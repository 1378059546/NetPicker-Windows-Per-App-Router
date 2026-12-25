r"""Control utility for NetPickerWfp driver (PoC).

Usage:
  python tools/rulectl/rulectl.py status
  python tools/rulectl/rulectl.py version
  python tools/rulectl/rulectl.py set-rule <app.exe|full-path> <ipv4|iface> [tcp|udp|both] [compat|strict]
  python tools/rulectl/rulectl.py add-rule <app.exe|full-path> <ipv4|iface> [tcp|udp|both] [compat|strict]
  python tools/rulectl/rulectl.py remove-rule <app.exe|full-path>
  python tools/rulectl/rulectl.py list-rules
  python tools/rulectl/rulectl.py refresh
  python tools/rulectl/rulectl.py abort-app <full-path>
  python tools/rulectl/rulectl.py clear-rules
  python tools/rulectl/rulectl.py set-target <app.exe> <ipv4>   (PoC-1 compat)
  python tools/rulectl/rulectl.py clear-target                   (PoC-1 compat)

Notes:
  - Requires BFE filters to be active (tools/rulectl/wfp_setup.exe add --wait,
    or the NetPickerWfpAgent service once installed).
  - app match is case-insensitive; a path-containing rule matches the complete
    canonical full path (filename-only rules match by base name; "*" matches all).
  - abort-app asks the driver to abort all tracked flows whose complete
    normalized app path matches <full-path>, forcing immediate reconnect.
  - Rewrites IPv4 source selection two ways:
      * bind redirect: wildcard binds always; explicit unicast binds in "strict" mode
      * connect redirect: outbound TCP source address for apps that never bind
  - mode=compat keeps an app's explicit bind unchanged; mode=strict moves explicit
    unicast binds too (loopback/multicast/broadcast skipped).
  - add/remove/list/refresh keep state in %ProgramData%\NetPicker\rules.json and
    push the whole table (up to 512 rules) to the driver. "refresh" re-resolves
    interface-alias targets, e.g. after a NIC change.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import os
import sys
import threading

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
OPEN_EXISTING = 3
FILE_ATTRIBUTE_NORMAL = 0x80
FILE_DEVICE_NETWORK = 0x00000012
METHOD_BUFFERED = 0
FILE_READ_ACCESS = 1
FILE_WRITE_ACCESS = 2


def ctl_code(device_type: int, function: int, method: int, access: int) -> int:
    return (device_type << 16) | (access << 14) | (function << 2) | method


IOCTL_NETPICKER_GET_VERSION = ctl_code(FILE_DEVICE_NETWORK, 0x800, METHOD_BUFFERED, FILE_READ_ACCESS)
IOCTL_NETPICKER_GET_STATUS = ctl_code(FILE_DEVICE_NETWORK, 0x801, METHOD_BUFFERED, FILE_READ_ACCESS)
IOCTL_NETPICKER_SET_RULES = ctl_code(FILE_DEVICE_NETWORK, 0x802, METHOD_BUFFERED, FILE_WRITE_ACCESS)
IOCTL_NETPICKER_CLEAR_RULES = ctl_code(FILE_DEVICE_NETWORK, 0x803, METHOD_BUFFERED, FILE_WRITE_ACCESS)
IOCTL_NETPICKER_SET_TARGET_V4 = ctl_code(FILE_DEVICE_NETWORK, 0x804, METHOD_BUFFERED, FILE_WRITE_ACCESS)
IOCTL_NETPICKER_CLEAR_TARGET = ctl_code(FILE_DEVICE_NETWORK, 0x805, METHOD_BUFFERED, FILE_WRITE_ACCESS)
IOCTL_NETPICKER_ABORT_APP = ctl_code(FILE_DEVICE_NETWORK, 0x806, METHOD_BUFFERED, FILE_WRITE_ACCESS)

NETPICKER_MAX_APP_NAME_CHARS = 64
NETPICKER_MAX_PATH_CHARS = 520
NETPICKER_WFP_VERSION = 2
NETPICKER_MATCH_EXE_PATH = 1
NETPICKER_PROTO_TCP = 0x1
NETPICKER_PROTO_UDP = 0x2
NETPICKER_IPV4 = 0x1
NETPICKER_IPV6 = 0x2
NETPICKER_MODE_COMPAT = 0
NETPICKER_MODE_STRICT = 1
NETPICKER_CUTOFF_V4 = 0x1
NETPICKER_CUTOFF_V6 = 0x2
NETPICKER_CUTOFF_ALL = NETPICKER_CUTOFF_V4 | NETPICKER_CUTOFF_V6

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
CreateFileW = kernel32.CreateFileW
CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
CreateFileW.restype = wintypes.HANDLE
DeviceIoControl = kernel32.DeviceIoControl
DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
DeviceIoControl.restype = wintypes.BOOL
CloseHandle = kernel32.CloseHandle
CloseHandle.argtypes = [wintypes.HANDLE]
CloseHandle.restype = wintypes.BOOL
INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value


class Version(ctypes.Structure):
    _fields_ = [("structSize", wintypes.ULONG), ("version", wintypes.ULONG)]


class Status(ctypes.Structure):
    _fields_ = [
        ("structSize", wintypes.ULONG),
        ("driverVersion", wintypes.ULONG),
        ("rulesLoaded", wintypes.ULONG),
        ("bfeReady", wintypes.ULONG),
        ("bindRedirectV4Hits", ctypes.c_uint64),
        ("bindRedirectV6Hits", ctypes.c_uint64),
        ("authConnectV4Hits", ctypes.c_uint64),
        ("authConnectV6Hits", ctypes.c_uint64),
        ("packetsRewritten", ctypes.c_uint64),
        ("packetsBlocked", ctypes.c_uint64),
    ]


class TargetV4(ctypes.Structure):
    _fields_ = [
        ("structSize", wintypes.ULONG),
        ("enabled", wintypes.ULONG),
        ("v4Addr", wintypes.ULONG),  # network byte order
        ("appFileName", wintypes.WCHAR * NETPICKER_MAX_APP_NAME_CHARS),
    ]


class RuleV1(ctypes.Structure):
    _fields_ = [
        ("structSize", wintypes.ULONG),
        ("enabled", wintypes.ULONG),
        ("matchType", wintypes.ULONG),
        ("mode", wintypes.ULONG),
        ("protocols", wintypes.ULONG),
        ("ipVersion", wintypes.ULONG),
        ("ifLuid", ctypes.c_uint64),
        ("v4Addr", wintypes.ULONG),  # network byte order
        ("v6Addr", ctypes.c_ubyte * 16),
        ("appPath", wintypes.WCHAR * NETPICKER_MAX_PATH_CHARS),
        # 1 = target NIC unavailable -> block the app (fail closed)
        ("cutoff", wintypes.ULONG),
    ]


class RuleSetV1(ctypes.Structure):
    _fields_ = [
        ("structSize", wintypes.ULONG),
        ("version", wintypes.ULONG),
        ("ruleCount", wintypes.ULONG),
        ("reserved", wintypes.ULONG),
    ]


class AbortAppV1(ctypes.Structure):
    _fields_ = [
        ("structSize", wintypes.ULONG),
        ("reserved", wintypes.ULONG),
        ("appPath", wintypes.WCHAR * NETPICKER_MAX_PATH_CHARS),
    ]


def open_device() -> int:
    h = CreateFileW(r"\\.\NetPickerWfp", GENERIC_READ | GENERIC_WRITE, 0, None, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, None)
    if h == INVALID_HANDLE_VALUE:
        raise OSError(ctypes.get_last_error(), "CreateFileW(\\\\.\\NetPickerWfp) failed")
    return h


def ioctl(handle: int, code: int, out_struct):
    returned = wintypes.DWORD(0)
    ok = DeviceIoControl(handle, code, None, 0, ctypes.byref(out_struct), ctypes.sizeof(out_struct), ctypes.byref(returned), None)
    if not ok:
        raise OSError(ctypes.get_last_error(), f"DeviceIoControl(0x{code:08x}) failed")
    return out_struct


def cmd_version():
    h = open_device()
    try:
        v = ioctl(h, IOCTL_NETPICKER_GET_VERSION, Version())
        print(f"driver version: {v.version} (struct={v.structSize})")
    finally:
        CloseHandle(h)


def cmd_status():
    h = open_device()
    try:
        s = ioctl(h, IOCTL_NETPICKER_GET_STATUS, Status())
        print(f"driverVersion      : {s.driverVersion}")
        print(f"bfeReady           : {s.bfeReady}")
        print(f"rulesLoaded        : {s.rulesLoaded}")
        print(f"bindHitsV4         : {s.bindRedirectV4Hits}")
        print(f"bindHitsV6         : {s.bindRedirectV6Hits}")
        print(f"connectHitsV4      : {s.authConnectV4Hits}")
        print(f"connectHitsV6      : {s.authConnectV6Hits}")
        print(f"packetsRewritten   : {s.packetsRewritten}")
        print(f"packetsBlocked     : {s.packetsBlocked}")
    finally:
        CloseHandle(h)


def _ip_to_nbo_u32(ip: str) -> int:
    # struct.pack gives network byte order; store as the same 4 bytes in a u32
    import socket, struct
    return struct.unpack("<I", socket.inet_aton(ip))[0]  # little-endian load of NBO bytes


def _ipv6_to_bytes(ip: str) -> bytes:
    import socket
    return socket.inet_pton(socket.AF_INET6, ip)


# ---- rule state (multi-rule UX) -------------------------------------------------

MAX_RULES = 512
STATE_DIR = os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"), "NetPicker")
STATE_PATH = os.path.join(STATE_DIR, "rules.json")
_state_lock = threading.RLock()


def state_lock() -> threading.RLock:
    """Shared lock for read-modify-write cycles on rules.json/settings.json."""
    return _state_lock


def _load_state() -> list[dict]:
    with _state_lock:
        try:
            with open(STATE_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            rules = data.get("rules", []) if isinstance(data, dict) else data
            return [r for r in rules if isinstance(r, dict) and r.get("app")]
        except FileNotFoundError:
            return []
        except (OSError, ValueError) as e:
            print(f"warning: cannot read {STATE_PATH}: {e}")
            return []


def _save_state(rules: list[dict]) -> None:
    with _state_lock:
        os.makedirs(STATE_DIR, exist_ok=True)
        tmp = STATE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "rules": rules}, f, ensure_ascii=False, indent=2)
        os.replace(tmp, STATE_PATH)


def _normalize_rule(app: str, target: str, proto: str, mode: str) -> dict:
    # 驱动按 '\\' 识别完整路径；统一分隔符，避免 D:/xxx 被当成文件名
    app = app.replace("/", "\\")
    proto = proto.lower()
    if proto not in ("tcp", "udp", "both", "any", "tcp+udp"):
        raise SystemExit(f"unknown proto: {proto} (use tcp|udp|both)")
    if proto in ("any", "tcp+udp"):
        proto = "both"
    mode = mode.lower()
    if mode not in ("compat", "strict"):
        raise SystemExit(f"unknown mode: {mode} (use compat|strict)")
    if len(app) >= NETPICKER_MAX_PATH_CHARS - 1:
        raise SystemExit(f"app path too long (max {NETPICKER_MAX_PATH_CHARS - 1} chars)")

    if ":" in target:
        ip = target.split("%", 1)[0]
        _ipv6_to_bytes(ip)  # validate
        return {"app": app, "target": target, "iface": None, "ipv6": ip, "ipv4": None,
                "proto": proto, "mode": mode, "enabled": 1}
    if "." in target and all(c.isdigit() or c == "." for c in target):
        ipv4, iface = target, None
    else:
        ipv4, iface = _resolve_ipv4_for_interface(target), target
        print(f"resolved interface '{target}' -> {ipv4}")
    return {"app": app, "target": target, "iface": iface, "ipv4": ipv4, "ipv6": None,
            "proto": proto, "mode": mode, "enabled": 1}


def _rule_cutoff_mask(rule: dict) -> int:
    """Per-family cutoff mask (bit0=v4, bit1=v6).

    New rules carry explicit cutoff_v4/cutoff_v6 flags so a dual-stack rule
    whose IPv6 address vanished still has v4 usable. Legacy rules only have
    the overall cutoff flag (1 = NIC unavailable -> block both families).
    """
    if "cutoff_v4" in rule or "cutoff_v6" in rule:
        mask = 0
        if rule.get("cutoff_v4"):
            mask |= NETPICKER_CUTOFF_V4
        if rule.get("cutoff_v6"):
            mask |= NETPICKER_CUTOFF_V6
        return mask
    return NETPICKER_CUTOFF_ALL if rule.get("cutoff") else 0


def _rule_to_struct(rule: dict) -> "RuleV1":
    r = RuleV1()
    r.structSize = ctypes.sizeof(RuleV1)
    r.enabled = 1 if rule.get("enabled", 1) else 0
    r.matchType = NETPICKER_MATCH_EXE_PATH
    r.mode = NETPICKER_MODE_STRICT if rule.get("mode") == "strict" else NETPICKER_MODE_COMPAT
    r.protocols = {"tcp": NETPICKER_PROTO_TCP, "udp": NETPICKER_PROTO_UDP}.get(rule.get("proto"), NETPICKER_PROTO_TCP | NETPICKER_PROTO_UDP)
    try:
        r.ifLuid = int(rule.get("ifLuid") or 0) & 0xFFFFFFFFFFFFFFFF
    except (TypeError, ValueError):
        r.ifLuid = 0
    r.appPath = rule["app"]
    r.cutoff = _rule_cutoff_mask(rule)

    # A rule may target both address families of the same NIC (dual-stack). A
    # rule that fills only one family makes the driver block the other family
    # for that app (fail closed: no leak through another NIC).
    v4 = rule.get("ipv4")
    v6 = rule.get("ipv6")
    if not v4 and not v6:
        tgt = str(rule.get("target") or "").strip()
        if ":" in tgt:
            v6 = tgt.split("%", 1)[0]
        elif tgt:
            v4 = tgt
    r.ipVersion = 0
    r.v4Addr = 0
    if v4:
        r.ipVersion |= NETPICKER_IPV4
        r.v4Addr = _ip_to_nbo_u32(v4)
    if v6:
        v6b = _ipv6_to_bytes(str(v6).split("%", 1)[0])
        r.ipVersion |= NETPICKER_IPV6
        for i in range(16):
            r.v6Addr[i] = v6b[i]
    return r


def rules_signature(rules: list[dict]) -> tuple:
    """Canonical snapshot signature: any change that affects driver behavior
    (target, family, cutoff mask, ifLuid, mode, protocols, app) changes it."""
    sig = []
    for rule in rules:
        s = _rule_to_struct(rule)
        sig.append((
            s.enabled, s.matchType, s.mode, s.protocols, s.ipVersion,
            int(s.ifLuid), int(s.v4Addr), bytes(s.v6Addr), str(s.appPath), int(s.cutoff),
        ))
    return tuple(sig)


def _registry_safe_blob(buf, header_size: int, count: int) -> bytes:
    """Registry replay must never block an app: clear the per-rule cutoff flag."""
    data = bytearray(bytes(buf))
    entry = ctypes.sizeof(RuleV1)
    tail = ctypes.sizeof(wintypes.ULONG)
    for i in range(count):
        off = header_size + i * entry + entry - tail
        data[off:off + tail] = b"\x00\x00\x00\x00"
    return bytes(data)


def _save_registry_blob(blob: bytes) -> None:
    """Persist the packed rule table so the agent can re-apply it after reboot."""
    try:
        import winreg
        key = winreg.CreateKeyEx(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\NetPicker", 0, winreg.KEY_SET_VALUE)
        try:
            winreg.SetValueEx(key, "RuleSetV1", 0, winreg.REG_BINARY, blob)
        finally:
            winreg.CloseKey(key)
    except OSError as e:
        print(f"warning: could not persist rules to registry: {e}")


def _push_rules(rules: list[dict]) -> None:
    if len(rules) > MAX_RULES:
        raise SystemExit(f"too many rules: {len(rules)} (max {MAX_RULES})")
    hdr = RuleSetV1()
    hdr.structSize = ctypes.sizeof(RuleSetV1)
    hdr.version = NETPICKER_WFP_VERSION
    hdr.ruleCount = len(rules)
    hdr.reserved = 0

    structs = [_rule_to_struct(x) for x in rules]
    total = ctypes.sizeof(hdr) + len(structs) * ctypes.sizeof(RuleV1)
    buf = (ctypes.c_ubyte * total)()
    ctypes.memmove(ctypes.addressof(buf), ctypes.byref(hdr), ctypes.sizeof(hdr))
    off = ctypes.sizeof(hdr)
    for s in structs:
        ctypes.memmove(ctypes.addressof(buf) + off, ctypes.byref(s), ctypes.sizeof(s))
        off += ctypes.sizeof(s)

    h = open_device()
    try:
        returned = wintypes.DWORD(0)
        ok = DeviceIoControl(h, IOCTL_NETPICKER_SET_RULES,
                             ctypes.byref(buf), total,
                             None, 0, ctypes.byref(returned), None)
        if not ok:
            raise OSError(ctypes.get_last_error(), "DeviceIoControl(SET_RULES) failed")
    finally:
        CloseHandle(h)
    _save_registry_blob(_registry_safe_blob(buf, ctypes.sizeof(hdr), len(structs)))


def cmd_add_rule(app: str, target: str, proto: str = "both", mode: str = "strict") -> None:
    rule = _normalize_rule(app, target, proto, mode)
    rules = [r for r in _load_state() if r.get("app", "").lower() != app.lower()
             or r.get("proto") != rule["proto"]]
    rules.append(rule)
    _push_rules(rules)
    _save_state(rules)
    print(f"rule added: app={rule['app']} target={rule['target']} proto={rule['proto']} mode={rule['mode']} ({len(rules)}/{MAX_RULES})")


def cmd_remove_rule(app: str) -> None:
    before = _load_state()
    after = [r for r in before if r.get("app", "").lower() != app.lower()]
    if len(after) == len(before):
        raise SystemExit(f"no rule for app: {app}")
    _push_rules(after)
    _save_state(after)
    print(f"rule removed: app={app} ({len(after)}/{MAX_RULES})")


def cmd_list_rules() -> None:
    rules = _load_state()
    if not rules:
        print("no rules")
        return
    print(f"{'app':<44} {'target':<40} {'proto':<6} {'mode':<7} source")
    for r in rules:
        src = r.get("iface") or "-"
        print(f"{r['app']:<44} {r.get('target',''):<40} {r.get('proto','both'):<6} {r.get('mode','compat'):<7} {src}")
    print(f"total {len(rules)}/{MAX_RULES}")


def cmd_refresh() -> None:
    rules = _load_state()
    if not rules:
        print("no rules to refresh")
        return
    changed = 0
    for r in rules:
        iface = r.get("iface")
        if not iface:
            continue
        ipv4 = _resolve_ipv4_for_interface(iface)
        if ipv4 != r.get("ipv4"):
            print(f"{r['app']}: {r.get('ipv4')} -> {ipv4} ({iface})")
            r["ipv4"] = ipv4
            changed += 1
    _push_rules(rules)
    _save_state(rules)
    print(f"refreshed {len(rules)} rule(s), {changed} changed")


def _resolve_ipv4_for_interface(name_or_index: str) -> str:
    """Resolve first IPv4 for an interface alias or index (Windows/PowerShell)."""
    import subprocess, json
    # Try as index first
    ps = (
        f"$k='{name_or_index}'; "
        "$a=$null; "
        "if($k -match '^\\d+$'){ $a=Get-NetIPAddress -AddressFamily IPv4 -InterfaceIndex ([int]$k) -ErrorAction SilentlyContinue | Select-Object -First 1 } "
        "if(-not $a){ $a=Get-NetIPAddress -AddressFamily IPv4 -InterfaceAlias $k -ErrorAction SilentlyContinue | Select-Object -First 1 } "
        "if(-not $a){ $a=Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.InterfaceAlias -like \"*$k*\" } | Select-Object -First 1 } "
        "if($a){ $a.IPAddress }"
    )
    out = subprocess.check_output(["powershell", "-NoProfile", "-Command", ps], text=True, encoding="utf-8", errors="replace").strip()
    if not out:
        raise SystemExit(f"could not resolve IPv4 for interface: {name_or_index}")
    return out.strip().splitlines()[-1].strip()


def cmd_clear_rules():
    h = open_device()
    try:
        returned = wintypes.DWORD(0)
        ok = DeviceIoControl(h, IOCTL_NETPICKER_CLEAR_RULES, None, 0, None, 0, ctypes.byref(returned), None)
        if not ok:
            raise OSError(ctypes.get_last_error(), "DeviceIoControl(CLEAR_RULES) failed")
        print("rules cleared")
    finally:
        CloseHandle(h)
    try:
        if os.path.exists(STATE_PATH):
            os.remove(STATE_PATH)
            print(f"state cleared: {STATE_PATH}")
    except OSError as e:
        print(f"warning: could not remove {STATE_PATH}: {e}")
    try:
        import winreg
        key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\NetPicker", 0, winreg.KEY_SET_VALUE)
        try:
            winreg.DeleteValue(key, "RuleSetV1")
        finally:
            winreg.CloseKey(key)
    except OSError:
        pass


def cmd_set_rule(app: str, ipv4_or_iface: str, proto: str = "both", mode: str = "strict"):
    rule = _normalize_rule(app, ipv4_or_iface, proto, mode)
    _push_rules([rule])
    _save_state([rule])
    print(f"rule set: app={rule['app']} target={rule['target']} proto={rule['proto']} mode={rule['mode']} (replaced all)")


def abort_app_flows(app_path: str) -> None:
    """Ask the driver to abort all tracked flows of one application (complete
    path) so old sockets reconnect through the current rules."""
    path = str(app_path or "")
    if not path:
        raise ValueError("empty app path")
    if len(path) >= NETPICKER_MAX_PATH_CHARS:
        raise ValueError("app path too long")
    req = AbortAppV1()
    req.structSize = ctypes.sizeof(AbortAppV1)
    req.reserved = 0
    req.appPath = path
    h = open_device()
    try:
        returned = wintypes.DWORD(0)
        ok = DeviceIoControl(h, IOCTL_NETPICKER_ABORT_APP,
                             ctypes.byref(req), ctypes.sizeof(req),
                             None, 0, ctypes.byref(returned), None)
        if not ok:
            raise OSError(ctypes.get_last_error(), "DeviceIoControl(ABORT_APP) failed")
    finally:
        CloseHandle(h)


def cmd_abort_app(app_path: str) -> None:
    abort_app_flows(app_path)
    print(f"abort requested: app={app_path}")


def cmd_set_target(app_name: str, ipv4: str):
    t = TargetV4()
    t.structSize = ctypes.sizeof(TargetV4)
    t.enabled = 1
    t.v4Addr = _ip_to_nbo_u32(ipv4)
    t.appFileName = app_name
    h = open_device()
    try:
        returned = wintypes.DWORD(0)
        ok = DeviceIoControl(h, IOCTL_NETPICKER_SET_TARGET_V4,
                             ctypes.byref(t), ctypes.sizeof(t),
                             None, 0, ctypes.byref(returned), None)
        if not ok:
            raise OSError(ctypes.get_last_error(), "DeviceIoControl(SET_TARGET_V4) failed")
        print(f"target set: app={app_name} ipv4={ipv4}")
    finally:
        CloseHandle(h)


def cmd_clear_target():
    h = open_device()
    try:
        returned = wintypes.DWORD(0)
        ok = DeviceIoControl(h, IOCTL_NETPICKER_CLEAR_TARGET, None, 0, None, 0, ctypes.byref(returned), None)
        if not ok:
            raise OSError(ctypes.get_last_error(), "DeviceIoControl(CLEAR_TARGET) failed")
        print("target cleared")
    finally:
        CloseHandle(h)


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[1] in {"-h", "--help", "help"}:
        print(__doc__.strip())
        return 2
    cmd = argv[1].lower()
    if cmd == "version":
        cmd_version()
        return 0
    if cmd == "status":
        cmd_status()
        return 0
    if cmd == "set-target":
        if len(argv) != 4:
            print("usage: rulectl.py set-target <app.exe> <ipv4>")
            return 2
        cmd_set_target(argv[2], argv[3])
        return 0
    if cmd == "clear-target":
        cmd_clear_target()
        return 0
    if cmd == "set-rule":
        if len(argv) not in (4, 5, 6):
            print("usage: rulectl.py set-rule <app.exe|full-path> <ipv4|iface> [tcp|udp|both] [compat|strict]")
            return 2
        proto = "both"
        mode = "strict"
        if len(argv) >= 5:
            if argv[4].lower() in ("compat", "strict"):
                mode = argv[4]
            else:
                proto = argv[4]
        if len(argv) == 6:
            mode = argv[5]
        cmd_set_rule(argv[2], argv[3], proto, mode)
        return 0
    if cmd == "clear-rules":
        cmd_clear_rules()
        return 0
    if cmd in ("add-rule", "add"):
        if len(argv) not in (4, 5, 6):
            print("usage: rulectl.py add-rule <app.exe|full-path> <ipv4|iface> [tcp|udp|both] [compat|strict]")
            return 2
        proto, mode = "both", "strict"
        if len(argv) >= 5:
            if argv[4].lower() in ("compat", "strict"):
                mode = argv[4]
            else:
                proto = argv[4]
        if len(argv) == 6:
            mode = argv[5]
        cmd_add_rule(argv[2], argv[3], proto, mode)
        return 0
    if cmd in ("remove-rule", "rm-rule"):
        if len(argv) != 3:
            print("usage: rulectl.py remove-rule <app.exe|full-path>")
            return 2
        cmd_remove_rule(argv[2])
        return 0
    if cmd in ("list-rules", "rules"):
        cmd_list_rules()
        return 0
    if cmd == "refresh":
        cmd_refresh()
        return 0
    if cmd == "abort-app":
        if len(argv) != 3:
            print("usage: rulectl.py abort-app <full-path>")
            return 2
        cmd_abort_app(argv[2])
        return 0
    print(f"unknown command: {cmd}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
