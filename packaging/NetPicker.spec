# -*- mode: python ; coding: utf-8 -*-
# NetPicker GUI (PySide6 Qt Quick / FluentWinUI3) PyInstaller spec.
# Build from the repository root:
#   pyinstaller --noconfirm --clean --distpath build/gui-dist ^
#       --workpath build/gui-work packaging/NetPicker.spec
import os

import PySide6

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))

datas = [
    (os.path.join(ROOT, "qml"), "qml"),
    (os.path.join(ROOT, "assets", "FBI.ico"), "assets"),
]

# Qt Quick runtime QML modules: Controls (incl. built-in FluentWinUI3 style),
# Layouts, Window, Templates, impl, etc. Bundled so the frozen app has no
# dependency on the build machine's PySide6 installation.
_qt_qml = os.path.join(os.path.dirname(PySide6.__file__), "qml")
if os.path.isdir(_qt_qml):
    datas.append((_qt_qml, os.path.join("PySide6", "qml")))

a = Analysis(
    [os.path.join(ROOT, "netpicker_main.py")],
    pathex=[ROOT, os.path.join(ROOT, "tools", "rulectl")],
    binaries=[],
    datas=datas,
    hiddenimports=[
        "shiboken6",
        "PySide6.QtQuick",
        "PySide6.QtQml",
        "PySide6.QtQuickControls2",
        "relay",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter",
        "_tkinter",
        "PIL",
        "numpy",
        "matplotlib",
        "unittest",
        "pydoc",
    ],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="NetPicker",
    icon=os.path.join(ROOT, "assets", "FBI.ico"),
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
