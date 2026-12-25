# -*- coding: utf-8 -*-
"""Qt Quick front-end backend for NetPicker.

All WFP / state operations stay in Python.  QML only renders properties and
calls slots; worker threads communicate with the GUI thread through a queue so
Qt objects are never touched off the main thread.
"""
from __future__ import annotations

import ctypes
import hashlib
import os
import queue
import sys
import threading
import time
import traceback
from collections import deque
from ctypes import wintypes
from pathlib import Path

from PySide6.QtCore import QObject, Property, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QFileDialog

import netpicker_core as core
import netpicker_i18n as i18n_mod
import rulectl  # type: ignore


class _SHFILEINFOW(ctypes.Structure):
    _fields_ = [
        ("hIcon", wintypes.HICON),
        ("iIcon", ctypes.c_int),
        ("dwAttributes", wintypes.DWORD),
        ("szDisplayName", wintypes.WCHAR * 260),
        ("szTypeName", wintypes.WCHAR * 80),
    ]


_SHELL_ICON_API = None


def _shell_icon_api():
    """SHGetFileInfoW wrapper.

    Qt's QFileIconProvider.pixmap() leaves the shell in a state where the native
    Windows file dialog raises first-chance COM RPC_E_WRONG_THREAD (0x8001010e)
    exceptions.  Extracting the HICON directly and converting it with
    QImage.fromHICON keeps the system dialog clean.
    """
    global _SHELL_ICON_API
    if _SHELL_ICON_API is None:
        shell32 = ctypes.windll.shell32
        user32 = ctypes.windll.user32
        shell32.SHGetFileInfoW.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(_SHFILEINFOW),
            wintypes.UINT, wintypes.UINT,
        ]
        shell32.SHGetFileInfoW.restype = ctypes.c_size_t
        user32.DestroyIcon.argtypes = [wintypes.HICON]
        user32.DestroyIcon.restype = wintypes.BOOL
        _SHELL_ICON_API = (shell32, user32)
    return _SHELL_ICON_API


def _urls_to_paths(paths) -> list[str]:
    """Accept local paths or file:// URLs (as delivered by QML DropArea)."""
    out: list[str] = []
    for p in paths or []:
        s = str(p).strip()
        if not s:
            continue
        if s.lower().startswith("file:"):
            local = QUrl(s).toLocalFile()
            if local:
                s = local
        out.append(s)
    return out


class NetPickerBackend(QObject):
    stateChanged = Signal()
    languageChanged = Signal()
    splitRulesChanged = Signal()
    runningAppsChanged = Signal()
    appCatalogChanged = Signal()
    blockedAppsChanged = Signal()
    adaptersChanged = Signal()
    connectionsChanged = Signal()
    nicRatesChanged = Signal()
    trafficChanged = Signal()
    toastRequested = Signal(str, str)
    showWindowRequested = Signal()
    hideWindowRequested = Signal()
    quitRequested = Signal()

    def __init__(self, parent=None, demo: bool = False) -> None:
        super().__init__(parent)
        self._demo = bool(demo)
        self._window = None
        self._ops_lock = threading.RLock()
        self._events: queue.Queue = queue.Queue()
        self._active = False
        self._exiting = False
        self._busy = False
        self._settings = core.load_settings()
        self._language = (
            i18n_mod.DEFAULT_LANGUAGE if self._demo
            else i18n_mod.normalize_language(self._settings.get("language"))
        )
        i18n_mod.set_language(self._language)
        self._status = i18n_mod.tr("正在初始化...", self._language)
        self._split: list[dict] = []
        self._blocked: list[dict] = []
        self._adapters: list[dict] = []
        self._selected_ip = ""
        self._running_apps: list[dict] = []
        self._installed_apps: list[dict] = []
        self._blocked_apps: list[dict] = []
        self._connections: list[dict] = []
        self._stale_connections: list[dict] = []
        self._uncovered_processes: list[dict] = []
        self._stale_sig: tuple = ()
        self._runtime_busy = False
        self._runtime_ts = 0.0
        self._abort_busy = False
        self._chart_app = ""
        self._app_catalog: list[dict] = []
        self._nic_rates: dict = {}
        self._nic_hist: dict = {}
        self._app_hist: dict = {}
        self._app_bytes: dict = {}
        self._app_rates: dict = {}
        self._last_nic_io: dict = {}
        self._last_nic_ts = 0.0
        # Cumulative per-NIC byte totals (persisted in traffic_stats.json).
        self._nic_totals: dict = {}
        self._traffic_save_ts = 0.0
        if not self._demo:
            try:
                self._nic_totals = dict(core.load_traffic_stats().get("nics") or {})
            except Exception:
                self._nic_totals = {}
        self._driver_status: dict = {"ok": False, "rulesLoaded": 0, "packetsRewritten": 0,
                                     "packetsBlocked": 0, "bfeReady": 0}
        self._pushed_sig = None
        self._watchdog_stop = threading.Event()
        self._watchdog_wake = threading.Event()
        self._watchdog_last_err = ""
        self._watchdog_last_err_ts = 0.0
        self._monitor_busy = False
        self._monitor_ts = 0.0
        self._inventory_busy = False
        self._catalog_busy = False
        self._icon_cache: dict = {}
        self._tray = None
        self._tray_ok = False
        self._start_minimized = "--minimized" in sys.argv[1:]
        self._auto_refresh = True

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(180)
        self._poll_timer.timeout.connect(self._poll_events)

        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(1000)
        self._tick_timer.timeout.connect(self._tick)

        self._monitor_timer = QTimer(self)
        self._monitor_timer.setInterval(1500)
        self._monitor_timer.timeout.connect(self._monitor_tick)

        self._inventory_timer = QTimer(self)
        self._inventory_timer.setInterval(5000)
        self._inventory_timer.timeout.connect(self.refreshInventory)

        if self._demo:
            self._seed_demo()
            return

        self._tray = core.TrayIcon(
            lambda ev: self._events.put(("tray", ev)),
            language=self._language,
        )
        try:
            self._tray.start()
            self._tray_ok = bool(self._tray.ok)
        except Exception as e:
            self._log_error("tray.start", e)
            self._tray = None
            self._tray_ok = False

        self._poll_timer.start()
        self._tick_timer.start()
        self._monitor_timer.start()
        self._inventory_timer.start()

        threading.Thread(target=self._watchdog_loop, name="np-qt-watchdog", daemon=True).start()
        QTimer.singleShot(150, self.start)
        QTimer.singleShot(900, self.refreshCatalog)
        if self._start_minimized and self._tray_ok:
            QTimer.singleShot(900, lambda: self.hideWindowRequested.emit())

    # ------------------------------------------------------------------
    # Qt properties
    # ------------------------------------------------------------------
    def _state(self) -> dict:
        combined = core.merge_rules(self._split, self._blocked)
        split_main = [r for r in self._split if not r.get("related")]
        blocked_main = [e for e in self._blocked if not e.get("related")]
        strict = sum(1 for r in split_main if str(r.get("mode", "")).lower() == "strict")
        sel = next((a for a in self._adapters if a.get("ip") == self._selected_ip), None)
        return {
            "active": self._active,
            "paused": bool(combined) and not self._active,
            "busy": self._busy,
            "status": self._status,
            "language": self._language,
            "counts": {
                "split": len(split_main),
                "splitRelated": max(0, len(self._split) - len(split_main)),
                "blocked": len(blocked_main),
                "blockedRelated": max(0, len(self._blocked) - len(blocked_main)),
                "effective": len(combined),
                "max": core.MAX_RULES,
                "strict": strict,
                "compat": max(0, len(split_main) - strict),
            },
            "settings": {
                "autostart": bool(self._settings.get("autostart", False)),
                "minimize_to_tray": bool(self._settings.get("minimize_to_tray", False)),
                "tray_ok": self._tray_ok,
            },
            "selectedIp": self._selected_ip,
            "selectedNic": sel.get("name", "") if sel else "",
            "driver": dict(self._driver_status),
            "staleConnections": [dict(x) for x in self._stale_connections[:80]],
            "uncoveredProcesses": [dict(x) for x in self._uncovered_processes[:120]],
            "hasRules": bool(combined),
            "chartApp": self._chart_app,
            "version": "2.7",
        }

    @Property("QVariantMap", notify=stateChanged)
    def state(self):
        return self._state()

    @Property(str, notify=languageChanged)
    def language(self):
        return self._language

    @Property("QVariantList", notify=languageChanged)
    def languages(self):
        return [
            {"text": item["label"], "value": item["code"]}
            for item in i18n_mod.LANGUAGES
        ]

    @Slot(str, str, result=str)
    def i18n(self, text: str, lang: str = "") -> str:
        """Translate a QML source string for the requested language."""
        return i18n_mod.tr(text, lang or self._language)

    @Slot(str)
    def setLanguage(self, code: str) -> None:
        new_lang = i18n_mod.normalize_language(code)
        if new_lang == self._language:
            return
        self._language = new_lang
        i18n_mod.set_language(new_lang)
        if self._demo:
            self._localize_demo(new_lang)
        if not self._demo:
            try:
                settings = core.load_settings()
                settings["language"] = new_lang
                core.save_settings(settings)
                self._settings = settings
            except Exception as e:
                self._log_error("set_language", e)
                self._post(
                    "error",
                    i18n_mod.tr("保存设置失败: {e}", new_lang, e=e),
                )
        if self._tray is not None:
            try:
                self._tray.set_language(new_lang)
            except Exception:
                pass
        combined = core.merge_rules(self._split, self._blocked)
        if self._active and combined:
            self._status = i18n_mod.tr(
                "已恢复 {n} 条规则，分流引擎运行中", new_lang, n=len(combined))
        elif combined:
            self._status = i18n_mod.tr(
                "已暂停全部规则，当前网络不受 NetPicker 限制", new_lang)
        else:
            self._status = i18n_mod.tr("服务就绪，等待添加应用", new_lang)
        self.languageChanged.emit()
        self.splitRulesChanged.emit()
        self.stateChanged.emit()

    def _rules_view(self) -> list[dict]:
        out = []
        blocked_keys = {core._norm_key(e.get("app", "")) for e in self._blocked}
        names: dict[str, str] = {}
        for r in self._split:
            app = str(r.get("app") or "")
            if app:
                names[core._norm_key(app)] = Path(app).stem
        for r in self._split:
            app = str(r.get("app") or "")
            if not app:
                continue
            blocked = core._norm_key(app) in blocked_keys
            cutoff4 = bool(r.get("cutoff_v4"))
            cutoff6 = bool(r.get("cutoff_v6"))
            if blocked:
                status, level = i18n_mod.tr("已断网", self._language), "danger"
            elif not self._active:
                status, level = i18n_mod.tr("已暂停", self._language), "muted"
            elif cutoff4 or cutoff6:
                fams = "/".join(x for x, k in (("IPv4", cutoff4), ("IPv6", cutoff6)) if k)
                status = i18n_mod.tr("目标不可达({fams})", self._language, fams=fams)
                level = "warn"
            else:
                status, level = i18n_mod.tr("有效", self._language), "ok"
            mode = "strict" if str(r.get("mode", "")).lower() == "strict" else "compat"
            related = bool(r.get("related"))
            group = str(r.get("group") or "")
            group_name = names.get(core._norm_key(group), "") or (Path(group).stem if group else "")
            out.append({
                "app": app,
                "name": Path(app).stem,
                "target": str(r.get("target") or r.get("ipv4") or r.get("ipv6") or ""),
                "ipv4": str(r.get("ipv4") or ""),
                "ipv6": str(r.get("ipv6") or ""),
                "proto": str(r.get("proto") or "both"),
                "mode": mode,
                "modeLabel": i18n_mod.tr("严格" if mode == "strict" else "兼容", self._language),
                "status": status,
                "level": level,
                "blocked": blocked,
                "related": related,
                "group": group,
                "groupName": group_name,
            })

        def _sort_key(x: dict):
            own = str(x.get("name") or "").lower()
            if x.get("related"):
                anchor = (str(x.get("groupName") or "") or Path(str(x.get("group") or "")).stem).lower()
                return (anchor, 1, own)
            return (own, 0, own)

        out.sort(key=_sort_key)
        return out

    @Property("QVariantList", notify=splitRulesChanged)
    def splitRules(self):
        return self._rules_view()

    @Property("QVariantList", notify=runningAppsChanged)
    def runningApps(self):
        return self._running_apps

    @Property("QVariantList", notify=appCatalogChanged)
    def appCatalog(self):
        return self._app_catalog

    @Property("QVariantList", notify=blockedAppsChanged)
    def blockedApps(self):
        return self._blocked_apps

    @Property("QVariantList", notify=adaptersChanged)
    def adapters(self):
        return self._adapters

    @Property("QVariantList", notify=connectionsChanged)
    def connections(self):
        return self._connections

    @Property("QVariantMap", notify=nicRatesChanged)
    def nicRates(self):
        return self._nic_rates

    @Property("QVariantMap", notify=trafficChanged)
    def appRates(self):
        return self._app_rates

    @Property("QVariantMap", notify=trafficChanged)
    def traffic(self):
        hist = self._nic_hist.get(self._selected_ip, {"up": [], "down": []})
        rate = self._nic_rates.get(self._selected_ip, {"up": 0.0, "down": 0.0})
        app_hist = self._app_hist.get(self._chart_app, {"up": [], "down": []})
        app_rate = self._app_bytes.get(self._chart_app, {"up": 0.0, "down": 0.0})
        sel = next((a for a in self._adapters if a.get("ip") == self._selected_ip), None)
        sel_name = str(sel.get("name") or "") if sel else ""
        tot = self._nic_totals.get(sel_name, {"up": 0, "down": 0})
        return {
            "nic": {
                "ip": self._selected_ip,
                "name": sel_name,
                "up": float(rate.get("up", 0.0)),
                "down": float(rate.get("down", 0.0)),
                "totalUp": int(tot.get("up", 0) or 0),
                "totalDown": int(tot.get("down", 0) or 0),
                "upHist": list(hist.get("up", [])),
                "downHist": list(hist.get("down", [])),
            },
            "app": {
                "path": self._chart_app,
                "name": Path(self._chart_app).stem if self._chart_app else "",
                "up": float(app_rate.get("up", 0.0)),
                "down": float(app_rate.get("down", 0.0)),
                "upHist": list(app_hist.get("up", [])),
                "downHist": list(app_hist.get("down", [])),
            },
        }

    # ------------------------------------------------------------------
    # event plumbing
    # ------------------------------------------------------------------
    def _post(self, kind: str, payload=None) -> None:
        self._events.put((kind, payload))

    def _t(self, text: str, **kwargs) -> str:
        return i18n_mod.tr(text, self._language, **kwargs)

    def _log_error(self, where: str, exc: BaseException) -> None:
        try:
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

    def _toast(self, message: str, level: str = "info") -> None:
        self._post("toast", (level, message))

    def _set_status(self, message: str) -> None:
        self._status = message
        self._post("state")

    def _poll_events(self) -> None:
        try:
            while True:
                kind, payload = self._events.get_nowait()
                if kind == "state":
                    self.stateChanged.emit()
                elif kind == "toast":
                    level, message = payload
                    self.toastRequested.emit(level, message)
                elif kind == "status":
                    self._status = str(payload)
                    self.stateChanged.emit()
                elif kind == "busy":
                    self._busy = bool(payload)
                    self.stateChanged.emit()
                elif kind == "split":
                    self._split = payload
                    self.splitRulesChanged.emit()
                    self.stateChanged.emit()
                elif kind == "inventory":
                    running, blocked = payload
                    self._running_apps = running
                    self._blocked_apps = blocked
                    self._app_catalog = core.build_app_catalog(self._installed_apps, self._running_apps)
                    self.runningAppsChanged.emit()
                    self.appCatalogChanged.emit()
                    self.blockedAppsChanged.emit()
                    self.stateChanged.emit()
                elif kind == "catalog":
                    self._installed_apps = payload
                    self._app_catalog = core.build_app_catalog(self._installed_apps, self._running_apps)
                    self.appCatalogChanged.emit()
                elif kind == "adapters":
                    self._adapters = payload
                    if not self._selected_ip or not any(a.get("ip") == self._selected_ip for a in self._adapters):
                        self._selected_ip = self._default_ip()
                    self.adaptersChanged.emit()
                    self.nicRatesChanged.emit()
                    self.stateChanged.emit()
                elif kind == "connections":
                    self._connections = payload
                    self.connectionsChanged.emit()
                elif kind == "monitor":
                    self._handle_monitor(payload)
                elif kind == "driver":
                    self._driver_status = payload
                    self.stateChanged.emit()
                elif kind == "show":
                    self.showWindowRequested.emit()
                elif kind == "hide":
                    self.hideWindowRequested.emit()
                elif kind == "quit":
                    self.quitRequested.emit()
                elif kind == "tray":
                    self._on_tray(payload)
                elif kind == "refresh_all":
                    self.refreshNics()
                    self.refreshInventory()
                elif kind == "error":
                    message = str(payload)
                    self._status = message
                    self._busy = False
                    self.stateChanged.emit()
                    self.toastRequested.emit("error", message)
        except queue.Empty:
            pass
        except Exception as e:
            self._log_error("poll_events", e)

    def _on_tray(self, event: str) -> None:
        if event == "show":
            self.showWindowRequested.emit()
        elif event == "exit":
            self.exitApp()

    # ------------------------------------------------------------------
    # startup / service / rules
    # ------------------------------------------------------------------
    def start(self) -> None:
        self._busy = True
        self.stateChanged.emit()
        threading.Thread(target=self._bootstrap_worker, name="np-qt-bootstrap", daemon=True).start()

    def _ensure_services(self) -> None:
        st = core.service_state(core.DRIVER_SVC)
        sys_path = core.driver_sys_path()
        if st == "not installed":
            core.sc("create", core.DRIVER_SVC, "type=", "kernel", "start=", "auto", "binPath=", sys_path)
        else:
            core.run_cmd(["sc.exe", "config", core.DRIVER_SVC, "start=", "auto", "binPath=", sys_path])
        code, out = core.sc("start", core.DRIVER_SVC)
        if code not in (0, 1056):
            raise RuntimeError(self._t("驱动启动失败({code}): {out}", code=code, out=out))
        if core.service_state(core.AGENT_SVC) == "not installed":
            setup = core.wfp_setup_path()
            code, out = core.run_cmd([setup, "install-service"])
            if code != 0:
                raise RuntimeError(self._t("安装过滤服务失败({code}): {out}", code=code, out=out))
        code, out = core.sc("start", core.AGENT_SVC)
        if code not in (0, 1056):
            raise RuntimeError(self._t("过滤服务启动失败({code}): {out}", code=code, out=out))

    def _probe_driver(self) -> dict:
        try:
            h = rulectl.open_device()
            try:
                s = rulectl.ioctl(h, rulectl.IOCTL_NETPICKER_GET_STATUS, rulectl.Status())
            finally:
                rulectl.CloseHandle(h)
            return {
                "ok": True,
                "version": int(s.driverVersion),
                "rulesLoaded": int(s.rulesLoaded),
                "bfeReady": int(s.bfeReady),
                "packetsRewritten": int(s.packetsRewritten),
                "packetsBlocked": int(s.packetsBlocked),
                "authHits": int(s.authConnectV4Hits + s.authConnectV6Hits),
                "bindHits": int(s.bindRedirectV4Hits + s.bindRedirectV6Hits),
            }
        except Exception:
            return {"ok": False, "version": 0, "rulesLoaded": 0, "bfeReady": 0,
                    "packetsRewritten": 0, "packetsBlocked": 0, "authHits": 0, "bindHits": 0}

    def _bootstrap_worker(self) -> None:
        try:
            with self._ops_lock:
                self._post("status", self._t("正在初始化 WFP 驱动与过滤服务..."))
                self._ensure_services()
                split = core.load_rules()
                blocked = core.load_blocked()
                split, blocked, _bf_added = self._backfill_now(split, blocked, include_static=True)
                if split and core.apply_cutoff(split):
                    core.save_rules(split)
                combined = core.merge_rules(split, blocked)
                if combined:
                    core.push_rules(combined)
                    self._pushed_sig = rulectl.rules_signature(combined)
                    self._active = True
                else:
                    core.clear_driver_rules()
                    self._pushed_sig = None
                    self._active = False
                self._split = split
                self._blocked = blocked
                try:
                    settings = core.load_settings()
                    exists = core.autostart_exists()
                    if bool(settings.get("autostart", False)) != exists:
                        settings["autostart"] = exists
                        core.save_settings(settings)
                    self._settings = settings
                except Exception:
                    pass
                self._driver_status = self._probe_driver()
                n = len(combined)
            self._post("split", self._split)
            self._post("driver", self._driver_status)
            self._post("busy", False)
            self._post("status", self._t("已恢复 {n} 条规则，分流引擎运行中", n=n)
                       if n else self._t("服务就绪，等待添加应用"))
            self._post("refresh_all")
        except Exception as e:
            self._log_error("bootstrap", e)
            self._post("busy", False)
            self._post("error", self._t("初始化失败: {e}", e=e))

    def _apply_lists(self, split: list[dict], blocked: list[dict], push: bool = True) -> list[dict]:
        """Push/save a new state. Caller holds _ops_lock."""
        combined = core.merge_rules(split, blocked)
        if len(combined) > core.MAX_RULES:
            raise ValueError(self._t(
                "规则数量 {n} 超过驱动上限 {max}，请移除部分应用",
                n=len(combined), max=core.MAX_RULES))
        if push:
            if combined:
                self._ensure_services()
                core.push_rules(combined)
                self._pushed_sig = rulectl.rules_signature(combined)
                self._active = True
            else:
                core.clear_driver_rules()
                self._pushed_sig = None
                self._active = False
        core.save_rules(split)
        core.save_blocked(blocked)
        self._split = split
        self._blocked = blocked
        self._driver_status = self._probe_driver()
        return combined

    def _backfill_now(self, split: list[dict], blocked: list[dict],
                      include_static: bool = False) -> tuple[list[dict], list[dict], int]:
        """Back-fill existing bindings with newly discovered helpers/services.
        Caller holds _ops_lock.  Returns (split, blocked, added_count)."""
        try:
            new_split, new_blocked, added, uncovered = core.backfill_bound_apps(
                split, blocked, include_static=include_static)
        except Exception as e:
            self._log_error("backfill_bound_apps", e)
            return split, blocked, 0
        self._uncovered_processes = uncovered
        if added:
            try:
                core.save_rules(new_split)
                core.save_blocked(new_blocked)
            except Exception as e:
                self._log_error("backfill_save", e)
        return new_split, new_blocked, len(added)

    def _runtime_sweep(self) -> None:
        """Periodically re-check running processes/descendants/services for
        already-bound apps and back-fill missing rules (bounded by budget)."""
        if self._demo or self._exiting or self._runtime_busy or self._busy or not self._active:
            return
        now = time.time()
        if now - self._runtime_ts < 4.0:
            return
        self._runtime_ts = now
        self._runtime_busy = True

        def work():
            try:
                with self._ops_lock:
                    if self._exiting or not self._active:
                        return
                    split = core.load_rules()
                    blocked = core.load_blocked()
                    try:
                        new_split, new_blocked, added, uncovered = core.backfill_bound_apps(
                            split, blocked, include_static=False)
                    except Exception as e:
                        self._log_error("runtime_sweep", e)
                        return
                    self._uncovered_processes = uncovered
                    if added:
                        self._apply_lists(new_split, new_blocked, push=True)
                        self._post("split", self._split)
                        self._post("driver", self._driver_status)
                        self._post("status", self._t(
                            "已自动补充 {n} 个关联/运行中进程规则", n=len(added)))
                        self._post("refresh_all")
                    self._post("state")
            except Exception as e:
                self._log_error("runtime_sweep", e)
            finally:
                self._runtime_busy = False
        threading.Thread(target=work, name="np-qt-runtime", daemon=True).start()

    def _abort_connections(self, app: str = "") -> None:
        if self._demo or self._exiting or self._abort_busy:
            return
        app_key = core._norm_key(app) if app else ""
        stale_all = [dict(r) for r in self._stale_connections]
        if app_key:
            target = [
                r for r in stale_all
                if app_key in (
                    core._norm_key(r.get("app") or ""),
                    core._norm_key(r.get("path") or ""),
                    core._norm_key(r.get("group") or ""),
                )
            ]
        else:
            target = stale_all
        paths: list[str] = []
        for r in target:
            p = str(r.get("path") or r.get("app") or "").strip()
            if p and p not in paths:
                paths.append(p)
        if app_key and "\\" in app:
            if not any(core._norm_key(p) == app_key for p in paths):
                paths.append(app)
        if not paths and not target:
            self._toast(self._t("当前没有需要断开的旧连接"), "info")
            return
        self._abort_busy = True
        n_rows = len(target)

        def work():
            try:
                core.abort_app_flows(paths)
                killed = core.abort_tcp_connections(target)
                self._monitor_ts = 0.0
                msg = self._t(
                    "已请求断开 {n} 个旧连接，应用将按当前规则重新连接",
                    n=n_rows or len(paths))
                if killed:
                    msg += self._t("（已直接终止 {k} 个连接）", k=killed)
                self._post("status", msg)
                self._toast(msg, "success")
                self._post("state")
            except Exception as e:
                self._log_error("abort_connections", e)
                self._toast(self._t("断开旧连接失败: {e}", e=e), "error")
            finally:
                self._abort_busy = False
        threading.Thread(target=work, name="np-qt-abort", daemon=True).start()

    @Slot()
    def abortStaleConnections(self) -> None:
        self._abort_connections("")

    @Slot(str)
    def abortAppFlows(self, app: str) -> None:
        self._abort_connections(str(app or ""))

    def _default_ip(self) -> str:
        # Prefer the NIC already used by saved rules so new bindings stay on
        # the same target after a restart.
        counts: dict[str, int] = {}
        for r in self._split:
            for t in core.rule_targets(r):
                counts[t] = counts.get(t, 0) + 1
        if counts:
            best = max(counts.items(), key=lambda kv: kv[1])[0]
            for a in self._adapters:
                if a.get("ip") == best:
                    return str(a.get("ip") or "")
        for a in self._adapters:
            if a.get("up") and a.get("kind") in ("wired", "usb"):
                return str(a.get("ip") or "")
        for a in self._adapters:
            if a.get("up"):
                return str(a.get("ip") or "")
        return str(self._adapters[0].get("ip") or "") if self._adapters else ""

    def _pick_adapter(self, ip: str = "") -> dict | None:
        want = str(ip or self._selected_ip or "")
        if want:
            for a in self._adapters:
                if a.get("ip") == want:
                    return a
        for a in self._adapters:
            if a.get("up") and a.get("kind") in ("wired", "usb"):
                return a
        return self._adapters[0] if self._adapters else None

    def _split_rule_for(self, app: str, adapter: dict) -> dict:
        ip = str(adapter.get("ip") or "")
        rule = rulectl._normalize_rule(app, ip, "both", "strict")
        v6 = str(adapter.get("ipv6") or "")
        if v6:
            rule["ipv6"] = v6
        luid = int(adapter.get("luid") or 0)
        if luid:
            rule["ifLuid"] = luid
        if adapter.get("name"):
            rule["ifaceName"] = str(adapter["name"])
        return rule

    # ------------------------------------------------------------------
    # public slots: navigation / NIC / chart
    # ------------------------------------------------------------------
    @Slot(str)
    def selectNic(self, ip: str) -> None:
        if not ip:
            return
        if ip != self._selected_ip:
            self._selected_ip = ip
            self.stateChanged.emit()
            self.nicRatesChanged.emit()
            self.trafficChanged.emit()

    @Slot(str)
    def setChartApp(self, path: str) -> None:
        path = str(path or "")
        if path == self._chart_app:
            return
        self._chart_app = path
        self.trafficChanged.emit()
        self.stateChanged.emit()

    @Slot()
    def refreshNics(self) -> None:
        def work():
            try:
                adapters = core.enumerate_adapters()
                out = []
                for a in adapters:
                    out.append({
                        "id": a.id, "name": a.name, "description": a.description,
                        "ip": a.ip, "ipv6": a.ipv6, "status": a.status,
                        "kind": a.kind, "luid": int(a.luid),
                        "ifIndex": int(a.if_index), "up": bool(a.is_up),
                        "kindLabel": {"wired": "有线", "usb": "USB", "wifi": "Wi-Fi",
                                      "virtual": "虚拟", "other": "其他"}.get(a.kind, a.kind),
                    })
                self._post("adapters", out)
            except Exception as e:
                self._log_error("refresh_nics", e)
                self._toast(self._t("刷新网卡失败: {e}", e=e), "error")
        threading.Thread(target=work, daemon=True).start()

    @Slot()
    def refreshInventory(self) -> None:
        if self._demo or self._inventory_busy:
            return
        self._inventory_busy = True

        def work():
            try:
                blocked = core.load_blocked()
                running = core.list_running_apps(blocked)
                blocked_view = core.blocked_apps_with_status(blocked)
                self._post("inventory", (running, blocked_view))
            except Exception as e:
                self._log_error("refresh_inventory", e)
            finally:
                self._inventory_busy = False
        threading.Thread(target=work, daemon=True).start()

    @Slot()
    def refreshCatalog(self) -> None:
        if self._demo or self._catalog_busy:
            return
        self._catalog_busy = True

        def work():
            try:
                self._post("catalog", core.list_installed_apps())
            except Exception as e:
                self._log_error("refresh_catalog", e)
            finally:
                self._catalog_busy = False
        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------------
    # public slots: split routing
    # ------------------------------------------------------------------
    @Slot()
    def toggleActive(self) -> None:
        if self._active:
            self.stopRules()
        else:
            self.startRules()

    @Slot()
    def startRules(self) -> None:
        def work():
            self._post("busy", True)
            try:
                with self._ops_lock:
                    split = core.load_rules()
                    blocked = core.load_blocked()
                    split, blocked, _bf_added = self._backfill_now(split, blocked, include_static=True)
                    if split and core.apply_cutoff(split):
                        core.save_rules(split)
                    combined = core.merge_rules(split, blocked)
                    if not combined:
                        self._active = False
                        self._pushed_sig = None
                        core.clear_driver_rules()
                        self._post("busy", False)
                        self._post("status", self._t("没有可生效的规则，请先添加应用"))
                        return
                    self._ensure_services()
                    core.push_rules(combined)
                    self._pushed_sig = rulectl.rules_signature(combined)
                    self._split = split
                    self._blocked = blocked
                    self._active = True
                    self._driver_status = self._probe_driver()
                    n = len(combined)
                self._post("split", self._split)
                self._post("driver", self._driver_status)
                self._post("busy", False)
                self._post("status", self._t("{n} 条规则已生效", n=n))
                self._toast(self._t("分流与断网规则已启动"), "success")
            except Exception as e:
                self._log_error("start_rules", e)
                self._post("busy", False)
                self._post("error", self._t("启动失败: {e}", e=e))
        threading.Thread(target=work, daemon=True).start()

    @Slot()
    def stopRules(self) -> None:
        def work():
            self._post("busy", True)
            try:
                with self._ops_lock:
                    self._active = False
                    self._pushed_sig = None
                    core.clear_driver_rules()
                    self._driver_status = self._probe_driver()
                self._post("driver", self._driver_status)
                self._post("busy", False)
                self._post("status", self._t("已暂停全部规则，当前网络不受 NetPicker 限制"))
                self._toast(self._t("已暂停全部规则"), "info")
            except Exception as e:
                self._log_error("stop_rules", e)
                self._post("busy", False)
                self._post("error", self._t("暂停失败: {e}", e=e))
        threading.Thread(target=work, daemon=True).start()

    @Slot("QVariantList")
    def addApps(self, paths) -> None:
        self._add_paths(paths, "")

    @Slot("QVariantList", str)
    def addAppsToNic(self, paths, ip: str) -> None:
        self._add_paths(paths, ip)

    def _add_paths(self, paths, ip: str) -> None:
        raw = _urls_to_paths(paths)
        if not raw:
            return

        def work():
            self._post("busy", True)
            try:
                with self._ops_lock:
                    adapter = self._pick_adapter(ip)
                    if not adapter:
                        raise RuntimeError(self._t("没有可用的网卡，请先刷新网卡"))
                    split = core.load_rules()
                    blocked = core.load_blocked()
                    seen_req: set[str] = set()
                    added_mains: list[dict] = []
                    added_related: list[dict] = []
                    removed_block = 0
                    limited = False
                    for p in raw:
                        app = core.normalize_app_path(p)
                        if not app:
                            continue
                        if not os.path.isfile(app):
                            raise RuntimeError(self._t("文件不存在: {app}", app=app))
                        if core._norm_key(app) == core._norm_key(sys.executable):
                            raise RuntimeError(self._t("不能绑定 NetPicker 自身"))
                        key = core._norm_key(app)
                        if key in seen_req:
                            continue
                        seen_req.add(key)
                        # Binding a blocked app to a NIC lifts its block group first.
                        if any(core._norm_key(e.get("app", "")) == key for e in blocked):
                            blocked, removed_entries = core.remove_blocked_cascade(blocked, app)
                            removed_block += len(removed_entries)
                        split, added_rules, _removed_rules, lim = core.add_split_with_related(
                            split, blocked, app, lambda a: self._split_rule_for(a, adapter),
                        )
                        if lim:
                            limited = True
                        for r in added_rules:
                            if r.get("related"):
                                added_related.append(r)
                            else:
                                added_mains.append(r)
                    if not added_mains:
                        self._post("busy", False)
                        return
                    if split and core.apply_cutoff(split):
                        pass
                    combined = self._apply_lists(split, blocked, push=True)
                    n = len(combined)
                self._post("split", self._split)
                self._post("driver", self._driver_status)
                self._post("busy", False)
                self._post("refresh_all")
                main_names = [Path(r.get("app", "")).stem for r in added_mains]
                rel_names = [Path(r.get("app", "")).stem for r in added_related]
                nic = f"{adapter.get('name')} ({adapter.get('ip')})"
                sep = self._t("、")
                etc = self._t(" 等")
                if rel_names:
                    shown = sep.join(rel_names[:5]) + (etc if len(rel_names) > 5 else "")
                    msg = self._t(
                        "已绑定 {mains} 及 {n} 个关联程序（{shown}）到 {nic}",
                        mains=sep.join(main_names), n=len(rel_names), shown=shown, nic=nic)
                else:
                    msg = self._t("已绑定 {mains} 到 {nic}",
                                  mains=sep.join(main_names), nic=nic)
                if removed_block:
                    msg += self._t("，并从断网列表恢复 {n} 个", n=removed_block)
                if limited:
                    msg += self._t(
                        "（受 {max} 条规则上限限制，部分关联程序未加入）",
                        max=core.MAX_RULES)
                self._post("status", msg)
                main_label = sep.join(main_names[:2]) + (etc if len(main_names) > 2 else "")
                if rel_names:
                    toast_msg = self._t(
                        "已绑定 {names} 及 {n} 个关联程序到目标网卡",
                        names=main_label, n=len(rel_names))
                else:
                    toast_msg = self._t("已绑定 {names} 到目标网卡", names=main_label)
                self._toast(toast_msg, "success")
            except Exception as e:
                self._log_error("add_apps", e)
                self._post("busy", False)
                self._post("error", self._t("添加失败: {e}", e=e))
        threading.Thread(target=work, daemon=True).start()

    @Slot(str)
    def removeApp(self, app: str) -> None:
        def work():
            self._post("busy", True)
            try:
                with self._ops_lock:
                    split, removed = core.remove_split_cascade(core.load_rules(), app)
                    blocked = core.load_blocked()
                    combined = self._apply_lists(split, blocked, push=self._active)
                    n = len(combined)
                self._post("split", self._split)
                self._post("driver", self._driver_status)
                self._post("busy", False)
                self._post("refresh_all")
                base_name = Path(app).stem
                extra = max(0, len(removed) - 1)
                if extra:
                    self._post("status", self._t(
                        "已移除绑定: {base} 及 {extra} 个关联程序",
                        base=base_name, extra=extra))
                    self._toast(self._t(
                        "已移除 {base} 及其 {extra} 个关联程序的绑定",
                        base=base_name, extra=extra), "info")
                else:
                    self._post("status", self._t("已移除绑定: {base}", base=base_name))
                    self._toast(self._t("已移除绑定: {base}", base=base_name), "info")
            except Exception as e:
                self._log_error("remove_app", e)
                self._post("busy", False)
                self._post("error", self._t("移除失败: {e}", e=e))
        threading.Thread(target=work, daemon=True).start()

    @Slot(str)
    def toggleMode(self, app: str) -> None:
        def work():
            self._post("busy", True)
            try:
                with self._ops_lock:
                    key = core._norm_key(app)
                    split = core.load_rules()
                    target = None
                    for r in split:
                        if core._norm_key(r.get("app", "")) == key:
                            target = r
                            break
                    if target is None:
                        self._post("busy", False)
                        return
                    new_mode = "compat" if str(target.get("mode", "compat")).lower() == "strict" else "strict"
                    extra = 0
                    if target.get("related"):
                        target["mode"] = new_mode
                    else:
                        # Toggle the main rule together with its auto-added group helpers
                        # so the whole product uses one consistent mode.
                        for r in split:
                            rk = core._norm_key(r.get("app", ""))
                            if rk == key:
                                r["mode"] = new_mode
                            elif r.get("related") and core._norm_key(r.get("group", "")) == key:
                                r["mode"] = new_mode
                                extra += 1
                    self._apply_lists(split, core.load_blocked(), push=self._active)
                self._post("split", self._split)
                self._post("driver", self._driver_status)
                self._post("busy", False)
                label = self._t("严格" if new_mode == "strict" else "兼容")
                suffix = self._t(" 及 {extra} 个关联程序", extra=extra) if extra else ""
                app_stem = Path(app).stem
                self._post("status", self._t(
                    "{name}{suffix} 已切换为{mode}模式（需重启应用生效）",
                    name=app_stem, suffix=suffix, mode=label))
                self._toast(self._t(
                    "{name}{suffix} → {mode}模式",
                    name=app_stem, suffix=suffix, mode=label), "info")
            except Exception as e:
                self._log_error("toggle_mode", e)
                self._post("busy", False)
                self._post("error", self._t("切换模式失败: {e}", e=e))
        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------------
    # public slots: app cutoff
    # ------------------------------------------------------------------
    @Slot(str)
    def blockApp(self, path: str) -> None:
        self._block_paths([path])

    @Slot("QVariantList")
    def blockApps(self, paths) -> None:
        self._block_paths([str(p) for p in (paths or [])])

    def _block_paths(self, paths: list[str]) -> None:
        paths = _urls_to_paths(paths)
        if not paths:
            return

        def work():
            self._post("busy", True)
            try:
                with self._ops_lock:
                    blocked = core.load_blocked()
                    split = core.load_rules()
                    seen_req: set[str] = set()
                    added: list[dict] = []
                    limited = False
                    for p in paths:
                        app = core.normalize_app_path(p)
                        if not app:
                            continue
                        if getattr(sys, "frozen", False) and core._norm_key(app) == core._norm_key(sys.executable):
                            raise RuntimeError(self._t("不能切断 NetPicker 自身的网络"))
                        if Path(app).stem.lower() == "netpickerwfpagent":
                            raise RuntimeError(self._t("不能切断 NetPicker 过滤服务"))
                        if not os.path.isfile(app):
                            raise RuntimeError(self._t("文件不存在: {app}", app=app))
                        key = core._norm_key(app)
                        if key in seen_req:
                            continue
                        seen_req.add(key)
                        # Step 1: add the main entry itself (or keep existing one).
                        out, added_main = core.add_blocked_with_related(
                            blocked, app, max_related=0,
                        )
                        combined_len = len(core.merge_rules(split, out))
                        if combined_len > core.MAX_RULES:
                            raise RuntimeError(self._t(
                                "规则数量超过驱动上限 {max}，请先移除部分断网或分流应用",
                                max=core.MAX_RULES))
                        # Step 2: bundle helper executables shipped with the same app,
                        # bounded by the remaining driver rule budget.  A helper that
                        # already has a split rule is still blocked (block wins, net
                        # rule count stays the same); its split rule resumes after unblock.
                        existing_keys = {core._norm_key(e.get("app", "")) for e in out}
                        split_keys = {core._norm_key(r.get("app", "")) for r in split}
                        wanted = [
                            r for r in core.find_related_executables(app)
                            if core._norm_key(r) not in existing_keys
                            and core._norm_key(r) != key
                        ]
                        room = max(0, core.MAX_RULES - combined_len)
                        take = 0
                        for rel in wanted:
                            cost = 0 if core._norm_key(rel) in split_keys else 1
                            if cost > room:
                                break
                            room -= cost
                            take += 1
                        if take < len(wanted):
                            limited = True
                        out, added_rel = core.add_blocked_with_related(
                            out, app, max_related=take,
                        )
                        blocked = out
                        added.extend(added_main)
                        added.extend(added_rel)
                    if not added:
                        self._post("busy", False)
                        self._post("status", self._t("所选应用及其关联进程已在断网列表中"))
                        return
                    self._apply_lists(split, blocked, push=True)
                self._post("split", self._split)
                self._post("driver", self._driver_status)
                self._post("busy", False)
                self._post("refresh_all")
                main_names = [e["name"] for e in added if not e.get("related")]
                rel_names = [e["name"] for e in added if e.get("related")]
                sep = self._t("、")
                etc = self._t(" 等")
                note = (self._t("（受 {max} 条规则上限限制，部分关联程序未加入）",
                                max=core.MAX_RULES) if limited else "")
                if main_names and rel_names:
                    shown = sep.join(rel_names[:5]) + (etc if len(rel_names) > 5 else "")
                    self._post("status", self._t(
                        "已切断联网: {mains}，并自动加入 {n} 个关联程序（{shown}）{note}",
                        mains=sep.join(main_names), n=len(rel_names), shown=shown, note=note))
                    main_label = sep.join(main_names[:2]) + (etc if len(main_names) > 2 else "")
                    self._toast(self._t(
                        "已切断 {names} 及 {n} 个关联程序的联网",
                        names=main_label, n=len(rel_names)), "danger")
                elif rel_names:
                    shown = sep.join(rel_names[:5]) + (etc if len(rel_names) > 5 else "")
                    self._post("status", self._t(
                        "已自动加入 {n} 个关联程序: {shown}{note}",
                        n=len(rel_names), shown=shown, note=note))
                    self._toast(self._t(
                        "已自动加入 {n} 个关联程序并切断联网", n=len(rel_names)), "danger")
                else:
                    names = sep.join(main_names)
                    self._post("status", self._t(
                        "已切断联网: {names}（新连接与已有连接均已阻断）{note}",
                        names=names, note=note))
                    self._toast(self._t("已切断 {names} 的联网", names=names), "danger")
            except Exception as e:
                self._log_error("block_apps", e)
                self._post("busy", False)
                self._post("error", self._t("断网失败: {e}", e=e))
        threading.Thread(target=work, daemon=True).start()

    @Slot(str)
    def unblockApp(self, app: str) -> None:
        def work():
            self._post("busy", True)
            try:
                with self._ops_lock:
                    blocked, removed = core.remove_blocked_cascade(core.load_blocked(), app)
                    split = core.load_rules()
                    self._apply_lists(split, blocked, push=self._active)
                self._post("split", self._split)
                self._post("driver", self._driver_status)
                self._post("busy", False)
                self._post("refresh_all")
                base_name = Path(app).stem
                extra = max(0, len(removed) - 1)
                if extra:
                    self._post("status", self._t(
                        "已恢复联网: {base} 及 {extra} 个关联程序",
                        base=base_name, extra=extra))
                    self._toast(self._t(
                        "已恢复 {base} 及其 {extra} 个关联程序的联网",
                        base=base_name, extra=extra), "success")
                else:
                    self._post("status", self._t("已恢复联网: {base}", base=base_name))
                    self._toast(self._t("已恢复 {base} 的联网", base=base_name), "success")
            except Exception as e:
                self._log_error("unblock_app", e)
                self._post("busy", False)
                self._post("error", self._t("恢复失败: {e}", e=e))
        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------------
    # settings / window / exit
    # ------------------------------------------------------------------
    @Slot(bool)
    def setAutostart(self, enabled: bool) -> None:
        def work():
            try:
                code, out = core.set_autostart(bool(enabled))
                if code != 0:
                    raise RuntimeError(out or f"exit {code}")
                with self._ops_lock:
                    data = core.load_settings()
                    data["autostart"] = bool(enabled)
                    data["minimize_to_tray"] = bool(self._settings.get("minimize_to_tray", False))
                    core.save_settings(data)
                    self._settings = data
                self._post("state")
                self._toast(self._t("已开启开机自动启动" if enabled else "已关闭开机自动启动"), "success")
            except Exception as e:
                self._log_error("set_autostart", e)
                self._post("error", self._t("设置开机自启失败: {e}", e=e))
        threading.Thread(target=work, daemon=True).start()

    @Slot(bool)
    def setMinimizeToTray(self, enabled: bool) -> None:
        try:
            data = core.load_settings()
            data["minimize_to_tray"] = bool(enabled)
            data["autostart"] = bool(self._settings.get("autostart", False))
            core.save_settings(data)
            self._settings = data
            self.stateChanged.emit()
            self._toast(self._t("关闭窗口时将最小化到托盘" if enabled else "关闭窗口时将退出并释放规则"), "info")
        except Exception as e:
            self._log_error("set_minimize_to_tray", e)
            self.toastRequested.emit("error", self._t("保存设置失败: {e}", e=e))

    @Slot(result=str)
    def closeAction(self) -> str:
        if self._exiting:
            return "quit"
        if bool(self._settings.get("minimize_to_tray", False)) and self._tray_ok:
            return "tray"
        if self._active or core.merge_rules(self._split, self._blocked):
            return "confirm"
        return "quit"

    @Slot()
    def exitApp(self) -> None:
        if self._exiting:
            return
        self._exiting = True
        self._busy = True
        self.stateChanged.emit()

        def work():
            try:
                self._save_traffic()
            except Exception:
                pass
            try:
                with self._ops_lock:
                    core.clear_driver_rules()
                    self._active = False
                    self._pushed_sig = None
            except Exception as e:
                self._log_error("exit_clear", e)
            try:
                self._watchdog_stop.set()
                self._watchdog_wake.set()
                if self._tray is not None:
                    self._tray.stop()
                    self._tray = None
            except Exception:
                pass
            self._post("quit")
        threading.Thread(target=work, name="np-qt-exit", daemon=True).start()

    def finalize_exit(self) -> None:
        try:
            self._exiting = True
            try:
                self._save_traffic()
            except Exception:
                pass
            self._watchdog_stop.set()
            self._watchdog_wake.set()
            if self._tray is not None:
                self._tray.stop()
                self._tray = None
        except Exception:
            pass

    # ------------------------------------------------------------------
    # icons / traffic / monitor / watchdog
    # ------------------------------------------------------------------
    @Slot(str, result=str)
    def iconUrl(self, path: str) -> str:
        path = str(path or "")
        if not path or not os.path.isfile(path):
            return ""
        key = core._norm_key(path)
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            mtime = 0
        cached = self._icon_cache.get(key)
        if cached and cached[0] == mtime:
            return cached[1]
        try:
            outdir = os.path.join(rulectl.STATE_DIR, "icons")
            fname = hashlib.sha1(f"{key}|{mtime}".encode("utf-8", "ignore")).hexdigest()[:20] + ".png"
            out = os.path.join(outdir, fname)
            if not os.path.exists(out):
                os.makedirs(outdir, exist_ok=True)
                img = self._load_app_icon(path)
                if img is None:
                    return ""
                if not img.save(out, "PNG"):
                    return ""
            url = QUrl.fromLocalFile(out).toString()
            self._icon_cache[key] = (mtime, url)
            return url
        except Exception as e:
            self._log_error("icon_url", e)
            return ""

    def _load_app_icon(self, path: str) -> QImage | None:
        try:
            shell32, user32 = _shell_icon_api()
            info = _SHFILEINFOW()
            got = shell32.SHGetFileInfoW(
                os.path.normpath(path), 0, ctypes.byref(info), ctypes.sizeof(info), 0x100
            )
            if not got or not info.hIcon:
                return None
            try:
                img = QImage.fromHICON(info.hIcon)
            finally:
                user32.DestroyIcon(info.hIcon)
            return None if img.isNull() else img
        except Exception:
            return None

    def _sample_nics(self) -> None:
        if core.psutil is None:
            return
        try:
            counters = core.psutil.net_io_counters(pernic=True)
        except Exception:
            return
        now = time.time()
        rates = {}
        dirty = False
        for a in self._adapters:
            name = str(a.get("name") or "")
            ip = str(a.get("ip") or "")
            io = counters.get(name)
            if io is None:
                for k, v in counters.items():
                    if k.lower() == name.lower():
                        io = v
                        break
            if io is None:
                continue
            prev = self._last_nic_io.get(name)
            up = down = 0.0
            if prev:
                dt = max(0.001, now - prev["ts"])
                d_sent = max(0, io.bytes_sent - prev["sent"])
                d_recv = max(0, io.bytes_recv - prev["recv"])
                up = d_sent / dt
                down = d_recv / dt
                if d_sent or d_recv:
                    tot = self._nic_totals.setdefault(name, {"up": 0, "down": 0})
                    tot["up"] = int(tot.get("up", 0)) + int(d_sent)
                    tot["down"] = int(tot.get("down", 0)) + int(d_recv)
                    dirty = True
            self._last_nic_io[name] = {"sent": io.bytes_sent, "recv": io.bytes_recv, "ts": now}
            tot = self._nic_totals.get(name) or {"up": 0, "down": 0}
            rates[ip] = {"up": up, "down": down, "total": io.bytes_sent + io.bytes_recv,
                         "totalUp": int(tot.get("up", 0)), "totalDown": int(tot.get("down", 0))}
            hist = self._nic_hist.setdefault(ip, {"up": deque(maxlen=60), "down": deque(maxlen=60)})
            hist["up"].append(up)
            hist["down"].append(down)
        if dirty and now - self._traffic_save_ts >= 5.0 and not self._demo:
            self._save_traffic()
        if rates:
            self._nic_rates = rates
            self.nicRatesChanged.emit()
            self.trafficChanged.emit()

    def _save_traffic(self) -> None:
        if self._demo:
            return
        try:
            core.save_traffic_stats({"nics": dict(self._nic_totals)})
            self._traffic_save_ts = time.time()
        except Exception as e:
            self._log_error("save_traffic_stats", e)

    @Slot()
    def resetTrafficStats(self) -> None:
        """Zero the cumulative per-NIC counters (does not touch live rates/rules)."""
        try:
            self._nic_totals = {}
            if not self._demo:
                core.save_traffic_stats({"nics": {}})
                self._traffic_save_ts = time.time()
            self.trafficChanged.emit()
            self.nicRatesChanged.emit()
            self._toast(self._t("已重置累计流量统计"), "success")
        except Exception as e:
            self._log_error("reset_traffic_stats", e)
            self._toast(self._t("重置流量统计失败: {e}", e=e), "error")

    def _tick(self) -> None:
        if self._exiting:
            return
        self._sample_nics()
        self._driver_status = self._probe_driver()
        self.stateChanged.emit()
        if self._auto_refresh:
            self._monitor_tick()
            self._runtime_sweep()

    def _notify_stale(self, stale: list[dict]) -> None:
        apps = sorted({
            core._norm_key(r.get("app") or r.get("path") or "")
            for r in (stale or [])
            if r.get("app") or r.get("path")
        })
        sig = tuple(apps)
        if not sig:
            self._stale_sig = ()
            return
        if sig == self._stale_sig:
            return
        self._stale_sig = sig
        msg = self._t(
            "检测到 {n} 个应用仍有旧连接未走目标网卡，请重启应用或点击“断开旧连接”",
            n=len(sig))
        self._toast(msg, "danger")
        self._post("status", msg)

    def _monitor_tick(self) -> None:
        if self._exiting or self._monitor_busy:
            return
        now = time.time()
        if now - self._monitor_ts < 1.2:
            return
        names = [str(r.get("app") or "") for r in self._split if r.get("app")]
        if not names and not self._chart_app:
            if self._stale_connections or self._stale_sig:
                self._stale_connections = []
                self._stale_sig = ()
                self.stateChanged.emit()
            return
        self._monitor_busy = True
        self._monitor_ts = now
        chart_app = self._chart_app
        active_now = self._active
        split_snapshot = list(self._split)
        blocked_snapshot = list(self._blocked)
        apps: list[str] = []
        seen_apps: set[str] = set()
        for r in split_snapshot:
            app = str(r.get("app") or "")
            if app and app not in seen_apps:
                seen_apps.add(app)
                apps.append(app)

        def work():
            rows, err, samples_by_app = [], None, {}
            stale: list[dict] = []
            try:
                rows = core.get_connections_snapshot(names)
            except Exception as e:
                err = str(e)
            if active_now:
                try:
                    stale = core.find_stale_connections(split_snapshot, blocked_snapshot, rows)
                except Exception as e:
                    self._log_error("find_stale_connections", e)
            # Sample every bound rule, not just the first 10: a main app can sit
            # behind a long block of related helper rules and must still show
            # its live throughput.  Match complete paths, never just file names.
            for app in apps:
                try:
                    app_key = core._norm_key(app)
                    app_rows = [x for x in rows if core._norm_key(x.get("path", "")) == app_key]
                    if not app_rows:
                        continue
                    samples = core.sample_app_bytes(app_rows)
                    if samples:
                        samples_by_app[app] = samples
                except Exception:
                    continue
            self._post("monitor", (rows, err, samples_by_app, chart_app, time.time(), stale))
        threading.Thread(target=work, name="np-qt-monitor", daemon=True).start()

    def _handle_monitor(self, payload) -> None:
        self._monitor_busy = False
        if len(payload) >= 6:
            rows, err, samples_by_app, chart_app, now, stale = payload[:6]
        else:
            rows, err, samples_by_app, chart_app, now = payload[:5]
            stale = []
        self._connections = rows[:300]
        self.connectionsChanged.emit()
        old_stale = self._stale_connections
        self._stale_connections = [dict(x) for x in (stale or [])]
        if self._stale_connections != old_stale:
            self.stateChanged.emit()
        self._notify_stale(self._stale_connections)
        if err:
            self._status = self._t("读取连接失败: {err}", err=err)
            self.stateChanged.emit()
        # Per-app throughput: unlisted apps drop to 0 immediately.
        rates: dict = {}
        for app in samples_by_app:
            sent = sum(v[0] for v in samples_by_app[app].values())
            recv = sum(v[1] for v in samples_by_app[app].values())
            prev = self._app_bytes.get(app)
            up = down = 0.0
            if prev:
                dt = max(0.001, now - prev.get("ts", now))
                up = max(0.0, (sent - prev.get("sent", sent)) / dt)
                down = max(0.0, (recv - prev.get("recv", recv)) / dt)
            self._app_bytes[app] = {"sent": sent, "recv": recv, "ts": now}
            rates[app] = {"up": up, "down": down}
        for app in list(self._app_bytes):
            if app not in rates:
                self._app_bytes.pop(app, None)
        self._app_rates = rates
        if chart_app:
            hist = self._app_hist.setdefault(chart_app, {"up": deque(maxlen=60), "down": deque(maxlen=60)})
            r = rates.get(chart_app, {"up": 0.0, "down": 0.0})
            hist["up"].append(r["up"])
            hist["down"].append(r["down"])
        self.trafficChanged.emit()

    def _watchdog_loop(self) -> None:
        while not self._watchdog_stop.is_set():
            try:
                if self._active and not self._exiting:
                    self._watchdog_tick()
            except Exception as e:
                self._watchdog_error(f"{type(e).__name__}: {e}")
            self._watchdog_wake.wait(core.WATCHDOG_INTERVAL)
            self._watchdog_wake.clear()

    def _watchdog_error(self, message: str) -> None:
        now = time.time()
        if message != self._watchdog_last_err or now - self._watchdog_last_err_ts >= 30:
            self._watchdog_last_err = message
            self._watchdog_last_err_ts = now
            self._log_error("watchdog", RuntimeError(message))
            self._post("status", self._t("网卡状态同步失败: {message}", message=message))

    def _watchdog_tick(self) -> None:
        snap = core.adapters_mod.snapshot_interfaces()
        if not snap:
            return
        pushed = False
        changed = False
        count = 0
        with self._ops_lock:
            if not self._active or self._exiting:
                return
            split = core.load_rules()
            blocked = core.load_blocked()
            changed = core.apply_cutoff(split, snap)
            combined = core.merge_rules(split, blocked)
            sig = rulectl.rules_signature(combined)
            if changed:
                core.save_rules(split)
            if sig != self._pushed_sig:
                core.push_rules(combined)
                self._pushed_sig = sig
                self._split = split
                self._blocked = blocked
                pushed = True
                count = len(combined)
                self._driver_status = self._probe_driver()
        if not pushed:
            return
        if self._watchdog_last_err:
            self._watchdog_last_err = ""
            self._post("status", self._t("网卡状态已恢复同步，共 {count} 条规则", count=count))
        if changed:
            self._post("split", self._split)
            self._post("driver", self._driver_status)
            self._post("status", self._t("检测到网卡状态变化，已自动更新 {count} 条规则", count=count))


    @Slot(QObject)
    def attachWindow(self, window) -> None:
        self._window = window

    def _pick_files_native(self, title: str) -> list[str]:
        """Open the system file picker (Explorer/native Windows dialog).

        NETPICKER_NON_NATIVE_DIALOG=1 keeps the Qt fallback for automated tests.
        """
        opts = QFileDialog.Option(0)
        if str(os.environ.get("NETPICKER_NON_NATIVE_DIALOG", "")).strip() in ("1", "true", "True"):
            opts = QFileDialog.Option.DontUseNativeDialog
        files, _ = QFileDialog.getOpenFileNames(
            None,
            title,
            "",
            self._t("应用程序 (*.exe *.lnk);;所有文件 (*.*)"),
            options=opts,
        )
        return [str(f) for f in (files or []) if str(f).strip()]

    @Slot(str)
    def pickApps(self, mode: str = "split") -> None:
        try:
            files = self._pick_files_native(
                self._t("选择要断网的应用" if mode == "block" else "选择要绑定网卡的应用"))
        except Exception as e:
            self._log_error("pick_apps", e)
            return
        if not files:
            return
        if mode == "block":
            self.blockApps(files)
        else:
            self.addApps(files)

    @Slot(result="QVariantList")
    def browseApps(self):
        """Native file picker that only returns paths (used by the picker dialog)."""
        try:
            return self._pick_files_native(self._t("选择要绑定网卡的应用"))
        except Exception as e:
            self._log_error("browse_apps", e)
            return []

    @Slot()
    def refreshStatus(self) -> None:
        self._driver_status = self._probe_driver()
        self.stateChanged.emit()

    @Slot()
    def unblockAll(self) -> None:
        blocked_before = core.load_blocked()
        if not blocked_before:
            return

        def work():
            self._post("busy", True)
            try:
                with self._ops_lock:
                    s = core.load_rules()
                    self._apply_lists(s, [], push=self._active)
                self._post("split", self._split)
                self._post("driver", self._driver_status)
                self._post("busy", False)
                self._post("refresh_all")
                self._post("status", self._t("已恢复全部应用的联网"))
                self._toast(self._t("已恢复 {n} 个应用的联网", n=len(blocked_before)), "success")
            except Exception as e:
                self._log_error("unblock_all", e)
                self._post("busy", False)
                self._post("error", self._t("恢复失败: {e}", e=e))
        threading.Thread(target=work, daemon=True).start()

    _DEMO_LABELS = {
        "zh-CN": {
            "usb": "以太网 2", "eth": "以太网", "usb_desc": "USB4 Type-C 2.5GbE 网卡",
            "wired": "有线", "wechat": "微信", "dingtalk": "钉钉",
        },
        "en": {
            "usb": "Ethernet 2", "eth": "Ethernet", "usb_desc": "USB4 Type-C 2.5GbE adapter",
            "wired": "Wired", "wechat": "WeChat", "dingtalk": "DingTalk",
        },
        "ja": {
            "usb": "イーサネット 2", "eth": "イーサネット", "usb_desc": "USB4 Type-C 2.5GbE アダプター",
            "wired": "有線", "wechat": "WeChat", "dingtalk": "DingTalk",
        },
        "de": {
            "usb": "Ethernet 2", "eth": "Ethernet", "usb_desc": "USB4 Typ-C 2,5-GbE-Adapter",
            "wired": "Kabel", "wechat": "WeChat", "dingtalk": "DingTalk",
        },
        "fr": {
            "usb": "Ethernet 2", "eth": "Ethernet", "usb_desc": "Adaptateur USB4 Type-C 2,5 GbE",
            "wired": "Filaire", "wechat": "WeChat", "dingtalk": "DingTalk",
        },
        "es": {
            "usb": "Ethernet 2", "eth": "Ethernet", "usb_desc": "Adaptador USB4 Type-C 2,5 GbE",
            "wired": "Cable", "wechat": "WeChat", "dingtalk": "DingTalk",
        },
        "it": {
            "usb": "Ethernet 2", "eth": "Ethernet", "usb_desc": "Adattatore USB4 Type-C 2,5 GbE",
            "wired": "Cablata", "wechat": "WeChat", "dingtalk": "DingTalk",
        },
        "ko": {
            "usb": "이더넷 2", "eth": "이더넷", "usb_desc": "USB4 Type-C 2.5GbE 어댑터",
            "wired": "유선", "wechat": "WeChat", "dingtalk": "DingTalk",
        },
    }

    def _localize_demo(self, lang: str) -> None:
        """Keep demo NIC/app names consistent with the selected UI language."""
        labels = self._DEMO_LABELS.get(lang) or self._DEMO_LABELS["en"]
        names = {"demo-usb": labels["usb"], "demo-eth": labels["eth"]}
        for a in self._adapters:
            aid = str(a.get("id") or "")
            if aid in names:
                a["name"] = names[aid]
            if aid == "demo-usb":
                a["description"] = labels["usb_desc"]
            elif aid == "demo-eth":
                a["kindLabel"] = labels["wired"]
        ip_to_name = {a.get("ip"): a.get("name") for a in self._adapters}
        for r in self._split:
            target = r.get("target")
            if target in ip_to_name and ip_to_name[target]:
                r["ifaceName"] = ip_to_name[target]
        app_names = {
            r"C:\Program Files\Tencent\WeChat\WeChat.exe": labels["wechat"],
            r"C:\Program Files\DingTalk\DingTalk.exe": labels["dingtalk"],
        }
        for app in self._installed_apps:
            nm = app_names.get(str(app.get("path") or ""))
            if nm:
                app["name"] = nm
        self._app_catalog = core.build_app_catalog(self._installed_apps, self._running_apps)
        base_totals = {
            "demo-usb": {"up": 1482000000, "down": 9360000000},
            "demo-eth": {"up": 421000000, "down": 2130000000},
        }
        self._nic_totals = {
            str(a.get("name")): dict(base_totals[str(a.get("id"))])
            for a in self._adapters
            if str(a.get("id") or "") in base_totals
        }
        self.adaptersChanged.emit()
        self.appCatalogChanged.emit()
        self.trafficChanged.emit()
        self.splitRulesChanged.emit()

    def _seed_demo(self) -> None:
        """Static sample state for UI screenshots without touching WFP."""
        import math
        import random
        random.seed(7)
        self._settings = {"autostart": True, "minimize_to_tray": True}
        self._tray_ok = True
        self._active = True
        self._status = i18n_mod.tr("已恢复 {n} 条规则，分流引擎运行中", self._language, n=5)
        self._driver_status = {
            "ok": True, "version": 2, "rulesLoaded": 5, "bfeReady": 1,
            "packetsRewritten": 128412, "packetsBlocked": 97, "authHits": 3521, "bindHits": 1290,
        }
        self._adapters = [
            {"id": "demo-usb", "name": "以太网 2", "description": "USB4 Type-C 2.5GbE 网卡",
             "ip": "10.77.0.2", "ipv6": "", "status": "Up", "kind": "usb",
             "luid": 1689399699963904, "ifIndex": 18, "up": True, "kindLabel": "USB"},
            {"id": "demo-eth", "name": "以太网", "description": "Intel(R) Ethernet Connection",
             "ip": "192.168.2.47", "ipv6": "", "status": "Up", "kind": "wired",
             "luid": 1689399690000001, "ifIndex": 14, "up": True, "kindLabel": "有线"},
            {"id": "demo-wifi", "name": "WLAN", "description": "Intel(R) Wi-Fi 6E AX211",
             "ip": "192.168.1.23", "ipv6": "", "status": "Disconnected", "kind": "wifi",
             "luid": 1689399690000002, "ifIndex": 9, "up": False, "kindLabel": "Wi-Fi"},
        ]
        self._selected_ip = "10.77.0.2"
        luid = 1689399699963904
        self._split = [
            {"app": r"C:\Program Files\Google\Chrome\Application\chrome.exe", "target": "10.77.0.2",
             "iface": None, "ifaceName": "以太网 2", "ifLuid": luid, "ipv4": "10.77.0.2",
             "ipv6": None, "proto": "both", "mode": "strict", "enabled": 1,
             "cutoff": 0, "cutoff_v4": 0, "cutoff_v6": 0},
            {"app": r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe", "target": "10.77.0.2",
             "iface": None, "ifaceName": "以太网 2", "ifLuid": luid, "ipv4": "10.77.0.2",
             "ipv6": None, "proto": "both", "mode": "strict", "enabled": 1,
             "cutoff": 0, "cutoff_v4": 0, "cutoff_v6": 0},
            {"app": r"C:\Program Files\Tencent\WeChat\WeChat.exe", "target": "10.77.0.2",
             "iface": None, "ifaceName": "以太网 2", "ifLuid": luid, "ipv4": "10.77.0.2",
             "ipv6": None, "proto": "both", "mode": "compat", "enabled": 1,
             "cutoff": 0, "cutoff_v4": 0, "cutoff_v6": 0},
            {"app": r"C:\Program Files\Google\Chrome\Application\chrome_proxy.exe", "target": "10.77.0.2",
             "iface": None, "ifaceName": "以太网 2", "ifLuid": luid, "ipv4": "10.77.0.2",
             "ipv6": None, "proto": "both", "mode": "strict", "enabled": 1,
             "cutoff": 0, "cutoff_v4": 0, "cutoff_v6": 0,
             "related": True, "group": r"C:\Program Files\Google\Chrome\Application\chrome.exe"},
            {"app": r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge_proxy.exe", "target": "10.77.0.2",
             "iface": None, "ifaceName": "以太网 2", "ifLuid": luid, "ipv4": "10.77.0.2",
             "ipv6": None, "proto": "both", "mode": "strict", "enabled": 1,
             "cutoff": 0, "cutoff_v4": 0, "cutoff_v6": 0,
             "related": True, "group": r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"},
            {"app": r"D:\Games\GameViewer\GameViewer.exe", "target": "10.77.0.2",
             "iface": None, "ifaceName": "以太网 2", "ifLuid": luid, "ipv4": "10.77.0.2",
             "ipv6": None, "proto": "tcp", "mode": "strict", "enabled": 1,
             "cutoff": 0, "cutoff_v4": 0, "cutoff_v6": 0},
            {"app": r"D:\Apps\Steam\steam.exe", "target": "192.168.2.47",
             "iface": None, "ifaceName": "以太网", "ifLuid": 1689399690000001, "ipv4": "192.168.2.47",
             "ipv6": None, "proto": "both", "mode": "strict", "enabled": 1,
             "cutoff": 0, "cutoff_v4": 0, "cutoff_v6": 0},
        ]
        self._blocked = [
            {"app": r"D:\Apps\Thunder\Thunder.exe", "name": "Thunder"},
            {"app": r"D:\Apps\Thunder\ThunderUpdater.exe", "name": "ThunderUpdater",
             "related": True, "group": r"D:\Apps\Thunder\Thunder.exe"},
            {"app": r"D:\Apps\Thunder\ThunderHelper.exe", "name": "ThunderHelper",
             "related": True, "group": r"D:\Apps\Thunder\Thunder.exe"},
            {"app": r"C:\Program Files\Telegram Desktop\Telegram.exe", "name": "Telegram"},
        ]
        self._running_apps = [
            {"path": r"C:\Program Files\Google\Chrome\Application\chrome.exe", "name": "Chrome", "running": True, "pidCount": 4},
            {"path": r"C:\Program Files\Tencent\WeChat\WeChat.exe", "name": "WeChat", "running": True, "pidCount": 2},
            {"path": r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe", "name": "msedge", "running": True, "pidCount": 3},
            {"path": r"D:\Games\GameViewer\GameViewer.exe", "name": "GameViewer", "running": True, "pidCount": 1},
            {"path": r"D:\Apps\Steam\steam.exe", "name": "steam", "running": True, "pidCount": 1},
            {"path": r"D:\Apps\PotPlayer\PotPlayerMini64.exe", "name": "PotPlayerMini64", "running": True, "pidCount": 1},
        ]
        self._installed_apps = [
            {"path": r"C:\Program Files\Google\Chrome\Application\chrome.exe", "name": "Google Chrome"},
            {"path": r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe", "name": "Microsoft Edge"},
            {"path": r"C:\Program Files\Tencent\WeChat\WeChat.exe", "name": "微信"},
            {"path": r"D:\Games\GameViewer\GameViewer.exe", "name": "GameViewer"},
            {"path": r"D:\Apps\Steam\steam.exe", "name": "Steam"},
            {"path": r"D:\Apps\PotPlayer\PotPlayerMini64.exe", "name": "PotPlayer 64 bit"},
            {"path": r"C:\Program Files\Mozilla Firefox\firefox.exe", "name": "Firefox"},
            {"path": r"C:\Users\Administrator\AppData\Local\Programs\Microsoft VS Code\Code.exe", "name": "Visual Studio Code"},
            {"path": r"C:\Program Files\DingTalk\DingTalk.exe", "name": "钉钉"},
            {"path": r"C:\Program Files\Spotify\Spotify.exe", "name": "Spotify"},
            {"path": r"C:\Program Files\Telegram Desktop\Telegram.exe", "name": "Telegram"},
        ]
        self._blocked_apps = [
            {"path": r"D:\Apps\Thunder\Thunder.exe", "name": "Thunder", "running": True, "pidCount": 1,
             "related": False, "group": "", "groupName": ""},
            {"path": r"D:\Apps\Thunder\ThunderUpdater.exe", "name": "ThunderUpdater", "running": True, "pidCount": 1,
             "related": True, "group": r"D:\Apps\Thunder\Thunder.exe", "groupName": "Thunder"},
            {"path": r"D:\Apps\Thunder\ThunderHelper.exe", "name": "ThunderHelper", "running": False, "pidCount": 0,
             "related": True, "group": r"D:\Apps\Thunder\Thunder.exe", "groupName": "Thunder"},
            {"path": r"C:\Program Files\Telegram Desktop\Telegram.exe", "name": "Telegram", "running": False, "pidCount": 0,
             "related": False, "group": "", "groupName": ""},
        ]
        self._connections = [
            {"pid": 1001, "name": "chrome.exe", "path": "", "local": "10.77.0.2:51422", "local_ip": "10.77.0.2", "remote": "142.250.72.14:443", "state": "Established", "proto": "TCP"},
            {"pid": 1001, "name": "chrome.exe", "path": "", "local": "10.77.0.2:51423", "local_ip": "10.77.0.2", "remote": "142.250.72.14:443", "state": "Established", "proto": "TCP"},
            {"pid": 1001, "name": "chrome.exe", "path": "", "local": "10.77.0.2:5353", "local_ip": "10.77.0.2", "remote": "8.8.8.8:53", "state": "Bound", "proto": "UDP"},
            {"pid": 1002, "name": "WeChat.exe", "path": "", "local": "10.77.0.2:44311", "local_ip": "10.77.0.2", "remote": "101.91.37.32:8080", "state": "Established", "proto": "TCP"},
            {"pid": 1003, "name": "msedge.exe", "path": "", "local": "10.77.0.2:52130", "local_ip": "10.77.0.2", "remote": "13.107.42.14:443", "state": "Established", "proto": "TCP"},
            {"pid": 1004, "name": "GameViewer.exe", "path": "", "local": "10.77.0.2:61002", "local_ip": "10.77.0.2", "remote": "118.25.12.61:7000", "state": "Established", "proto": "TCP"},
            {"pid": 1004, "name": "GameViewer.exe", "path": "", "local": "10.77.0.2:61003", "local_ip": "10.77.0.2", "remote": "118.25.12.61:7001", "state": "Bound", "proto": "UDP"},
        ]
        up_hist = [max(0.0, 110000 + 70000 * math.sin(i / 5.0) + random.uniform(-16000, 16000)) for i in range(46)]
        down_hist = [max(0.0, 1900000 + 900000 * math.sin(i / 7.0 + 1.2) + random.uniform(-220000, 220000)) for i in range(46)]
        self._nic_totals = {
            "以太网 2": {"up": 1482000000, "down": 9360000000},
            "以太网": {"up": 421000000, "down": 2130000000},
        }
        self._nic_rates = {"10.77.0.2": {"up": 184320.0, "down": 2359296.0, "total": 0}}
        self._nic_hist = {"10.77.0.2": {"up": deque(up_hist, maxlen=60), "down": deque(down_hist, maxlen=60)}}
        self._app_hist = {}
        self._app_bytes = {}
        self._app_rates = {
            r"C:\Program Files\Google\Chrome\Application\chrome.exe": {"up": 23600.0, "down": 2120000.0},
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe": {"up": 5400.0, "down": 388000.0},
            r"C:\Program Files\Tencent\WeChat\WeChat.exe": {"up": 8200.0, "down": 96000.0},
            r"D:\Games\GameViewer\GameViewer.exe": {"up": 1240000.0, "down": 420000.0},
        }
        self._chart_app = ""
        self._app_catalog = core.build_app_catalog(self._installed_apps, self._running_apps)
        self._localize_demo(self._language)


def create_backend() -> NetPickerBackend:
    return NetPickerBackend()
