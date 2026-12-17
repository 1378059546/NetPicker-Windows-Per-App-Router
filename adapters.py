"""网卡枚举模块。

使用 PowerShell Get-NetAdapter 获取网卡 GUID / 描述 / 状态（稳定标识），
使用 psutil 获取各网卡 IPv4 地址；PowerShell 不可用时回退为纯 psutil
（此时以网卡名称作为标识）。
"""
from __future__ import annotations

import ctypes
import json
import os
import socket
import subprocess
from dataclasses import dataclass

import psutil

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


class _NET_LUID(ctypes.Structure):
    _fields_ = [("Value", ctypes.c_uint64)]


if os.name == "nt":
    try:
        _iphlpapi = ctypes.WinDLL("iphlpapi")
        _convert_alias = _iphlpapi.ConvertInterfaceAliasToLuid
        _convert_alias.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(_NET_LUID)]
        _convert_alias.restype = ctypes.c_ulong
    except Exception:
        _convert_alias = None
else:
    _convert_alias = None


def alias_to_luid(alias: str) -> int:
    """Convert a friendly interface alias (e.g. '以太网 2') to its 64-bit LUID.

    The LUID is the identity Windows networking/WFP uses; it is stable across
    IP address changes and equals FWPS_FIELD_OUTBOUND_IPPACKET_*_IP_LOCAL_INTERFACE.
    """
    if _convert_alias is None or not alias:
        return 0
    try:
        luid = _NET_LUID()
        rc = _convert_alias(str(alias), ctypes.byref(luid))
        if rc == 0:
            return int(luid.Value)
    except Exception:
        pass
    return 0

# 已连接优先排序时的类型权重
_KIND_ORDER = {"wired": 0, "usb": 1, "wifi": 2, "other": 3, "virtual": 4}


@dataclass
class Adapter:
    """一张网卡的信息。"""

    id: str            # 稳定标识：InterfaceGuid（缺失时回退为名称）
    name: str          # 友好名称，如 "以太网"
    description: str   # 硬件描述
    ip: str            # 主 IPv4 地址
    status: str        # "Up" / "Down" / 其他
    kind: str          # wired / wifi / usb / virtual / other
    ipv6: str = ""     # 全局 IPv6 地址（无则为空）
    if_index: int = 0  # Windows ifIndex
    luid: int = 0      # Windows interface LUID (driver target identity)

    @property
    def is_up(self) -> bool:
        """网卡是否处于已连接状态。"""
        return self.status.lower() in ("up", "connected")


def _ps_adapters(timeout: int = 10) -> dict:
    """通过 PowerShell 查询网卡元数据，返回 {名称: 元数据dict}。

    失败时返回空 dict，由调用方回退到纯 psutil 方案。
    """
    script = (
        "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
        "Get-NetAdapter | Select-Object Name,InterfaceDescription,"
        "InterfaceGuid,ifIndex,Status | ConvertTo-Json -Compress"
    )
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-Command", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=CREATE_NO_WINDOW,
    )
    data = json.loads(proc.stdout or "[]")
    if isinstance(data, dict):
        data = [data]
    result: dict = {}
    for item in data:
        if isinstance(item, dict) and item.get("Name"):
            result[str(item["Name"])] = item
    return result


def _classify(name: str, description: str) -> str:
    """根据名称与描述推断网卡连接类型（统一转小写后匹配，大小写不敏感）。"""
    text = f"{name} {description}".lower()
    # 虚拟类关键字优先判断（如 "Microsoft Wi-Fi Direct Virtual Adapter"）
    virtual_keys = (
        "hyper-v", "vethernet", "vmware", "virtualbox", "virtual",
        "loopback", "tap adapter", "tap-windows", "tun", "wsl", "vpn",
        "teredo", "isatap", "bluetooth", "wi-fi direct",
    )
    if any(k in text for k in virtual_keys):
        return "virtual"
    if any(k in text for k in ("wi-fi", "wifi", "wlan", "802.11", "无线")):
        return "wifi"
    # USB 类：USB 网卡及手机 USB 共享（Remote NDIS / RNDIS）
    if "usb" in text or "rndis" in text or "remote ndis" in text:
        return "usb"
    return "wired"


def _ipv4_of(name: str) -> tuple:
    """按名称查 IPv4 地址，返回 (主地址, 全部地址列表)。优先非 APIPA 地址。"""
    addrs = psutil.net_if_addrs().get(name, [])
    ips = [
        a.address for a in addrs
        if a.family == socket.AF_INET and not a.address.startswith("127.")
    ]
    if not ips:
        return "", []
    primary = next((ip for ip in ips if not ip.startswith("169.254.")), ips[0])
    return primary, ips


def _ipv6_of(name: str) -> str:
    """按名称查全局 IPv6 地址（跳过 ::1 与 fe80 链路本地）。"""
    try:
        addrs = psutil.net_if_addrs().get(name, [])
    except Exception:
        return ""
    for a in addrs:
        if a.family != socket.AF_INET6:
            continue
        addr = a.address.split("%", 1)[0]
        low = addr.lower()
        if low in ("::", "::1") or low.startswith("fe80"):
            continue
        return addr
    return ""


def enumerate_adapters(timeout: int = 10) -> list:
    """枚举本机所有有 IPv4 地址的非回环网卡，已连接的排在前面。"""
    try:
        meta_map = _ps_adapters(timeout)
    except Exception:
        meta_map = {}

    stats = {}
    try:
        stats = psutil.net_if_stats()
    except Exception:
        pass

    result: list = []
    for name, _addrs in psutil.net_if_addrs().items():
        if "loopback" in name.lower():
            continue
        ip, _ips = _ipv4_of(name)
        if not ip:
            continue  # 未启用 IPv4 的接口直接跳过
        meta = meta_map.get(name, {})
        description = str(meta.get("InterfaceDescription") or "")
        guid = str(meta.get("InterfaceGuid") or "")
        if meta.get("Status"):
            status = str(meta["Status"])
        else:
            st = stats.get(name)
            status = "Up" if (st and st.isup) else "Down"
        kind = _classify(name, description)
        try:
            if_index = int(meta.get("ifIndex") or 0)
        except (TypeError, ValueError):
            if_index = 0
        result.append(Adapter(
            id=guid or name,
            name=name,
            description=description,
            ip=ip,
            status=status,
            kind=kind,
            ipv6=_ipv6_of(name),
            if_index=if_index,
            luid=alias_to_luid(name),
        ))

    result.sort(key=lambda a: (0 if a.is_up else 1,
                               _KIND_ORDER.get(a.kind, 9), a.name))
    return result


def snapshot_interfaces() -> dict | None:
    """Fast fail-closed probe used by the background watchdog (~10ms).

    Returns {"by_luid": {luid: info}, "by_name": {name: info}, "addr": {ip: info}}.
    info has name, luid, up, ipv4 (list), ipv6 (list), primary_v4, primary_v6.
    Returns None if the probe itself failed, so callers keep the last known
    rules instead of mistaking a transient psutil error for "all NICs gone".
    Uses only psutil C calls + the LUID alias conversion; never spawns PowerShell.
    """
    by_luid: dict = {}
    by_name: dict = {}
    by_addr: dict = {}
    try:
        stats = psutil.net_if_stats()
        addrs_map = psutil.net_if_addrs()
    except Exception:
        return None

    names = set(stats.keys()) | set(addrs_map.keys())
    for name in names:
        if "loopback" in name.lower():
            continue
        st = stats.get(name)
        up = bool(st and st.isup)
        v4, v6 = [], []
        for a in addrs_map.get(name, []):
            if a.family == socket.AF_INET:
                ip = (a.address or "").split("%", 1)[0]
                if ip and not ip.startswith("127.") and ip not in v4:
                    v4.append(ip)
            elif a.family == socket.AF_INET6:
                ip = (a.address or "").split("%", 1)[0]
                low = ip.lower()
                if ip and low not in ("::", "::1") and not low.startswith("fe80") and ip not in v6:
                    v6.append(ip)
        primary_v4 = next((x for x in v4 if not x.startswith("169.254.")), v4[0] if v4 else "")
        luid = alias_to_luid(name)
        info = {
            "name": name, "luid": luid, "up": up,
            "ipv4": v4, "ipv6": v6,
            "primary_v4": primary_v4, "primary_v6": v6[0] if v6 else "",
        }
        by_name[name] = info
        if luid:
            by_luid[luid] = info
        for ip in v4:
            by_addr[ip] = {"up": up, "luid": luid, "name": name, "family": 4}
        for ip in v6:
            by_addr[ip] = {"up": up, "luid": luid, "name": name, "family": 6}
    return {"by_luid": by_luid, "by_name": by_name, "addr": by_addr}


def current_ip_for(adapter: Adapter) -> str:
    """启动前现查现用：按网卡名称实时查询当前 IPv4（应对 DHCP 换址）。

    查询成功但网卡当前没有 IPv4 时返回空字符串，调用方必须据此取消
    启动（不得使用过期地址）；仅当查询本身异常时才回退缓存的 adapter.ip。
    """
    try:
        ip, _ips = _ipv4_of(adapter.name)
    except Exception:
        return adapter.ip
    return ip
