"""Windows iphlpapi 的 ctypes 绑定：TCP ESTATS 字节统计 + 路由/网卡索引查询。

设计依据见 `docs/design-monitor.md` §1.3 / §1.5，均为本机实测结论：
- GetPerTcpConnectionEStats 真实签名为 11 参数（Rw/Ros/Rod 各带 version+size）；
- 本机 Win11 26200 的 Data ROD 结构为 96 字节，旧系统为 56 字节（运行时探测）；
- 未 enable 时 Get 返回 0 但内容是垃圾，因此每次读取前都先 enable，并做量级闸门。
"""
from __future__ import annotations

import ctypes
import socket
from ctypes import wintypes

AF_INET = 2
AF_INET6 = 23

TCP_ESTATS_DATA = 1
MIB_TCP_STATE_ESTAB = 5

ERROR_SUCCESS = 0
ERROR_ACCESS_DENIED = 5

# Data ROD 结构尺寸：本机 Win11 26200 实测 96；Win10/旧版 56
ROD_SIZE_PRIMARY = 96
ROD_SIZE_FALLBACK = 56
# 合理性闸门：超过 16 TiB 视为未初始化垃圾
MAX_PLAUSIBLE_BYTES = 16 * 1024 ** 4

_OFFSET_OUT = 0
_OFFSET_IN = 16


class MIB_TCPROW(ctypes.Structure):
    """IPv4 TCP 连接行（与 GetExtendedTcpTable 的 OWNER_PID 表同布局）。"""

    _fields_ = [
        ("dwState", wintypes.DWORD),
        ("dwLocalAddr", wintypes.DWORD),
        ("dwLocalPort", wintypes.DWORD),
        ("dwRemoteAddr", wintypes.DWORD),
        ("dwRemotePort", wintypes.DWORD),
    ]


class TCP_ESTATS_DATA_RW(ctypes.Structure):
    """TCP_ESTATS_DATA_RW_v0：仅一个 EnableCollection 布尔。"""

    _fields_ = [("EnableCollection", ctypes.c_ubyte)]


_iphlpapi = ctypes.WinDLL("iphlpapi", use_last_error=True)

_iphlpapi.SetPerTcpConnectionEStats.argtypes = [
    ctypes.POINTER(MIB_TCPROW), ctypes.c_int,
    ctypes.c_void_p, wintypes.ULONG, wintypes.ULONG, wintypes.ULONG,
]
_iphlpapi.SetPerTcpConnectionEStats.restype = wintypes.DWORD

_iphlpapi.GetPerTcpConnectionEStats.argtypes = [
    ctypes.POINTER(MIB_TCPROW), ctypes.c_int,
    ctypes.c_void_p, wintypes.ULONG, wintypes.ULONG,
    ctypes.c_void_p, wintypes.ULONG, wintypes.ULONG,
    ctypes.c_void_p, wintypes.ULONG, wintypes.ULONG,
]
_iphlpapi.GetPerTcpConnectionEStats.restype = wintypes.DWORD

_iphlpapi.GetBestInterface.argtypes = [wintypes.ULONG, ctypes.POINTER(wintypes.ULONG)]
_iphlpapi.GetBestInterface.restype = wintypes.DWORD

_iphlpapi.GetAdaptersAddresses.argtypes = [
    wintypes.ULONG, wintypes.ULONG, ctypes.c_void_p,
    ctypes.c_void_p, ctypes.POINTER(wintypes.ULONG),
]
_iphlpapi.GetAdaptersAddresses.restype = wintypes.DWORD


def is_admin() -> bool:
    """当前进程是否具备管理员权限（ESTATS 写入需要）。"""
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _addr_to_dword(ip: str) -> int:
    """点分十进制 IPv4 → MIB 结构里的 DWORD（内存字节序与网络序一致）。"""
    return int.from_bytes(socket.inet_aton(ip), "little")


def _port_to_dword(port: int) -> int:
    """端口 → MIB 结构里的 DWORD（低 16 位为网络字节序）。"""
    return socket.ntohs(port & 0xFFFF)


def _build_row(laddr: tuple, raddr: tuple) -> MIB_TCPROW:
    """(ip, port) 二元组 → MIB_TCPROW。"""
    return MIB_TCPROW(
        MIB_TCP_STATE_ESTAB,
        _addr_to_dword(laddr[0]),
        _port_to_dword(int(laddr[1])),
        _addr_to_dword(raddr[0]),
        _port_to_dword(int(raddr[1])),
    )


def enable_data_collection(laddr: tuple, raddr: tuple) -> int:
    """对单条连接开启 TCP_ESTATS_DATA 采集。

    返回 0 成功；5 = ERROR_ACCESS_DENIED（非管理员）；87 = 元组不匹配；
    其余为 Win32 错误码。不抛异常。
    """
    try:
        row = _build_row(laddr, raddr)
        rw = TCP_ESTATS_DATA_RW(1)
        return int(_iphlpapi.SetPerTcpConnectionEStats(
            ctypes.byref(row), TCP_ESTATS_DATA,
            ctypes.byref(rw), 0, ctypes.sizeof(rw), 0,
        ))
    except Exception:
        return -1


def _read_with_size(row: MIB_TCPROW, size: int):
    """按指定 ROD 尺寸读取一次，返回 (rc, bytes_out, bytes_in)。"""
    buf = (ctypes.c_ubyte * size)()
    rc = int(_iphlpapi.GetPerTcpConnectionEStats(
        ctypes.byref(row), TCP_ESTATS_DATA,
        None, 0, 0,
        None, 0, 0,
        ctypes.byref(buf), 0, size,
    ))
    if rc != ERROR_SUCCESS:
        return rc, -1, -1
    raw = bytes(buf)
    out = int.from_bytes(raw[_OFFSET_OUT:_OFFSET_OUT + 8], "little")
    inn = int.from_bytes(raw[_OFFSET_IN:_OFFSET_IN + 8], "little")
    if out > MAX_PLAUSIBLE_BYTES or inn > MAX_PLAUSIBLE_BYTES:
        # 未启用采集时的未初始化内存，丢弃
        return -1, -1, -1
    return 0, out, inn


def read_data_bytes(laddr: tuple, raddr: tuple) -> tuple:
    """读取连接的累计收发字节，返回 (rc, bytes_out, bytes_in)。

    rc=0 表示读取成功；失败时字节数为 -1。内部先探测 96 字节结构，
    失败再回退 56 字节（兼容旧版 Windows）。
    """
    try:
        row = _build_row(laddr, raddr)
    except Exception:
        return -1, -1, -1
    rc, out, inn = _read_with_size(row, ROD_SIZE_PRIMARY)
    if rc == 0:
        return 0, out, inn
    rc2, out2, inn2 = _read_with_size(row, ROD_SIZE_FALLBACK)
    if rc2 == 0:
        return 0, out2, inn2
    return rc, -1, -1


def best_route_ifindex(dest_ip: str) -> int | None:
    """GetBestInterface：到目标地址会走哪个网卡（ifIndex）。失败返回 None。"""
    try:
        idx = wintypes.ULONG()
        rc = _iphlpapi.GetBestInterface(_addr_to_dword(dest_ip), ctypes.byref(idx))
        return int(idx.value) if rc == ERROR_SUCCESS else None
    except Exception:
        return None


class _SOCKET_ADDRESS(ctypes.Structure):
    _fields_ = [("lpSockaddr", ctypes.c_void_p), ("iSockaddrLength", ctypes.c_int)]


class _IP_ADAPTER_ADDRESSES(ctypes.Structure):
    pass


_IP_ADAPTER_ADDRESSES._fields_ = [
    ("Length", wintypes.ULONG),
    ("IfIndex", wintypes.DWORD),
    ("Next", ctypes.POINTER(_IP_ADAPTER_ADDRESSES)),
    ("AdapterName", ctypes.c_char_p),
    ("FirstUnicastAddress", ctypes.POINTER(_SOCKET_ADDRESS)),
    ("FirstAnycastAddress", ctypes.c_void_p),
    ("FirstMulticastAddress", ctypes.c_void_p),
    ("FirstDnsServerAddress", ctypes.c_void_p),
    ("DnsSuffix", ctypes.c_wchar_p),
    ("Description", ctypes.c_wchar_p),
    ("FriendlyName", ctypes.c_wchar_p),
    ("PhysicalAddress", ctypes.c_ubyte * 8),
    ("PhysicalAddressLength", wintypes.ULONG),
    ("Flags", wintypes.ULONG),
    ("Mtu", wintypes.ULONG),
    ("IfType", wintypes.ULONG),
    ("OperStatus", ctypes.c_int),
    ("Ipv6IfIndex", wintypes.ULONG),
    ("ZoneIndices", wintypes.ULONG * 16),
    ("FirstPrefix", ctypes.c_void_p),
]

_GAA_FLAG_SKIP_ANYCAST = 0x0002
_GAA_FLAG_SKIP_MULTICAST = 0x0004
_GAA_FLAG_SKIP_DNS_SERVER = 0x0008
_ERROR_BUFFER_OVERFLOW = 111


def get_ifindex_map() -> dict:
    """GetAdaptersAddresses → {ifIndex: (FriendlyName, InterfaceGuid)}。

    FriendlyName 与 psutil 的接口名一致；InterfaceGuid 对应 Adapter.id。
    """
    flags = (_GAA_FLAG_SKIP_ANYCAST | _GAA_FLAG_SKIP_MULTICAST
             | _GAA_FLAG_SKIP_DNS_SERVER)
    size = wintypes.ULONG(15 * 1024)
    for _ in range(3):
        buf = ctypes.create_string_buffer(size.value)
        rc = int(_iphlpapi.GetAdaptersAddresses(
            AF_INET, flags, None, ctypes.cast(buf, ctypes.c_void_p),
            ctypes.byref(size)))
        if rc == _ERROR_BUFFER_OVERFLOW:
            continue
        if rc != ERROR_SUCCESS:
            return {}
        result = {}
        node = ctypes.cast(buf, ctypes.POINTER(_IP_ADAPTER_ADDRESSES))
        while node:
            item = node.contents
            guid = (item.AdapterName or b"").decode("ascii", "replace")
            result[int(item.IfIndex)] = (item.FriendlyName or "", guid)
            node = item.Next
        return result
    return {}


def default_ifindex() -> int | None:
    """查询访问公网时的默认网卡 ifIndex（用公共 DNS 地址探测）。"""
    for probe in ("223.5.5.5", "8.8.8.8", "114.114.114.114"):
        idx = best_route_ifindex(probe)
        if idx is not None:
            return idx
    return None
