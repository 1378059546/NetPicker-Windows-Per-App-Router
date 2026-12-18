# -*- coding: utf-8 -*-
"""NetPicker WFP GUI - 打开即用，关闭即释放。

设计目标（商用级）：
- 双击启动后自动安装/启动驱动与代理服务（无需手动点“安装”）
- 如果已有规则，自动把规则推入驱动，让绑定的应用立刻走指定网卡
- 关闭窗口自动清空驱动规则，恢复正常网络（规则文件保留，下次启动自动恢复）
- 选择网卡 -> 拖入/选择应用 -> 立即生效；界面保持简洁
"""
from __future__ import annotations

import ast
import ctypes
import json
import os
import queue
import socket
import subprocess
import sys
import threading
import time
import tkinter as tk
from ctypes import wintypes
from tkinter import filedialog, messagebox, ttk
from collections import deque

try:
    import psutil
except Exception:
    psutil = None

try:
    from monitor import estats as estats_mod
except Exception:
    estats_mod = None

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD
    _HAS_DND = True
except Exception:
    DND_FILES = None
    TkinterDnD = None
    _HAS_DND = False

HERE = os.path.dirname(os.path.abspath(getattr(sys, "_MEIPASS", os.path.abspath(__file__))))
SRC_DIR = os.path.dirname(os.path.abspath(__file__))
for p in (SRC_DIR, HERE, os.path.join(SRC_DIR, "tools", "rulectl")):
    if p not in sys.path:
        sys.path.insert(0, p)

from adapters import enumerate_adapters  # type: ignore
import adapters as adapters_mod  # type: ignore
import rulectl  # type: ignore

try:
    import launcher
except Exception:
    launcher = None

APP_TITLE = "NetPicker"
CREATE_NO_WINDOW = 0x08000000
DRIVER_SVC = "NetPickerWfpPoc0"
AGENT_SVC = "NetPickerWfpAgent"
AUTOSTART_TASK = "NetPickerAutostart"
SETTINGS_PATH = os.path.join(rulectl.STATE_DIR, "settings.json")
WATCHDOG_INTERVAL = 0.18

# ---------- 基础工具 ----------

def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def relaunch_as_admin() -> None:
    params = " ".join(f'"{a}"' for a in sys.argv[1:])
    if getattr(sys, "frozen", False):
        ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, params, os.getcwd(), 1)
    else:
        script = os.path.abspath(__file__)
        ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, f'"{script}" {params}', os.getcwd(), 1)


def base_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def find_file(*candidates: str) -> str | None:
    for root in (base_dir(), SRC_DIR, HERE, os.getcwd()):
        for c in candidates:
            p = os.path.join(root, c)
            if os.path.exists(p):
                return os.path.normpath(p)
    return None


def wfp_setup_path() -> str:
    p = find_file(os.path.join("tools", "rulectl", "wfp_setup.exe"), "wfp_setup.exe")
    if not p:
        raise FileNotFoundError("找不到 wfp_setup.exe")
    return p


def driver_sys_path() -> str:
    p = find_file(os.path.join("build", "poc0", "NetPickerWfp.sys"), "NetPickerWfp.sys")
    if not p:
        raise FileNotFoundError("找不到 NetPickerWfp.sys")
    return p


def run_cmd(args: list[str], timeout: int = 90) -> tuple[int, str]:
    proc = subprocess.run(args, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout, creationflags=CREATE_NO_WINDOW)
    out = (proc.stdout or "") + (("\n" + proc.stderr) if proc.stderr else "")
    return proc.returncode, out.strip()


def sc(*args: str) -> tuple[int, str]:
    return run_cmd(["sc.exe", *args])


def load_settings() -> dict:
    try:
        with open(SETTINGS_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(data: dict) -> None:
    with rulectl.state_lock():
        os.makedirs(rulectl.STATE_DIR, exist_ok=True)
        tmp = SETTINGS_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, SETTINGS_PATH)


def _autostart_command() -> str:
    """Command line launched by Task Scheduler at logon."""
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --minimized'
    exe = sys.executable
    pyw = os.path.join(os.path.dirname(exe), "pythonw.exe")
    if os.path.exists(pyw):
        exe = pyw
    script = os.path.abspath(__file__)
    return f'"{exe}" "{script}" --minimized'


def set_autostart(enabled: bool) -> tuple[int, str]:
    if enabled:
        return run_cmd([
            "schtasks.exe", "/Create", "/TN", AUTOSTART_TASK,
            "/TR", _autostart_command(), "/SC", "ONLOGON", "/RL", "HIGHEST", "/F",
        ], timeout=45)
    code, out = run_cmd(["schtasks.exe", "/Delete", "/TN", AUTOSTART_TASK, "/F"], timeout=45)
    if code != 0:
        low = (out or "").lower()
        if "cannot find" in low or "找不到" in out or "不存在" in out:
            return 0, out
    return code, out


def autostart_exists() -> bool:
    try:
        code, _ = run_cmd(["schtasks.exe", "/Query", "/TN", AUTOSTART_TASK], timeout=20)
        return code == 0
    except Exception:
        return False


def service_state(name: str) -> str:
    code, out = sc("query", name)
    if code != 0:
        return "not installed"
    u = out.upper()
    if "RUNNING" in u:
        return "Running"
    if "STOPPED" in u:
        return "Stopped"
    if "PENDING" in u:
        return "Pending"
    return "Unknown"


def _ps_json(script: str, timeout: int = 20):
    code, out = run_cmd(["powershell", "-NoProfile", "-Command", script], timeout=timeout)
    if code != 0 or not out:
        return None
    try:
        return json.loads(out)
    except Exception:
        return None


def fmt_rate(bps: float) -> str:
    if bps < 1024:
        return f"{bps:.0f} B/s"
    if bps < 1024 * 1024:
        return f"{bps / 1024:.1f} KB/s"
    return f"{bps / 1024 / 1024:.2f} MB/s"


def fmt_bytes(n: float) -> str:
    n = float(max(0, n))
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024
    return f"{n:.1f} TB"


def parse_dnd_files(raw: str) -> list[str]:
    parts, buf, depth = [], "", 0
    for ch in raw:
        if ch == "{":
            depth += 1
            if depth == 1:
                continue
        elif ch == "}":
            depth -= 1
            if depth == 0:
                parts.append(buf)
                buf = ""
                continue
        if ch in " \t\r\n" and depth == 0:
            if buf:
                parts.append(buf)
                buf = ""
            continue
        buf += ch
    if buf:
        parts.append(buf)
    return [p for p in parts if p]


# ---------- 规则引擎（保留 rules.json 作为用户配置） ----------

def _repair_app_value(app: str) -> str:
    """Normalize saved/entered app paths and repair legacy values.

    Fixes: forward slashes; old bug that stored str(tuple) from
    launcher.resolve_shortcut() ('C:\\...\\x.exe', [...], '...'); .lnk paths
    normalized to their target exe.
    """
    s = str(app or "").strip().strip('"')
    if not s:
        return s
    if s.startswith("(") and s.endswith(")"):
        try:
            val = ast.literal_eval(s)
            if isinstance(val, (tuple, list)) and val and isinstance(val[0], str):
                s = val[0].strip().strip('"')
        except Exception:
            pass
    if s.lower().endswith(".lnk") and launcher is not None:
        try:
            res = launcher.resolve_shortcut(s)
            if isinstance(res, (tuple, list)):
                exe = str(res[0] or "").strip().strip('"') if res else ""
            else:
                exe = str(res or "").strip().strip('"')
            if exe:
                s = exe
        except Exception:
            pass
    return s.replace("/", "\\")


def load_rules() -> list[dict]:
    with rulectl.state_lock():
        try:
            rules = rulectl._load_state()
        except Exception:
            return []
        changed = False
        for r in rules:
            fixed = _repair_app_value(r.get("app", ""))
            if fixed and fixed != r.get("app", ""):
                r["app"] = fixed
                changed = True
        if changed:
            try:
                rulectl._save_state(rules)
            except Exception:
                pass
        return rules


def save_rules(rules: list[dict]) -> None:
    rulectl._save_state(rules)


def push_rules(rules: list[dict]) -> None:
    rulectl._push_rules(rules)


def clear_driver_rules() -> None:
    """清空驱动规则和开机回放 blob，但保留 rules.json。"""
    try:
        h = rulectl.open_device()
        try:
            returned = ctypes.c_ulong(0)
            rulectl.DeviceIoControl(h, rulectl.IOCTL_NETPICKER_CLEAR_RULES, None, 0, None, 0,
                                    ctypes.byref(returned), None)
        finally:
            rulectl.CloseHandle(h)
    except Exception:
        pass
    try:
        import winreg
        key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\NetPicker", 0, winreg.KEY_SET_VALUE)
        try:
            winreg.DeleteValue(key, "RuleSetV1")
        finally:
            winreg.CloseKey(key)
    except OSError:
        pass


def normalize_app_path(p: str) -> str:
    return _repair_app_value(p)


# ---------- 连接采样 ----------

_TCP_STATE = {
    "ESTABLISHED": "Established", "LISTEN": "Listen", "TIME_WAIT": "TimeWait",
    "CLOSE_WAIT": "CloseWait", "SYN_SENT": "SynSent", "SYN_RECV": "SynRecv",
    "FIN_WAIT1": "FinWait1", "FIN_WAIT2": "FinWait2", "LAST_ACK": "LastAck",
    "CLOSING": "Closing", "CLOSED": "Closed", "NONE": "Bound", "DELETE_TCB": "Closed",
}


def current_addresses() -> dict:
    """当前本机所有非回环地址 -> 所在网卡是否 Up（用于判断规则是否 fail-closed）。"""
    out: dict = {}
    if psutil is None:
        return out
    try:
        stats = psutil.net_if_stats()
        for name, addrs in psutil.net_if_addrs().items():
            st = stats.get(name)
            up = bool(st and st.isup)
            for a in addrs:
                if a.family not in (socket.AF_INET, socket.AF_INET6):
                    continue
                addr = a.address.split("%", 1)[0]
                if not addr or addr.startswith("127.") or addr in ("::1", "::"):
                    continue
                out[addr] = up
    except Exception:
        pass
    return out


def rule_family_targets(rule: dict) -> tuple[str, str]:
    """Return configured (ipv4, ipv6) target addresses of a rule (strings, '' if none)."""
    v4 = str(rule.get("ipv4") or "").strip().split("%", 1)[0]
    v6 = str(rule.get("ipv6") or "").strip().split("%", 1)[0]
    tgt = str(rule.get("target") or "").strip().split("%", 1)[0]
    if not v4 and tgt and ":" not in tgt:
        v4 = tgt
    if not v6 and tgt and ":" in tgt:
        v6 = tgt
    return v4, v6


def rule_targets(rule: dict) -> list[str]:
    """一条规则针对的目标地址（IPv4 和/或 IPv6），用于展示与可用性判断。"""
    out = []
    for v in rule_family_targets(rule):
        if v and v not in out:
            out.append(v)
    return out


def _resolve_rule_iface(rule: dict, snap: dict):
    """Find the live interface for a rule by stored LUID, alias name, or target IP."""
    by_luid = snap.get("by_luid", {})
    try:
        luid = int(rule.get("ifLuid") or 0)
    except (TypeError, ValueError):
        luid = 0
    if luid and luid in by_luid:
        return by_luid[luid]
    name = str(rule.get("ifaceName") or rule.get("iface") or "").strip()
    if name:
        low = name.lower()
        for info in snap.get("by_name", {}).values():
            if str(info.get("name", "")).lower() == low:
                return info
    v4, v6 = rule_family_targets(rule)
    for addr in (v4, v6):
        if not addr:
            continue
        ent = snap.get("addr", {}).get(addr)
        if ent:
            info = by_luid.get(ent.get("luid"))
            if info:
                return info
            info = snap.get("by_name", {}).get(ent.get("name"))
            if info:
                return info
    return None


def apply_cutoff(rules: list[dict], snap: dict | None = None) -> bool:
    """Refresh per-family availability / cutoff flags and adapter identity.

    Fail-closed per address family: if a configured target family's address is
    not currently assigned to the rule's target interface while that interface
    is Up, that family is marked cut off (NETPICKER_CUTOFF_V4/V6 in driver).
    A dual-stack rule whose IPv6 vanished therefore still uses IPv4 while IPv6
    flows are blocked; if all configured families are unavailable the rule's
    overall cutoff flag is 1 (UI display/tests). The configured target address
    is kept in rules.json and in the pushed rule so the kernel outbound guard
    can recognize stale-source packets from existing flows.
    """
    if snap is None:
        snap = adapters_mod.snapshot_interfaces()
    if not snap:
        # Probe failed: keep the previous cutoff state rather than blocking
        # everything; the kernel outbound guard still enforces target LUID.
        return False
    by_addr = snap.get("addr", {})
    changed = False
    for r in rules:
        v4, v6 = rule_family_targets(r)
        info = _resolve_rule_iface(r, snap)
        if info and info.get("luid"):
            try:
                old_luid = int(r.get("ifLuid") or 0)
            except (TypeError, ValueError):
                old_luid = 0
            if old_luid != info["luid"]:
                r["ifLuid"] = info["luid"]
                changed = True
            if not r.get("ifaceName") and info.get("name"):
                r["ifaceName"] = info["name"]
                changed = True
            up = bool(info.get("up"))
            # Same NIC got a new IP (DHCP lease change / reconnect): follow it.
            old_v4, old_v6 = v4, v6
            cur_v4 = info.get("primary_v4") or ""
            cur_v6 = info.get("primary_v6") or ""
            if v4 and up and cur_v4 and cur_v4 != v4:
                r["ipv4"] = cur_v4
                if str(r.get("target") or "").strip().split("%", 1)[0] == old_v4:
                    r["target"] = cur_v4
                v4 = cur_v4
                changed = True
            if v6 and up and cur_v6 and cur_v6 != v6:
                r["ipv6"] = cur_v6
                if str(r.get("target") or "").strip().split("%", 1)[0] == old_v6:
                    r["target"] = cur_v6
                v6 = cur_v6
                changed = True
            avail4 = bool(v4) and up and v4 in (info.get("ipv4") or [])
            avail6 = bool(v6) and up and v6 in (info.get("ipv6") or [])
        else:
            ent4 = by_addr.get(v4) if v4 else None
            ent6 = by_addr.get(v6) if v6 else None
            try:
                rule_luid = int(r.get("ifLuid") or 0)
            except (TypeError, ValueError):
                rule_luid = 0
            avail4 = bool(ent4 and ent4.get("up") and (not rule_luid or int(ent4.get("luid") or 0) == rule_luid))
            avail6 = bool(ent6 and ent6.get("up") and (not rule_luid or int(ent6.get("luid") or 0) == rule_luid))
        block4 = bool(v4) and not avail4
        block6 = bool(v6) and not avail6
        has_targets = bool(v4 or v6)
        all_blocked = (not has_targets) or ((not v4 or block4) and (not v6 or block6))
        updates = {
            "cutoff_v4": 1 if block4 else 0,
            "cutoff_v6": 1 if block6 else 0,
            "cutoff": 1 if all_blocked else 0,
        }
        for k, val in updates.items():
            if int(r.get(k) or 0) != val:
                r[k] = val
                changed = True
    return changed


def get_connections_snapshot(names: list[str]) -> list[dict]:
    """用 psutil 采样绑定进程的 TCP/UDP 连接（不启动 PowerShell，不会卡死）。"""
    if psutil is None or not names:
        return []
    name_set = set()
    for n in names:
        base = os.path.basename(str(n)).strip().lower()
        if base.endswith(".exe"):
            base = base[:-4]
        if base:
            name_set.add(base)
    if not name_set:
        return []

    proc_map: dict = {}
    try:
        for proc in psutil.process_iter(["pid", "name", "exe"]):
            info = proc.info or {}
            pname = str(info.get("name") or "").lower()
            if pname.endswith(".exe"):
                pname = pname[:-4]
            if pname and pname in name_set:
                proc_map[int(info.get("pid") or 0)] = (
                    str(info.get("name") or ""),
                    str(info.get("exe") or ""),
                )
    except Exception:
        return []
    if not proc_map:
        return []

    try:
        conns = psutil.net_connections(kind="inet")
    except Exception:
        return []

    rows = []
    for c in conns:
        pid = c.pid
        if pid is None or pid not in proc_map:
            continue
        laddr, raddr = c.laddr, c.raddr
        local_ip = getattr(laddr, "ip", "") if laddr else ""
        local = f"{local_ip}:{laddr.port}" if laddr else ""
        remote = f"{raddr.ip}:{raddr.port}" if raddr else ""
        name, path = proc_map[pid]
        rows.append({
            "pid": pid,
            "name": name,
            "path": path,
            "local": local,
            "local_ip": local_ip,
            "remote": remote,
            "state": _TCP_STATE.get(str(c.status or "").upper(), str(c.status or "")),
        })
    order = {"Established": 0, "Listen": 1, "Bound": 2, "CloseWait": 3, "TimeWait": 4}
    rows.sort(key=lambda r: (order.get(r["state"], 9), r["name"].lower(), r["local"]))
    return rows


# ---------- 系统托盘（ctypes Shell_NotifyIcon，无第三方依赖） ----------

WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_COMMAND = 0x0111
WM_APP = 0x8000
WM_TRAYICON = WM_APP + 1
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_CONTEXTMENU = 0x007B
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP = 1, 2, 4
ID_TRAY_SHOW, ID_TRAY_EXIT = 1001, 1002
TPM_RIGHTBUTTON = 0x0002
TPM_BOTTOMALIGN = 0x0020
TPM_RETURNCMD = 0x0100


class _TrayGUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]


class _NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", _TrayGUID),
        ("hBalloonIcon", wintypes.HICON),
    ]


_TRAY_WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
                                   wintypes.WPARAM, wintypes.LPARAM)


class _WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", _TRAY_WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", wintypes.HICON),
    ]


if os.name == "nt":
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    _user32.DefWindowProcW.restype = ctypes.c_ssize_t
    _user32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
    _user32.RegisterClassExW.restype = ctypes.c_ushort
    _user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
    _user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                        wintypes.DWORD, ctypes.c_int, ctypes.c_int,
                                        ctypes.c_int, ctypes.c_int, wintypes.HWND,
                                        wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p]
    _user32.CreateWindowExW.restype = wintypes.HWND
    _user32.DestroyWindow.argtypes = [wintypes.HWND]
    _user32.DestroyWindow.restype = wintypes.BOOL
    _user32.LoadIconW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
    _user32.LoadIconW.restype = wintypes.HICON
    _user32.CreatePopupMenu.argtypes = []
    _user32.CreatePopupMenu.restype = wintypes.HMENU
    _user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
    _user32.AppendMenuW.restype = wintypes.BOOL
    _user32.TrackPopupMenuEx.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_int,
                                         ctypes.c_int, wintypes.HWND, ctypes.c_void_p]
    _user32.TrackPopupMenuEx.restype = ctypes.c_int
    _user32.DestroyMenu.argtypes = [wintypes.HMENU]
    _user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    _user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    _user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    _user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
    _user32.GetMessageW.restype = ctypes.c_int
    _user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    _user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    _user32.PostQuitMessage.argtypes = [ctypes.c_int]
    _shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(_NOTIFYICONDATAW)]
    _shell32.Shell_NotifyIconW.restype = wintypes.BOOL
    _kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    _kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE


class TrayIcon:
    def __init__(self, emit) -> None:
        self._emit = emit
        self._thread = None
        self._hwnd = None
        self._ready = threading.Event()
        self._proc = _TRAY_WNDPROC(self._wndproc_impl)
        self._class_name = f"NetPickerTray_{os.getpid()}"
        self._icon = None
        self._nid = None

    def start(self) -> None:
        if os.name != "nt":
            return
        self._thread = threading.Thread(target=self._run, name="np-tray", daemon=True)
        self._thread.start()
        self._ready.wait(2.0)

    def stop(self) -> None:
        try:
            if self._hwnd:
                _user32.PostMessageW(self._hwnd, WM_CLOSE, 0, 0)
            if self._thread:
                self._thread.join(1.5)
        except Exception:
            pass

    def _add_icon(self, hwnd) -> None:
        self._icon = _user32.LoadIconW(None, ctypes.c_void_p(32512))  # IDI_APPLICATION
        nid = _NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
        nid.hWnd = hwnd
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAYICON
        nid.hIcon = self._icon
        nid.szTip = "NetPicker 分应用分流（规则生效中）"
        self._nid = nid
        _shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))

    def _remove_icon(self) -> None:
        try:
            if self._nid is not None:
                _shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid))
        except Exception:
            pass
        self._nid = None

    def _run(self) -> None:
        hinst = _kernel32.GetModuleHandleW(None)
        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.lpfnWndProc = self._proc
        wc.hInstance = hinst
        wc.lpszClassName = self._class_name
        _user32.RegisterClassExW(ctypes.byref(wc))
        hwnd = _user32.CreateWindowExW(0, self._class_name, "NetPickerTray", 0,
                                       0, 0, 0, 0, None, None, hinst, None)
        if not hwnd:
            self._ready.set()
            return
        self._hwnd = hwnd
        self._add_icon(hwnd)
        self._ready.set()
        msg = wintypes.MSG()
        while True:
            r = _user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if r <= 0:
                break
            _user32.TranslateMessage(ctypes.byref(msg))
            _user32.DispatchMessageW(ctypes.byref(msg))
        self._remove_icon()
        self._hwnd = None
        try:
            _user32.UnregisterClassW(self._class_name, hinst)
        except Exception:
            pass

    def _show_menu(self, hwnd) -> None:
        menu = _user32.CreatePopupMenu()
        if not menu:
            return
        _user32.AppendMenuW(menu, 0, ID_TRAY_SHOW, "显示主界面")
        _user32.AppendMenuW(menu, 0, ID_TRAY_EXIT, "退出并释放规则")
        pt = wintypes.POINT()
        _user32.GetCursorPos(ctypes.byref(pt))
        _user32.SetForegroundWindow(hwnd)
        cmd = _user32.TrackPopupMenuEx(menu, TPM_RIGHTBUTTON | TPM_BOTTOMALIGN | TPM_RETURNCMD,
                                       pt.x, pt.y, hwnd, None)
        _user32.PostMessageW(hwnd, 0, 0, 0)
        _user32.DestroyMenu(menu)
        if cmd == ID_TRAY_SHOW:
            self._emit("show")
        elif cmd == ID_TRAY_EXIT:
            self._emit("exit")

    def _wndproc_impl(self, hwnd, msg, wparam, lparam):
        if msg == WM_TRAYICON:
            ev = int(lparam) & 0xFFFF
            if ev in (WM_RBUTTONUP, WM_CONTEXTMENU):
                self._show_menu(hwnd)
            elif ev in (WM_LBUTTONDBLCLK, WM_LBUTTONUP):
                self._emit("show")
            return 0
        if msg == WM_COMMAND:
            cmd = int(wparam) & 0xFFFF
            if cmd == ID_TRAY_SHOW:
                self._emit("show")
            elif cmd == ID_TRAY_EXIT:
                self._emit("exit")
            return 0
        if msg == WM_CLOSE:
            self._remove_icon()
            _user32.DestroyWindow(hwnd)
            return 0
        if msg == WM_DESTROY:
            _user32.PostQuitMessage(0)
            return 0
        return _user32.DefWindowProcW(hwnd, msg, wparam, lparam)


BaseTk = TkinterDnD.Tk if _HAS_DND else tk.Tk


class App(BaseTk):
    def __init__(self) -> None:
        super().__init__()
        self.title(APP_TITLE)
        self.geometry("1280x820")
        self.minsize(1080, 720)
        self.configure(bg="#f6f7f9")
        self.adapters = []
        self.selected_ip = tk.StringVar(value="")
        self.app_path = tk.StringVar(value="")
        self.status = tk.StringVar(value="正在初始化...")
        self.active = False
        self._auto = tk.BooleanVar(value=True)
        self.only_current_nic = tk.BooleanVar(value=False)
        settings = load_settings()
        self.autostart_var = tk.BooleanVar(value=bool(settings.get("autostart", False)))
        self.tray_var = tk.BooleanVar(value=bool(settings.get("minimize_to_tray", False)))
        self._last_status = None
        self._last_status_ts = None
        self._after_id = None
        self._poll_after_id = None
        self._busy = False
        self._busy_ts = 0.0
        self._queue = queue.Queue()
        self._events = queue.Queue()
        self._sys_slow = ""
        self._sys_slow_ts = 0.0
        self._ops_lock = threading.RLock()  # 串行化 rules.json 修改 + 驱动下发
        self._pushed_sig = None  # 最近一次成功下发的完整规则快照签名
        self._watchdog_last_err = ""
        self._watchdog_last_err_ts = 0.0
        self._wd_stop = threading.Event()
        self._wd_wake = threading.Event()
        self._exiting = False
        self._tray = None
        self._tray_ok = False
        self._tray_hint_shown = False
        self._start_minimized = "--minimized" in sys.argv[1:]
        self._last_nic_io = None
        self._last_nic_ts = None
        self._nic_hist = {}
        self._app_hist = {}
        self._app_bytes = {}
        self._build_ui()
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        try:
            self._tray = TrayIcon(lambda ev: self._events.put(("tray", ev)))
            self._tray.start()
            self._tray_ok = bool(self._tray is not None and self._tray._hwnd)
        except Exception as e:
            self._tray = None
            self._tray_ok = False
            self._log_error("tray.start", e)
        if self._start_minimized and self._tray_ok:
            self.withdraw()
        threading.Thread(target=self._watchdog_loop, name="np-watchdog", daemon=True).start()
        self.after(250, self._poll_events)
        self.after(100, self.bootstrap)

    # ---------- UI ----------
    def _build_ui(self) -> None:
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure("Title.TLabel", font=("Microsoft YaHei UI", 16, "bold"))
        style.configure("Sub.TLabel", foreground="#666")
        style.configure("Big.TButton", font=("Microsoft YaHei UI", 10, "bold"), padding=(14, 6))

        # 顶部
        top = ttk.Frame(self, padding=(16, 12, 16, 6))
        top.pack(fill="x")
        ttk.Label(top, text="NetPicker", style="Title.TLabel").pack(side="left")
        ttk.Label(top, text="  分应用出口绑定（打开即生效，关闭即释放）", style="Sub.TLabel").pack(side="left", padx=(4, 0))
        self.btn_toggle = ttk.Button(top, text="启动", style="Big.TButton", command=self.toggle_active)
        self.btn_toggle.pack(side="right")
        self.lbl_state = ttk.Label(top, text="● 未启动", foreground="#b33")
        self.lbl_state.pack(side="right", padx=12)

        # 状态条
        bar = ttk.Frame(self, padding=(16, 0, 16, 6))
        bar.pack(fill="x")
        self.lbl_sys = ttk.Label(bar, text="检查环境...", foreground="#555")
        self.lbl_sys.pack(side="left")
        ttk.Checkbutton(bar, text="实时监控", variable=self._auto, command=self._schedule).pack(side="right")
        ttk.Checkbutton(bar, text="关闭窗口时最小化到托盘", variable=self.tray_var,
                        command=self._save_ui_settings).pack(side="right", padx=(0, 8))
        ttk.Checkbutton(bar, text="开机自启", variable=self.autostart_var,
                        command=self._on_autostart_toggle).pack(side="right", padx=(0, 8))

        # 主体：左网卡 / 右应用
        body = ttk.Frame(self, padding=(16, 0, 16, 8))
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)
        body.columnconfigure(1, weight=2)
        body.rowconfigure(0, weight=1)

        # 左：网卡
        nic_box = ttk.LabelFrame(body, text="网卡（选择目标出口）", padding=8)
        nic_box.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        self.nic_tree = ttk.Treeview(nic_box, columns=("name", "ip", "speed", "status"), show="headings", height=10)
        for col, text, w in (("name", "网卡", 150), ("ip", "IPv4", 120), ("speed", "实时", 100), ("status", "状态", 70)):
            self.nic_tree.heading(col, text=text)
            self.nic_tree.column(col, width=w, anchor="w")
        self.nic_tree.pack(fill="both", expand=True)
        self.nic_tree.bind("<<TreeviewSelect>>", self.on_nic_select)
        if _HAS_DND:
            try:
                self.nic_tree.drop_target_register(DND_FILES)
                self.nic_tree.dnd_bind("<<Drop>>", self.on_drop_on_nic)
            except Exception:
                pass
        nrow = ttk.Frame(nic_box)
        nrow.pack(fill="x", pady=(6, 0))
        ttk.Button(nrow, text="刷新网卡", command=self.refresh_nics).pack(side="left")
        ttk.Checkbutton(nrow, text="只看此网卡应用", variable=self.only_current_nic, command=self.refresh_apps).pack(side="left", padx=8)

        # 右：应用列表
        app_box = ttk.LabelFrame(body, text="已绑定的应用（拖入 .exe/.lnk 到下方列表即可添加）", padding=8)
        app_box.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        self.app_tree = ttk.Treeview(app_box, columns=("app", "nic", "proto", "mode", "state"), show="headings", height=8)
        for col, text, w in (("app", "应用", 240), ("nic", "绑定网卡IP", 130), ("proto", "协议", 55), ("mode", "模式", 55), ("state", "状态", 145)):
            self.app_tree.heading(col, text=text)
            self.app_tree.column(col, width=w, anchor="w")
        self.app_tree.pack(fill="both", expand=True)
        if _HAS_DND:
            try:
                self.app_tree.drop_target_register(DND_FILES)
                self.app_tree.dnd_bind("<<Drop>>", self.on_drop_apps)
            except Exception:
                pass

        row = ttk.Frame(app_box)
        row.pack(fill="x", pady=(8, 0))
        ttk.Label(row, text="应用:").pack(side="left")
        ent = ttk.Entry(row, textvariable=self.app_path)
        ent.pack(side="left", fill="x", expand=True, padx=6)
        if _HAS_DND:
            try:
                ent.drop_target_register(DND_FILES)
                ent.dnd_bind("<<Drop>>", self.on_drop_app)
            except Exception:
                pass
        ttk.Button(row, text="浏览", command=self.browse_app).pack(side="left")
        ttk.Button(row, text="添加", command=self.add_app).pack(side="left", padx=6)
        ttk.Button(row, text="删除选中", command=self.remove_app).pack(side="left")
        ttk.Button(row, text="切换严格/兼容", command=self.toggle_mode).pack(side="left", padx=6)

        ttk.Label(app_box, text="提示：添加后立即生效；“严格”会强制改写显式绑定（TIM 等 UDP 应用必须），老连接需重启对应程序。", style="Sub.TLabel").pack(anchor="w", pady=(6, 0))

        # 监控
        mon = ttk.LabelFrame(self, text="实时监控", padding=8)
        mon.pack(fill="both", expand=False, padx=16, pady=(0, 8))
        self.lbl_traffic = ttk.Label(mon, text="流量监控准备中...", foreground="#333")
        self.lbl_traffic.pack(anchor="w")
        charts = ttk.Frame(mon)
        charts.pack(fill="both", expand=True, pady=(6, 0))
        charts.columnconfigure(0, weight=1)
        charts.columnconfigure(1, weight=1)
        self.nic_canvas = tk.Canvas(charts, height=120, bg="#0f1722", highlightthickness=0)
        self.nic_canvas.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        self.app_canvas = tk.Canvas(charts, height=120, bg="#0f1722", highlightthickness=0)
        self.app_canvas.grid(row=0, column=1, sticky="nsew", padx=(6, 0))

        conn_box = ttk.LabelFrame(mon, text="规则应用的实际连接", padding=4)
        conn_box.pack(fill="both", expand=True, pady=(6, 0))
        self.conn_tree = ttk.Treeview(conn_box, columns=("name", "local", "remote", "state", "match"), show="headings", height=4)
        for col, text, w in (("name", "进程", 100), ("local", "本地", 200), ("remote", "远端", 220), ("state", "状态", 90), ("match", "判定", 260)):
            self.conn_tree.heading(col, text=text)
            self.conn_tree.column(col, width=w, anchor="w")
        self.conn_tree.pack(fill="both", expand=True)

        # 底部
        bottom = ttk.Frame(self, padding=(16, 0, 16, 10))
        bottom.pack(fill="x")
        ttk.Label(bottom, textvariable=self.status, foreground="#333").pack(side="left")
        ttk.Button(bottom, text="退出并释放规则", command=lambda: self.exit_app(confirm=True)).pack(side="right")

    # ---------- 启动流程 ----------
    def bootstrap(self) -> None:
        if not is_admin():
            self.set_status("需要管理员权限，正在尝试提权...")
            try:
                relaunch_as_admin()
                self.destroy()
                return
            except Exception as e:
                messagebox.showerror(APP_TITLE, f"无法提权: {e}")
        self.set_status("正在自动安装/启动服务...")
        threading.Thread(target=self._bootstrap_worker, daemon=True).start()

    def _save_ui_settings(self) -> None:
        try:
            data = load_settings()
            data["minimize_to_tray"] = bool(self.tray_var.get())
            data["autostart"] = bool(self.autostart_var.get())
            save_settings(data)
        except Exception as e:
            self._log_error("save_settings", e)

    def _set_autostart_setting(self, value: bool) -> None:
        try:
            data = load_settings()
            data["autostart"] = bool(value)
            data["minimize_to_tray"] = bool(self.tray_var.get())
            save_settings(data)
        except Exception as e:
            self._log_error("save_settings", e)

    def _on_autostart_toggle(self) -> None:
        want = bool(self.autostart_var.get())
        self.set_status("正在设置开机自启...")

        def work():
            try:
                code, out = set_autostart(want)
                ok = code == 0
                msg = "" if ok else (out.strip() or f"exit {code}")
            except Exception as e:
                ok, msg = False, str(e)
            self._events.put(("autostart_result", want, ok, msg))

        threading.Thread(target=work, daemon=True).start()

    def _on_tray_event(self, ev: str) -> None:
        if ev == "show":
            if self._exiting:
                return
            try:
                self.deiconify()
                try:
                    self.state("normal")
                except Exception:
                    pass
                self.lift()
                self.focus_force()
            except Exception:
                pass
        elif ev == "exit":
            self.exit_app(confirm=False)

    def _poll_events(self) -> None:
        """常驻 UI 事件泵：与“实时监控”开关无关，托盘/看门狗结果都能刷新界面。"""
        self._poll_after_id = None
        try:
            while True:
                item = self._events.get_nowait()
                kind = item[0]
                if kind == "tray":
                    self._on_tray_event(item[1])
                elif kind == "status":
                    self.set_status(item[1])
                elif kind == "active":
                    self._set_active(bool(item[1]))
                elif kind == "fatal":
                    self._fatal(item[1])
                elif kind == "refresh_all":
                    try:
                        self.refresh_all()
                    except Exception:
                        pass
                elif kind == "refresh_apps":
                    try:
                        self.refresh_apps()
                    except Exception:
                        pass
                elif kind == "clear_app_path":
                    self.app_path.set("")
                elif kind == "autostart_state":
                    exists = bool(item[1])
                    if bool(self.autostart_var.get()) != exists:
                        self.autostart_var.set(exists)
                        self._set_autostart_setting(exists)
                elif kind == "autostart_result":
                    _, want, ok, msg = item
                    if ok:
                        self._set_autostart_setting(want)
                        self.set_status("已开启开机自启（登录 Windows 后自动启动）" if want
                                        else "已关闭开机自启")
                    else:
                        self.autostart_var.set(not want)
                        self._set_autostart_setting(not want)
                        self.set_status(f"设置开机自启失败: {msg}")
        except queue.Empty:
            pass
        except Exception as e:
            self._log_error("poll_events", e)
        finally:
            if not self._exiting:
                self._poll_after_id = self.after(300, self._poll_events)

    def _bootstrap_worker(self) -> None:
        try:
            self._ensure_services()
            with self._ops_lock:
                rules = load_rules()
                active = False
                if rules:
                    if apply_cutoff(rules):
                        save_rules(rules)
                    push_rules(rules)
                    self._pushed_sig = rulectl.rules_signature(rules)
                    active = True
                else:
                    # 清掉上次异常退出可能残留的驱动规则，保证“没规则=没绑定”
                    clear_driver_rules()
                    self._pushed_sig = None
                self.active = active
            self._events.put(("active", active))
            if active:
                self._events.put(("status", f"已自动加载 {len(rules)} 条规则（网卡断开自动阻断）"))
            else:
                self._events.put(("status", "环境就绪，请选择网卡并添加应用"))
        except Exception as e:
            self._events.put(("fatal", f"初始化失败: {e}"))
            return
        try:
            self._events.put(("autostart_state", autostart_exists()))
        except Exception:
            pass
        self._events.put(("refresh_all",))

    def _ensure_services(self) -> None:
        # 驱动
        st = service_state(DRIVER_SVC)
        sys_path = driver_sys_path()
        if st == "not installed":
            sc("create", DRIVER_SVC, "type=", "kernel", "start=", "auto", "binPath=", sys_path)
        else:
            run_cmd(["sc.exe", "config", DRIVER_SVC, "start=", "auto", "binPath=", sys_path])
        code, out = sc("start", DRIVER_SVC)
        if code not in (0, 1056):
            raise RuntimeError(f"启动驱动失败({code}): {out}")

        # 代理服务
        if service_state(AGENT_SVC) == "not installed":
            setup = wfp_setup_path()
            code, out = run_cmd([setup, "install-service"])
            if code != 0:
                raise RuntimeError(f"安装代理服务失败({code}): {out}")
        code, out = sc("start", AGENT_SVC)
        if code not in (0, 1056):
            raise RuntimeError(f"启动代理服务失败({code}): {out}")

    def _fatal(self, msg: str) -> None:
        self.set_status(msg)
        messagebox.showerror(APP_TITLE, msg)

    # ---------- 状态 ----------
    def _set_active(self, value: bool) -> None:
        self.active = value
        if value:
            self.btn_toggle.config(text="停止")
            self.lbl_state.config(text="● 已启动", foreground="#1b8f3a")
        else:
            self.btn_toggle.config(text="启动")
            self.lbl_state.config(text="● 未启动", foreground="#b33")

    def set_status(self, msg: str) -> None:
        self.status.set(msg)
        self.update_idletasks()

    def _log_error(self, where: str, exc: BaseException) -> None:
        """把后台刷新/阻断同步异常写入日志，避免定时器静默失效。"""
        try:
            import traceback
            os.makedirs(rulectl.STATE_DIR, exist_ok=True)
            path = os.path.join(rulectl.STATE_DIR, "gui.log")
            if os.path.exists(path) and os.path.getsize(path) > 512 * 1024:
                try:
                    os.replace(path, path + ".1")
                except OSError:
                    pass
            with open(path, "a", encoding="utf-8") as f:
                f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {where}: {exc!r}\n")
                f.write(traceback.format_exc())
        except Exception:
            pass

    def toggle_active(self) -> None:
        if self.active:
            self.stop_rules()
        else:
            self.start_rules()

    def start_rules(self) -> None:
        def work():
            try:
                with self._ops_lock:
                    if self._exiting:
                        return
                    self._ensure_services()
                    rules = load_rules()
                    if apply_cutoff(rules):
                        save_rules(rules)
                    push_rules(rules)
                    self._pushed_sig = rulectl.rules_signature(rules)
                    self.active = True
                    self._watchdog_last_err = ""
                    n = len(rules)
                self._events.put(("active", True))
                self._events.put(("status", f"已启动，{n} 条规则生效"))
                self._events.put(("refresh_apps",))
            except Exception as e:
                self._log_error("start_rules", e)
                self._events.put(("status", f"启动失败: {e}"))
        threading.Thread(target=work, daemon=True).start()

    def stop_rules(self) -> None:
        def work():
            try:
                with self._ops_lock:
                    self.active = False
                    clear_driver_rules()
                    self._pushed_sig = None
                self._events.put(("active", False))
                self._events.put(("status", "已停止，流量恢复正常（规则已保留）"))
                self._events.put(("refresh_apps",))
            except Exception as e:
                self._log_error("stop_rules", e)
                self._events.put(("status", f"停止失败: {e}"))
        threading.Thread(target=work, daemon=True).start()

    # ---------- 刷新 ----------
    def refresh_all(self) -> None:
        for name, fn in (("sys", self.refresh_sys), ("nics", self.refresh_nics),
                         ("apps", self.refresh_apps), ("monitor", self.refresh_monitor)):
            try:
                fn()
            except Exception as e:
                self._log_error("refresh_all." + name, e)
        # 启动每秒定时器：实时监控、状态刷新与 fail-closed cutoff 同步都靠它驱动。
        self._schedule()

    def refresh_sys(self, force: bool = False) -> None:
        # 慢查询（bcdedit + sc）15 秒一次；驱动计数器每秒刷新
        now = time.time()
        if force or not self._sys_slow or now - self._sys_slow_ts >= 15:
            self._sys_slow = self._probe_sys()
            self._sys_slow_ts = now
        self.lbl_sys.config(text=self._sys_slow + self._probe_driver())

    def _probe_sys(self) -> str:
        ts = "unknown"
        try:
            _, out = run_cmd(["bcdedit", "/enum", "{current}"], timeout=15)
            for line in out.splitlines():
                if "testsigning" in line.lower():
                    ts = line.split()[-1]
                    break
        except Exception:
            pass
        bfe = service_state("BFE")
        drv = service_state(DRIVER_SVC)
        ag = service_state(AGENT_SVC)
        return f"管理员 是 | TestSigning {ts} | BFE {bfe} | 驱动 {drv} | 代理 {ag}"

    def _probe_driver(self) -> str:
        """驱动计数器：改写/阻断数，用来直观确认规则真的生效。"""
        try:
            h = rulectl.open_device()
            try:
                s = rulectl.ioctl(h, rulectl.IOCTL_NETPICKER_GET_STATUS, rulectl.Status())
            finally:
                rulectl.CloseHandle(h)
            return f" | 规则 {s.rulesLoaded} | 改写 {s.packetsRewritten} | 阻断 {s.packetsBlocked}"
        except Exception:
            return ""

    def refresh_nics(self) -> None:
        selected = self.selected_ip.get().strip()
        for i in self.nic_tree.get_children():
            self.nic_tree.delete(i)
        try:
            self.adapters = enumerate_adapters()
        except Exception as e:
            self.adapters = []
            self.set_status(f"枚举网卡失败: {e}")
            return
        first_up = None
        for a in self.adapters:
            iid = self.nic_tree.insert("", "end", values=(a.name, a.ip, "", a.status))
            if a.ip == selected:
                self.nic_tree.selection_set(iid)
            if first_up is None and a.is_up and a.kind in ("wired", "usb"):
                first_up = a.ip
        if not self.nic_tree.selection() and self.adapters:
            self.selected_ip.set(first_up or self.adapters[0].ip)

    def refresh_apps(self) -> None:
        for i in self.app_tree.get_children():
            self.app_tree.delete(i)
        rules = load_rules()
        only = self.only_current_nic.get()
        cur_ip = self.selected_ip.get().strip()
        for r in rules:
            target = str(r.get("target") or r.get("ipv4") or "")
            if only and cur_ip and target != cur_ip:
                continue
            if not self.active:
                state = "待启动"
            elif r.get("cutoff"):
                state = "⛔ 已阻断(网卡不可用)"
            elif r.get("cutoff_v4") or r.get("cutoff_v6"):
                fams = "/".join(x for x, k in (("IPv4", "cutoff_v4"), ("IPv6", "cutoff_v6")) if r.get(k))
                state = f"⛔ 部分阻断({fams})"
            else:
                state = "生效"
            mode = "严格" if str(r.get("mode", "compat")).lower() == "strict" else "兼容"
            self.app_tree.insert("", "end", values=(r.get("app", ""), target, r.get("proto", ""), mode, state))

    def refresh_monitor(self) -> None:
        """启动一次后台采样；结果通过队列回传 UI 线程（不在子线程碰 Tk）。"""
        if psutil is None:
            return
        now = time.time()
        if self._busy and now - self._busy_ts < 6:
            return  # 上一次采样还没回来，别叠加
        self._busy = True
        self._busy_ts = now
        self.refresh_nic_traffic()
        rules = load_rules()
        names = [r.get("app", "") for r in rules if r.get("app")]
        cur = self.app_path.get().strip().strip('"')
        if cur:
            names.append(cur)
        chart_app = self._chart_app(rules)

        def worker():
            rows, err = [], None
            samples, key = {}, ""
            try:
                rows = get_connections_snapshot(names)
            except Exception as e:
                err = str(e)
            try:
                if chart_app:
                    base = os.path.basename(str(chart_app)).lower()
                    key = base[:-4] if base.endswith(".exe") else base
                    app_rows = [x for x in rows
                                if x["name"].lower() == key
                                or os.path.basename(str(x.get("path", ""))).lower() == base]
                    samples = self._sample_app_bytes(app_rows)
            except Exception:
                samples = {}
            self._queue.put((rows, err, samples, key, chart_app))

        threading.Thread(target=worker, daemon=True).start()

    def _drain_monitor(self) -> None:
        """UI 线程取出后台采样结果并渲染（只保留最新一份）。"""
        item = None
        try:
            while True:
                item = self._queue.get_nowait()
        except queue.Empty:
            pass
        if item is None:
            # 看门狗：采样线程异常卡住时解锁，避免监控永久冻结
            if self._busy and time.time() - self._busy_ts > 8:
                self._busy = False
            return
        self._busy = False
        rows, err, samples, key, chart_app = item
        self._render(rows, err, samples, key, chart_app)

    def _chart_app(self, rules) -> str:
        sel = self.app_tree.selection()
        if sel:
            vals = self.app_tree.item(sel[0], "values")
            if vals:
                return str(vals[0])
        if rules:
            return str(rules[0].get("app", ""))
        return ""

    def _render(self, rows: list[dict], err: str | None,
                samples: dict | None = None, chart_key: str = "",
                chart_app: str = "") -> None:
        self._busy = False
        if err:
            self.set_status(f"连接采样失败: {err}")
        rules = load_rules()
        # 连接表
        for i in self.conn_tree.get_children():
            self.conn_tree.delete(i)
        rule_map = {}
        for r in rules:
            base = os.path.basename(str(r.get("app", ""))).lower()
            if base.endswith(".exe"):
                base = base[:-4]
            rule_map.setdefault(base, []).append(r)
        for x in rows[:200]:
            matched = rule_map.get(x["name"].lower(), [])
            if matched:
                targets = ",".join(str(r.get("target") or r.get("ipv4") or r.get("ipv6") or "") for r in matched)
                target_set = set()
                for r in matched:
                    target_set.update(rule_targets(r))
                if x["state"] == "Established":
                    if x["local_ip"] in target_set:
                        match = f"✅ 走目标 {x['local_ip']}"
                    elif x["local_ip"].startswith("127.") or x["local_ip"] in ("::1", "::"):
                        match = "本机回环"
                    else:
                        match = f"⚠️ 当前 {x['local_ip']}，应为 {targets}（重启程序）"
                else:
                    match = f"规则({targets})"
            else:
                match = ""
            self.conn_tree.insert("", "end", values=(x["name"], x["local"], x["remote"], x["state"], match))
        self._update_app_status(rules, rows)
        self._update_app_chart(rules, rows, samples or {}, chart_key, chart_app)

    def _update_app_status(self, rules, rows) -> None:
        # 把实时连接结果写回“已绑定的应用”状态列
        by_base = {}
        for x in rows:
            by_base.setdefault(x["name"].lower(), []).append(x)
        rule_by_base = {}
        for r in rules or []:
            b = os.path.basename(str(r.get("app", ""))).lower()
            if b.endswith(".exe"):
                b = b[:-4]
            rule_by_base[b] = r
        for iid in self.app_tree.get_children():
            vals = list(self.app_tree.item(iid, "values"))
            if len(vals) < 5:
                continue
            app = str(vals[0])
            target = str(vals[1])
            base = os.path.basename(app).lower()
            if base.endswith(".exe"):
                base = base[:-4]
            rule = rule_by_base.get(base) or {}
            conns = by_base.get(base, [])
            target_set = set(rule_targets(rule)) if rule else {target}
            if not self.active:
                state = "待启动"
            elif rule.get("cutoff"):
                state = "⛔ 已阻断(网卡不可用)"
            elif rule.get("cutoff_v4") or rule.get("cutoff_v6"):
                fams = "/".join(x for x, k in (("IPv4", "cutoff_v4"), ("IPv6", "cutoff_v6")) if rule.get(k))
                state = f"⛔ 部分阻断({fams})"
            elif not conns:
                state = "— 无连接"
            else:
                est = [c for c in conns if c["state"] == "Established"]
                on_target = [c for c in est if c["local_ip"] in target_set]
                off_target = [c for c in est if c["local_ip"] not in target_set and not c["local_ip"].startswith("127.") and c["local_ip"] not in ("::1", "::")]
                if on_target and not off_target:
                    state = "✅ 已走目标"
                elif off_target:
                    state = "⚠️ 旧连接"
                else:
                    state = "…"
            vals[4] = state
            self.app_tree.item(iid, values=tuple(vals))

    def refresh_nic_traffic(self) -> None:
        if psutil is None:
            self.lbl_traffic.config(text="流量监控不可用：缺少 psutil")
            return
        ip = self.selected_ip.get().strip()
        a = next((x for x in self.adapters if x.ip == ip), None)
        if a is None:
            self.lbl_traffic.config(text="请选择一个网卡以查看实时流量")
            return
        try:
            counters = psutil.net_io_counters(pernic=True)
            io = counters.get(a.name)
            if io is None:
                for k, v in counters.items():
                    if k.lower() == a.name.lower():
                        io = v
                        break
        except Exception as e:
            self.lbl_traffic.config(text=f"读取网卡流量失败: {e}")
            return
        if io is None:
            self.lbl_traffic.config(text=f"未找到网卡计数器: {a.name}")
            return
        now = time.time()
        up = down = 0.0
        if self._last_nic_io and self._last_nic_io.get("key") == a.name and self._last_nic_ts:
            dt = max(0.001, now - self._last_nic_ts)
            up = max(0.0, (io.bytes_sent - self._last_nic_io["sent"]) / dt)
            down = max(0.0, (io.bytes_recv - self._last_nic_io["recv"]) / dt)
        self._last_nic_io = {"key": a.name, "sent": io.bytes_sent, "recv": io.bytes_recv}
        self._last_nic_ts = now
        hist = self._nic_hist.setdefault(a.name, {"up": deque(maxlen=60), "down": deque(maxlen=60)})
        hist["up"].append(up)
        hist["down"].append(down)
        self._draw(self.nic_canvas, list(hist["up"]), list(hist["down"]))
        self.lbl_traffic.config(
            text=f"网卡[{a.name} {a.ip}] ↑ {fmt_rate(up)}  ↓ {fmt_rate(down)}  累计 {fmt_bytes(io.bytes_sent + io.bytes_recv)}"
        )
        # 更新网卡行实时速率
        for iid in self.nic_tree.get_children():
            vals = self.nic_tree.item(iid, "values")
            if len(vals) >= 2 and vals[1] == a.ip:
                self.nic_tree.item(iid, values=(vals[0], vals[1], f"↑{fmt_rate(up)}", vals[3]))
                break

    def _update_app_chart(self, rules, rows, samples: dict, chart_key: str,
                          chart_app: str) -> None:
        rules = rules or []
        if not rules:
            self._draw(self.app_canvas, [0, 0], [0, 0])
            return
        app = chart_app or self._chart_app(rules)
        if not app:
            return
        base = os.path.basename(str(app)).lower()
        base_name = chart_key or (base[:-4] if base.endswith(".exe") else base)
        now = time.time()
        up = down = 0.0
        if samples:
            sent = sum(v[0] for v in samples.values())
            recv = sum(v[1] for v in samples.values())
            prev = self._app_bytes.get(base_name)
            if prev:
                dt = max(0.001, now - prev.get("ts", now))
                up = max(0.0, (sent - prev.get("sent", sent)) / dt)
                down = max(0.0, (recv - prev.get("recv", recv)) / dt)
            self._app_bytes[base_name] = {"sent": sent, "recv": recv, "ts": now}
        hist = self._app_hist.setdefault(base_name, {"up": deque(maxlen=60), "down": deque(maxlen=60)})
        hist["up"].append(up)
        hist["down"].append(down)
        self._draw(self.app_canvas, list(hist["up"]), list(hist["down"]))

    def _sample_app_bytes(self, rows: list[dict]) -> dict[int, tuple[int, int]]:
        if estats_mod is None:
            return {}
        out = {}
        by_pid = {}
        for r in rows:
            by_pid.setdefault(int(r["pid"]), []).append(r)
        for pid, conns in by_pid.items():
            sent = recv = 0
            ok = False
            for c in conns[:40]:
                try:
                    lip, lport = c["local"].rsplit(":", 1)
                    rip, rport = c["remote"].rsplit(":", 1)
                    if ":" in lip or ":" in rip:
                        continue
                    estats_mod.enable_data_collection((lip, int(lport)), (rip, int(rport)))
                    rc, b_out, b_in = estats_mod.read_data_bytes((lip, int(lport)), (rip, int(rport)))
                    if rc == 0 and b_out >= 0 and b_in >= 0:
                        sent += int(b_out)
                        recv += int(b_in)
                        ok = True
                except Exception:
                    continue
            if ok:
                out[pid] = (sent, recv)
        return out

    def _draw(self, canvas: tk.Canvas, up: list[float], down: list[float]) -> None:
        canvas.delete("all")
        w = max(100, int(canvas.winfo_width() or 300))
        h = max(60, int(canvas.winfo_height() or 120))
        pl, pr, pt, pb = 44, 8, 8, 16
        iw, ih = max(10, w - pl - pr), max(10, h - pt - pb)
        for i in range(4):
            y = pt + ih * i / 3
            canvas.create_line(pl, y, w - pr, y, fill="#223042")
        canvas.create_line(pl, pt, pl, h - pb, fill="#3a4b5f")
        canvas.create_line(pl, h - pb, w - pr, h - pb, fill="#3a4b5f")
        maxv = max([1.0, *up, *down])
        maxv *= 1.2
        for i, v in enumerate([maxv, maxv / 2, 0]):
            y = pt + ih * i / 2
            canvas.create_text(2, y, anchor="nw", fill="#9fb3c8", text=fmt_rate(v), font=("Segoe UI", 7))
        def plot(vals, color):
            if len(vals) < 2:
                return
            pts = []
            for i, v in enumerate(vals[-60:]):
                x = pl + iw * i / max(1, len(vals[-60:]) - 1)
                y = pt + ih - (min(v, maxv) / maxv) * ih
                pts.extend([x, y])
            if len(pts) >= 4:
                canvas.create_line(*pts, fill=color, width=2, smooth=True)
        plot(down, "#4cc2ff")
        plot(up, "#ff7b72")
        canvas.create_text(w - pr - 4, pt + 2, anchor="ne", fill="#4cc2ff", text="↓", font=("Segoe UI", 9, "bold"))
        canvas.create_text(w - pr - 22, pt + 2, anchor="ne", fill="#ff7b72", text="↑", font=("Segoe UI", 9, "bold"))

    # ---------- 事件 ----------
    def _schedule(self) -> None:
        if self._after_id:
            try:
                self.after_cancel(self._after_id)
            except Exception:
                pass
        self._after_id = None
        if self._auto.get():
            self._after_id = self.after(1000, self._tick)

    def _tick(self) -> None:
        """UI 采样/图表刷新（受“实时监控”开关控制）；规则同步由后台看门狗负责。"""
        self._after_id = None
        try:
            for name, fn in (("drain", self._drain_monitor),
                             ("sys", self.refresh_sys),
                             ("monitor", self.refresh_monitor)):
                try:
                    fn()
                except Exception as e:
                    self._log_error("tick." + name, e)
        finally:
            if self._auto.get():
                self._after_id = self.after(1000, self._tick)

    # ---------- 独立后台看门狗（网卡断开 fail-closed） ----------
    def _watchdog_error(self, msg: str) -> None:
        now = time.time()
        if msg != self._watchdog_last_err or now - self._watchdog_last_err_ts >= 30:
            self._log_error("watchdog", RuntimeError(msg))
            self._watchdog_last_err = msg
            self._watchdog_last_err_ts = now
            self._events.put(("status", f"网卡监控/规则同步失败: {msg}"))

    def _watchdog_loop(self) -> None:
        """~180ms 周期探测网卡与目标地址，不依赖 Tk mainloop 的监控开关。

        网卡掉线/禁用/重连/IP 变化时立刻刷新 cutoff 并重推规则；驱动出站层守卫
        在规则到达前的零窗口内也会丢弃已建立流量的泄漏包。"""
        while not self._wd_stop.is_set():
            try:
                if self.active and not self._exiting:
                    self._watchdog_tick()
            except Exception as e:
                self._watchdog_error(f"{type(e).__name__}: {e}")
            self._wd_wake.wait(WATCHDOG_INTERVAL)
            self._wd_wake.clear()

    def _watchdog_tick(self) -> None:
        snap = adapters_mod.snapshot_interfaces()
        if not snap:
            return
        pushed = False
        changed = False
        count = 0
        with self._ops_lock:
            if not self.active or self._exiting:
                return
            rules = rulectl._load_state()
            if not rules:
                return
            changed = apply_cutoff(rules, snap)
            sig = rulectl.rules_signature(rules)
            if changed:
                rulectl._save_state(rules)
            if sig != self._pushed_sig:
                rulectl._push_rules(rules)
                self._pushed_sig = sig
                pushed = True
                count = len(rules)
        if not pushed:
            return
        if self._watchdog_last_err:
            self._watchdog_last_err = ""
            self._events.put(("status", f"驱动规则已恢复同步（{count} 条）"))
        if changed:
            self._events.put(("refresh_apps",))
            self._events.put(("status", f"检测到网卡状态变化，已自动更新 {count} 条规则"))

    def on_nic_select(self, _e=None) -> None:
        sel = self.nic_tree.selection()
        if not sel:
            return
        vals = self.nic_tree.item(sel[0], "values")
        if len(vals) >= 2:
            self.selected_ip.set(vals[1])
        self.refresh_nic_traffic()

    def browse_app(self) -> None:
        p = filedialog.askopenfilename(title="选择应用", filetypes=[("程序", "*.exe"), ("快捷方式", "*.lnk"), ("所有文件", "*.*")])
        if p:
            self.app_path.set(p)

    def on_drop_app(self, event) -> None:
        paths = parse_dnd_files(getattr(event, "data", "") or "")
        if paths:
            self.app_path.set(paths[0])

    def on_drop_apps(self, event) -> None:
        paths = parse_dnd_files(getattr(event, "data", "") or "")
        if not paths:
            return
        self._add_paths(paths)

    def on_drop_on_nic(self, event) -> None:
        row = self.nic_tree.identify_row(event.y)
        if row:
            self.nic_tree.selection_set(row)
            vals = self.nic_tree.item(row, "values")
            if len(vals) >= 2:
                self.selected_ip.set(vals[1])
        self.on_drop_apps(event)

    def add_app(self) -> None:
        p = self.app_path.get().strip().strip('"')
        if not p:
            self.browse_app()
            p = self.app_path.get().strip().strip('"')
        if p:
            self._add_paths([p])

    def _add_paths(self, paths: list[str]) -> None:
        ip = self.selected_ip.get().strip()
        if not ip:
            messagebox.showwarning(APP_TITLE, "请先在左侧选择一个网卡。")
            return
        paths = [normalize_app_path(p) for p in paths if p.strip()]
        if not paths:
            return
        # 选中的网卡如果同时有全局 IPv6，则规则双栈下发；没有则只下发 IPv4，
        # 另一族由驱动 fail-closed 阻断（避免应用从默认网卡泄漏）。
        adapter = next((x for x in self.adapters if x.ip == ip), None)
        v6 = (adapter.ipv6 if adapter is not None else "") or ""
        luid = int(adapter.luid) if adapter is not None else 0
        nic_name = adapter.name if adapter is not None else ""
        if not luid or not nic_name:
            try:
                ent = (adapters_mod.snapshot_interfaces() or {}).get("addr", {}).get(ip)
                if ent:
                    luid = luid or int(ent.get("luid") or 0)
                    nic_name = nic_name or str(ent.get("name") or "")
            except Exception:
                pass
        def work():
            try:
                with self._ops_lock:
                    if self._exiting:
                        return
                    rules = load_rules()
                    for p in paths:
                        rule = rulectl._normalize_rule(p, ip, "both", "strict")
                        if v6:
                            rule["ipv6"] = v6
                        if luid:
                            rule["ifLuid"] = int(luid)
                        if nic_name:
                            rule["ifaceName"] = nic_name
                        rules = [r for r in rules if r.get("app", "").lower() != p.lower()]
                        rules.append(rule)
                    apply_cutoff(rules)
                    rulectl._save_state(rules)
                    # 添加即生效：自动推入驱动
                    rulectl._push_rules(rules)
                    self._pushed_sig = rulectl.rules_signature(rules)
                    self.active = True
                    n = len(rules)
                name = os.path.basename(paths[0])
                self._events.put(("active", True))
                self._events.put(("status", f"已添加 {name} -> {ip}，已生效"))
                self._events.put(("refresh_apps",))
                self._events.put(("clear_app_path",))
            except Exception as e:
                self._log_error("add_paths", e)
                self._events.put(("status", f"添加失败: {e}"))
        threading.Thread(target=work, daemon=True).start()

    def remove_app(self) -> None:
        sel = self.app_tree.selection()
        if not sel:
            return
        app = self.app_tree.item(sel[0], "values")[0]
        if not messagebox.askyesno(APP_TITLE, f"删除绑定的应用？\n{app}"):
            return
        def work():
            try:
                with self._ops_lock:
                    if self._exiting:
                        return
                    rules = [r for r in load_rules() if str(r.get("app", "")).lower() != str(app).lower()]
                    rulectl._save_state(rules)
                    rulectl._push_rules(rules)
                    self._pushed_sig = rulectl.rules_signature(rules)
                self._events.put(("status", f"已删除: {app}"))
                self._events.put(("refresh_apps",))
            except Exception as e:
                self._log_error("remove_app", e)
                self._events.put(("status", f"删除失败: {e}"))
        threading.Thread(target=work, daemon=True).start()

    def toggle_mode(self) -> None:
        """切换选中应用的规则模式：严格（强制改写显式绑定）<-> 兼容。"""
        sel = self.app_tree.selection()
        if not sel:
            messagebox.showinfo(APP_TITLE, "请先在应用列表中选中一条规则。")
            return
        app = self.app_tree.item(sel[0], "values")[0]

        def work():
            try:
                with self._ops_lock:
                    if self._exiting:
                        return
                    rules = load_rules()
                    new_mode = None
                    for r in rules:
                        if str(r.get("app", "")).lower() == str(app).lower():
                            cur = str(r.get("mode", "compat")).lower()
                            new_mode = "compat" if cur == "strict" else "strict"
                            r["mode"] = new_mode
                            break
                    if new_mode is None:
                        return
                    apply_cutoff(rules)
                    rulectl._save_state(rules)
                    rulectl._push_rules(rules)
                    self._pushed_sig = rulectl.rules_signature(rules)
                    self.active = True
                label = "严格" if new_mode == "strict" else "兼容"
                self._events.put(("status", f"已切换规则模式: {os.path.basename(str(app))} -> {label}（老连接需重启应用）"))
                self._events.put(("refresh_apps",))
            except Exception as e:
                self._log_error("toggle_mode", e)
                self._events.put(("status", f"切换模式失败: {e}"))

        threading.Thread(target=work, daemon=True).start()

    # ---------- 退出 / 托盘 ----------
    def _hide_to_tray(self) -> None:
        if not self._tray_ok:
            self.exit_app(confirm=False)
            return
        try:
            self.withdraw()
        except Exception:
            self.exit_app(confirm=False)
            return
        if not self._tray_hint_shown:
            self._tray_hint_shown = True
            self.set_status("已最小化到系统托盘，规则继续生效；右键托盘图标可退出并释放规则")

    def on_close(self) -> None:
        """点窗口 X：启用“关闭到托盘”时隐藏并保持规则；否则视为退出并释放。"""
        if self._exiting:
            return
        if self.tray_var.get() and self._tray_ok:
            self._hide_to_tray()
        else:
            self.exit_app(confirm=False)

    def exit_app(self, confirm: bool = False) -> None:
        if self._exiting:
            return
        if confirm and self.active:
            if not messagebox.askyesno(APP_TITLE, "退出将释放所有已下发的规则，绑定应用会恢复正常出口。\n确定退出？"):
                return
        self._exiting = True
        self.active = False
        self._wd_stop.set()
        self._wd_wake.set()
        try:
            with self._ops_lock:
                clear_driver_rules()
        except Exception:
            pass
        if self._poll_after_id:
            try:
                self.after_cancel(self._poll_after_id)
            except Exception:
                pass
            self._poll_after_id = None
        if self._tray is not None:
            try:
                self._tray.stop()
            except Exception:
                pass
            self._tray = None
            self._tray_ok = False
        try:
            self.destroy()
        except Exception:
            pass


def main() -> int:
    try:
        app = App()
        app.mainloop()
        return 0
    except Exception as e:
        try:
            messagebox.showerror(APP_TITLE + " 启动失败", str(e))
        except Exception:
            pass
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
