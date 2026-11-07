"""IPv4 优先开关：让双栈应用按 IPv4 连，从而被 ForceBindIP 绑住。

背景（实测 2026-11-07）：ForceBindIP 注入的 BindIP.dll 只 hook IPv4 的
bind/connect，IPv6 连接永远按系统路由选出口。Windows 默认前缀策略
`::/0`(40) 高于 `::ffff:0:0/96`(35)，双栈域名会先给 IPv6；而 USB 网络共享
这类绑定网卡通常没有全局 IPv6（只有 fe80），于是应用的 IPv6 连接必然从
默认线路泄漏，表现为「绑定没生效」。

把 `::ffff:0:0/96` 的优先级抬到 60 后，getaddrinfo 改把 IPv4 排前面，应用
按顺序连接时就会落到 IPv4 —— 再被注入绑到指定网卡。实测：
    before  ['240e:e9:...', '58.217.183.232']
    after   ['58.217.183.232', '240e:e9:...']
命令行等价于 `netsh int ipv6 set prefixpolicy ::ffff:0:0/96 60 4`，
恢复即写回原值（出厂默认 35）。改动是全局的，但一条命令可逆、不装驱动。
"""

from __future__ import annotations

import ctypes
import locale
import socket
import subprocess
import sys

PREFIX = "::ffff:0:0/96"
DEFAULT_PRECEDENCE = 35      # Windows 出厂值
PREFER_V4_PRECEDENCE = 60    # 高于 ::/0 的 40 即 IPv4 优先
IPV6_ANY_PRECEDENCE = 40


def _decode(data: bytes) -> str:
    """netsh 输出按控制台代码页编码，中文系统是 GBK。"""
    for enc in (locale.getpreferredencoding(False), "gbk", "utf-8"):
        try:
            return data.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", "replace")


def _netsh(args: list, timeout: float = 6.0) -> str:
    try:
        proc = subprocess.run(["netsh"] + args, capture_output=True,
                              timeout=timeout,
                              creationflags=getattr(subprocess,
                                                    "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return ""
    return _decode(proc.stdout or b"")


def parse_precedence(text: str, prefix: str = PREFIX) -> int | None:
    """从 `netsh int ipv6 show prefixpolicies` 文本里取某前缀的优先级。

    行格式（列宽随语言变，只认前缀串）：`        35      4  ::ffff:0:0/96`
    """
    for line in (text or "").splitlines():
        if prefix not in line:
            continue
        for token in line.replace(prefix, " ").split():
            try:
                return int(token)
            except ValueError:
                continue
    return None


def current_precedence() -> int | None:
    return parse_precedence(_netsh(["int", "ipv6", "show", "prefixpolicies"]))


def is_ipv4_preferred() -> bool:
    value = current_precedence()
    return value is not None and value > IPV6_ANY_PRECEDENCE


def set_ipv4_preferred(enabled: bool) -> tuple:
    """开关 IPv4 优先，返回 (ok, message)。

    只改 `::ffff:0:0/96` 一条前缀的优先级，不碰别的策略项；关闭时写回
    Windows 出厂值 35。
    """
    if sys.platform != "win32":
        return False, "仅支持 Windows"
    if not is_elevated():
        return False, "需要以管理员身份运行 NetPicker 才能改网络前缀策略"
    target = PREFER_V4_PRECEDENCE if enabled else DEFAULT_PRECEDENCE
    _netsh(["int", "ipv6", "set", "prefixpolicy", PREFIX, str(target), "4"])
    actual = current_precedence()
    if actual is None:
        return False, "改完读不回前缀策略，请手动确认"
    if enabled and actual < PREFER_V4_PRECEDENCE:
        return False, f"设置未生效（当前 {actual}，可能是组策略锁定）"
    if not enabled and actual > IPV6_ANY_PRECEDENCE:
        return False, f"还原未生效（当前 {actual}）"
    return True, ("IPv4 优先已开启" if enabled else "已恢复 IPv6 优先")


def interface_has_global_ipv6(name: str) -> bool:
    """该网卡是否有可路由的全局 IPv6（fe80 链路本地不算）。"""
    try:
        addrs = psutil_if_addrs()
    except Exception:
        return False
    for item in addrs.get(name, []):
        try:
            if item.family != socket.AF_INET6:
                continue
        except Exception:
            continue
        ip = (getattr(item, "address", "") or "").split("%")[0].lower()
        if not ip or ip == "::1" or ip.startswith("fe80") or \
                ip.startswith("fc") or ip.startswith("fd"):
            continue
        return True
    return False


def psutil_if_addrs() -> dict:
    """抽出来便于测试打桩。"""
    import psutil
    return psutil.net_if_addrs()


def global_ipv6_ifaces() -> set:
    try:
        names = list(psutil_if_addrs())
    except Exception:
        return set()
    return {n for n in names if interface_has_global_ipv6(n)}


def needs_ipv4_preference(bound_iface: str) -> bool:
    """绑定网卡没全局 IPv6、系统别处有 → 注入通道必然泄漏，建议开 IPv4 优先。"""
    if not bound_iface:
        return False
    if interface_has_global_ipv6(bound_iface):
        return False
    return bool(global_ipv6_ifaces() - {bound_iface})


def is_elevated() -> bool:
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False
