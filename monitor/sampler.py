"""采样引擎：每秒采集网卡速率与进程连接，判定"流量是否走错线路"。

设计见 docs/design-monitor.md。核心原则：
- 线路验证靠连接的本地 IP 归属（无需管理员）；
- 流量验证靠 TCP ESTATS 字节（需管理员，失败则降级并在 UI 明示）；
- 快照不可变，采样线程只替换引用，UI 无需加锁。
"""
from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass, field, replace
from enum import Enum

import psutil

from adapters import Adapter
from monitor import estats


class RiskLevel(str, Enum):
    """应用流量归属的风险等级。"""

    OK = "ok"                                  # 全部连接走绑定线路
    WRONG_IFACE_ACTIVE = "wrong_active"         # 走错线且有真实流量（严重）
    WRONG_IFACE_IDLE = "wrong_idle"             # 走错线但无字节流动（警告）
    UNBOUND_DEFAULT = "unbound_default"         # 未绑定，走系统默认线路
    UNBOUND_OFF_DEFAULT = "unbound_off_default"  # 未绑定，但流量走了非默认线路
    UDP_UNVERIFIED = "udp_unverified"           # 仅 UDP，无法验证
    CANT_VERIFY_NO_IP = "cant_verify_no_ip"     # 绑定网卡无 IPv4
    CANT_VERIFY_NOT_RUNNING = "not_running"     # 已绑定但无网络活动
    CANT_VERIFY_NO_ADMIN = "cant_verify_admin"  # 权限不足，流量级验证不可用
    NOT_APPLICABLE_LOOPBACK = "loopback"        # 仅本机环回
    RECENT_ACTIVITY = "recent"                  # 刚结束连接（短连接应用）


RISK_PRIORITY = {
    RiskLevel.WRONG_IFACE_ACTIVE: 0,
    RiskLevel.WRONG_IFACE_IDLE: 1,
    RiskLevel.UDP_UNVERIFIED: 2,
    RiskLevel.UNBOUND_OFF_DEFAULT: 2.5,   # 未绑定却走非默认线：需上浮提醒
    RiskLevel.CANT_VERIFY_NO_IP: 3,
    RiskLevel.CANT_VERIFY_NO_ADMIN: 4,
    RiskLevel.UNBOUND_DEFAULT: 5,
    RiskLevel.NOT_APPLICABLE_LOOPBACK: 6,
    RiskLevel.RECENT_ACTIVITY: 7,
    RiskLevel.CANT_VERIFY_NOT_RUNNING: 8,
    RiskLevel.OK: 9,
}


@dataclass(frozen=True)
class ConnInfo:
    """单条连接（或 UDP 端点）的快照。"""

    proto: str
    laddr_ip: str
    laddr_port: int
    raddr_ip: str
    raddr_port: int
    status: str
    bytes_in: int          # -1 表示不可用
    bytes_out: int
    estats_ok: bool
    iface_name: str        # 本地 IP 所属网卡；空串 = 未知
    is_loopback: bool
    via_proxy: bool = False  # True = 本地代理出口的合成连接（见 _attribute_relay）

    @property
    def has_bytes(self) -> bool:
        return (self.bytes_in or 0) > 0 or (self.bytes_out or 0) > 0

    @property
    def endpoint(self) -> str:
        if not self.raddr_ip:
            return f"{self.laddr_ip}:{self.laddr_port}"
        return f"{self.laddr_ip}:{self.laddr_port} → {self.raddr_ip}:{self.raddr_port}"


@dataclass(frozen=True)
class ProcTraffic:
    """一个应用（按 exe 聚合，同 exe 多开合并）的流量与风险快照。"""

    pid: int
    name: str
    exe_path: str
    bound_adapter_id: str
    bound_adapter_name: str
    risk: RiskLevel
    sent_bps: float
    recv_bps: float
    session_sent: int
    session_recv: int
    tcp_count: int
    udp_count: int
    conns: tuple = ()
    note: str = ""

    @property
    def key(self) -> tuple:
        return (self.exe_path.lower(), self.name.lower())

    @property
    def live(self) -> bool:
        return self.tcp_count + self.udp_count > 0


@dataclass(frozen=True)
class NicRate:
    """一张网卡的速率与累计。"""

    name: str
    ip: str
    kind: str
    is_virtual: bool
    is_up: bool
    sent_bps: float
    recv_bps: float
    session_sent: int
    session_recv: int
    conn_count: int
    history: tuple = ()


@dataclass(frozen=True)
class Alert:
    """走错线告警。"""

    level: RiskLevel
    proc_name: str
    bound_adapter_name: str
    wrong_adapter_name: str
    message: str
    conns: tuple = ()


@dataclass(frozen=True)
class SampleSnapshot:
    """一整帧采样结果（不可变）。"""

    ts: float
    nics: dict
    procs: tuple
    alerts: tuple
    is_admin: bool
    estats_mode: int          # 0=可用 1=非管理员降级 2=不支持
    default_ifname: str
    proc_count: int
    conn_count: int
    alert_count: int

    @property
    def total_recv_bps(self) -> float:
        return sum(n.recv_bps for n in self.nics.values() if not n.is_virtual)

    @property
    def total_sent_bps(self) -> float:
        return sum(n.sent_bps for n in self.nics.values() if not n.is_virtual)


def format_bytes(value: float) -> str:
    """字节数 → 人类可读（B/KB/MB/GB/TB）。"""
    if value is None or value < 0:
        return "—"
    step = 1024.0
    units = ("B", "KB", "MB", "GB", "TB")
    v = float(value)
    for unit in units:
        if v < step or unit == units[-1]:
            return f"{v:.0f} {unit}" if unit == "B" else f"{v:.1f} {unit}"
        v /= step
    return f"{v:.1f} TB"


def format_rate(bps: float) -> str:
    """字节/秒 → 速率文本。"""
    if bps is None or bps < 0:
        return "—"
    return format_bytes(bps) + "/s"


# --------------------------------------------------------------------------
# 归属与判定（纯函数，便于单测）
# --------------------------------------------------------------------------

def ip_to_iface() -> dict:
    """实时 IPv4/IPv6 地址 → (网卡名, 是否虚拟) 映射（每 tick 重建）。"""
    from adapters import _classify

    result = {}
    try:
        addrs = psutil.net_if_addrs()
    except Exception:
        return result
    for name, items in addrs.items():
        if "loopback" in name.lower():
            continue
        virtual = _classify(name, "") == "virtual"
        for item in items:
            try:
                if item.family not in (2, 23):
                    continue
            except Exception:
                continue
            ip = getattr(item, "address", "")
            if ip.startswith("127.") or ip == "::1":
                continue
            result[ip] = (name, virtual)
    return result


def _is_loopback(ip: str) -> bool:
    return ip.startswith("127.") or ip in ("::1", "0.0.0.0", "")


def judge(bound: Adapter | None, conns: tuple, ip2iface: dict,
          estats_mode: int, default_ifname: str = "") -> tuple:
    """按设计文档 §4 规则表判定单进程风险，返回 (RiskLevel, note)。

    `default_ifname` 是当前系统默认线路的网卡名：未绑定应用的判定需要它
    区分"确实只走默认线"与"有连接走了非默认线"；为空时退化为旧的
    UNBOUND_DEFAULT 结论（拿不到默认线路就无法区分）。

    代理通道：`via_proxy=True` 的合成连接本地地址是回环（真实的
    127.0.0.1:relay 端口），但它的出口网卡由中继的源 IP 决定，因此
    不能按"仅本机环回"丢弃 —— 否则代理通道永远无法证明走对线，也
    不会在走错线时报警。
    """
    live = [c for c in conns
            if c.via_proxy or not _is_loopback(c.laddr_ip)]
    if not live:
        if conns:
            return RiskLevel.NOT_APPLICABLE_LOOPBACK, "仅本机环回连接"
        return RiskLevel.CANT_VERIFY_NOT_RUNNING, "未检测到网络活动"

    tcp = [c for c in live if c.proto == "tcp"]
    udp = [c for c in live if c.proto == "udp"]

    if bound is None:
        names = [c.iface_name for c in live if c.iface_name]
        # 只要有任何一条连接走了非默认线，就不能声称"默认线路"——否则与本行
        # 线路徽标"未绑定·{网卡}"自相矛盾（浏览器这类应用常同时有两条线的
        # 连接，按"多数"判定会把走了 USB 的应用说成默认线路）。
        # note 里报告出现次数最多的那条非默认网卡，平票按名称稳定排序。
        off = [n for n in names if default_ifname and n != default_ifname]
        if off:
            iface = sorted(off, key=lambda n: (-names.count(n), n))[0]
            return (RiskLevel.UNBOUND_OFF_DEFAULT,
                    f"未绑定 · 走了非默认线路 {iface}")
        iface = sorted(names, key=lambda n: (-names.count(n), n))[0] \
            if names else ""
        note = f"未绑定 · 走默认线路 {iface}" if iface else "未绑定 · 默认线路"
        return RiskLevel.UNBOUND_DEFAULT, note

    wrong = [c for c in live
             if c.iface_name and c.iface_name != bound.name
             and not ip2iface.get(c.laddr_ip, ("", False))[1]]

    if wrong:
        # IPv4 / IPv6 分开统计。BindIP.dll 只 hook IPv4 的 bind/connect，
        # IPv6 连接永远按系统路由选出口；绑定网卡没有全局 IPv6（USB 网络
        # 共享的典型情况）时，应用的 IPv6 连接必然从默认线路走。这与
        # "注入完全没生效" 是两件事，必须让用户一眼看出区别。
        v6 = [c for c in wrong if ":" in c.laddr_ip]
        v4 = [c for c in wrong if ":" not in c.laddr_ip]
        ifaces = "、".join(sorted({c.iface_name for c in wrong}))
        if not v4:
            return (RiskLevel.WRONG_IFACE_IDLE,
                    f"仅 IPv6 连接走了 {ifaces}（绑定的是 {bound.name}）；"
                    f"该网卡没有全局 IPv6，注入只能绑 IPv4")
        tail = f"；另有 {len(v6)} 条 IPv6 连接无法绑定" if v6 else ""
        if estats_mode == 0 and any(c.has_bytes for c in v4):
            return (RiskLevel.WRONG_IFACE_ACTIVE,
                    f"流量正从 {ifaces} 发出（绑定的是 {bound.name}），"
                    f"建议关闭该应用后重新启动{tail}")
        extra = "" if estats_mode == 0 else "，且无管理员权限无法确认是否有流量"
        return (RiskLevel.WRONG_IFACE_IDLE,
                f"存在来自 {ifaces} 的连接（绑定的是 {bound.name}）"
                f"{extra}{tail}")

    if not bound.ip:
        return RiskLevel.CANT_VERIFY_NO_IP, "绑定网卡当前没有 IPv4，无法验证"

    if not tcp and udp:
        return (RiskLevel.UDP_UNVERIFIED,
                "仅 UDP 连接，Windows 无法按连接统计/验证线路")

    if estats_mode != 0:
        return (RiskLevel.OK,
                f"线路已核对：全部连接经 {bound.name}（流量统计需管理员权限）")

    return RiskLevel.OK, f"全部连接均走 {bound.name}"


# --------------------------------------------------------------------------
# 采样线程
# --------------------------------------------------------------------------

class MonitorThread(threading.Thread):
    """每秒采样一次，发布不可变快照。只有本线程写内部状态。"""

    TICK = 1.0
    HISTORY = 60
    RECENT_TTL = 20.0   # 短连接应用保留秒数
    ROUTE_REFRESH_TICKS = 5  # 默认线路至少每 N 个 tick 强制刷新一次

    def __init__(self, get_bindings, tick: float = TICK, get_adapters=None,
                 get_relay_map=None):
        super().__init__(daemon=True, name="NetPickerMonitor")
        self._get_bindings = get_bindings
        self._get_adapters = get_adapters  # 返回 Adapter 列表的回调（可空）
        # 返回 {监听端口: (绑定应用 exe 小写, 出口源 IP)} 的回调（可空）。
        # 为 None 时监控行为与引入代理通道前完全一致。
        self._get_relay_map = get_relay_map
        self._tick = tick
        self._stop_evt = threading.Event()
        self._snapshot = None
        self.error = ""

        self._admin = estats.is_admin()
        self._estats_mode = 0 if self._admin else 1
        self._ifindex_map = {}
        self._default_ifname = ""
        self._kind_map = {}          # adapter.name -> kind（含 description 判定）
        self._tick_count = 0         # 采样轮次（用于周期刷新默认线路）
        self._last_nic_names = None  # 上一轮网卡名集合（变化即刷新）

        self._prev_nic = {}          # name -> (sent, recv)
        self._prev_conn = {}         # conn key -> (out, in)
        self._enabled = set()        # 已开启 ESTATS 的连接 key
        self._session = {}           # proc_key -> [sent, recv]
        self._history = {}           # name -> deque
        self._name_cache = {}        # pid -> (name, exe)
        self._last_seen = {}         # proc_key -> ts
        self._recent = {}            # proc_key -> (ProcTraffic, ts) 短连接保留

    # ---- 对外接口 ----

    def latest(self):
        """主线程读取最新快照（可能为 None）。"""
        return self._snapshot

    def stop(self) -> None:
        self._stop_evt.set()

    # ---- 默认线路与网卡类型 ----

    def _refresh_route(self) -> None:
        """刷新 ifindex 映射与默认线路名。

        Windows 路由随时可能变化（网卡禁用/恢复、切换网络），因此不能
        永久缓存首次采样结果：首次采样、网卡集合变化或每
        ROUTE_REFRESH_TICKS 个 tick 时调用。刷新失败时保留旧值并写
        self.error，避免瞬时 API 异常清空默认线路显示。
        """
        try:
            mapping = estats.get_ifindex_map()
            idx = estats.default_ifindex()
            name = ""
            if idx is not None:
                name = mapping.get(idx, ("", ""))[0]
            if mapping:
                self._ifindex_map = mapping
            if name:
                self._default_ifname = name
        except Exception as exc:
            self.error = f"刷新默认线路失败：{type(exc).__name__}: {exc}"

    def _refresh_kind_map(self) -> None:
        """从宿主适配器列表构建 name -> kind 映射。

        enumerate_adapters 用完整 description 判定类型（如 USB 手机共享
        网卡），比仅凭接口名的 _classify 更准确；取不到时再回退。
        """
        if self._get_adapters is None:
            return
        try:
            adapters = self._get_adapters() or []
        except Exception:
            return
        self._kind_map = {a.name: a.kind for a in adapters}

    # ---- 主循环 ----

    def run(self) -> None:
        next_tick = time.monotonic()
        while not self._stop_evt.is_set():
            try:
                self._sample()
                self.error = ""
            except Exception as exc:  # 采样失败不应终止线程
                self.error = f"{type(exc).__name__}: {exc}"
            next_tick += self._tick
            delay = next_tick - time.monotonic()
            if delay > 0:
                self._stop_evt.wait(delay)
            else:
                next_tick = time.monotonic()

    # ---- 单次采样 ----

    def _sample(self) -> None:
        ts = time.time()
        ip2iface = ip_to_iface()
        bindings = self._get_bindings() or {}

        nics, nic_conns = self._sample_nics(ip2iface)
        conns_raw = self._connections()
        conns_by_proc, all_conns = self._sample_conns(conns_raw, ip2iface)

        procs = []
        for proc_key, item in conns_by_proc.items():
            procs.append(self._build_proc(proc_key, item, bindings, ip2iface))
        procs.extend(self._idle_bindings(conns_by_proc, bindings, ts))
        procs = self._with_recent(procs)
        # 行序必须稳定（风险置顶 + 名称排序），否则每秒按速率重排会
        # 导致列表抖动、并让 UI 的增量重绘失效。
        procs.sort(key=lambda p: (RISK_PRIORITY.get(p.risk, 9),
                                  p.name.lower(), p.exe_path.lower()))

        alerts = tuple(
            Alert(p.risk, p.name, p.bound_adapter_name,
                  _wrong_iface_names(p, ip2iface),
                  p.note, p.conns)
            for p in procs
            if p.risk in (RiskLevel.WRONG_IFACE_ACTIVE, RiskLevel.WRONG_IFACE_IDLE)
        )

        for conn in all_conns:
            if conn.iface_name in nics:
                count = nic_conns.get(conn.iface_name, 0) + 1
                nic_conns[conn.iface_name] = count
        for name, count in nic_conns.items():
            if name in nics:
                nics[name] = _replace_conn_count(nics[name], count)

        self._snapshot = SampleSnapshot(
            ts=ts, nics=nics, procs=tuple(procs), alerts=alerts,
            is_admin=self._admin, estats_mode=self._estats_mode,
            default_ifname=self._default_ifname,
            proc_count=len(procs), conn_count=len(all_conns),
            alert_count=len(alerts),
        )

    def _with_recent(self, procs: list) -> list:
        """短连接应用保留一段时间，避免"每秒重新采样时列表闪烁消失"。

        只有存在活跃连接的应用才参与风险判定；刚断开的行标为
        RECENT_ACTIVITY（空心灰点），绝不复用旧的"正常"结论。
        """
        now = time.time()
        present = {p.key for p in procs}
        for proc in procs:
            if proc.risk is not RiskLevel.CANT_VERIFY_NOT_RUNNING:
                self._recent[proc.key] = (proc, now)

        rows = list(procs)
        for key, (row, seen) in list(self._recent.items()):
            age = now - seen
            if age > self.RECENT_TTL:
                self._recent.pop(key, None)
                continue
            if key in present:
                continue
            rows.append(replace(
                row, risk=RiskLevel.RECENT_ACTIVITY, tcp_count=0, udp_count=0,
                sent_bps=0.0 if row.sent_bps >= 0 else -1.0,
                recv_bps=0.0 if row.recv_bps >= 0 else -1.0,
                conns=(),
                note=f"最近 {int(age)} 秒前有网络活动，当前无活跃连接",
            ))
        return rows

    def _sample_nics(self, ip2iface: dict) -> tuple:
        """网卡级速率（系统计数器差分，无需权限）。"""
        result = {}
        conn_count = {}
        try:
            counters = psutil.net_io_counters(pernic=True)
        except Exception:
            return result, conn_count
        try:
            stats = psutil.net_if_stats()
        except Exception:
            stats = {}

        self._tick_count += 1
        names_now = {n for n in counters if "loopback" not in n.lower()}
        if (not self._ifindex_map
                or names_now != self._last_nic_names
                or self._tick_count % self.ROUTE_REFRESH_TICKS == 0):
            self._refresh_route()
        self._last_nic_names = names_now
        self._refresh_kind_map()

        ip_of = {}
        for ip, (name, _virtual) in ip2iface.items():
            ip_of.setdefault(name, ip)

        from adapters import _classify

        for name, counter in counters.items():
            low = name.lower()
            if "loopback" in low:
                continue
            sent, recv = int(counter.bytes_sent), int(counter.bytes_recv)
            prev = self._prev_nic.get(name)
            d_sent = max(0, sent - prev[0]) if prev else 0
            d_recv = max(0, recv - prev[1]) if prev else 0
            self._prev_nic[name] = (sent, recv)

            # 优先用带 description 判定的适配器类型（修复 USB 网卡误判）
            kind = self._kind_map.get(name) or _classify(name, "")
            virtual = kind == "virtual"
            st = stats.get(name)
            is_up = bool(st.isup) if st else False

            ring = self._history.setdefault(name, deque(maxlen=self.HISTORY))
            ring.append(d_recv)

            base = result.get(name)
            session_sent = (base.session_sent if base else 0) + d_sent
            session_recv = (base.session_recv if base else 0) + d_recv
            result[name] = NicRate(
                name=name, ip=ip_of.get(name, ""), kind=kind, is_virtual=virtual,
                is_up=is_up, sent_bps=float(d_sent), recv_bps=float(d_recv),
                session_sent=session_sent, session_recv=session_recv,
                conn_count=0, history=tuple(ring),
            )
        return result, conn_count

    def _connections(self) -> list:
        try:
            return psutil.net_connections(kind="inet")
        except Exception:
            return []

    def _proc_meta(self, pid) -> tuple:
        if not pid:
            return ("system", "")
        cached = self._name_cache.get(pid)
        if cached:
            return cached
        try:
            proc = psutil.Process(pid)
            meta = (proc.name(), proc.exe() or "")
        except Exception:
            meta = (f"pid {pid}", "")
        self._name_cache[pid] = meta
        return meta

    def _sample_conns(self, raw: list, ip2iface: dict) -> tuple:
        """连接归因 + ESTATS 字节差分，按进程聚合。

        本地代理通道：监听端口命中 `get_relay_map()` 的连接属于中继进程，
        不冒充"未绑定野进程"；其出口流量以 `via_proxy=True` 的合成连接
        记到绑定应用名下（见 `_attribute_relay`）。
        """
        relay_map = self._relay_ports()
        grouped = {}
        all_conns = []
        seen_keys = set()
        _owners, relay_only_pids = self._relay_pids(raw, relay_map)

        for conn in raw:
            laddr, raddr = conn.laddr, conn.raddr
            if not laddr:
                continue
            lip = getattr(laddr, "ip", "") or ""
            lport = int(getattr(laddr, "port", 0) or 0)
            rip = getattr(raddr, "ip", "") if raddr else ""
            rport = int(getattr(raddr, "port", 0) or 0) if raddr else 0
            proto = "tcp" if conn.type == 1 else "udp"
            iface = ip2iface.get(lip, ("", False))[0]

            bytes_out = bytes_in = -1
            estats_ok = False
            key = (lip, lport, rip, rport, proto)
            if (proto == "tcp" and self._estats_mode == 0
                    and conn.status == "ESTABLISHED"
                    and rip and ":" not in lip and ":" not in rip
                    and not _is_loopback(lip)):
                if key not in self._enabled:
                    rc = estats.enable_data_collection((lip, lport), (rip, rport))
                    if rc == 0:
                        self._enabled.add(key)
                    elif rc == 5:
                        self._estats_mode = 1
                    elif rc not in (87, 1168, 120):
                        if len(self._enabled) == 0:
                            self._estats_mode = 2
                if self._estats_mode == 0:
                    rc, out, inn = estats.read_data_bytes((lip, lport), (rip, rport))
                    if rc == 0:
                        bytes_out, bytes_in, estats_ok = out, inn, True

            seen_keys.add(key)
            meta = self._proc_meta(conn.pid)
            proc_key = (meta[0].lower(), meta[1].lower())
            is_loop = _is_loopback(lip)

            info = ConnInfo(
                proto=proto, laddr_ip=lip, laddr_port=lport,
                raddr_ip=rip or "", raddr_port=rport,
                status=conn.status or "", bytes_in=bytes_in,
                bytes_out=bytes_out, estats_ok=estats_ok,
                iface_name=iface, is_loopback=is_loop,
            )
            all_conns.append(info)

            if conn.pid in relay_only_pids:
                # 中继进程只做出口（监听 + 接受 + 从绑定网卡外连）：
                # 连接保留在 all_conns 里供网卡计数，但不单独成行。
                continue

            entry = grouped.setdefault(proc_key, {
                "name": meta[0], "exe": meta[1], "pid": conn.pid or 0,
                "conns": [], "sent": 0, "recv": 0, "tcp": 0, "udp": 0,
            })
            entry["conns"].append(info)
            if proto == "tcp":
                entry["tcp"] += 1
            else:
                entry["udp"] += 1

            d_out = d_in = 0
            if estats_ok:
                prev = self._prev_conn.get(key)
                if prev:
                    d_out = max(0, bytes_out - prev[0])
                    d_in = max(0, bytes_in - prev[1])
                self._prev_conn[key] = (bytes_out, bytes_in)
            entry["sent"] += d_out
            entry["recv"] += d_in

        # 清理已消失连接的差分缓存（避免无限增长）
        for key in list(self._prev_conn):
            if key not in seen_keys:
                self._prev_conn.pop(key, None)
                self._enabled.discard(key)

        if relay_map:
            self._attribute_relay(raw, grouped, relay_map, ip2iface)

        return grouped, all_conns

    # ---- 本地代理通道归因 ----

    def _relay_ports(self) -> dict:
        """当前活跃代理端口 → (绑定应用 exe 小写, 出口源 IP)。"""
        if self._get_relay_map is None:
            return {}
        try:
            return dict(self._get_relay_map() or {})
        except Exception:
            return {}

    def _relay_pids(self, raw: list, relay_map: dict) -> tuple:
        """返回 (持有代理端口的 pid 集合, 其中"只做代理"的 pid 集合)。

        "只做代理" = 该进程的每条连接要么本地端口是代理端口（监听/接受），
        要么本地 IP 是中继的出口源 IP（真正的外连）。这类进程从应用列表
        隐藏；只要它还多一条普通连接，就正常按未绑定进程展示。
        """
        if not relay_map:
            return set(), set()
        owners = set()
        for conn in raw:
            laddr = conn.laddr
            if laddr and conn.pid and int(getattr(laddr, "port", 0) or 0) in relay_map:
                owners.add(conn.pid)
        if not owners:
            return set(), set()
        src_ips = {v[1] for v in relay_map.values()
                   if isinstance(v, (tuple, list)) and len(v) >= 2 and v[1]}
        relay_only = set()
        for pid in owners:
            only = True
            for conn in raw:
                if conn.pid != pid or not conn.laddr:
                    continue
                lip = getattr(conn.laddr, "ip", "") or ""
                port = int(getattr(conn.laddr, "port", 0) or 0)
                if port in relay_map or lip in src_ips:
                    continue
                only = False
                break
            if only:
                relay_only.add(pid)
        return owners, relay_only

    def _attribute_relay(self, raw: list, grouped: dict, relay_map: dict,
                         ip2iface: dict) -> None:
        """把代理端口的出口记到绑定应用名下（合成连接，via_proxy=True）。

        只有端口上出现 ESTABLISHED 连接（浏览器已连上中继）才归因；找不到
        该 exe 的进程行时跳过，避免应用未运行时凭空造出幽灵行。合成连接
        的本地地址是真实的回环端点，网卡取自中继源 IP —— judge() 靠
        `via_proxy` 让它参与走错线判定。
        """
        active = []
        for conn in raw:
            laddr = conn.laddr
            if not laddr or conn.status != "ESTABLISHED":
                continue
            port = int(getattr(laddr, "port", 0) or 0)
            if port in relay_map and port not in active:
                active.append(port)
        if not active:
            return

        by_exe = {}
        for item in grouped.values():
            exe = (item.get("exe") or "").lower()
            if exe:
                by_exe[exe] = item

        for port in active:
            value = relay_map[port]
            if not isinstance(value, (tuple, list)) or len(value) < 2:
                continue
            target = by_exe.get(str(value[0]).lower())
            if target is None:
                continue
            iface = ip2iface.get(value[1], ("", False))[0]
            target["conns"].append(ConnInfo(
                proto="tcp", laddr_ip="127.0.0.1", laddr_port=port,
                raddr_ip="", raddr_port=0, status="ESTABLISHED",
                bytes_in=-1, bytes_out=-1, estats_ok=False,
                iface_name=iface, is_loopback=True, via_proxy=True,
            ))
            target["tcp"] += 1

    def _build_proc(self, proc_key: tuple, item: dict, bindings: dict,
                    ip2iface: dict) -> ProcTraffic:
        name, exe = item["name"], item["exe"]
        bound = None
        if exe:
            lower = exe.lower()
            bound = bindings.get(lower) or bindings.get(lower.rsplit("\\", 1)[-1])
        risk, note = judge(bound, tuple(item["conns"]), ip2iface,
                           self._estats_mode,
                           default_ifname=self._default_ifname)
        note = _note_with_proxy(item["conns"], note)

        session = self._session.setdefault(proc_key, [0, 0])
        session[0] += item["sent"]
        session[1] += item["recv"]
        self._last_seen[proc_key] = time.time()

        rates = (float(item["sent"]), float(item["recv"])) \
            if self._estats_mode == 0 else (-1.0, -1.0)

        return ProcTraffic(
            pid=item["pid"], name=name, exe_path=exe,
            bound_adapter_id=(bound.id if bound else ""),
            bound_adapter_name=(bound.name if bound else ""),
            risk=risk, sent_bps=rates[0], recv_bps=rates[1],
            session_sent=session[0], session_recv=session[1],
            tcp_count=item["tcp"], udp_count=item["udp"],
            conns=tuple(item["conns"]), note=note,
        )

    def _idle_bindings(self, grouped: dict, bindings: dict, ts: float) -> list:
        """已绑定但当前没有网络活动的应用，产出"未运行"行。"""
        rows = []
        running_exes = {k[1] for k in grouped}
        running_names = {e.rsplit("\\", 1)[-1] for e in running_exes}
        for exe_lower, adapter in bindings.items():
            if "\\" not in exe_lower:      # 跳过文件名兜底键，避免重复行
                continue
            base = exe_lower.rsplit("\\", 1)[-1]
            if exe_lower in running_exes or base in running_names:
                continue
            name = base.rsplit(".", 1)[0]
            rows.append(ProcTraffic(
                pid=0, name=name, exe_path=exe_lower,
                bound_adapter_id=adapter.id, bound_adapter_name=adapter.name,
                risk=RiskLevel.CANT_VERIFY_NOT_RUNNING,
                sent_bps=-1.0, recv_bps=-1.0, session_sent=0, session_recv=0,
                tcp_count=0, udp_count=0, conns=(),
                note="未检测到网络活动（应用可能未启动）",
            ))
        return rows


def _replace_conn_count(nic: NicRate, count: int) -> NicRate:
    return NicRate(
        name=nic.name, ip=nic.ip, kind=nic.kind, is_virtual=nic.is_virtual,
        is_up=nic.is_up, sent_bps=nic.sent_bps, recv_bps=nic.recv_bps,
        session_sent=nic.session_sent, session_recv=nic.session_recv,
        conn_count=count, history=nic.history,
    )


def _note_with_proxy(conns, note: str) -> str:
    """代理通道归因的说明后缀：出口网卡 + 是否存在直连实例。

    同一 exe 的多个实例被合并成一行（多开时无法按 pid 拆行），因此用
    "（含直连实例）"提示这一行里既有经代理的实例、也有绕过代理直连的
    实例 —— 风险等级取最严重的那条连接，后缀负责说明原因。
    """
    via = [c for c in conns if getattr(c, "via_proxy", False)]
    if not via:
        return note
    direct = [c for c in conns
              if not getattr(c, "via_proxy", False)
              and not _is_loopback(c.laddr_ip)]
    ifaces = []
    for conn in via:
        if conn.iface_name and conn.iface_name not in ifaces:
            ifaces.append(conn.iface_name)
    tail = (f"经本地代理由 {'、'.join(ifaces)} 出口" if ifaces
            else "经本地代理出口")
    if direct:
        tail += "（含直连实例）"
    return f"{note} · {tail}"


def _wrong_iface_names(proc: ProcTraffic, ip2iface: dict) -> str:
    names = []
    for conn in proc.conns:
        if (conn.iface_name and (conn.via_proxy or not conn.is_loopback)
                and conn.iface_name != proc.bound_adapter_name
                and not ip2iface.get(conn.laddr_ip, ("", False))[1]):
            if conn.iface_name not in names:
                names.append(conn.iface_name)
    return "、".join(names)
