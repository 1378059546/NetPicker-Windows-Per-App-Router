"""本地 SOCKS5 强制出口中继（生产版）。

Chromium 系多进程应用无法被 ForceBindIP 可靠注入（NetworkService 子进程
逃逸且注入版进程树会在 1-2 分钟内崩溃），改为本机代理方案：

  浏览器 --proxy-server=socks5://127.0.0.1:<port>  →  SocksRelay
  →  上游 socket 显式 bind((source_ip, 0)) 再 connect

出口被强制到指定网卡。这是**硬失败**设计：源网卡不存在时上游 bind() 抛
WinError 10049，向浏览器回 SOCKS 失败码使其真的连不上，绝不静默放行。

仅监听回环地址（本机代理，禁止暴露到局域网）；标准库实现；
单线程 selectors 事件循环跑在守护线程里。
"""
from __future__ import annotations

import selectors
import socket
import threading
import time

LOOPBACK_PREFIX = "127."
MAX_CONNECTIONS = 512       # 并发连接上限，超出直接回 SOCKS 失败码
IDLE_TIMEOUT = 300.0        # 空闲连接超时（秒）

# SOCKS5 回复码
REP_OK = 0x00
REP_GENERAL = 0x01           # general SOCKS server failure
REP_CMD_UNSUPPORTED = 0x07   # command not supported（仅支持 CONNECT）
REP_ATYP_UNSUPPORTED = 0x08  # address type not supported（IPv6 不支持）

# 连接状态
ST_GREET = 0        # 等待方法协商
ST_REQ = 1          # 等待 CONNECT 请求
ST_CONNECTING = 2   # 上游连接中
ST_RELAY = 3        # 双向转发中

REPLY_OK = b"\x05\x00\x00\x01" + b"\x00" * 6   # 成功：BND.ADDR 0.0.0.0:0


def _err_reply(code: int) -> bytes:
    return b"\x05" + bytes([code]) + b"\x00\x01" + b"\x00" * 6


class EgressUnavailable(Exception):
    """指定源 IP 不在本机网卡地址中，出口不可用。"""


def is_local_ipv4(ip: str) -> bool:
    """探测 ip 是否可作为本机出站源地址（能 bind 即为本机地址）。

    bind 失败（典型 WinError 10049）说明该地址不属于任何本机网卡。
    """
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            probe.bind((ip, 0))
        finally:
            probe.close()
        return True
    except OSError:
        return False


class _Conn:
    """单条代理连接的状态。"""

    __slots__ = ("sock", "up", "state", "target", "ok", "c2u", "u2c",
                 "client_eof", "up_eof", "last_active", "closed",
                 "client_reg", "up_reg")

    def __init__(self, sock: socket.socket):
        self.sock: socket.socket | None = sock    # 浏览器侧
        self.up: socket.socket | None = None      # 上游侧
        self.state = ST_GREET
        self.target = ""
        self.ok = False
        self.c2u = b""              # 待发：浏览器 → 上游
        self.u2c = b""              # 待发：上游 → 浏览器
        self.client_eof = False
        self.up_eof = False
        self.last_active = time.monotonic()
        self.closed = False
        self.client_reg = True      # client sock 是否已注册到 selector
        self.up_reg = False


class SocksRelay:
    """绑定指定源 IP 的本机 SOCKS5 中继。

    用法：
        relay = SocksRelay("192.168.100.100")
        port = relay.start()
        ... 启动浏览器 --proxy-server=socks5://127.0.0.1:<port>
        relay.stop()
    """

    def __init__(self, source_ip: str, host: str = "127.0.0.1", port: int = 0):
        if host != "127.0.0.1" and not host.startswith(LOOPBACK_PREFIX):
            raise ValueError(
                f"拒绝监听非回环地址 {host}：本机代理只允许 127.x.x.x")
        self.source_ip = source_ip
        self.host = host
        self.requested_port = port
        self._listener: socket.socket | None = None
        self._sel: selectors.DefaultSelector | None = None
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._conns: dict[int, _Conn] = {}   # id(client sock) → conn
        self._stats = {"total": 0, "active": 0, "bind_failed": 0,
                       "last_error": ""}

    # ---- 对外接口 ------------------------------------------------------

    @property
    def stats(self) -> dict:
        with self._lock:
            return dict(self._stats)

    def start(self) -> int:
        """启动事件循环线程，返回实际监听端口。已启动时返回现有端口。

        监听端口起不来（占用/权限）抛 EgressUnavailable，由启动器统一提示。
        """
        if self._listener is not None:
            return self._listener.getsockname()[1]
        self._stop_event.clear()
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind((self.host, self.requested_port))
            listener.listen(128)
        except OSError as exc:
            try:
                listener.close()
            except OSError:
                pass
            raise EgressUnavailable(
                f"本地代理端口 {self.host}:{self.requested_port} 启动失败：{exc}"
            ) from exc
        listener.setblocking(False)
        self._listener = listener
        self._sel = selectors.DefaultSelector()
        self._sel.register(listener, selectors.EVENT_READ, ("listener", None))
        self._thread = threading.Thread(
            target=self._run, name=f"socks-relay-{self.source_ip}",
            daemon=True)
        self._thread.start()
        return listener.getsockname()[1]

    def stop(self) -> None:
        """幂等关停：断开所有连接、关闭监听端口并回收线程。"""
        if self._stop_event.is_set() and self._listener is None:
            return
        self._stop_event.set()
        listener, self._listener = self._listener, None
        if listener is not None:
            try:
                listener.close()
            except OSError:
                pass
        for conn in list(self._conns.values()):
            self._drop(conn)
        thread, self._thread = self._thread, None
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
        sel, self._sel = self._sel, None
        if sel is not None:
            sel.close()

    # ---- 事件循环（守护线程内） -----------------------------------------

    def _run(self) -> None:
        sel = self._sel
        listener = self._listener
        while not self._stop_event.is_set():
            try:
                events = sel.select(timeout=0.5)
            except OSError:
                continue
            for key, mask in events:
                kind, conn = key.data
                if conn is not None and conn.closed:
                    continue  # 同一轮 select 里已被另一侧事件关闭
                try:
                    if kind == "listener":
                        self._accept(listener)
                    elif kind == "client":
                        self._on_client(conn, mask)
                    else:
                        self._on_upstream(conn, mask)
                except Exception as exc:  # 单连接异常不拖垮事件循环
                    self._record_error(f"conn {conn.target}: {exc!r}")
                    self._drop(conn)
            self._reap_idle()

    def _accept(self, listener: socket.socket) -> None:
        while True:
            try:
                sock, _addr = listener.accept()
            except (BlockingIOError, InterruptedError, OSError):
                return
            if self._stats["active"] >= MAX_CONNECTIONS:
                try:
                    sock.setblocking(True)
                    sock.sendall(_err_reply(REP_GENERAL))
                except OSError:
                    pass
                try:
                    sock.close()
                except OSError:
                    pass
                continue
            sock.setblocking(False)
            conn = _Conn(sock)
            self._conns[id(sock)] = conn
            self._stats["total"] += 1
            self._stats["active"] += 1
            self._sel.register(sock, selectors.EVENT_READ, ("client", conn))

    def _reap_idle(self) -> None:
        now = time.monotonic()
        for conn in list(self._conns.values()):
            if not conn.closed and now - conn.last_active > IDLE_TIMEOUT:
                self._drop(conn)

    # ---- 浏览器侧 ------------------------------------------------------

    def _on_client(self, conn: _Conn, mask: int) -> None:
        if mask & selectors.EVENT_WRITE:
            self._flush_client(conn)
            if conn.closed:
                return
        if conn.client_eof:
            return  # 已 EOF 的 socket 只剩冲刷职责
        conn.last_active = time.monotonic()
        try:
            data = conn.sock.recv(65536)
        except (BlockingIOError, InterruptedError):
            return
        except OSError:
            self._drop(conn)
            return
        if not data:
            self._client_eof(conn)
            return
        if conn.state == ST_GREET:
            if len(data) >= 2 and data[0] == 5:
                conn.u2c = b"\x05\x00"
                conn.state = ST_REQ
                self._update(conn)
            else:
                self._drop(conn)
            return
        if conn.state == ST_REQ:
            if len(data) < 4 or data[0] != 5 or data[1] != 0x01:
                code = (REP_CMD_UNSUPPORTED if data[:1] == b"\x05"
                        else REP_GENERAL)
                self._reply_then_close(conn, code)
                return
            target, host, port, err = self._parse_request(data)
            if err:
                self._reply_then_close(conn, err)
                return
            conn.target = target
            self._connect_upstream(conn, host, port)
            return
        if conn.state == ST_RELAY:
            conn.c2u += data
            self._update(conn)

    def _client_eof(self, conn: _Conn) -> None:
        conn.client_eof = True
        if conn.state == ST_RELAY:
            if not conn.c2u and conn.up is not None and not conn.up_eof:
                try:
                    conn.up.shutdown(socket.SHUT_WR)
                except OSError:
                    self._drop(conn)
                    return
                conn.up_eof = True
            self._maybe_finish(conn)
        else:
            self._drop(conn)

    def _connect_upstream(self, conn: _Conn, host: str, port: int) -> None:
        """上游连接：先显式 bind 源 IP（硬失败闸门），再非阻塞 connect。"""
        try:
            infos = socket.getaddrinfo(host, port, socket.AF_INET,
                                       socket.SOCK_STREAM)
            dest = infos[0][4]
            up = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            up.setblocking(False)
            up.bind((self.source_ip, 0))          # <<< 强制出口网卡
            up.connect_ex(dest)
        except (OSError, UnicodeError) as exc:
            try:
                up.close()                        # 已创建的 socket 一并回收
            except (OSError, UnboundLocalError, NameError):
                pass
            # 硬失败：源网卡不存在（典型 WinError 10049）等，绝不静默放行
            with self._lock:
                self._stats["bind_failed"] += 1
                self._stats["last_error"] = str(exc)
            print(f"EGRESS_UNAVAILABLE source_ip={self.source_ip} "
                  f"target={conn.target} err={exc}", flush=True)
            self._reply_then_close(conn, REP_GENERAL)
            return
        conn.up = up
        self._sel.register(up, selectors.EVENT_WRITE, ("upstream", conn))
        conn.up_reg = True
        conn.state = ST_CONNECTING
        self._update(conn)

    @staticmethod
    def _parse_request(data: bytes) -> tuple:
        """解析 CONNECT 请求 → (target, host, port, 错误码)。"""
        atyp = data[3]
        if atyp == 0x01:                                # IPv4
            if len(data) < 10:
                return "", "", 0, REP_GENERAL
            host = socket.inet_ntop(socket.AF_INET, data[4:8])
            port = int.from_bytes(data[8:10], "big")
        elif atyp == 0x03:                              # 域名
            n = data[4]
            if len(data) < 5 + n + 2:
                return "", "", 0, REP_GENERAL
            host = data[5:5 + n].decode("ascii", errors="replace")
            port = int.from_bytes(data[5 + n:7 + n], "big")
        else:                                           # IPv6 等不支持
            return "", "", 0, REP_ATYP_UNSUPPORTED
        return f"{host}:{port}", host, port, REP_OK

    # ---- 上游侧 --------------------------------------------------------

    def _on_upstream(self, conn: _Conn, mask: int) -> None:
        if mask & selectors.EVENT_WRITE:
            self._flush_upstream(conn)
            if conn.closed:
                return
        if conn.up_eof:
            return  # 已 EOF 的 socket 只剩冲刷职责
        conn.last_active = time.monotonic()
        if conn.state == ST_CONNECTING:
            err = conn.up.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
            if err != 0:
                self._reply_then_close(conn, REP_GENERAL)
                return
            conn.ok = True
            conn.state = ST_RELAY
            conn.u2c += REPLY_OK
            self._update(conn)
            return
        try:
            data = conn.up.recv(65536)
        except (BlockingIOError, InterruptedError):
            return
        except OSError:
            self._drop(conn)
            return
        if not data:
            conn.up_eof = True
            if not conn.u2c and conn.sock is not None and not conn.client_eof:
                try:
                    conn.sock.shutdown(socket.SHUT_WR)
                except OSError:
                    self._drop(conn)
                    return
                conn.client_eof = True
            self._maybe_finish(conn)
            return
        conn.u2c += data
        self._update(conn)

    # ---- 转发泵（半关闭 + 背压） ----------------------------------------

    def _flush_client(self, conn: _Conn) -> None:
        if conn.u2c and conn.sock is not None:
            try:
                n = conn.sock.send(conn.u2c)
            except (BlockingIOError, InterruptedError):
                return
            except OSError:
                self._drop(conn)
                return
            conn.u2c = conn.u2c[n:]
        if (not conn.u2c and conn.up_eof and not conn.client_eof
                and conn.sock is not None):
            try:
                conn.sock.shutdown(socket.SHUT_WR)
            except OSError:
                self._drop(conn)
                return
            conn.client_eof = True
        self._maybe_finish(conn)

    def _flush_upstream(self, conn: _Conn) -> None:
        if conn.c2u and conn.up is not None:
            try:
                n = conn.up.send(conn.c2u)
            except (BlockingIOError, InterruptedError):
                return
            except OSError:
                self._drop(conn)
                return
            conn.c2u = conn.c2u[n:]
        if (not conn.c2u and conn.client_eof and not conn.up_eof
                and conn.up is not None):
            try:
                conn.up.shutdown(socket.SHUT_WR)
            except OSError:
                self._drop(conn)
                return
            conn.up_eof = True
        self._maybe_finish(conn)

    def _maybe_finish(self, conn: _Conn) -> None:
        if conn.client_eof and conn.up_eof and not conn.u2c and not conn.c2u:
            self._drop(conn)
        else:
            self._update(conn)

    # ---- 订阅管理 ------------------------------------------------------

    def _update(self, conn: _Conn) -> None:
        """按状态重算两侧 socket 的读写订阅。

        EOF 且无待发数据的 socket 订阅为 0 事件——selectors 不接受 0，
        此时注销该 socket，待重新有待发数据时再注册。
        """
        if conn.closed or self._sel is None:
            return
        try:
            if conn.state == ST_RELAY:
                cev = selectors.EVENT_READ
                if conn.client_eof:
                    cev = selectors.EVENT_WRITE if conn.u2c else 0
                elif conn.u2c:
                    cev |= selectors.EVENT_WRITE
                self._sub(conn, "client", cev)
                if conn.up is not None:
                    uev = selectors.EVENT_READ
                    if conn.up_eof:
                        uev = selectors.EVENT_WRITE if conn.c2u else 0
                    elif conn.c2u:
                        uev |= selectors.EVENT_WRITE
                    self._sub(conn, "upstream", uev)
            elif conn.state == ST_CONNECTING:
                # 上游结果未定前，浏览器侧数据一律忽略（处理器有守卫）
                self._sub(conn, "client", selectors.EVENT_READ)
                self._sub(conn, "upstream", selectors.EVENT_WRITE)
            else:  # 握手阶段：读请求，且冲握手回复
                ev = selectors.EVENT_READ
                if conn.u2c:
                    ev |= selectors.EVENT_WRITE
                self._sub(conn, "client", ev)
        except (OSError, ValueError):
            self._drop(conn)

    def _sub(self, conn: _Conn, side: str, events: int) -> None:
        sock_attr = "sock" if side == "client" else "up"
        sock = getattr(conn, sock_attr)
        registered = conn.client_reg if side == "client" else conn.up_reg
        if sock is None:
            return
        if events == 0:
            if registered:
                try:
                    self._sel.unregister(sock)
                except (KeyError, ValueError):
                    pass
                if side == "client":
                    conn.client_reg = False
                else:
                    conn.up_reg = False
            return
        tag = ("client", conn) if side == "client" else ("upstream", conn)
        try:
            if registered:
                self._sel.modify(sock, events, tag)
            else:
                self._sel.register(sock, events, tag)
                if side == "client":
                    conn.client_reg = True
                else:
                    conn.up_reg = True
        except (KeyError, ValueError):
            raise

    # ---- 关闭 ----------------------------------------------------------

    def _drop(self, conn: _Conn) -> None:
        """关闭并清理一条连接（幂等）。"""
        if conn.closed:
            return
        conn.closed = True
        if conn.sock is not None:
            self._conns.pop(id(conn.sock), None)
        self._close_sockets(conn)
        self._stats["active"] = max(0, self._stats["active"] - 1)

    def _close_sockets(self, conn: _Conn) -> None:
        for side in ("up", "sock"):
            sock = getattr(conn, side)
            reg_key = f"{'client' if side == 'sock' else 'up'}_reg"
            if sock is None:
                continue
            setattr(conn, side, None)
            setattr(conn, reg_key, False)
            if self._sel is not None:
                try:
                    self._sel.unregister(sock)
                except Exception:
                    pass
            try:
                sock.close()
            except OSError:
                pass

    def _reply_then_close(self, conn: _Conn, code: int) -> None:
        """回 SOCKS 失败码后关闭：先断上游，回复经 u2c 泵冲刷后自然收尾。"""
        if conn.up is not None:
            self._sel.unregister(conn.up)
            try:
                conn.up.close()
            except OSError:
                pass
            conn.up = None
            conn.up_reg = False
        conn.u2c += _err_reply(code)
        conn.state = ST_RELAY
        conn.up_eof = True
        conn.client_eof = True
        self._update(conn)

    def _record_error(self, msg: str) -> None:
        with self._lock:
            self._stats["last_error"] = msg
