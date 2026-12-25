# -*- coding: utf-8 -*-
"""NetPicker shared backend helpers.

This module is UI-toolkit independent.  The Qt Quick front-end
(``netpicker_main.py`` + ``netpicker_qt.py`` + ``qml/``) imports it; the
legacy Tkinter GUI has been retired (kept in git history only).
"""
from __future__ import annotations

import ast
import ctypes
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path

import netpicker_i18n as i18n

try:
    import psutil
except Exception:  # pragma: no cover - diagnostics path
    psutil = None

HERE = os.path.dirname(os.path.abspath(getattr(sys, "_MEIPASS", os.path.abspath(__file__))))
SRC_DIR = os.path.dirname(os.path.abspath(__file__))
for _p in (SRC_DIR, HERE, os.path.join(SRC_DIR, "tools", "rulectl")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from adapters import enumerate_adapters  # type: ignore
import adapters as adapters_mod  # type: ignore
import rulectl  # type: ignore

try:
    from monitor import estats as estats_mod  # type: ignore
except Exception:
    estats_mod = None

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
BLOCKED_PATH = os.path.join(rulectl.STATE_DIR, "blocked_apps.json")
TRAFFIC_PATH = os.path.join(rulectl.STATE_DIR, "traffic_stats.json")
WATCHDOG_INTERVAL = 0.18
MAX_RULES = int(getattr(rulectl, "MAX_RULES", 512))


# ---------------------------------------------------------------------------
# process / path helpers
# ---------------------------------------------------------------------------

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
        script = os.path.abspath(sys.argv[0])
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
        raise FileNotFoundError(i18n.tr("找不到 wfp_setup.exe"))
    return p


def driver_sys_path() -> str:
    p = find_file(os.path.join("build", "poc0", "NetPickerWfp.sys"), "NetPickerWfp.sys")
    if not p:
        raise FileNotFoundError(i18n.tr("找不到 NetPickerWfp.sys"))
    return p


def icon_path() -> str | None:
    return find_file(os.path.join("assets", "FBI.ico"), "FBI.ico")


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
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --minimized'
    exe = sys.executable
    pyw = os.path.join(os.path.dirname(exe), "pythonw.exe")
    if os.path.exists(pyw):
        exe = pyw
    script = os.path.abspath(sys.argv[0])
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


def fmt_rate(bps: float) -> str:
    bps = float(max(0.0, bps))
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


# ---------------------------------------------------------------------------
# split-routing rules (unchanged on-disk format)
# ---------------------------------------------------------------------------

def _repair_app_value(app: str) -> str:
    """Normalize saved/entered app paths and repair legacy values."""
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


def normalize_app_path(p: str) -> str:
    return _repair_app_value(p)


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
    if len(rules) > MAX_RULES:
        raise ValueError(i18n.tr(
            "规则数量 {n} 超过驱动上限 {max}，请移除部分应用",
            n=len(rules), max=MAX_RULES))
    rulectl._push_rules(rules)


def clear_driver_rules() -> None:
    """Clear kernel rules and the registry replay blob (keeps JSON files)."""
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


def current_addresses() -> dict:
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
    v4 = str(rule.get("ipv4") or "").strip().split("%", 1)[0]
    v6 = str(rule.get("ipv6") or "").strip().split("%", 1)[0]
    tgt = str(rule.get("target") or "").strip().split("%", 1)[0]
    if not v4 and tgt and ":" not in tgt:
        v4 = tgt
    if not v6 and tgt and ":" in tgt:
        v6 = tgt
    return v4, v6


def rule_targets(rule: dict) -> list[str]:
    out = []
    for v in rule_family_targets(rule):
        if v and v not in out:
            out.append(v)
    return out


def _resolve_rule_iface(rule: dict, snap: dict):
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
    """Refresh per-family availability and fail-closed cutoff flags."""
    if snap is None:
        snap = adapters_mod.snapshot_interfaces()
    if not snap:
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


# ---------------------------------------------------------------------------
# blocked-app list (separate from split-routing rules)
# ---------------------------------------------------------------------------

def _norm_key(path: str) -> str:
    return os.path.normcase(str(path or "").replace("/", "\\")).strip()


def load_blocked() -> list[dict]:
    with rulectl.state_lock():
        try:
            with open(BLOCKED_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return []
    raw = data.get("apps", []) if isinstance(data, dict) else data
    out: list[dict] = []
    seen: set[str] = set()
    if not isinstance(raw, list):
        return out
    for item in raw:
        if isinstance(item, str):
            app, name = item, ""
        elif isinstance(item, dict):
            app = str(item.get("app") or "")
            name = str(item.get("name") or "")
        else:
            continue
        app = _repair_app_value(app)
        key = _norm_key(app)
        if not key or key in seen:
            continue
        seen.add(key)
        entry = {"app": app, "name": name or Path(app).stem}
        if isinstance(item, dict):
            if item.get("related"):
                entry["related"] = True
            group = str(item.get("group") or "")
            if group:
                entry["group"] = group
        out.append(entry)
    out.sort(key=lambda x: (x.get("name") or "").lower())
    return out


def save_blocked(entries: list[dict]) -> None:
    with rulectl.state_lock():
        os.makedirs(rulectl.STATE_DIR, exist_ok=True)
        tmp = BLOCKED_PATH + ".tmp"
        clean = []
        seen = set()
        for e in entries:
            app = _repair_app_value(str(e.get("app") or ""))
            key = _norm_key(app)
            if not key or key in seen:
                continue
            seen.add(key)
            item = {"app": app, "name": str(e.get("name") or Path(app).stem)}
            if e.get("related"):
                item["related"] = True
            group = str(e.get("group") or "")
            if group:
                item["group"] = group
            clean.append(item)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "apps": clean}, f, ensure_ascii=False, indent=2)
        os.replace(tmp, BLOCKED_PATH)


def load_traffic_stats() -> dict:
    """Cumulative per-NIC byte counters (keyed by interface alias)."""
    with rulectl.state_lock():
        try:
            with open(TRAFFIC_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return {"nics": {}}
    raw = data.get("nics", {}) if isinstance(data, dict) else {}
    nics: dict[str, dict] = {}
    if isinstance(raw, dict):
        for name, v in raw.items():
            if not isinstance(v, dict):
                continue
            try:
                up = max(0, int(v.get("up", 0) or 0))
                down = max(0, int(v.get("down", 0) or 0))
            except (TypeError, ValueError):
                continue
            if up or down:
                nics[str(name)] = {"up": up, "down": down}
    return {"nics": nics}


def save_traffic_stats(stats: dict) -> None:
    raw = stats.get("nics", {}) if isinstance(stats, dict) else {}
    clean: dict[str, dict] = {}
    if isinstance(raw, dict):
        for name, v in raw.items():
            if not isinstance(v, dict):
                continue
            try:
                up = max(0, int(v.get("up", 0) or 0))
                down = max(0, int(v.get("down", 0) or 0))
            except (TypeError, ValueError):
                continue
            if up or down:
                clean[str(name)] = {"up": up, "down": down}
    with rulectl.state_lock():
        os.makedirs(rulectl.STATE_DIR, exist_ok=True)
        tmp = TRAFFIC_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "nics": clean}, f, ensure_ascii=False, indent=2)
        os.replace(tmp, TRAFFIC_PATH)


def make_block_rule(app: str) -> dict:
    """A zero-target rule: blocks new flows in both families and, on push,
    the driver aborts already-tracked flows for the same app."""
    return {
        "app": str(app), "target": "", "iface": None, "ipv4": None, "ipv6": None,
        "proto": "both", "mode": "strict", "enabled": 1,
        "cutoff": 0, "cutoff_v4": 0, "cutoff_v6": 0, "blocked": True,
    }


def merge_rules(split_rules: list[dict], blocked_entries: list[dict]) -> list[dict]:
    blocked_keys = {_norm_key(e.get("app", "")) for e in blocked_entries if e.get("app")}
    out = [dict(r) for r in split_rules if _norm_key(r.get("app", "")) not in blocked_keys]
    seen = {_norm_key(r.get("app", "")) for r in out}
    for e in blocked_entries:
        app = str(e.get("app") or "")
        key = _norm_key(app)
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(make_block_rule(app))
    return out


def is_blocked_path(path: str, blocked_entries: list[dict] | None = None) -> bool:
    if blocked_entries is None:
        blocked_entries = load_blocked()
    key = _norm_key(path)
    return any(_norm_key(e.get("app", "")) == key for e in blocked_entries)


# ---------------------------------------------------------------------------
# related helper executables ("应用族"): bundling helpers when blocking an app
# ---------------------------------------------------------------------------
# Many apps are thin shells: the visible window is one process, while network
# work (WinGet updates, package engines, elevators, self-updaters, crash
# reporters) is done by sibling executables.  Blocking only the shell leaves
# the helpers online, so the UI adds them to the same block group.

RELATED_MAX_DEPTH_DIRS = 4096

_RELATED_LOCALE_RE = re.compile(r"^[a-z]{2,3}(-[A-Za-z0-9]{2,10})+$")
_RELATED_SKIP_DIRS = {
    "node_modules", ".git", "__pycache__", "cache", "caches", "logs",
    "locales", "locale", "temp", "tmp", "crashpad", "microsoft.ui.xaml",
    "runtimes",
}
# Installers/uninstallers/redistributables are never long-lived network workers.
# Shared helper names (msedgewebview2.exe, aria2c.exe, pwsh.exe, python.exe,
# conhost.exe, ...) are deliberately NOT excluded any more: rules match the
# complete normalized application path in the kernel, so the same file name in
# another product directory can no longer collide.
_RELATED_SKIP_PREFIXES = (
    "unins", "uninstall", "unwise", "vcredist", "vc_redist", "dotnetfx",
    "dxsetup", "dxwebsetup", "oalinst", "netpicker",
)


def _norm_real(path: str) -> str:
    try:
        return os.path.normcase(os.path.realpath(path))
    except OSError:
        return os.path.normcase(os.path.abspath(path))


def _related_dir_is_shared(exe_dir: str) -> bool:
    """True for folders where unrelated programs live side by side."""
    nd = _norm_real(exe_dir)
    _drive, tail = os.path.splitdrive(nd)
    if tail in ("\\", "/", ""):
        return True
    exact: set[str] = set()
    for env in ("ProgramFiles", "ProgramFiles(x86)", "ProgramData",
                "APPDATA", "LOCALAPPDATA", "TEMP", "TMP"):
        val = os.environ.get(env)
        if val:
            exact.add(_norm_real(val))
    home = os.path.expanduser("~")
    for sub in ("", "Desktop", "Downloads", "Documents"):
        exact.add(_norm_real(os.path.join(home, sub)))
    if nd in exact:
        return True
    sysroot = _norm_real(os.environ.get("SystemRoot", r"C:\Windows"))
    return nd == sysroot or nd.startswith(sysroot + os.sep)


def _is_windows_system_path(path: str) -> bool:
    """True for files under %SystemRoot% (OS-owned shared binaries)."""
    if not path:
        return False
    sysroot = _norm_real(os.environ.get("SystemRoot", r"C:\Windows"))
    key = _norm_key(path)
    return key == sysroot or key.startswith(sysroot + os.sep)


def _app_path_fits(path: str) -> bool:
    """Rules are stored in a fixed 520-char WCHAR buffer (519 + NUL)."""
    return 0 < len(str(path or "")) < getattr(rulectl, "NETPICKER_MAX_PATH_CHARS", 520)


def _related_install_root(app_path: str) -> str | None:
    """Best-effort product root for an exe (the app dir, or one/two levels up
    when the parent folder is clearly named after the same product)."""
    exe_dir = os.path.dirname(app_path)
    if not exe_dir or not os.path.isdir(exe_dir) or _related_dir_is_shared(exe_dir):
        return None
    brand = re.split(r"[._\-\s]+", os.path.splitext(os.path.basename(app_path))[0].lower())[0]
    root = exe_dir
    if len(brand) >= 3:
        cur = exe_dir
        for _ in range(2):
            parent = os.path.dirname(cur)
            if not parent or parent == cur or _related_dir_is_shared(parent):
                break
            try:
                pnames = [e.name.lower() for e in os.scandir(parent)
                          if e.is_file(follow_symlinks=False) and e.name.lower().endswith(".exe")]
            except OSError:
                break
            if len(pnames) > 30:
                break
            hit = (brand in os.path.basename(parent).lower()
                   or any(n.startswith(brand) for n in pnames))
            if not hit:
                break
            root = parent
            cur = parent
    return root


def find_related_executables(app_path: str, limit: int | None = None) -> list[str]:
    """Find executables shipped with the same product as app_path.

    Scans the app directory, its product install root (including root-level
    service exes) and the whole product tree, skipping only uninstallers,
    installers, redistributables, locales/caches and dependency/runtime dirs.
    There is no helper-count cap by default: callers bound the result by the
    remaining shared driver rule budget.  Deduplication is by full path, not by
    file name, because kernel rules match the complete normalized path.
    """
    limit_n: int | None = None
    if limit is not None:
        try:
            limit_n = int(limit)
        except (TypeError, ValueError):
            limit_n = None
        if limit_n is not None and limit_n <= 0:
            return []
    if not app_path:
        return []
    app = os.path.abspath(str(app_path))
    exe_dir = os.path.dirname(app)
    if not exe_dir or not os.path.isfile(app):
        return []
    root = _related_install_root(app)
    if not root:
        return []

    app_key = _norm_key(app)
    same_norm = _norm_real(exe_dir)
    cands: list[tuple[int, int, str, str]] = []

    def add_dir(folder: str, depth: int) -> None:
        try:
            entries = list(os.scandir(folder))
        except OSError:
            return
        same_dir = _norm_real(folder) == same_norm
        for ent in entries:
            try:
                if not ent.is_file(follow_symlinks=False):
                    continue
            except OSError:
                continue
            low = ent.name.lower()
            if not low.endswith(".exe"):
                continue
            if (ent.path == app or _norm_key(ent.path) == app_key
                    or not _app_path_fits(ent.path)
                    or low.startswith(_RELATED_SKIP_PREFIXES)
                    or low.endswith("setup.exe") or low.endswith("_installer.exe")
                    or low.endswith("-installer.exe") or "redist" in low):
                continue
            cands.append((0 if same_dir else 1, depth, low, ent.path))

    add_dir(exe_dir, 0)
    if _norm_real(root) != same_norm:
        add_dir(root, 0)

    # Breadth-first walk over the entire product root (no arbitrary depth or
    # helper cap).  Skip dependency/cache/locale folders; never follow reparse
    # points so cyclic links cannot loop.
    queue: list[tuple[str, int]] = []
    try:
        queue = [(e.path, 1) for e in sorted(os.scandir(root), key=lambda x: x.name.lower())
                 if e.is_dir(follow_symlinks=False)]
    except OSError:
        queue = []
    visited_dirs: set[str] = set()
    root_real = _norm_real(root)
    seen_dirs = 0
    while queue and seen_dirs < RELATED_MAX_DEPTH_DIRS:
        folder, depth = queue.pop(0)
        folder_real = _norm_real(folder)
        if folder_real in visited_dirs or folder_real == root_real:
            continue
        visited_dirs.add(folder_real)
        seen_dirs += 1
        base = os.path.basename(folder)
        if base.lower() in _RELATED_SKIP_DIRS or _RELATED_LOCALE_RE.match(base):
            continue
        # exe_dir was already scanned above; still descend into its children.
        if folder_real != same_norm:
            add_dir(folder, depth)
        try:
            entries = sorted(os.scandir(folder), key=lambda x: x.name.lower())
        except OSError:
            entries = []
        for ent in entries:
            try:
                if ent.is_dir(follow_symlinks=False):
                    if ent.name.lower() in _RELATED_SKIP_DIRS or _RELATED_LOCALE_RE.match(ent.name):
                        continue
                    queue.append((ent.path, depth + 1))
            except OSError:
                pass

    out: list[str] = []
    seen_paths: set[str] = set()
    for _same, _depth, _low, path in sorted(cands):
        key = _norm_key(path)
        if key in seen_paths:
            continue
        seen_paths.add(key)
        out.append(path)
        if limit_n is not None and len(out) >= limit_n:
            break
    return out


def add_blocked_with_related(
    blocked: list[dict],
    app_path: str,
    *,
    exclude_keys: set[str] | None = None,
    max_related: int | None = None,
) -> tuple[list[dict], list[dict]]:
    """Add app_path (if missing) plus its helper executables to a block list.

    Returns (new_blocked, added_entries).  Already-blocked entries are kept;
    missing helpers are still back-filled for an already-blocked main app.
    max_related=None means all discovered helpers (subject to caller budget).
    """
    app = str(app_path or "")
    app_key = _norm_key(app)
    out = [dict(e) for e in blocked]
    existing = {_norm_key(e.get("app", "")): e for e in out}
    added: list[dict] = []
    if app_key and app_key not in existing:
        entry = {"app": app, "name": Path(app).stem}
        out.append(entry)
        existing[app_key] = entry
        added.append(entry)

    limit: int | None = None
    if max_related is not None:
        try:
            limit = max(0, int(max_related))
        except (TypeError, ValueError):
            limit = None
    skip = set(existing.keys())
    if exclude_keys:
        skip |= {_norm_key(k) for k in exclude_keys if str(k or "").strip()}
    skip.add(app_key)
    count = 0
    for rel in find_related_executables(app):
        if limit is not None and count >= limit:
            break
        key = _norm_key(rel)
        if not key or key in skip:
            continue
        entry = {"app": rel, "name": Path(rel).stem, "related": True, "group": app}
        out.append(entry)
        existing[key] = entry
        added.append(entry)
        skip.add(key)
        count += 1
    return out, added


def remove_blocked_cascade(blocked: list[dict], app: str) -> tuple[list[dict], list[dict]]:
    """Remove app from the block list; if it is a main entry, also remove the
    helpers that were auto-added with it.  Returns (kept, removed_entries)."""
    key = _norm_key(app)
    kept: list[dict] = []
    removed: list[dict] = []
    for e in blocked:
        ekey = _norm_key(e.get("app", ""))
        if ekey == key or (e.get("related") and _norm_key(e.get("group", "")) == key):
            removed.append(e)
        else:
            kept.append(e)
    return kept, removed


def remove_split_cascade(rules: list[dict], app: str) -> tuple[list[dict], list[dict]]:
    """Remove app's split rule; if it is a main entry, also remove the helper
    rules that were auto-added with it (single helper removal removes only it)."""
    key = _norm_key(app)
    kept: list[dict] = []
    removed: list[dict] = []
    for r in rules:
        rkey = _norm_key(r.get("app", ""))
        if rkey == key or (r.get("related") and _norm_key(r.get("group", "")) == key):
            removed.append(r)
        else:
            kept.append(r)
    return kept, removed


def add_split_with_related(
    split: list[dict],
    blocked: list[dict],
    app_path: str,
    make_rule,
    *,
    max_related: int | None = None,
) -> tuple[list[dict], list[dict], list[dict], bool]:
    """Insert/replace app_path's split rule and bundle helper executables that
    ship with the same product (same discovery as the block list).

    Re-binding a main app replaces its rule and refreshes its auto-added group
    helpers to the new target NIC.  Helpers that are already blocked or already
    have their own split rule are left untouched.
    Returns (new_split, added_rules, removed_rules, limited).
    """
    app = str(app_path or "")
    key = _norm_key(app)
    out = [dict(r) for r in split]
    removed = [r for r in out
               if _norm_key(r.get("app", "")) == key
               or (r.get("related") and _norm_key(r.get("group", "")) == key)]
    out = [r for r in out
           if not (_norm_key(r.get("app", "")) == key
                   or (r.get("related") and _norm_key(r.get("group", "")) == key))]
    if not key:
        return out, [], removed, False

    main_rule = make_rule(app)
    out.append(main_rule)
    added: list[dict] = [main_rule]
    combined_now = len(merge_rules(out, blocked))
    if combined_now > MAX_RULES:
        raise RuntimeError(i18n.tr(
            "规则数量超过驱动上限 {max}，请先移除部分断网或分流应用", max=MAX_RULES))

    explicit_limit: int | None = None
    if max_related is not None:
        try:
            explicit_limit = max(0, int(max_related))
        except (TypeError, ValueError):
            explicit_limit = 0
        if explicit_limit == 0:
            explicit_limit = 0
    existing_keys = {_norm_key(r.get("app", "")) for r in out}
    blocked_keys = {_norm_key(e.get("app", "")) for e in blocked}
    wanted: list[str] = []
    for rel in find_related_executables(app):
        rk = _norm_key(rel)
        if rk == key or rk in existing_keys or rk in blocked_keys:
            continue
        wanted.append(rel)
    room = max(0, MAX_RULES - combined_now)
    take = min(len(wanted), room)
    if explicit_limit is not None:
        take = min(take, explicit_limit)
    limited = take < len(wanted)
    for rel in wanted[:take]:
        rule = make_rule(rel)
        rule["related"] = True
        rule["group"] = app
        out.append(rule)
        added.append(rule)
        existing_keys.add(_norm_key(rel))
    return out, added, removed, limited


# ---------------------------------------------------------------------------
# live connections / app inventory
# ---------------------------------------------------------------------------

_TCP_STATE = {
    "ESTABLISHED": "Established", "LISTEN": "Listen", "TIME_WAIT": "TimeWait",
    "CLOSE_WAIT": "CloseWait", "SYN_SENT": "SynSent", "SYN_RECV": "SynRecv",
    "FIN_WAIT1": "FinWait1", "FIN_WAIT2": "FinWait2", "LAST_ACK": "LastAck",
    "CLOSING": "Closing", "CLOSED": "Closed", "NONE": "Bound", "DELETE_TCB": "Closed",
}


def _normalize_ip(ip: str) -> str:
    s = str(ip or "").strip().split("%", 1)[0]
    if not s:
        return ""
    try:
        import ipaddress
        addr = ipaddress.ip_address(s)
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        return str(addr).lower()
    except Exception:
        return s.lower()


def _ip_ignored(ip: str) -> bool:
    s = _normalize_ip(ip)
    if not s:
        return True
    try:
        import ipaddress
        addr = ipaddress.ip_address(s)
        return bool(addr.is_loopback or addr.is_unspecified)
    except Exception:
        return s.startswith("127.") or s in ("0.0.0.0", "::")


def _raw_connection_row(c) -> dict | None:
    pid = getattr(c, "pid", None)
    if pid is None:
        return None
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return None
    laddr, raddr = c.laddr, c.raddr
    local_ip = str(getattr(laddr, "ip", "") or "") if laddr else ""
    local_port = int(getattr(laddr, "port", 0) or 0) if laddr else 0
    remote_ip = str(getattr(raddr, "ip", "") or "") if raddr else ""
    remote_port = int(getattr(raddr, "port", 0) or 0) if raddr else 0
    local = f"{local_ip}:{local_port}" if laddr else ""
    remote = f"{remote_ip}:{remote_port}" if raddr else ""
    proto = "UDP" if str(getattr(c, "type", "")).lower().endswith("udp") else "TCP"
    return {
        "pid": pid, "local": local, "local_ip": local_ip, "local_port": local_port,
        "remote": remote, "remote_ip": remote_ip, "remote_port": remote_port,
        "state": _TCP_STATE.get(str(c.status or "").upper(), str(c.status or "")),
        "proto": proto,
    }


def list_inet_connections() -> list[dict]:
    """All TCP/UDP socket rows with PIDs (read-only snapshot)."""
    if psutil is None:
        return []
    try:
        conns = psutil.net_connections(kind="inet")
    except Exception:
        return []
    rows = []
    for c in conns:
        row = _raw_connection_row(c)
        if row is not None:
            rows.append(row)
    return rows


def _process_snapshot() -> list[dict]:
    if psutil is None:
        return []
    out: list[dict] = []
    try:
        it = psutil.process_iter(["pid", "ppid", "name", "exe"])
    except Exception:
        return []
    for p in it:
        try:
            info = p.info or {}
            pid = int(info.get("pid") or 0)
            if not pid:
                continue
            exe = str(info.get("exe") or "")
            out.append({
                "pid": pid,
                "ppid": int(info.get("ppid") or 0),
                "name": str(info.get("name") or (os.path.basename(exe) if exe else "")),
                "exe": exe,
            })
        except Exception:
            continue
    return out


def _service_image_path(binpath: str) -> str:
    """Extract the executable path from a Windows service ImagePath/binary path."""
    s = str(binpath or "").strip()
    if not s:
        return ""
    s = os.path.expandvars(s)
    if s.startswith('"'):
        end = s.find('"', 1)
        s = s[1:end] if end > 0 else s[1:]
    else:
        m = re.match(r"(.+?\.exe)(?=\s|$)", s, re.IGNORECASE)
        s = m.group(1) if m else s.split(None, 1)[0]
    s = s.strip().strip('"')
    if s.startswith("\\??\\"):
        s = s[4:]
    low = s.lower()
    if low.startswith("\\systemroot\\"):
        s = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), s[len("\\systemroot\\"):])
    elif low.startswith("system32\\"):
        s = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), s)
    return s


def _service_snapshot() -> list[dict]:
    if psutil is None or not hasattr(psutil, "win_service_iter"):
        return []
    out: list[dict] = []
    try:
        it = psutil.win_service_iter()
    except Exception:
        return []
    for svc in it:
        try:
            d = svc.as_dict() or {}
            pid = d.get("pid")
            out.append({
                "name": str(d.get("name") or ""),
                "displayName": str(d.get("display_name") or ""),
                "status": str(d.get("status") or ""),
                "binpath": str(d.get("binpath") or ""),
                "image": _service_image_path(d.get("binpath") or ""),
                "pid": int(pid) if pid else 0,
            })
        except Exception:
            continue
    return out


def get_connections_snapshot(names: list[str], *, connections: list[dict] | None = None,
                             procs: list[dict] | None = None) -> list[dict]:
    """Connections owned by processes whose full exe path (or bare app name)
    matches one of ``names``.  Full paths are matched exactly, so two different
    msedgewebview2.exe / pwsh.exe / aria2c.exe copies never mix."""
    if psutil is None or not names:
        return []
    path_keys: set[str] = set()
    name_set: set[str] = set()
    for n in names:
        s = str(n or "").strip()
        if not s:
            continue
        if "\\" in s or "/" in s:
            path_keys.add(_norm_key(s))
        else:
            base = s.lower()
            if base.endswith(".exe"):
                base = base[:-4]
            if base:
                name_set.add(base)
    if not path_keys and not name_set:
        return []

    proc_list = procs if procs is not None else _process_snapshot()
    proc_map: dict[int, tuple[str, str]] = {}
    for info in proc_list:
        exe = str(info.get("exe") or "")
        pname = str(info.get("name") or (os.path.basename(exe) if exe else ""))
        key = _norm_key(exe) if exe else ""
        base = pname.lower()
        if base.endswith(".exe"):
            base = base[:-4]
        if (key and key in path_keys) or (base and base in name_set):
            proc_map[int(info.get("pid") or 0)] = (pname, exe)
    if not proc_map:
        return []

    raw = connections if connections is not None else list_inet_connections()
    rows = []
    for c in raw:
        pid = int(c.get("pid") or 0)
        if pid not in proc_map:
            continue
        name, path = proc_map[pid]
        rows.append({
            "pid": pid, "name": name, "path": path,
            "local": str(c.get("local") or ""), "local_ip": str(c.get("local_ip") or ""),
            "remote": str(c.get("remote") or ""), "remote_ip": str(c.get("remote_ip") or ""),
            "state": str(c.get("state") or ""), "proto": str(c.get("proto") or "TCP"),
        })
    order = {"Established": 0, "Listen": 1, "Bound": 2, "CloseWait": 3, "TimeWait": 4}
    rows.sort(key=lambda r: (order.get(r["state"], 9), r["name"].lower(), r["local"]))
    return rows


# ---------------------------------------------------------------------------
# runtime process-tree / Windows service association, coverage audit and
# stale-connection detection
# ---------------------------------------------------------------------------

_ROLE_ORDER = {"app": 0, "service": 1, "helper": 2, "descendant": 3}


def _bound_groups(split: list[dict], blocked: list[dict]) -> list[dict]:
    """Main bound applications and every rule/entry that belongs to their group."""
    specs: dict[str, dict] = {}
    order: list[str] = []

    def ensure(app: str) -> dict:
        key = _norm_key(app)
        if key not in specs:
            specs[key] = {"key": key, "app": app, "keys": set(),
                          "split": False, "blocked": False, "split_rule": None}
            order.append(key)
        return specs[key]

    for r in split or []:
        app = str(r.get("app") or "")
        if not app or r.get("related"):
            continue
        g = ensure(app)
        g["split"] = True
        g["keys"].add(_norm_key(app))
        if g["split_rule"] is None:
            g["split_rule"] = r
    for e in blocked or []:
        app = str(e.get("app") or "")
        if not app or e.get("related"):
            continue
        g = ensure(app)
        g["blocked"] = True
        g["keys"].add(_norm_key(app))
    for r in split or []:
        app = str(r.get("app") or "")
        if not app or not r.get("related"):
            continue
        g = specs.get(_norm_key(r.get("group") or ""))
        if g:
            g["keys"].add(_norm_key(app))
    for e in blocked or []:
        app = str(e.get("app") or "")
        if not app or not e.get("related"):
            continue
        g = specs.get(_norm_key(e.get("group") or ""))
        if g:
            g["keys"].add(_norm_key(app))
    return [specs[k] for k in order]


def runtime_coverage(split: list[dict], blocked: list[dict], *,
                     include_static: bool = False,
                     procs: list[dict] | None = None,
                     services: list[dict] | None = None,
                     connections: list[dict] | None = None) -> dict:
    """Associate running processes, descendants and Windows services with bound
    apps and report which executables are not yet covered by any rule.

    Seeds: processes whose exe matches the app/group rule, and services whose
    image is in the group or under the product install root (covers root-level
    services started by SCM with no GUI parent).  Descendants are followed via
    PPID.  With ``include_static=True`` product-tree executables are included
    too, so old bindings made before full-root scanning are back-filled.
    """
    groups = _bound_groups(split, blocked)
    all_bound_keys: set[str] = set()
    for r in split or []:
        if r.get("app"):
            all_bound_keys.add(_norm_key(r["app"]))
    for e in blocked or []:
        if e.get("app"):
            all_bound_keys.add(_norm_key(e["app"]))

    proc_list = procs if procs is not None else _process_snapshot()
    svc_list = services if services is not None else _service_snapshot()
    conn_list = connections if connections is not None else list_inet_connections()

    by_pid = {int(p["pid"]): p for p in proc_list if p.get("pid")}
    children: dict[int, list[int]] = {}
    by_exe: dict[str, list[int]] = {}
    for p in proc_list:
        pid = int(p.get("pid") or 0)
        if not pid:
            continue
        ppid = int(p.get("ppid") or 0)
        if ppid:
            children.setdefault(ppid, []).append(pid)
        exe = str(p.get("exe") or "")
        if exe:
            by_exe.setdefault(_norm_key(exe), []).append(pid)

    ips_by_pid: dict[int, set[str]] = {}
    for c in conn_list:
        pid = c.get("pid")
        lip = str(c.get("local_ip") or "")
        if pid and not _ip_ignored(lip):
            ips_by_pid.setdefault(int(pid), set()).add(_normalize_ip(lip))

    services_by_pid: dict[int, list[dict]] = {}
    for s in svc_list:
        if s.get("pid"):
            services_by_pid.setdefault(int(s["pid"]), []).append(s)

    group_order = {g["key"]: i for i, g in enumerate(groups)}
    candidates: list[dict] = []
    for g in groups:
        app = g["app"]
        root = _related_install_root(app)
        root_key = _norm_key(root) if root else ""

        assoc_services: list[dict] = []
        service_names_by_key: dict[str, list[str]] = {}
        for svc in svc_list:
            img = str(svc.get("image") or "")
            ikey = _norm_key(img)
            if not ikey:
                continue
            under_root = bool(root_key and (ikey == root_key or ikey.startswith(root_key + os.sep)))
            if (ikey in g["keys"] or under_root) and os.path.isfile(img):
                assoc_services.append(svc)
                service_names_by_key.setdefault(ikey, []).append(str(svc.get("name") or ""))

        seed_role: dict[int, str] = {}
        for p in proc_list:
            pid = int(p.get("pid") or 0)
            exe = str(p.get("exe") or "")
            ek = _norm_key(exe)
            if not pid or not ek:
                continue
            if ek in g["keys"]:
                if ek == g["key"]:
                    role = "app"
                elif ek in service_names_by_key:
                    role = "service"
                else:
                    role = "helper"
                seed_role[pid] = role
        for svc in assoc_services:
            spid = svc.get("pid")
            if spid and int(spid) in by_pid:
                seed_role.setdefault(int(spid), "service")

        assoc_pids: dict[int, str] = dict(seed_role)
        queue = list(seed_role.keys())
        visited = set(queue)
        while queue:
            pid = queue.pop(0)
            for cpid in children.get(pid, []):
                if cpid in visited:
                    continue
                visited.add(cpid)
                cinfo = by_pid.get(cpid) or {}
                ck = _norm_key(cinfo.get("exe") or "")
                role = "service" if (ck and ck in service_names_by_key) else "descendant"
                assoc_pids[cpid] = role
                queue.append(cpid)

        cand: dict[str, dict] = {}

        def put(path_key: str, path: str, role: str, pids, svc_names) -> None:
            if not path_key or not path or not _app_path_fits(path):
                return
            ent = cand.get(path_key)
            if ent is None:
                ent = {"groupKey": g["key"], "app": app, "path": path, "key": path_key,
                       "name": Path(path).stem, "roles": set(), "pids": set(), "services": set()}
                cand[path_key] = ent
            ent["roles"].add(role)
            ent["pids"].update(int(x) for x in pids if x)
            ent["services"].update(str(x) for x in svc_names if x)

        for pid, role in assoc_pids.items():
            p = by_pid.get(pid) or {}
            exe = str(p.get("exe") or "")
            if not exe:
                continue
            svc_names = [str(s.get("name") or "") for s in services_by_pid.get(pid, [])]
            put(_norm_key(exe), exe, role, [pid], svc_names)
        for svc in assoc_services:
            img = str(svc.get("image") or "")
            if not img:
                continue
            spid = svc.get("pid")
            put(_norm_key(img), img, "service", [spid] if spid else [], [str(svc.get("name") or "")])
        if include_static:
            for sp in find_related_executables(app):
                sk = _norm_key(sp)
                put(sk, sp, "helper", by_exe.get(sk, []), [])

        allowed_targets: set[str] = set()
        if g["split"] and g.get("split_rule") is not None:
            v4, v6 = rule_family_targets(g["split_rule"])
            if v4:
                allowed_targets.add(_normalize_ip(v4))
            if v6:
                allowed_targets.add(_normalize_ip(v6))
        for ent in cand.values():
            pids = sorted(ent["pids"])
            local_ips: set[str] = set()
            for pid in pids:
                local_ips.update(ips_by_pid.get(pid, set()))
            roles = sorted(ent["roles"], key=lambda r: _ROLE_ORDER.get(r, 9))
            role = roles[0] if roles else "descendant"
            if g["blocked"]:
                leak_ips = sorted(local_ips)
            elif g["split"] and allowed_targets:
                leak_ips = sorted(ip for ip in local_ips if ip not in allowed_targets)
            else:
                leak_ips = []
            candidates.append({
                "groupKey": g["key"], "app": app, "name": ent["name"],
                "path": ent["path"], "key": ent["key"], "role": role, "roles": roles,
                "running": bool(pids), "pids": pids,
                "services": sorted(ent["services"]),
                "localIps": sorted(local_ips), "leakIps": leak_ips,
                "system": _is_windows_system_path(ent["path"]),
                "covered": ent["key"] in all_bound_keys,
            })

    candidates.sort(key=lambda c: (
        group_order.get(c["groupKey"], 9999), 0 if c["running"] else 1,
        _ROLE_ORDER.get(c["role"], 9), c["name"].lower(), c["path"].lower(),
    ))
    return {"candidates": candidates, "boundKeys": all_bound_keys}


def _make_related_rule(group: dict, path: str) -> dict:
    base = dict(group.get("split_rule") or {})
    rule: dict = {
        "app": str(path),
        "target": base.get("target", ""),
        "iface": base.get("iface"),
        "ipv4": base.get("ipv4"),
        "ipv6": base.get("ipv6"),
        "proto": base.get("proto", "both"),
        "mode": base.get("mode", "compat"),
        "enabled": base.get("enabled", 1),
        "related": True,
        "group": str(base.get("app") or group.get("app") or ""),
    }
    for k in ("ifLuid", "ifaceName", "cutoff", "cutoff_v4", "cutoff_v6"):
        if k in base:
            rule[k] = base[k]
    return rule


def backfill_bound_apps(split: list[dict], blocked: list[dict], *,
                        include_static: bool = False,
                        procs: list[dict] | None = None,
                        services: list[dict] | None = None,
                        connections: list[dict] | None = None
                        ) -> tuple[list[dict], list[dict], list[dict], list[dict]]:
    """Back-fill already-bound apps with newly discovered product helpers,
    running descendants and services, bounded by the remaining MAX_RULES
    budget.  Returns (new_split, new_blocked, added_entries, uncovered).

    OS-owned binaries under %SystemRoot% are never auto-added (routing every
    copy machine-wide would be unsafe); they are reported as uncovered only
    when they actually own non-loopback connections, together with local IPs.
    """
    cov = runtime_coverage(split, blocked, include_static=include_static,
                           procs=procs, services=services, connections=connections)
    groups = {g["key"]: g for g in _bound_groups(split, blocked)}
    new_split = [dict(r) for r in split]
    new_blocked = [dict(e) for e in blocked]
    covered = {_norm_key(r.get("app", "")) for r in new_split if r.get("app")}
    covered |= {_norm_key(e.get("app", "")) for e in new_blocked if e.get("app")}
    room = max(0, MAX_RULES - len(merge_rules(new_split, new_blocked)))
    added: list[dict] = []
    uncovered: list[dict] = []
    uncovered_keys: set[str] = set()

    for cand in cov["candidates"]:
        key = cand["key"]
        if key in covered:
            continue
        reason = None
        if cand.get("system"):
            if cand.get("localIps"):
                reason = "system"
            else:
                # Never auto-add OS-owned binaries; report only when they
                # actually own non-loopback traffic.
                continue
        elif room <= 0:
            reason = "budget"
        if reason:
            if key not in uncovered_keys:
                item = dict(cand)
                item["reason"] = reason
                grp = groups.get(cand.get("groupKey"))
                item["blocked"] = bool(grp and grp.get("blocked"))
                item["split"] = bool(grp and grp.get("split"))
                uncovered.append(item)
                uncovered_keys.add(key)
            continue
        g = groups.get(cand["groupKey"])
        if not g:
            continue
        if g["blocked"]:
            entry = {"app": cand["path"], "name": Path(cand["path"]).stem,
                     "related": True, "group": g["app"]}
            new_blocked.append(entry)
            added.append(entry)
        elif g["split"] and g.get("split_rule") is not None:
            rule = _make_related_rule(g, cand["path"])
            new_split.append(rule)
            added.append(rule)
        else:
            continue
        covered.add(key)
        room = max(0, room - 1)
    return new_split, new_blocked, added, uncovered


def find_stale_connections(split: list[dict], blocked: list[dict],
                           rows: list[dict]) -> list[dict]:
    """Detect post-bind sockets whose local source IP is not the rule target
    (pre-existing connections created before the app was bound keep the old
    source address until closed/aborted or the app restarts)."""
    blocked_keys = {_norm_key(e.get("app", "")) for e in (blocked or []) if e.get("app")}
    rule_by_key: dict[str, dict] = {}
    for r in split or []:
        app = str(r.get("app") or "")
        key = _norm_key(app)
        if not app or not key or key in rule_by_key:
            continue
        try:
            if not int(r.get("enabled", 1) or 0):
                continue
        except (TypeError, ValueError):
            pass
        rule_by_key[key] = r

    out: list[dict] = []
    for row in rows or []:
        path = str(row.get("path") or "")
        rule = rule_by_key.get(_norm_key(path))
        if rule is None:
            continue
        if not row.get("remote"):
            continue
        state = str(row.get("state") or "")
        if state.lower() in ("listen",):
            continue
        lip = str(row.get("local_ip") or "")
        if _ip_ignored(lip):
            continue
        v4, v6 = rule_family_targets(rule)
        allowed = [_normalize_ip(x) for x in (v4, v6) if x]
        if not allowed:
            continue
        if _normalize_ip(lip) in allowed:
            continue
        app = str(rule.get("app") or path)
        out.append({
            "app": app, "group": str(rule.get("group") or app),
            "name": Path(app).stem, "path": path,
            "pid": int(row.get("pid") or 0),
            "proto": str(row.get("proto") or "TCP"),
            "local": str(row.get("local") or ""),
            "localIp": lip, "remote": str(row.get("remote") or ""),
            "state": state, "target": (v4 or v6 or ""),
            "blocked": _norm_key(path) in blocked_keys,
        })
    out.sort(key=lambda x: (x["name"].lower(), x["pid"], x["proto"], x["local"], x["remote"]))
    return out


def abort_app_flows(app_paths: list[str]) -> dict:
    """Ask the WFP driver to abort tracked flows for each app path (forces
    reconnect through the current rules)."""
    result = {"requested": 0, "ok": 0, "failed": 0}
    for app in app_paths or []:
        if not app:
            continue
        result["requested"] += 1
        try:
            rulectl.abort_app_flows(str(app))
            result["ok"] += 1
        except Exception:
            result["failed"] += 1
    return result


class _MIB_TCPROW(ctypes.Structure):
    _fields_ = [
        ("dwState", wintypes.DWORD),
        ("dwLocalAddr", wintypes.DWORD),
        ("dwLocalPort", wintypes.DWORD),
        ("dwRemoteAddr", wintypes.DWORD),
        ("dwRemotePort", wintypes.DWORD),
    ]


def abort_tcp_connections(rows: list[dict]) -> int:
    """Best-effort IPv4 TCP TCB deletion fallback (also kills flows that were
    created before the driver started tracking them)."""
    if os.name != "nt":
        return 0
    try:
        import struct as _struct
        iphlp = ctypes.WinDLL("iphlpapi")
        set_tcp_entry = iphlp.SetTcpEntry
        set_tcp_entry.argtypes = [ctypes.POINTER(_MIB_TCPROW)]
        set_tcp_entry.restype = wintypes.ULONG
    except Exception:
        return 0
    count = 0
    for r in rows or []:
        if str(r.get("proto") or "").upper() != "TCP":
            continue
        try:
            lip, lport = str(r["local"]).rsplit(":", 1)
            rip, rport = str(r["remote"]).rsplit(":", 1)
            if not lip or not rip or ":" in lip or ":" in rip:
                continue
            lip = _normalize_ip(lip)
            rip = _normalize_ip(rip)
            if ":" in lip or ":" in rip:
                continue
            row = _MIB_TCPROW()
            row.dwState = 12  # MIB_TCP_STATE_DELETE_TCB
            row.dwLocalAddr = _struct.unpack("<I", socket.inet_aton(lip))[0]
            row.dwLocalPort = socket.htons(int(lport))
            row.dwRemoteAddr = _struct.unpack("<I", socket.inet_aton(rip))[0]
            row.dwRemotePort = socket.htons(int(rport))
            if set_tcp_entry(ctypes.byref(row)) == 0:
                count += 1
        except Exception:
            continue
    return count


_SKIP_EXE_NAMES = {
    "svchost", "conhost", "dllhost", "runtimebroker", "backgroundtaskhost",
    "searchhost", "textinputhost", "startmenuexperiencehost", "shellexperiencehost",
    "ctfmon", "taskhostw", "sihost", "fontdrvhost", "dwm", "winlogon", "csrss",
    "smss", "lsass", "services", "wininit", "registry", "memcompression",
    "spoolsv", "wmiprvse", "securityhealthservice", "msmpeng", "nissrv",
    "sgrmbroker", "dashost", "wudfhost", "unsecapp", "searchindexer",
    "systemsettings", "lockapp", "useroobebroker", "smartscreen",
}


def _is_user_app(path: str) -> bool:
    if not path:
        return False
    low = os.path.normcase(path)
    if "\\windows\\" in low or "\\windowsapps\\" in low:
        return False
    name = os.path.basename(low)
    stem = name[:-4] if name.endswith(".exe") else name
    if stem in _SKIP_EXE_NAMES:
        return False
    if stem.startswith("netpicker"):
        return False
    if getattr(sys, "frozen", False) and low == os.path.normcase(sys.executable):
        return False
    return True


_INSTALLED_SKIP_WORDS = (
    "uninstall", "卸载", "readme", "read me", "帮助", "help", "文档", "documentation",
    "website", "官网", "官方网站", "license", "许可", "changelog", "更新日志",
    "release notes", "修复", "repair", "telemetry", "crash report", "问题报告",
)
_INSTALLED_SKIP_EXE_PREFIXES = ("unins", "uninstall", "setup", "installer", "install_", "install-",
                                "crashreport", "crashpad", "reporter", "update.exe", "updater.exe")


def _resolve_lnk_target(lnk_path: str) -> str:
    if launcher is None:
        return ""
    try:
        res = launcher.resolve_shortcut(Path(lnk_path))
        if isinstance(res, (tuple, list)):
            exe = str(res[0] or "").strip().strip('"') if res else ""
        else:
            exe = str(res or "").strip().strip('"')
        return exe
    except Exception:
        return ""


def _installed_roots() -> list[str]:
    env = os.environ
    out: list[str] = []
    for base in (env.get("ProgramData", ""), env.get("APPDATA", "")):
        if base:
            out.append(os.path.join(base, r"Microsoft\Windows\Start Menu\Programs"))
    for base in (env.get("PUBLIC", ""), env.get("USERPROFILE", "")):
        if base:
            out.append(os.path.join(base, "Desktop"))
    if env.get("USERPROFILE"):
        out.append(os.path.join(env["USERPROFILE"], r"Start Menu\Programs"))
    seen: set[str] = set()
    roots: list[str] = []
    for d in out:
        key = os.path.normcase(os.path.abspath(d))
        if key not in seen and os.path.isdir(d):
            seen.add(key)
            roots.append(d)
    return roots


def list_installed_apps(roots: list[str] | None = None, resolve=None) -> list[dict]:
    """Enumerate Start Menu / Desktop shortcuts and resolve them to real .exe targets."""
    resolver = resolve or _resolve_lnk_target
    scan_roots = _installed_roots() if roots is None else list(roots)
    by_key: dict[str, dict] = {}
    scanned = 0
    for root in scan_roots:
        if not root or not os.path.isdir(root):
            continue
        for folder, dirs, files in os.walk(root):
            depth = folder[len(root):].count(os.sep)
            if depth >= 4:
                dirs[:] = []
            dirs.sort(key=str.lower)
            for fname in sorted(files, key=str.lower):
                if not fname.lower().endswith(".lnk"):
                    continue
                scanned += 1
                if scanned > 3000:
                    break
                stem = fname[:-4].strip()
                low = stem.lower()
                if any(w in low for w in _INSTALLED_SKIP_WORDS):
                    continue
                lnk = os.path.join(folder, fname)
                try:
                    exe = str(resolver(lnk) or "").strip().strip('"')
                except Exception:
                    continue
                if not exe or not exe.lower().endswith(".exe"):
                    continue
                exe = os.path.abspath(exe)
                if not os.path.isfile(exe) or not _is_user_app(exe):
                    continue
                base = os.path.basename(exe).lower()
                if base in _SKIP_EXE_NAMES or base.startswith(_INSTALLED_SKIP_EXE_PREFIXES):
                    continue
                key = _norm_key(exe)
                if key in by_key:
                    continue
                by_key[key] = {
                    "path": exe,
                    "name": stem or Path(exe).stem,
                    "installed": True,
                    "source": "installed",
                }
            if scanned > 3000:
                break
    apps = list(by_key.values())
    apps.sort(key=lambda a: (str(a["name"]).lower(), str(a["path"]).lower()))
    return apps


def build_app_catalog(installed: list[dict] | None, running: list[dict] | None) -> list[dict]:
    """Merge installed shortcuts with currently running apps (running first)."""
    by_key: dict[str, dict] = {}
    for a in installed or []:
        path = str(a.get("path") or "")
        if not path:
            continue
        by_key[_norm_key(path)] = {
            "path": path,
            "name": str(a.get("name") or Path(path).stem),
            "running": False,
            "pidCount": 0,
            "installed": True,
        }
    for a in running or []:
        path = str(a.get("path") or "")
        if not path:
            continue
        key = _norm_key(path)
        cur = by_key.get(key)
        if cur is None:
            by_key[key] = {
                "path": path,
                "name": str(a.get("name") or Path(path).stem),
                "running": True,
                "pidCount": int(a.get("pidCount") or 0),
                "installed": False,
            }
        else:
            cur["running"] = True
            cur["pidCount"] = int(a.get("pidCount") or 0)
    out = list(by_key.values())
    out.sort(key=lambda a: (not a["running"], str(a["name"]).lower(), str(a["path"]).lower()))
    return out


def list_running_apps(blocked_entries: list[dict] | None = None) -> list[dict]:
    if psutil is None:
        return []
    blocked_keys = {_norm_key(e.get("app", "")) for e in (blocked_entries or [])}
    seen: dict[str, dict] = {}
    try:
        procs = psutil.process_iter(["pid", "name", "exe"])
    except Exception:
        return []
    for proc in procs:
        try:
            info = proc.info or {}
            exe = str(info.get("exe") or "")
            if not exe or not os.path.isfile(exe) or not _is_user_app(exe):
                continue
            key = _norm_key(exe)
            if key in blocked_keys:
                continue
            ent = seen.get(key)
            if ent is None:
                ent = {
                    "path": exe,
                    "name": Path(exe).stem,
                    "pids": [],
                    "running": True,
                }
                seen[key] = ent
            ent["pids"].append(int(info.get("pid") or 0))
        except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
            continue
    apps = list(seen.values())
    for a in apps:
        a["pidCount"] = len(a["pids"])
        a.pop("pids", None)
    apps.sort(key=lambda x: (str(x["name"]).lower(), str(x["path"]).lower()))
    return apps


def blocked_apps_with_status(blocked_entries: list[dict] | None = None) -> list[dict]:
    entries = blocked_entries if blocked_entries is not None else load_blocked()
    running: dict[str, list[int]] = {}
    if psutil is not None:
        try:
            for proc in psutil.process_iter(["pid", "exe"]):
                try:
                    exe = str((proc.info or {}).get("exe") or "")
                    if exe:
                        running.setdefault(_norm_key(exe), []).append(int(proc.info.get("pid") or 0))
                except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
                    continue
        except Exception:
            running = {}
    names: dict[str, str] = {}
    for e in entries:
        key = _norm_key(e.get("app", ""))
        if key:
            names[key] = str(e.get("name") or Path(str(e.get("app") or "")).stem)
    out = []
    for e in entries:
        app = str(e.get("app") or "")
        pids = running.get(_norm_key(app), [])
        name = str(e.get("name") or Path(app).stem)
        related = bool(e.get("related"))
        group = str(e.get("group") or "")
        group_name = names.get(_norm_key(group), "") or (Path(group).stem if group else "")
        out.append({
            "path": app,
            "name": name,
            "running": bool(pids),
            "pidCount": len(pids),
            "related": related,
            "group": group,
            "groupName": group_name,
        })

    def _sort_key(x: dict):
        own = str(x.get("name") or "").lower()
        if x.get("related"):
            anchor = (str(x.get("groupName") or "") or Path(str(x.get("group") or "")).stem).lower()
            return (anchor, 1, not x.get("running"), own)
        return (own, 0, not x.get("running"), own)

    out.sort(key=_sort_key)
    return out


def sample_app_bytes(rows: list[dict]) -> dict[int, tuple[int, int]]:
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


# ---------------------------------------------------------------------------
# tray icon (ctypes Shell_NotifyIcon, no extra dependency)
# ---------------------------------------------------------------------------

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
LR_LOADFROMFILE = 0x0010
LR_DEFAULTSIZE = 0x0040
IMAGE_ICON = 1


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
    _user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
                                   ctypes.c_int, ctypes.c_int, wintypes.UINT]
    _user32.LoadImageW.restype = wintypes.HANDLE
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
    def __init__(self, emit, language: str = i18n.DEFAULT_LANGUAGE) -> None:
        self._emit = emit
        self._thread = None
        self._hwnd = None
        self._ready = threading.Event()
        self._proc = _TRAY_WNDPROC(self._wndproc_impl)
        self._class_name = f"NetPickerQtTray_{os.getpid()}"
        self._icon = None
        self._nid = None
        self._language = i18n.normalize_language(language)
        self.ok = False

    def set_language(self, language: str) -> None:
        self._language = i18n.normalize_language(language)
        nid = self._nid
        if nid is None:
            return
        try:
            nid.szTip = i18n.tr("NetPicker · 应用分流与断网", self._language)
            _shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))
        except Exception:
            pass

    def start(self) -> None:
        if os.name != "nt":
            return
        self._thread = threading.Thread(target=self._run, name="np-qt-tray", daemon=True)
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
        path = icon_path()
        if path:
            self._icon = _user32.LoadImageW(None, path, IMAGE_ICON, 0, 0, LR_LOADFROMFILE | LR_DEFAULTSIZE)
        if not self._icon:
            self._icon = _user32.LoadIconW(None, ctypes.c_void_p(32512))
        nid = _NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
        nid.hWnd = hwnd
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAYICON
        nid.hIcon = self._icon
        nid.szTip = i18n.tr("NetPicker · 应用分流与断网", self._language)
        self._nid = nid
        self.ok = bool(_shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)))

    def _remove_icon(self) -> None:
        try:
            if self._nid is not None:
                _shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid))
        except Exception:
            pass
        self._nid = None
        self.ok = False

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
        _user32.AppendMenuW(menu, 0, ID_TRAY_SHOW, i18n.tr("显示主界面", self._language))
        _user32.AppendMenuW(menu, 0, ID_TRAY_EXIT, i18n.tr("退出并释放规则", self._language))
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
