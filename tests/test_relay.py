"""relay / 双通道启动 单元级验证。

覆盖：SocksRelay 正常转发（echo server）、上游源地址强制、源网卡不存在
的硬失败路径、launch_proxied 参数构造与冲突回退、detect_route_mode 判定、
storage route 字段向后兼容、stop 幂等与端口释放。

运行：C:\\Python312\\python.exe -m unittest discover -s tests -v
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import launcher  # noqa: E402
import relay as relay_mod  # noqa: E402
import storage  # noqa: E402
from relay import SocksRelay, is_local_ipv4  # noqa: E402

PY_EXE = r"C:\Python312\python.exe"

# ---- 真机路径（Edge / notepad）：路径规范化与通道判定用 ----------------
EDGE_APP_DIR = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application")
EDGE_STUB_EXE = EDGE_APP_DIR / "msedge.exe"
# 缺陷报告里那台机器上的版本目录（用户从任务管理器「打开文件所在位置」
# 拿到的就是这里的 exe）
EDGE_REPORTED_EXE = EDGE_APP_DIR / "157.0.4341.42" / "msedge.exe"
NOTEPAD_EXE = Path(r"C:\Windows\System32\notepad.exe")


def edge_version_exe() -> Path | None:
    """真机上任一版本号目录里的 msedge.exe；取不到返回 None。

    版本号随 Edge 自动更新变化，不写死：报告路径不在了就退到最新版本号
    目录，避免测试因浏览器升级而失效。
    """
    if EDGE_REPORTED_EXE.is_file():
        return EDGE_REPORTED_EXE
    if not EDGE_STUB_EXE.is_file():
        return None
    try:
        for sub in sorted(EDGE_APP_DIR.iterdir(), reverse=True):
            if not sub.is_dir():
                continue
            if not launcher._VERSION_DIR_RE.match(sub.name):
                continue
            exe = sub / "msedge.exe"
            if exe.is_file():
                return exe
    except OSError:
        return None
    return None


def _free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class EchoServer:
    """本地回环 echo server：逐字节回显，并记录每个客户端的 peer 地址。"""

    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.port = self.sock.getsockname()[1]
        self.peer_ips = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self):
        self.sock.settimeout(0.2)
        while not self._stop.is_set():
            try:
                conn, addr = self.sock.accept()
            except (socket.timeout, OSError):
                continue
            self.peer_ips.append(addr[0])
            try:
                conn.settimeout(3)
                data = conn.recv(65536)
                conn.sendall(data)
            except OSError:
                pass
            finally:
                conn.close()

    def stop(self):
        self._stop.set()
        self._thread.join(timeout=2)
        self.sock.close()


def _socks_connect(port: int, target: bytes, timeout: float = 5.0):
    """作为 SOCKS5 客户端走完整握手 + CONNECT，返回 (reply, sock)。"""
    sock = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    sock.settimeout(timeout)
    sock.sendall(b"\x05\x01\x00")           # greeting: 无认证
    reply = sock.recv(2)
    assert reply == b"\x05\x00", f"方法协商失败: {reply!r}"
    sock.sendall(b"\x05\x01\x00" + target)  # CMD=CONNECT
    reply = sock.recv(32)
    return reply, sock


class SocksRelayTest(unittest.TestCase):
    """relay.SocksRelay：转发、源地址、硬失败、生命周期。"""

    def setUp(self):
        self.cleanup = []

    def tearDown(self):
        for item in self.cleanup:
            item()
        for relay in self._relays():
            relay.stop()

    def _relays(self):
        import gc
        for obj in gc.get_objects():
            if isinstance(obj, SocksRelay):
                yield obj

    def _track(self, close_fn):
        self.cleanup.append(close_fn)

    def test_relay_roundtrip_and_source_ip(self):
        """CONNECT 经 relay 到 echo server 正常收发，上游源地址=127.0.0.1。"""
        echo = EchoServer()
        self._track(echo.stop)
        relay = SocksRelay("127.0.0.1")
        self._track(relay.stop)
        port = relay.start()

        target = b"\x01" + socket.inet_aton("127.0.0.1") + \
            self.echo_port_bytes(echo.port)
        reply, sock = _socks_connect(port, target)
        self.assertEqual(reply[1], 0x00, f"CONNECT 应成功: {reply!r}")
        sock.sendall(b"hello-netpicker")
        self.assertEqual(sock.recv(1024), b"hello-netpicker")
        sock.close()
        self.assertIn("127.0.0.1", echo.peer_ips, "echo 看到的源地址应是 127.0.0.1")
        self.assertEqual(relay.stats["total"], 1)
        self.assertEqual(relay.stats["bind_failed"], 0)

    @staticmethod
    def echo_port_bytes(port):
        return port.to_bytes(2, "big")

    def test_hard_fail_when_source_ip_missing(self):
        """源 IP 不存在 → 回 0x01 失败码、bind_failed=1、无成功建连。"""
        echo = EchoServer()
        self._track(echo.stop)
        relay = SocksRelay("192.168.99.99")
        self._track(relay.stop)
        port = relay.start()

        target = b"\x01" + socket.inet_aton("127.0.0.1") + \
            self.echo_port_bytes(echo.port)
        reply, sock = _socks_connect(port, target)
        self.assertEqual(reply[1], 0x01, "应回 SOCKS general failure")
        sock.close()
        # 让事件循环处理完
        deadline = time.time() + 2
        while time.time() < deadline and relay.stats["bind_failed"] < 1:
            time.sleep(0.05)
        self.assertEqual(relay.stats["bind_failed"], 1)
        self.assertEqual(echo.peer_ips, [], "硬失败时不能有任何成功建连")
        self.assertTrue(relay.stats["last_error"])

    def test_ipv6_target_reply_08(self):
        """ATYP=0x04（IPv6）→ 回 0x08 地址类型不支持。"""
        relay = SocksRelay("127.0.0.1")
        self._track(relay.stop)
        port = relay.start()
        target = b"\x04" + b"\x00" * 16 + (80).to_bytes(2, "big")
        reply, sock = _socks_connect(port, target)
        self.assertEqual(reply[1], 0x08)
        sock.close()

    def test_stop_idempotent_and_port_released(self):
        """stop() 幂等；连续 start/stop 10 次不报 WinError 10048。"""
        relay = SocksRelay("127.0.0.1")
        self._track(relay.stop)
        for _ in range(10):
            port = relay.start()
            relay.stop()
            relay.stop()  # 幂等
            # 端口应已释放：可立即重新 bind
            probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            probe.bind(("127.0.0.1", port))
            probe.close()
        self.assertEqual(relay.stats["active"], 0)

    def test_reject_non_loopback_host(self):
        """host 非 127.x → 构造时直接拒绝。"""
        with self.assertRaises(ValueError):
            SocksRelay("127.0.0.1", host="0.0.0.0")

    def test_is_local_ipv4(self):
        self.assertTrue(is_local_ipv4("127.0.0.1"))
        self.assertFalse(is_local_ipv4("192.168.99.99"))


class LaunchProxiedTest(unittest.TestCase):
    """launch_proxied 参数构造、冲突回退与出口校验。"""

    NOTEPAD = Path(r"C:\Windows\System32\notepad.exe")

    def setUp(self):
        self.cleanup = []

    def tearDown(self):
        for item in self.cleanup:
            item()

    def _track(self, close_fn):
        self.cleanup.append(close_fn)

    def test_appends_proxy_args_and_keeps_user_args(self):
        """代理通道：追加 proxy 参数 + 独立 profile，且不破坏用户 args。"""
        captured = {}
        tmp_root = Path(tempfile.mkdtemp(prefix="np_profiles_"))
        self._track(lambda: shutil.rmtree(tmp_root, ignore_errors=True))
        self._track(launcher.stop_all)

        def fake_popen(cmd, cwd=None, **kw):
            captured["cmd"] = list(cmd)
            captured["cwd"] = cwd
            proc = mock.Mock()
            proc.pid = 4242
            proc.poll.return_value = 0
            proc.wait.return_value = 0
            return proc

        with mock.patch.object(launcher, "PROFILE_ROOT", tmp_root), \
                mock.patch.object(launcher.subprocess, "Popen", fake_popen):
            handle = launcher.launch_proxied(
                "127.0.0.1", str(self.NOTEPAD), ["--user-flag=1"],
                workdir=None, verify=False)
        try:
            port = handle.port
            cmd = captured["cmd"]
            self.assertEqual(cmd[0], str(self.NOTEPAD))
            self.assertEqual(cmd[1], "--user-flag=1")
            joined = " ".join(cmd[2:])
            self.assertIn(f"--proxy-server=socks5://127.0.0.1:{port}", joined)
            self.assertIn("--proxy-bypass-list=<-loopback>", joined)
            self.assertIn("--disable-quic", joined)
            self.assertIn("--user-data-dir=", joined, "必须强制独立 profile")
            self.assertIn("--disable-background-mode", joined)
            self.assertIn("--no-first-run", joined)
            self.assertIn("--no-default-browser-check", joined)
            self.assertIn("--new-window", joined)
            self.assertTrue(str(handle.profile).startswith(str(tmp_root)))
            self.assertRegex(Path(handle.profile).name,
                             r"^notepad-[0-9a-f]{8}$")
            self.assertTrue(Path(handle.profile).is_dir(), "profile 目录应已创建")
            self.assertTrue(handle.profile_created, "首次启动应标记为新建")
            self.assertEqual(handle.app_exe, str(self.NOTEPAD))
            self.assertEqual(handle.source_ip, "127.0.0.1")
            self.assertEqual(handle.mode, "proxy")
            self.assertGreater(port, 0)
            self.assertIsNotNone(handle.relay)
            self.assertEqual(handle.exe_path, str(self.NOTEPAD))
        finally:
            handle.stop()

    def test_user_supplied_profile_respected(self):
        """用户自带 --user-data-dir → 尊重不覆盖，也不额外追加首启参数。"""
        captured = {}
        self._track(launcher.stop_all)

        def fake_popen(cmd, cwd=None, **kw):
            captured["cmd"] = list(cmd)
            proc = mock.Mock()
            proc.pid = 4343
            proc.poll.return_value = 0
            return proc

        with mock.patch.object(launcher.subprocess, "Popen", fake_popen):
            handle = launcher.launch_proxied(
                "127.0.0.1", str(self.NOTEPAD),
                ["--user-data-dir=C:\\myprofile"], verify=False)
        try:
            joined = " ".join(captured["cmd"])
            self.assertEqual(joined.count("--user-data-dir"), 1, joined)
            self.assertIn("--user-data-dir=C:\\myprofile", joined)
            self.assertEqual(handle.profile, "")
        finally:
            handle.stop()

    def test_profile_dir_is_per_app_not_per_iface(self):
        """profile_dir_for：<stem 规整化>-<路径 sha1 前 8 位>，按应用固定。"""
        tmp_root = Path(tempfile.mkdtemp(prefix="np_profiles_"))
        self._track(lambda: shutil.rmtree(tmp_root, ignore_errors=True))
        with mock.patch.object(launcher, "PROFILE_ROOT", tmp_root):
            path = launcher.profile_dir_for(r"D:\Apps\My Browser.exe")
            self.assertTrue(path.is_dir(), "目录应被真实创建")
            self.assertRegex(path.name, r"^my-browser-[0-9a-f]{8}$")
            # 同一 exe（哪怕换了网卡）目录不变；不同 exe 目录不同
            self.assertEqual(launcher.profile_dir_for(
                r"D:\Apps\My Browser.exe"), path)
            other = launcher.profile_dir_for(r"D:\Apps\Other.exe")
            self.assertNotEqual(other, path)
            # 同名 exe 装在不同目录：stem 相同，靠路径哈希区分
            a = launcher.profile_dir_for(r"D:\A\app.exe")
            b = launcher.profile_dir_for(r"D:\B\app.exe")
            self.assertNotEqual(a, b, "同名不同目录的 exe 不能共用一个配置目录")

    def test_relay_map_tracks_live_port(self):
        """relay_map：启动后含该端口，handle.stop() 后立即移除。"""
        self._track(launcher.stop_all)
        release = threading.Event()

        def fake_popen(cmd, cwd=None, **kw):
            proc = mock.Mock()
            proc.pid = 4646
            proc.poll.return_value = None
            proc.wait.side_effect = lambda: release.wait(5)
            return proc

        tmp_root = Path(tempfile.mkdtemp(prefix="np_profiles_"))
        self._track(lambda: shutil.rmtree(tmp_root, ignore_errors=True))
        with mock.patch.object(launcher, "PROFILE_ROOT", tmp_root), \
                mock.patch.object(launcher.subprocess, "Popen", fake_popen):
            handle = launcher.launch_proxied(
                "127.0.0.1", str(self.NOTEPAD), [], verify=False)
        try:
            self.assertEqual(launcher.relay_map().get(handle.port),
                             (str(self.NOTEPAD).lower(), "127.0.0.1"))
        finally:
            handle.stop()
            release.set()
        self.assertNotIn(handle.port, launcher.relay_map())

    def test_relay_start_oserror_becomes_egress_unavailable(self):
        """本地端口起不来（OSError）→ 转 EgressUnavailable 交给 UI 提示。"""
        fake_relay = mock.Mock()
        fake_relay.start.side_effect = OSError(10048, "address in use")
        with mock.patch.object(launcher, "SocksRelay",
                               return_value=fake_relay), \
                mock.patch.object(launcher.subprocess, "Popen") as fake_popen:
            with self.assertRaises(relay_mod.EgressUnavailable) as ctx:
                launcher.launch_proxied("127.0.0.1", str(self.NOTEPAD), [])
            fake_popen.assert_not_called()
        self.assertIn("127.0.0.1", str(ctx.exception))
        fake_relay.stop.assert_called()

    def test_duplicate_proxy_launch_rejected(self):
        """同一配置目录已有存活实例 → AlreadyRunning，且不起 relay/Popen。"""
        with mock.patch.object(launcher, "profile_instances",
                               return_value=[1234]), \
                mock.patch.object(launcher, "SocksRelay") as fake_relay, \
                mock.patch.object(launcher.subprocess, "Popen") as fake_popen:
            with self.assertRaises(launcher.AlreadyRunning) as ctx:
                launcher.launch_proxied("127.0.0.1", str(self.NOTEPAD), [])
            fake_popen.assert_not_called()
            fake_relay.assert_not_called()
        self.assertIn("已在运行", str(ctx.exception))
        self.assertIn("1234", str(ctx.exception))

    def test_profile_instances_filters_browser_role(self):
        """profile_instances：只认带该 --user-data-dir 的 browser 角色。"""
        class P:
            def __init__(self, pid, cmd, name="msedge.exe"):
                self.info = {"pid": pid, "name": name}
                self._cmd = cmd

            def cmdline(self):
                return self._cmd

        root = Path(r"C:\Users\x\AppData\Local\NetPicker\profiles\msedge-ab12cd34")
        procs = [
            P(1, ["msedge.exe", f"--user-data-dir={root}"]),
            P(2, ["msedge.exe", f"--user-data-dir={root}", "--type=renderer"]),
            P(3, ["msedge.exe", "--user-data-dir=C:\\other"]),
            P(4, ["msedge.exe", f"--user-data-dir={root}"], name="chrome.exe"),
        ]
        with mock.patch.object(launcher.psutil, "process_iter",
                               return_value=procs):
            # 不给名字时按命令行匹配：同名目录的 4 号也算（名字只是性能筛）
            self.assertEqual(launcher.profile_instances(root), [1, 4])
            # 给了进程名候选后，先把别的进程筛掉（性能路径）
            self.assertEqual(
                launcher.profile_instances(root, ["msedge.exe"]), [1])

    def test_live_pids_merges_profile_and_launcher_process(self):
        """live_pids：目录里的 browser + 启动进程去重合并。

        关键：LaunchHandle 自己的 stub 已退出，但目录里还有 browser 活着时，
        live_pids() 必须非空——否则卡片会被判成「已停止」。
        """
        proc = mock.Mock()
        proc.pid = 4321
        proc.poll.return_value = None
        handle = launcher.LaunchHandle(mode="proxy", proc=proc,
                                       profile_dir=Path(r"C:\p"))
        with mock.patch.object(launcher, "profile_instances",
                               return_value=[111, 4321]):
            self.assertEqual(handle.live_pids(), [111, 4321])
        proc.poll.return_value = 0          # stub 已退
        with mock.patch.object(launcher, "profile_instances",
                               return_value=[222]):
            self.assertEqual(handle.live_pids(), [222],
                             "目录里仍有 browser 就不能判退出")
        with mock.patch.object(launcher, "profile_instances",
                               return_value=[]):
            self.assertEqual(handle.live_pids(), [])

    def test_verify_failure_cleans_up_and_unregisters(self):
        """能读到命令行但没有代理参数（参数被吞）→ 清场：杀树、关中继、撤登记。"""
        proc = mock.Mock()
        proc.pid = 8888
        proc.poll.return_value = None          # 进程还活着，但命令行没有代理参数
        handle = launcher.LaunchHandle(mode="proxy", proc=proc,
                                       relay=mock.Mock(), port=17998,
                                       profile_dir=Path(r"C:\p"))
        launcher._RELAY_REGISTRY[17998] = ("x.exe", "127.0.0.1")
        try:
            with mock.patch.object(launcher, "profile_instances",
                                   return_value=[8888]), \
                    mock.patch.object(launcher, "_cmdline_of",
                                      return_value="msedge.exe about:blank"), \
                    mock.patch.object(launcher, "kill_tree") as fake_kill:
                ok = launcher._verify_handle(handle, timeout=0.3,
                                             interval=0.05)
            self.assertFalse(ok)
            self.assertFalse(handle.verified)
            self.assertIn("没有我们下发的代理参数", handle.verify_reason)
            fake_kill.assert_called_once_with(8888)
            handle.relay.stop.assert_called_once()
            self.assertNotIn(17998, launcher.relay_map(), "清场后中继不应再登记")
        finally:
            launcher._RELAY_REGISTRY.pop(17998, None)

    def test_verify_unreadable_cmdline_does_not_kill(self):
        """命令行一个都读不到（权限/已退出）→ 只写原因，绝不杀进程、不关中继。"""
        proc = mock.Mock()
        proc.pid = 999
        proc.poll.return_value = None
        relay = mock.Mock()
        handle = launcher.LaunchHandle(mode="proxy", proc=proc, relay=relay,
                                       port=17997,
                                       profile_dir=Path(r"C:\p"))
        launcher._RELAY_REGISTRY[17997] = ("x.exe", "127.0.0.1")
        try:
            with mock.patch.object(launcher, "profile_instances",
                                   return_value=[999]), \
                    mock.patch.object(launcher, "_cmdline_of",
                                      return_value=""), \
                    mock.patch.object(launcher, "kill_tree") as fake_kill:
                ok = launcher._verify_handle(handle, timeout=0.3,
                                             interval=0.05)
            self.assertFalse(ok)
            self.assertFalse(handle.verified)
            self.assertIn("无法读取", handle.verify_reason)
            fake_kill.assert_not_called()
            relay.stop.assert_not_called()
            self.assertIn(17997, launcher.relay_map(), "不能替用户结束浏览器")
        finally:
            launcher._RELAY_REGISTRY.pop(17997, None)

    def test_verify_handle_detects_stub_exit(self):
        """自检：Popen 进程提前退出（单实例 stub）→ 判定失败，不杀任何东西。"""
        proc = mock.Mock()
        proc.pid = 6666
        proc.poll.return_value = 0
        handle = launcher.LaunchHandle(mode="proxy", proc=proc,
                                       relay=mock.Mock(), port=17999)
        with mock.patch.object(launcher, "kill_tree") as fake_kill:
            ok = launcher._verify_handle(handle, timeout=0.5, interval=0.05)
        self.assertFalse(ok)
        self.assertFalse(handle.verified)
        self.assertIn("提前退出", handle.verify_reason)
        fake_kill.assert_not_called()

    def test_probe_sets_verified_from_cmdline(self):
        """探测：命令行含本端口 proxy → True；不含 → False + 原因。"""
        proc = mock.Mock()
        proc.pid = 7777
        proc.poll.return_value = None
        handle = launcher.LaunchHandle(mode="proxy", proc=proc,
                                       relay=mock.Mock(), port=17999,
                                       profile_dir=Path(r"C:\p"))
        good = "msedge.exe --proxy-server=socks5://127.0.0.1:17999"
        with mock.patch.object(launcher, "profile_instances",
                               return_value=[111]), \
                mock.patch.object(launcher, "_cmdline_of", return_value=good):
            self.assertTrue(launcher._verify_handle(handle, timeout=1.0,
                                                    interval=0.05))
        self.assertTrue(handle.verified)
        self.assertEqual(handle.verify_reason, "")

        handle2 = launcher.LaunchHandle(mode="proxy", proc=proc,
                                        relay=mock.Mock(), port=17999,
                                        profile_dir=Path(r"C:\p"))
        with mock.patch.object(launcher, "profile_instances",
                               return_value=[111]), \
                mock.patch.object(launcher, "_cmdline_of",
                                  return_value="msedge.exe about:blank"), \
                mock.patch.object(launcher, "kill_tree"):
            self.assertFalse(launcher._verify_handle(handle2, timeout=0.3,
                                                     interval=0.05))
        self.assertFalse(handle2.verified)
        self.assertTrue(handle2.verify_reason)

    def test_verify_handle_ok_when_cmdline_has_proxy(self):
        """自检：任一 browser 进程命令行带本 relay 端口 → verified=True。"""
        proc = mock.Mock()
        proc.pid = 7777
        proc.poll.return_value = None
        handle = launcher.LaunchHandle(mode="proxy", proc=proc,
                                       relay=mock.Mock(), port=17999,
                                       profile_dir=Path(r"C:\p"))

        fake_root = mock.Mock()
        fake_root.cmdline.return_value = [
            "msedge.exe", "--proxy-server=socks5://127.0.0.1:17999"]
        with mock.patch.object(launcher, "profile_instances",
                               return_value=[7777]), \
                mock.patch.object(launcher.psutil, "Process",
                                  return_value=fake_root):
            ok = launcher._verify_handle(handle, timeout=0.5, interval=0.05)
        self.assertTrue(ok, handle.verify_reason)
        self.assertTrue(handle.verified)
        self.assertEqual(handle.verify_reason, "")

    def test_verify_runs_in_background_by_default(self):
        """launch_proxied 默认不阻塞：探测在后台，调用返回 < 0.5 秒。"""
        proc = mock.Mock()
        proc.pid = 9999
        proc.poll.return_value = None
        tmp_root = Path(tempfile.mkdtemp(prefix="np_profiles_"))
        self._track(lambda: shutil.rmtree(tmp_root, ignore_errors=True))
        slow_probe = lambda *a, **k: time.sleep(3)      # noqa: E731
        with mock.patch.object(launcher, "PROFILE_ROOT", tmp_root), \
                mock.patch.object(launcher.subprocess, "Popen",
                                  return_value=proc), \
                mock.patch.object(launcher, "_verify_handle",
                                  side_effect=slow_probe), \
                mock.patch.object(launcher, "register_handle"):
            started = time.monotonic()
            handle = launcher.launch_proxied("127.0.0.1", str(self.NOTEPAD), [])
            elapsed = time.monotonic() - started
        try:
            self.assertLess(elapsed, 0.5, f"启动被探测阻塞了 {elapsed:.2f}s")
            self.assertFalse(handle.verified, "调用方返回时探测尚未出结论")
            self.assertEqual(handle.verify_port, handle.port)
        finally:
            handle.stop()

    def test_kill_tree_returns_zero_when_process_missing(self):
        """kill_tree：psutil 拿不到进程 → 返回 0，且不调用任何外部命令。"""
        with mock.patch.object(launcher.psutil, "Process",
                               side_effect=launcher.psutil.NoSuchProcess(1)), \
                mock.patch.object(launcher.subprocess, "run") as fake_run:
            self.assertEqual(launcher.kill_tree(1234), 0)
        fake_run.assert_not_called()

    def test_relay_start_port_conflict_raises_egress(self):
        """监听端口被占用 → relay.start 抛 EgressUnavailable。"""
        blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        blocker.bind(("127.0.0.1", 0))
        port = blocker.getsockname()[1]
        blocker.listen(1)
        try:
            relay = SocksRelay("127.0.0.1", port=port)
            with self.assertRaises(relay_mod.EgressUnavailable):
                relay.start()
        finally:
            blocker.close()

    def test_user_proxy_server_falls_back_to_inject(self):
        """用户已给 --proxy-server → 不覆盖，回退注入通道并给出原因。"""
        with mock.patch.object(launcher, "launch_bound") as fake_bound:
            fake_bound.return_value = mock.Mock(pid=1, poll=lambda: 0,
                                                wait=lambda t=None: 0)
            handle = launcher.launch_proxied(
                "127.0.0.1", str(self.NOTEPAD),
                ["--proxy-server=http://127.0.0.1:8118"])
            self.assertEqual(handle.mode, "inject")
            self.assertIn("--proxy-server", handle.note)
            fake_bound.assert_called_once()
        # 用户给 --no-proxy-server 同样回退
        with mock.patch.object(launcher, "launch_bound") as fake_bound:
            fake_bound.return_value = mock.Mock(pid=1, poll=lambda: 0,
                                                wait=lambda t=None: 0)
            handle = launcher.launch_proxied(
                "127.0.0.1", str(self.NOTEPAD), ["--no-proxy-server"])
            self.assertEqual(handle.mode, "inject")

    def test_egress_unavailable_raises(self):
        """出口 IP 不在本机网卡 → 启动前直接抛 EgressUnavailable。"""
        with mock.patch.object(launcher.subprocess, "Popen") as fake_popen:
            with self.assertRaises(relay_mod.EgressUnavailable):
                launcher.launch_proxied("192.168.99.99", str(self.NOTEPAD),
                                        [])
            fake_popen.assert_not_called()

    def test_detect_route_mode(self):
        """Edge 目录 → proxy 且理由含特征文件；notepad → inject。"""
        edge_dir = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application")
        msedge = edge_dir / "msedge.exe"
        if msedge.is_file():
            mode, reason = launcher.explain_route_mode(msedge)
            self.assertEqual(mode, "proxy")
            self.assertTrue("chrome_elf.dll" in reason
                            or "icudtl.dat" in reason
                            or "特征文件" in reason, reason)
        mode, reason = launcher.explain_route_mode(self.NOTEPAD)
        self.assertEqual(mode, "inject", reason)
        self.assertEqual(launcher.detect_route_mode(self.NOTEPAD), "inject")


class KillTreeRealProcessTest(unittest.TestCase):
    """kill_tree：真实父子进程树必须一起被结束。"""

    def test_kill_tree_terminates_parent_and_child(self):
        import psutil
        parent = subprocess.Popen([
            PY_EXE, "-c",
            "import subprocess, sys, time; "
            "subprocess.Popen([sys.executable, '-c', "
            "'import time; time.sleep(120)']); "
            "time.sleep(120)",
        ])
        try:
            deadline = time.time() + 15
            child_pid = 0
            while time.time() < deadline and not child_pid:
                try:
                    kids = psutil.Process(parent.pid).children(recursive=True)
                except psutil.Error:
                    kids = []
                if kids:
                    child_pid = kids[0].pid
                else:
                    time.sleep(0.1)
            self.assertTrue(child_pid, "15 秒内未观察到子进程，无法验证进程树")

            count = launcher.kill_tree(parent.pid, timeout=5.0)
            self.assertGreaterEqual(count, 2, "父+子都应被处理")
            self.assertIsNotNone(parent.wait(timeout=10), "父进程应被结束")
            deadline = time.time() + 5
            while time.time() < deadline and psutil.pid_exists(child_pid):
                time.sleep(0.1)
            self.assertFalse(psutil.pid_exists(child_pid), "子进程应被结束")
        finally:
            if parent.poll() is None:
                parent.kill()


class StorageRouteCompatTest(unittest.TestCase):
    """storage route 字段：向后兼容，旧配置不得被改写塞键。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="netpicker_route_"))
        self._patcher = mock.patch.multiple(
            storage,
            CONFIG_DIR=self.tmp,
            CONFIG_PATH=self.tmp / "config.json",
        )
        self._patcher.start()

    def tearDown(self):
        self._patcher.stop()
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_legacy_config_roundtrip_without_route_key(self):
        """旧配置（无 route）读入再保存，文件不应多出 route 键。"""
        legacy = {
            "{GUID-A}": [{"name": "foo", "exe_path": r"D:\a\foo.exe",
                          "args": []}],
            storage.NAMES_KEY: {"{GUID-A}": "以太网"},
        }
        with open(storage.CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(legacy, f, ensure_ascii=False)

        loaded = storage.load_config()
        self.assertEqual(storage.get_route(loaded["{GUID-A}"][0]), "auto")
        storage.save_config(loaded)

        raw = json.loads(storage.CONFIG_PATH.read_text(encoding="utf-8"))
        self.assertNotIn("route", raw["{GUID-A}"][0],
                         "旧条目保存后不应凭空多出 route 键")

    def test_route_values(self):
        app = {"name": "x", "exe_path": "x.exe", "route": "proxy"}
        self.assertEqual(storage.get_route(app), "proxy")
        self.assertEqual(storage.get_route({"name": "y"}), "auto")
        self.assertEqual(storage.get_route({"route": "bogus"}), "auto")


class NormalizeExePathTest(unittest.TestCase):
    """normalize_exe_path：版本目录路径还原成启动存根（纯路径判断）。"""

    def test_edge_version_dir_restores_launch_stub(self):
        """真机路径 …\\Application\\157.0.4341.42\\msedge.exe → Application 存根。"""
        exe = edge_version_exe()
        if exe is None:
            self.skipTest("本机没有 Edge，跳过真机路径用例")
        got = launcher.normalize_exe_path(str(exe))
        self.assertEqual(got, str(EDGE_STUB_EXE),
                         f"版本目录路径应还原成启动存根，实得 {got}")
        self.assertTrue(Path(got).is_file(), f"还原出的存根必须真实存在：{got}")

    def test_ordinary_exe_kept_as_is(self):
        """不含版本目录的普通路径必须原样返回（notepad.exe）。"""
        raw = str(NOTEPAD_EXE)
        self.assertEqual(launcher.normalize_exe_path(raw), raw)
        # 存根路径本身也不该被继续上溯
        stub = str(EDGE_STUB_EXE)
        self.assertEqual(launcher.normalize_exe_path(stub), stub)

    def test_missing_path_returns_input_without_raising(self):
        """文件不存在/路径非法一律原样返回，绝不抛异常。"""
        for raw in (r"C:\no such dir\9.9.9\a.exe", r"D:\tmp\1.2\ghost.exe",
                    "", "   ", "???", r"C:\\", "relative/x.exe"):
            got = launcher.normalize_exe_path(raw)
            self.assertIsInstance(got, str)
            self.assertEqual(got, raw)

    def test_version_dir_layout_built_from_scratch(self):
        """临时目录搭一份 Application\\<版本号>\\msedge.exe 布局。"""
        tmp = Path(tempfile.mkdtemp(prefix="netpicker_norm_"))
        try:
            app_dir = tmp / "Application"
            (app_dir / "3.4.5").mkdir(parents=True)
            stub = app_dir / "msedge.exe"
            stub.write_bytes(b"MZ")
            inner = app_dir / "3.4.5" / "msedge.exe"
            inner.write_bytes(b"MZ")
            self.assertEqual(launcher.normalize_exe_path(str(inner)), str(stub))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class EdgeVersionDirRouteModeTest(unittest.TestCase):
    """通道判定验收表：真机上这些路径的判定必须成立。"""

    def _assert_proxy(self, exe: Path) -> None:
        self.assertTrue(exe.is_file(), f"路径不存在：{exe}")
        mode, reason = launcher.explain_route_mode(exe)
        self.assertEqual(mode, "proxy", f"{exe} -> {mode}（{reason}）")

    def test_reported_version_dir_is_proxy(self):
        exe = edge_version_exe()
        if exe is None:
            self.skipTest("本机没有 Edge，跳过真机路径用例")
        self._assert_proxy(exe)

    def test_other_version_dir_is_proxy(self):
        """Edge 同时留着上一个版本目录，两个都得判对。"""
        other = EDGE_APP_DIR / "156.0.4314.58" / "msedge.exe"
        if not other.is_file():
            self.skipTest("本机没有 156.0.4314.58 版本目录")
        self._assert_proxy(other)

    def test_application_stub_is_proxy(self):
        if not EDGE_STUB_EXE.is_file():
            self.skipTest("本机没有 Edge 启动存根")
        self._assert_proxy(EDGE_STUB_EXE)

    def test_helper_exe_in_version_dir_is_proxy(self):
        """msedge_proxy.exe 是族成员，可能被单独拖进来绑定。"""
        exe = edge_version_exe()
        if exe is None:
            self.skipTest("本机没有 Edge，跳过真机路径用例")
        helper = exe.parent / "msedge_proxy.exe"
        if not helper.is_file():
            self.skipTest("该版本目录没有 msedge_proxy.exe")
        self._assert_proxy(helper)

    def test_notepad_still_inject(self):
        self.assertEqual(launcher.detect_route_mode(str(NOTEPAD_EXE)),
                         "inject")
        mode, reason = launcher.explain_route_mode(str(NOTEPAD_EXE))
        self.assertEqual(mode, "inject", reason)


class VersionFieldsFallbackTest(unittest.TestCase):
    """_version_fields：pywin32 的空结果不能掩盖 PowerShell 兜底，且带缓存。"""

    def setUp(self):
        # 缓存是进程级共享的，逐条用例前清掉，避免互相串味
        launcher._VERINFO_CACHE.clear()
        self.addCleanup(launcher._VERINFO_CACHE.clear)

    def test_version_fields_uses_ps_fallback_when_win32_empty(self):
        """("","") 是非空元组，旧代码 `if result:` 会把它当成成功返回。"""
        with mock.patch.object(launcher, "_verinfo_win32",
                               return_value=("", "")), \
                mock.patch.object(launcher, "_verinfo_ps",
                                  return_value=("Microsoft Corporation",
                                                "Microsoft Edge")) as fake_ps:
            self.assertEqual(launcher._version_fields(NOTEPAD_EXE),
                             ("Microsoft Corporation", "Microsoft Edge"))
            fake_ps.assert_called_once()

    def test_version_fields_ignores_partial_win32_result(self):
        """只有一个字段不算读到（变异：and 改 or 会被这条抓住）。"""
        with mock.patch.object(launcher, "_verinfo_win32",
                               return_value=("Tencent", "")), \
                mock.patch.object(launcher, "_verinfo_ps",
                                  return_value=("Microsoft Corporation",
                                                "Microsoft Edge")) as fake_ps:
            self.assertEqual(launcher._version_fields(NOTEPAD_EXE),
                             ("Microsoft Corporation", "Microsoft Edge"))
            fake_ps.assert_called_once()

    def test_win32_value_wins_when_present(self):
        with mock.patch.object(launcher, "_verinfo_win32",
                               return_value=("Tencent", "TIM")), \
                mock.patch.object(launcher, "_verinfo_ps") as fake_ps:
            self.assertEqual(launcher._version_fields(NOTEPAD_EXE),
                             ("Tencent", "TIM"))
            fake_ps.assert_not_called()

    def test_both_sources_empty_returns_empty(self):
        with mock.patch.object(launcher, "_verinfo_win32",
                               return_value=("", "")), \
                mock.patch.object(launcher, "_verinfo_ps",
                                  return_value=("", "")):
            self.assertEqual(launcher._version_fields(NOTEPAD_EXE), ("", ""))

    def test_version_fields_caches_negative(self):
        """不存在的路径也缓存：连续两次只查一次 PowerShell。"""
        missing = Path(r"C:\no such dir\nothing-here.exe")
        with mock.patch.object(launcher, "_verinfo_win32",
                               return_value=("", "")), \
                mock.patch.object(launcher, "_verinfo_ps",
                                  return_value=("", "")) as fake_ps:
            self.assertEqual(launcher._version_fields(missing), ("", ""))
            self.assertEqual(launcher._version_fields(missing), ("", ""))
            fake_ps.assert_called_once()

    def test_version_fields_caches_positive(self):
        """命中缓存后两个来源都不再被调用。"""
        with mock.patch.object(launcher, "_verinfo_win32",
                               return_value=("Tencent", "TIM")) as fake_win32, \
                mock.patch.object(launcher, "_verinfo_ps") as fake_ps:
            self.assertEqual(launcher._version_fields(NOTEPAD_EXE),
                             ("Tencent", "TIM"))
            self.assertEqual(launcher._version_fields(NOTEPAD_EXE),
                             ("Tencent", "TIM"))
            fake_win32.assert_called_once()
            fake_ps.assert_not_called()

    def test_powershell_timeout_is_three_seconds(self):
        """超时必须收紧到 3 秒（UI 线程会间接触发这条）。"""
        with mock.patch.object(launcher.subprocess, "run") as fake_run:
            fake_run.return_value = mock.Mock(stdout="", returncode=0)
            launcher._verinfo_ps(NOTEPAD_EXE)
            self.assertEqual(fake_run.call_args.kwargs["timeout"], 3)

    def test_powershell_timeout_expired_is_treated_as_failure(self):
        """超时视为失败并进负缓存，不抛给调用方。"""
        missing = Path(r"C:\no such dir\slow.exe")
        expired = launcher.subprocess.TimeoutExpired(cmd="powershell",
                                                    timeout=3)
        with mock.patch.object(launcher, "_verinfo_win32",
                               return_value=("", "")), \
                mock.patch.object(launcher, "_verinfo_ps",
                                  side_effect=expired) as fake_ps:
            self.assertEqual(launcher._version_fields(missing), ("", ""))
            self.assertIn(str(missing).lower(), launcher._VERINFO_CACHE)
            self.assertEqual(launcher._version_fields(missing), ("", ""))
            fake_ps.assert_called_once()

    def test_real_edge_version_fields_are_readable(self):
        """真机 Edge：翻译表在 VarFileInfo，旧代码读 info["Translated"] 必然落空。"""
        exe = edge_version_exe()
        if exe is None:
            self.skipTest("本机没有 Edge，跳过真机路径用例")
        company, product = launcher._version_fields(exe)
        self.assertIn("Microsoft", company)
        self.assertIn("Edge", product)


class VersionInfoCacheIsolationTest(unittest.TestCase):
    """Edge 靠特征文件就命中，不该再走 PE 兜底（也就不该起 PowerShell）。"""

    def setUp(self):
        launcher._VERINFO_CACHE.clear()
        self.addCleanup(launcher._VERINFO_CACHE.clear)

    def test_edge_detection_does_not_touch_powershell(self):
        exe = edge_version_exe()
        if exe is None:
            self.skipTest("本机没有 Edge，跳过真机路径用例")
        self.assertEqual(launcher.detect_route_mode(str(exe)), "proxy")
        key = str(exe).lower()
        self.assertNotIn(key, launcher._VERINFO_CACHE,
                         f"Edge 走特征分支即可，不该读版本信息：{key}")
        self.assertEqual(launcher._VERINFO_CACHE, {},
                         "版本信息缓存应为空，说明没有触发 PowerShell 兜底")

    def test_ordinary_exe_still_gets_cached(self):
        """普通 exe 才该走版本信息这条路，且只走一次。"""
        self.assertEqual(launcher.detect_route_mode(str(NOTEPAD_EXE)),
                         "inject")
        self.assertIn(str(NOTEPAD_EXE).lower(), launcher._VERINFO_CACHE)
        before = dict(launcher._VERINFO_CACHE)
        self.assertEqual(launcher.detect_route_mode(str(NOTEPAD_EXE)),
                         "inject")
        self.assertEqual(launcher._VERINFO_CACHE, before, "第二次应命中缓存")


class ChromiumLayoutEvidenceTest(unittest.TestCase):
    """只靠目录布局判定：不绑定某个具体版本目录，也不放行 System32 的 icudtl。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="netpicker_layout_"))
        # 这些用例只验证目录布局，版本信息兜底固定为空，避免真起 PowerShell
        patcher = mock.patch.object(launcher, "_version_fields",
                                    return_value=("", ""))
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _touch(self, *parts) -> Path:
        path = self.tmp.joinpath(*parts)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"")
        return path

    def _assert_proxy(self, exe: Path) -> None:
        mode, reason = launcher.explain_route_mode(exe)
        self.assertEqual(mode, "proxy", f"{exe} -> {mode}（{reason}）")

    def test_future_version_dir_with_only_icudtl(self):
        """版本号目录 + 只有一个 icudtl.dat → proxy（不依赖 156/157 这种具体版本）。"""
        exe = self._touch("app", "999.0.1.1", "msedge.exe")
        self._touch("app", "999.0.1.1", "icudtl.dat")
        self._assert_proxy(exe)

    def test_edge_prefixed_marker_counts(self):
        """Edge 改名后的 msedge_elf.dll / msedge_100_percent.pak 也算特征。"""
        exe = self._touch("EdgeB", "1.2.3.4", "msedge.exe")
        self._touch("EdgeB", "1.2.3.4", "msedge_elf.dll")
        self._assert_proxy(exe)

        exe2 = self._touch("EdgeC", "1.2.3.4", "msedge.exe")
        self._touch("EdgeC", "1.2.3.4", "msedge_100_percent.pak")
        self._assert_proxy(exe2)

    def test_grandparent_marker_counts(self):
        """父目录是版本号但自身无标记，祖父目录有标记 → proxy。"""
        exe = self._touch("EdgeD", "1.2.3.4", "msedge.exe")
        self._touch("EdgeD", "chrome_elf.dll")
        self._assert_proxy(exe)

    def test_stub_dir_scans_version_subdirs(self):
        """Application\\msedge.exe 这种存根：靠版本号子目录的特征判定。"""
        exe = self._touch("EdgeE", "msedge.exe")
        self._touch("EdgeE", "5.6.7.8", "icudtl.dat")
        self._assert_proxy(exe)

    def test_icudtl_outside_version_dir_is_ignored(self):
        """普通目录里的 icudtl.dat 不采信（System32 也有一个同名文件）。"""
        exe = self._touch("plain", "tool.exe")
        self._touch("plain", "icudtl.dat")
        mode, reason = launcher.explain_route_mode(exe)
        self.assertEqual(mode, "inject", f"{exe} -> {mode}（{reason}）")

    def test_portable_chromium_without_version_dir_is_proxy(self):
        """绿色版：exe 与 chrome_elf.dll 同目录、没有版本号子目录 → 仍 proxy。

        降耗闸门只挡「扫子目录」这一步，同目录标记不受影响。
        """
        exe = self._touch("portable", "chrome.exe")
        self._touch("portable", "chrome_elf.dll")
        self._assert_proxy(exe)
        self.assertEqual(launcher.normalize_exe_path(str(exe)), str(exe),
                         "绿色版没有外层存根，路径必须原样返回")

    def test_non_chromium_name_skips_version_subdir_scan(self):
        """非 Chromium 名字不再扫子目录：邻居有版本目录也不改变判定。

        System32 这类大目录有 5000+ 条目，扫一遍几十毫秒；普通 exe 不可能
        挂在版本号布局下，所以按名字先挡掉。
        """
        exe = self._touch("notbrowser", "tool.exe")
        self._touch("notbrowser", "1.2.3.4", "icudtl.dat")
        self._touch("notbrowser", "1.2.3.4", "msedge_elf.dll")
        mode, reason = launcher.explain_route_mode(exe)
        self.assertEqual(mode, "inject", f"{exe} -> {mode}（{reason}）")
        self.assertFalse(launcher._may_have_version_subdirs("tool.exe"))
        for name in ("msedge.exe", "chrome.exe", "brave.exe", "vivaldi.exe",
                     "opera.exe", "msedge_proxy.exe", "msedgewebview2.exe"):
            self.assertTrue(launcher._may_have_version_subdirs(name),
                            f"{name} 应放行去扫版本号子目录")


class ConfigPathMigrationTest(unittest.TestCase):
    """storage.normalize_config_paths：老配置的版本目录路径一次性迁移。"""

    @staticmethod
    def _config(exe_path: str, name: str = "msedge") -> dict:
        return {
            "{GUID-A}": [{"name": name, "exe_path": exe_path, "args": [],
                          "workdir": ""}],
            "{GUID-B}": [{"name": "notepad", "exe_path": str(NOTEPAD_EXE),
                          "args": []}],
            storage.NAMES_KEY: {"{GUID-A}": "以太网 2",
                                "{GUID-B}": "以太网 2"},
        }

    def test_migrates_version_dir_keeps_name_and_is_idempotent(self):
        exe = edge_version_exe()
        if exe is None:
            self.skipTest("本机没有 Edge，跳过真机路径用例")
        cfg = self._config(str(exe))
        changed = storage.normalize_config_paths(cfg)
        self.assertEqual(changed, 1, "只应改动那一条版本目录路径")
        self.assertEqual(cfg["{GUID-A}"][0]["exe_path"], str(EDGE_STUB_EXE))
        self.assertEqual(cfg["{GUID-A}"][0]["name"], "msedge",
                         "显示名不得被改名")
        self.assertEqual(cfg["{GUID-B}"][0]["exe_path"], str(NOTEPAD_EXE),
                         "普通路径不应被改写")
        self.assertEqual(cfg[storage.NAMES_KEY]["{GUID-A}"], "以太网 2",
                         "保留键不应被动")
        # 幂等：再跑一次没有任何改动，内容逐字相同
        snapshot = json.dumps(cfg, ensure_ascii=False, sort_keys=True)
        self.assertEqual(storage.normalize_config_paths(cfg), 0)
        self.assertEqual(json.dumps(cfg, ensure_ascii=False, sort_keys=True),
                         snapshot)

    def test_migration_without_change_returns_zero(self):
        cfg = self._config(str(NOTEPAD_EXE))
        self.assertEqual(storage.normalize_config_paths(cfg), 0)

    def test_migration_tolerates_broken_entries(self):
        """非 dict 条目、缺 exe_path、非字符串 exe_path 都不能崩。"""
        cfg = {"{GUID-A}": [None, {"name": "x"}, {"exe_path": 42},
                            {"exe_path": ""}],
               storage.NAMES_KEY: {"{GUID-A}": "以太网"},
               "__families": {"fam_1": {"main_exe": str(NOTEPAD_EXE)}}}
        self.assertEqual(storage.normalize_config_paths(cfg), 0)
        self.assertEqual(cfg["__families"]["fam_1"]["main_exe"],
                         str(NOTEPAD_EXE))
        self.assertEqual(storage.normalize_config_paths(None), 0)

    # ---- 应用族（__families）必须跟着一起迁移 ----

    def test_migration_updates_family_main_exe(self):
        """族主程序标记换成存根（不参与成员匹配，只求配置自洽）。"""
        exe = edge_version_exe()
        if exe is None:
            self.skipTest("本机没有 Edge，跳过真机路径用例")
        raw = str(exe)
        cfg = self._config(raw)
        cfg[storage.FAMILIES_KEY] = {
            "fam_d8332c33": {"id": "fam_d8332c33", "schema": 1,
                             "name": "msedge", "main_exe": raw},
        }
        changed = storage.normalize_config_paths(cfg)
        self.assertEqual(changed, 2, "应用条目 1 + 族主程序 1")
        fam = cfg[storage.FAMILIES_KEY]["fam_d8332c33"]
        self.assertEqual(str(Path(fam["main_exe"])).lower(),
                         str(EDGE_STUB_EXE).lower())
        self.assertEqual(fam["name"], "msedge", "族名不应被动")
        # 幂等
        snapshot = json.dumps(cfg, ensure_ascii=False, sort_keys=True)
        self.assertEqual(storage.normalize_config_paths(cfg), 0)
        self.assertEqual(json.dumps(cfg, ensure_ascii=False, sort_keys=True),
                         snapshot)

    def test_migration_updates_family_path_members_only(self):
        """path 成员是「保留旧的 + 追加存根」，其余 match 一律不动。"""
        exe = edge_version_exe()
        if exe is None:
            self.skipTest("本机没有 Edge，跳过真机路径用例")
        raw = str(exe)
        members = [
            {"match": "path", "value": raw, "confidence": "high",
             "label": "msedge", "source": "user"},
            {"match": "name", "value": raw, "confidence": "high"},
            {"match": "prefix", "value": raw, "confidence": "medium"},
            {"match": "service", "value": raw, "confidence": "medium"},
            {"match": "cmdline", "value": raw, "confidence": "low"},
        ]
        cfg = {storage.FAMILIES_KEY: {
            "fam_1": {"id": "fam_1", "main_exe": str(NOTEPAD_EXE),
                      "members": members},
        }}
        changed = storage.normalize_config_paths(cfg)
        self.assertEqual(changed, 1, "只为那条 match=path 追加一个成员")
        self.assertEqual(len(members), 6, "members 应增长 1 条，而不是替换")
        # 旧成员保留（仍从版本目录启动的辅助进程要能被盯住）
        self.assertEqual(members[0]["value"], raw, "旧 path 成员不得被替换")
        extra = members[-1]
        self.assertEqual(extra["match"], "path")
        self.assertEqual(str(Path(extra["value"])).lower(),
                         str(EDGE_STUB_EXE).lower())
        self.assertEqual(extra["label"], "msedge", "沿用旧成员的 label")
        self.assertEqual(extra["confidence"], "high")
        self.assertEqual(extra["source"], "user")
        for member in members[1:5]:
            self.assertEqual(member["value"], raw,
                             f"match={member['match']} 不是路径，不该被改写")
        # 幂等：第二次不重复追加
        snapshot = json.dumps(cfg, ensure_ascii=False, sort_keys=True)
        self.assertEqual(storage.normalize_config_paths(cfg), 0)
        self.assertEqual(len(members), 6, "不得重复追加")
        self.assertEqual(json.dumps(cfg, ensure_ascii=False, sort_keys=True),
                         snapshot)

    def test_migration_skips_path_member_already_stub(self):
        """path 成员已经是存根 → 规范化后不变，不追加。"""
        stub = str(EDGE_STUB_EXE)
        members = [{"match": "path", "value": stub.lower(),
                    "confidence": "high"}]
        cfg = {storage.FAMILIES_KEY: {
            "fam_1": {"id": "fam_1", "main_exe": stub.lower(),
                      "members": members}}}
        self.assertEqual(storage.normalize_config_paths(cfg), 0)
        self.assertEqual(len(members), 1)

    def test_migration_tolerates_broken_families(self):
        """__families 结构损坏时不抛异常，其余部分照常迁移。"""
        exe = edge_version_exe()
        if exe is None:
            self.skipTest("本机没有 Edge，跳过真机路径用例")
        raw = str(exe)
        cfg = self._config(raw)
        cfg[storage.FAMILIES_KEY] = ["not-a-dict"]        # 整体类型错
        self.assertEqual(storage.normalize_config_paths(cfg), 1,
                         "只有应用条目被改，族整体跳过")
        self.assertEqual(str(Path(cfg["{GUID-A}"][0]["exe_path"])).lower(),
                         str(EDGE_STUB_EXE).lower())

        cfg[storage.FAMILIES_KEY] = {
            "fam_none": None,                             # 族值类型错
            "fam_bad_members": {"main_exe": 123,          # main_exe 非字符串
                                "members": "not-a-list"},  # members 类型错
            "fam_odd": {"main_exe": "",                   # 空串
                        "members": [None, "x", 5,
                                    {"match": "path", "value": 6},
                                    {"match": "path", "value": ""}]},
        }
        self.assertEqual(storage.normalize_config_paths(cfg), 0,
                         "坏结构一律跳过，应用条目此时已迁移过")



class RouteDetectionPerformanceTest(unittest.TestCase):
    """结构性回退的护栏：普通 exe 判通道不得再退化到大目录扫描。

    判定结果本身看不出闸门是否还在（8 条验收不变式在无闸门时也全绿），
    所以这里钉两条：
    - test_route_detection_on_ordinary_exe_is_fast：宽松耗时阈值（30ms），
      抓「把 os.scandir 退回 sorted(parent.iterdir())」这类整体性能回退；
    - test_non_chromium_exe_never_scans_parent_dir：确定性护栏，直接断言
      非 Chromium 名字根本不触发 os.scandir —— 耗时阈值分不出「只删闸门」
      （保留 scandir 时仅 5.0–8.8ms），这条可以。
    """

    def test_route_detection_on_ordinary_exe_is_fast(self):
        """普通 exe 判通道耗时护栏（30ms）。

        守的是「名字闸门与 os.scandir 一起被还原（= 177cab4 的扫法）」这类
        整体回退（实测 52.7–59.3ms，30ms 阈值下 5/5 红，跨两套机器负载）；
        只还原 scandir、闸门仍在时耗时 4.1–5.1ms，这条用例是绿的——那种
        单点退化由下面的 spy 断言配合代码审阅兜住。它**不**负责发现「只删掉
        名字闸门」的退化：那种耗时仍有 5–9ms，由
        test_non_chromium_exe_never_scans_parent_dir 的 scandir spy 断言负责。
        """
        target = Path(r"C:\Windows\System32\notepad.exe")
        if not target.is_file():
            self.skipTest("notepad.exe 不存在，跳过耗时护栏")
        start = time.perf_counter()
        launcher.detect_route_mode(str(target))
        elapsed = (time.perf_counter() - start) * 1000
        self.assertLess(elapsed, 30.0,
                        f"普通 exe 判通道耗时 {elapsed:.1f}ms，"
                        "疑似退化回 sorted(parent.iterdir()) 的目录扫描")

    def test_non_chromium_exe_never_scans_parent_dir(self):
        """notepad 不在浏览器名单 → 连 os.scandir 都不该调（闸门锁定）。"""
        if not NOTEPAD_EXE.is_file():
            self.skipTest("notepad.exe 不存在，跳过闸门护栏")
        calls = []

        def spy(path):
            calls.append(str(path))
            raise AssertionError(f"不该扫描 {path}")

        with mock.patch.object(launcher.os, "scandir", side_effect=spy):
            self.assertEqual(launcher.detect_route_mode(str(NOTEPAD_EXE)),
                             "inject")
        self.assertEqual(calls, [], f"普通 exe 不该扫父目录：{calls}")

    def test_chromium_stub_still_scans_parent_dir(self):
        """对照：Chromium 存根必须照旧去扫版本号子目录（闸门没挡过头）。"""
        if not EDGE_STUB_EXE.is_file():
            self.skipTest("本机没有 Edge 启动存根")
        scanned = []
        real_scandir = os.scandir

        def spy(path):
            scanned.append(str(path))
            return real_scandir(path)

        with mock.patch.object(launcher.os, "scandir", side_effect=spy):
            self.assertEqual(launcher.explain_route_mode(EDGE_STUB_EXE)[0],
                             "proxy")
        self.assertTrue(scanned, "Chromium 存根应当扫父目录找版本号子目录")


if __name__ == "__main__":
    unittest.main()
