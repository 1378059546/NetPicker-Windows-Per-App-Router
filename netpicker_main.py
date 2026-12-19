# -*- coding: utf-8 -*-
"""NetPicker GUI entry point (Qt Quick / FluentWinUI3).

Usage:
    NetPicker.exe [--minimized]
    python netpicker_main.py [--demo] [--screenshot <png>] [--page N]
"""
from __future__ import annotations

import ctypes
import faulthandler
import os
import sys
import tempfile
import time
import traceback

CRASH_LOG = os.path.join(tempfile.gettempdir(), "netpicker-crash.log")


def _enable_crash_log() -> None:
    try:
        log = open(CRASH_LOG, "a", encoding="utf-8", errors="replace")
        faulthandler.enable(file=log, all_threads=True)
        log.write(f"\n===== NetPicker(Qt) start {time.strftime('%Y-%m-%d %H:%M:%S')}"
                  f" | python {sys.version.split()[0]} | pid {os.getpid()}"
                  f" | exe {sys.executable} =====\n")
        log.flush()
    except Exception:
        pass


_APP_TITLE = "NetPicker · 应用分流与断网"
_SINGLETON_HANDLE = None


def _acquire_single_instance() -> bool:
    """Only one GUI may own the driver watchdog; surface the existing window instead."""
    global _SINGLETON_HANDLE
    if os.name != "nt":
        return True
    try:
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        k32.CreateMutexW.restype = wintypes.HANDLE
        handle = k32.CreateMutexW(None, False, "Global\\NetPickerGuiSingleton_v1")
        if not handle:
            return True
        if ctypes.get_last_error() != 183:  # ERROR_ALREADY_EXISTS
            _SINGLETON_HANDLE = handle
            return True

        user32 = ctypes.windll.user32
        user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        user32.FindWindowW.restype = wintypes.HWND
        enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        user32.EnumWindows.argtypes = [enum_proc, wintypes.LPARAM]
        user32.EnumWindows.restype = wintypes.BOOL
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]

        def find_main_window() -> int:
            # The window title is localized (e.g. "NetPicker · ..."), so match
            # the "NetPicker" prefix instead of one fixed Chinese title.
            hits = []

            def cb(hwnd, _lparam):
                if not user32.IsWindowVisible(hwnd):
                    return True
                buf = ctypes.create_unicode_buffer(256)
                user32.GetWindowTextW(hwnd, buf, 255)
                if buf.value.startswith("NetPicker"):
                    hits.append(int(hwnd))
                    return False
                return True

            user32.EnumWindows(enum_proc(cb), 0)
            return hits[0] if hits else 0

        for _ in range(14):
            hwnd = find_main_window()
            if hwnd:
                user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                user32.SetForegroundWindow(hwnd)
                break
            time.sleep(0.15)
        return False
    except Exception:
        return True


def _resource_roots() -> list[str]:
    roots: list[str] = []
    if getattr(sys, "frozen", False):
        roots.append(os.path.dirname(sys.executable))
        meipass = getattr(sys, "_MEIPASS", "")
        if meipass:
            roots.append(meipass)
    here = os.path.dirname(os.path.abspath(__file__))
    roots.append(here)
    roots.append(os.getcwd())
    out: list[str] = []
    for r in roots:
        if r and r not in out:
            out.append(r)
    return out


def _find_qml_dir() -> str:
    for root in _resource_roots():
        for cand in (os.path.join(root, "qml"), os.path.join(root, "share", "qml")):
            if os.path.isfile(os.path.join(cand, "Main.qml")):
                return cand
    raise FileNotFoundError("未找到 QML 界面资源目录 (qml/Main.qml)")


def _find_icon() -> str | None:
    for root in _resource_roots():
        for cand in (os.path.join(root, "assets", "FBI.ico"), os.path.join(root, "FBI.ico")):
            if os.path.isfile(cand):
                return cand
    return None


def _arg_value(flag: str) -> str | None:
    if flag in sys.argv:
        i = sys.argv.index(flag)
        if i + 1 < len(sys.argv):
            return sys.argv[i + 1]
    return None


def main() -> int:
    _enable_crash_log()

    # FluentWinUI3 is a built-in Qt Quick Controls style (Qt 6.8+).
    os.environ.setdefault("QT_QUICK_CONTROLS_STYLE", "FluentWinUI3")

    demo = "--demo" in sys.argv or "--screenshot" in sys.argv
    shot_path = _arg_value("--screenshot")

    if not demo:
        try:
            from netpicker_core import is_admin, relaunch_as_admin
            if not is_admin():
                relaunch_as_admin()
                return 0
        except Exception:
            traceback.print_exc()
        if not _acquire_single_instance():
            return 0

    try:
        from PySide6.QtCore import Qt, QTimer, QUrl
        from PySide6.QtGui import QFont, QIcon
        from PySide6.QtQml import QQmlApplicationEngine
        from PySide6.QtWidgets import QApplication
        import PySide6
    except Exception as exc:
        try:
            ctypes.windll.user32.MessageBoxW(
                None, f"缺少运行库 PySide6：{exc}", "NetPicker", 0x10)
        except Exception:
            pass
        return 1

    app = QApplication(sys.argv)
    app.setApplicationName("NetPicker")
    app.setOrganizationName("NetPicker")
    app.setQuitOnLastWindowClosed(False)
    try:
        app.styleHints().setColorScheme(Qt.ColorScheme.Dark)
    except Exception:
        pass
    app.setFont(QFont("Microsoft YaHei UI", 10))
    ico = _find_icon()
    if ico:
        app.setWindowIcon(QIcon(ico))

    try:
        qml_dir = _find_qml_dir()
    except Exception as exc:
        try:
            ctypes.windll.user32.MessageBoxW(None, str(exc), "NetPicker", 0x10)
        except Exception:
            pass
        return 1

    # Import after style env is set so QML modules resolve consistently.
    src_dir = os.path.dirname(os.path.abspath(__file__))
    if src_dir not in sys.path:
        sys.path.insert(0, src_dir)
    from netpicker_qt import NetPickerBackend  # type: ignore

    backend = NetPickerBackend(demo=demo)

    engine = QQmlApplicationEngine()
    # Frozen builds ship the Qt QML modules next to the PySide6 package copy.
    for cand in (
        os.path.join(os.path.dirname(PySide6.__file__), "qml"),
        os.path.join(getattr(sys, "_MEIPASS", ""), "PySide6", "qml"),
        os.path.join(os.path.dirname(sys.executable), "PySide6", "qml"),
    ):
        if cand and os.path.isdir(cand):
            engine.addImportPath(cand)

    def _on_warnings(warnings):
        try:
            os.makedirs(os.path.dirname(CRASH_LOG), exist_ok=True)
            with open(os.path.join(tempfile.gettempdir(), "netpicker-qml.log"), "a", encoding="utf-8") as f:
                for w in warnings:
                    f.write(w.toString() + "\n")
        except Exception:
            pass

    engine.warnings.connect(_on_warnings)
    engine.rootContext().setContextProperty("backend", backend)
    engine.load(QUrl.fromLocalFile(os.path.join(qml_dir, "Main.qml")))
    if not engine.rootObjects():
        try:
            ctypes.windll.user32.MessageBoxW(None, "界面加载失败，请查看 %TEMP%\\netpicker-qml.log", "NetPicker", 0x10)
        except Exception:
            pass
        return 1

    root = engine.rootObjects()[0]
    try:
        backend.attachWindow(root)
    except Exception:
        pass
    backend.quitRequested.connect(app.quit)

    page = _arg_value("--page")
    if page is not None:
        try:
            root.setProperty("pageIndex", int(page))
        except Exception:
            pass

    def _grab() -> None:
        try:
            if hasattr(root, "raise_") and hasattr(root, "requestActivate"):
                root.raise_()
                root.requestActivate()
        except Exception:
            pass
        QTimer.singleShot(450, _do_grab)

    def _do_grab() -> None:
        try:
            img = None
            for _attempt in range(6):
                try:
                    import shiboken6
                    from PySide6.QtQuick import QQuickWindow
                    qw = shiboken6.wrapInstance(shiboken6.getCppPointer(root)[0], QQuickWindow)
                    img = qw.grabWindow()
                    if img is not None and not img.isNull():
                        break
                except Exception:
                    img = None
                time.sleep(0.12)
            if img is None or img.isNull():
                img = app.primaryScreen().grabWindow(root.winId())
            if shot_path:
                img.save(shot_path)
            print("screenshot saved:", shot_path, img.width(), img.height(), flush=True)
        except Exception:
            traceback.print_exc()
        try:
            backend.finalize_exit()
        except Exception:
            pass
        app.quit()

    if shot_path:
        QTimer.singleShot(1800, _grab)

    try:
        rc = app.exec()
    except Exception:
        traceback.print_exc()
        rc = 1
    try:
        backend.finalize_exit()
    except Exception:
        pass
    return int(rc or 0)


if __name__ == "__main__":
    raise SystemExit(main())
