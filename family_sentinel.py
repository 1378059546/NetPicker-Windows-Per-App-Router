"""应用族运行期哨兵：发现「未受绑定保护的族成员正在联网」并告警。

语义（对齐 docs/design-app-family.md §6.1，绝不做"隔离/保证"承诺）：
- 族主程序走代理（proxy）：Chromium 的多进程（同 exe 名的
  renderer/utility 等）都经代理出去 → 已覆盖；主程序拉起的**其他 exe**
  （如 GameViewerService.exe）不走代理 → 未覆盖。
- 族主程序走注入（inject）：只有被注入的那一个进程受保护 →
  仅 main_pid 已覆盖，其余成员全部未覆盖。
- 未覆盖成员出现外网连接（raddr_ip 非空且非回环）→ 产出 SentryAlert，
  文案只陈述事实（它现在从哪条线出去）。

匹配语义沿用 storage 成员 schema：path 全等（小写）、name 全等（小写）、
prefix 前缀、service 用"服务名是进程名子串"做近似；cmdline 匹配本轮
不实现（psutil.process_iter 不采集 cmdline，留待后续版本）。

线程安全：evaluate/dedupe 是纯函数（不调 psutil，可离线测）；
FamilySentinel 线程内所有异常吞掉并记录，绝不拖垮主程序。
"""
from __future__ import annotations

import os
import threading
import time
import traceback
from dataclasses import dataclass, field
from types import SimpleNamespace

TICK_SECONDS = 2.0
DEDUPE_WINDOW = 60.0   # 同一 (pid, member) 的告警静默窗口（秒）


@dataclass
class SentryAlert:
    """一条"未受绑定保护却在联网"的告警。"""

    member_label: str
    pid: int
    name: str
    egress_ifaces: list = field(default_factory=list)
    message: str = ""


def _get(obj, attr, default=""):
    """兼容对象与 dict 两种进程/连接表示。"""
    if isinstance(obj, dict):
        return obj.get(attr, default)
    return getattr(obj, attr, default)


def is_external_conn(conn) -> bool:
    """是否外网连接：raddr_ip 非空且非回环/未指定地址。"""
    raddr = _get(conn, "raddr_ip", "") or ""
    return bool(raddr) and raddr not in ("0.0.0.0", "::", "::1") \
        and not raddr.startswith("127.")


def match_member(proc_name_lower: str, proc_exe_lower: str,
                 member: dict) -> bool:
    """storage 成员 match 语义：path/name/prefix/service（cmdline 忽略）。"""
    match = member.get("match", "path")
    value = str(member.get("value") or "").lower()
    if not value:
        return False
    if match == "path":
        return bool(proc_exe_lower) and proc_exe_lower == value
    if match == "name":
        return bool(proc_name_lower) and proc_name_lower == value
    if match == "prefix":
        return bool(proc_exe_lower) and proc_exe_lower.startswith(value)
    if match == "service":
        # 近似：服务成员按"服务名出现在进程名里"命中（服务可能由
        # 同名 exe 或 svchost 承载，前者才是我们要找的）
        return bool(proc_name_lower) and value in proc_name_lower
    return False


def _is_covered(pid: int, proc_name_lower: str, main_exe_lower_base: str,
                main_pid: int, mode: str) -> bool:
    """覆盖判定：proxy 下同 exe 名的多进程都算已覆盖；inject 只保 main_pid。"""
    if mode == "proxy":
        return bool(main_exe_lower_base) and proc_name_lower == main_exe_lower_base
    if mode == "inject":
        return pid == main_pid
    return False


def classify(procs, family: dict, main_pid: int, main_exe: str,
             mode: str) -> dict:
    """族内进程的覆盖状态快照：pid → {name,label,covered,online,egress_ifaces}。

    供 FamilyInfoDialog 的状态列与 evaluate 共用（单次遍历同时算出）。
    """
    members = [m for m in (family.get("members") or []) if isinstance(m, dict)]
    main_base = os.path.basename(str(main_exe or "")).lower()
    result: dict = {}
    for proc in procs:
        pid = _get(proc, "pid", 0) or 0
        name = (_get(proc, "name", "") or "").lower()
        exe = (_get(proc, "exe_path", "") or "").lower()
        member = next(
            (m for m in members if match_member(name, exe, m)), None)
        if member is None:
            continue
        conns = _get(proc, "conns", ()) or ()
        ext = [c for c in conns if is_external_conn(c)]
        result[pid] = {
            "name": _get(proc, "name", "") or name,
            "label": member.get("label") or member.get("value") or name,
            "covered": _is_covered(pid, name, main_base, main_pid, mode),
            "online": bool(ext),
            "egress_ifaces": sorted(
                {(_get(c, "iface_name", "") or "") for c in ext} - {""}),
        }
    return result


def evaluate(procs, family: dict, main_pid: int, main_exe: str, mode: str,
             bound_adapter=None) -> list:
    """产出未覆盖且联网成员的告警列表（纯函数，不调 psutil）。

    bound_adapter：绑定网卡（Adapter），当前仅作为告警上下文保留；
    文案一律以实测的 egress_ifaces 为准，不做任何保证性表述。
    """
    alerts: list = []
    for pid, info in classify(procs, family, main_pid, main_exe,
                              mode).items():
        if info["covered"] or not info["online"]:
            continue
        label = info["label"]
        where = "、".join(info["egress_ifaces"]) if info["egress_ifaces"] \
            else "未知网卡"
        alerts.append(SentryAlert(
            member_label=label, pid=pid, name=info["name"],
            egress_ifaces=list(info["egress_ifaces"]),
            message=f"{label} 未受绑定保护，正从 {where} 联网"))
    return alerts


def dedupe(alerts: list, now: float, last_seen: dict,
           window: float = DEDUPE_WINDOW) -> tuple:
    """同一 (pid, member_label) 在 window 秒内只保留一条（纯函数）。

    last_seen: {(pid, label): 上次产出时间}。抑制时不刷新时间戳，
    因此持续联网的成员每过 window 秒会再提醒一次；pid 消失后的重置
    由调用方从 last_seen 里剔除即可。
    返回 (本轮应产出的告警, 新的 last_seen)。
    """
    seen = dict(last_seen)
    fresh: list = []
    for alert in alerts:
        key = (alert.pid, alert.member_label)
        ts = seen.get(key)
        if ts is not None and now - ts < window:
            continue
        seen[key] = now
        fresh.append(alert)
    return fresh, seen


def _default_ip2iface() -> dict:
    """复用 monitor.sampler.ip_to_iface（IP → (网卡名, 是否虚拟)）。"""
    try:
        from monitor.sampler import ip_to_iface

        return ip_to_iface()
    except Exception:
        return {}


class FamilySentinel(threading.Thread):
    """每 TICK_SECONDS 采集一次进程与连接，产出族覆盖告警。

    - on_alerts(alerts) 在哨兵线程回调，UI 侧需自行投递到主线程；
    - status：最近一轮 classify 结果（pid → 状态），供只读族视图展示；
    - 所有异常吞掉并打印，绝不让主程序崩溃。
    """

    def __init__(self, family: dict, main_pid: int, main_exe: str, mode: str,
                 bound_adapter=None, on_alerts=None, tick: float = TICK_SECONDS,
                 ip2iface_provider=None):
        super().__init__(daemon=True, name="family-sentinel")
        self.family = family or {}
        self.main_pid = main_pid
        self.main_exe = main_exe or ""
        self.mode = mode
        self.bound_adapter = bound_adapter
        self.on_alerts = on_alerts
        self.tick = tick
        self.ip2iface_provider = ip2iface_provider or _default_ip2iface
        self.alerts: list = []          # 累计告警（供演示/调试）
        self.status: dict = {}          # 最近一轮 classify 快照
        self._stop_event = threading.Event()
        self._last_seen: dict = {}

    def stop(self) -> None:
        """请求停止（幂等）。"""
        self._stop_event.set()

    def run(self) -> None:
        while not self._stop_event.wait(self.tick):
            try:
                self._tick_once()
            except Exception:
                # 哨兵绝不能拖垮主程序：任何异常（psutil 消失、权限、
                # 连接表变化）都只记录、下一轮重试
                traceback.print_exc()

    def _tick_once(self) -> None:
        procs = self._collect()
        now = time.time()
        alerts = evaluate(procs, self.family, self.main_pid, self.main_exe,
                          self.mode, self.bound_adapter)
        alerts, self._last_seen = dedupe(alerts, now, self._last_seen)
        # pid 已消失的告警键重置（进程重启后可立即再告警）
        alive = {_get(p, "pid", 0) or 0 for p in procs}
        self._last_seen = {k: t for k, t in self._last_seen.items()
                           if k[0] in alive}
        self.status = classify(procs, self.family, self.main_pid,
                               self.main_exe, self.mode)
        if alerts:
            self.alerts.extend(alerts)
            if self.on_alerts is not None:
                self.on_alerts(alerts)

    def _collect(self) -> list:
        """psutil 采集：进程元数据 + 按_pid 归组的连接（含出口网卡名）。"""
        import psutil

        ip2iface = self.ip2iface_provider() or {}
        conns_by_pid: dict = {}
        try:
            raw = psutil.net_connections(kind="inet")
        except Exception:
            raw = []
        for conn in raw:
            try:
                pid = conn.pid or 0
                laddr = (getattr(conn.laddr, "ip", "") or ""
                         if conn.laddr else "")
                raddr = (getattr(conn.raddr, "ip", "") or ""
                         if conn.raddr else "")
            except Exception:
                continue
            conns_by_pid.setdefault(pid, []).append(SimpleNamespace(
                iface_name=ip2iface.get(laddr, ("", False))[0] if laddr else "",
                laddr_ip=laddr, raddr_ip=raddr))
        procs: list = []
        for proc in psutil.process_iter(["pid", "ppid", "name", "exe"]):
            try:
                info = proc.info
                procs.append(SimpleNamespace(
                    pid=info["pid"] or 0, ppid=info["ppid"] or 0,
                    name=info["name"] or "", exe_path=info["exe"] or "",
                    conns=tuple(conns_by_pid.get(info["pid"], ()))))
            except Exception:
                continue
        return procs
