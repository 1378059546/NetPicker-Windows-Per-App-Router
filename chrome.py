"""无边框窗口外观封装：去掉系统标题栏、保留可缩放边框与任务栏行为。

思路：不使用 overrideredirect(True)（会让窗口脱离任务栏、无法分屏与
正常最小化），而是保留原生窗口句柄，仅移除 WS_CAPTION 样式位：

- WS_THICKFRAME / WS_SYSMENU / WS_MINIMIZEBOX / WS_MAXIMIZEBOX 全部保留，
  因此拖边改大小、双击标题栏最大化、任务栏图标还原都由系统原生处理；
- DWM 圆角与沉浸式深色标题栏（防止移除 caption 后残留白条）尽力启用，
  老系统不支持时静默降级；
- 拖动走 ReleaseCapture + WM_NCLBUTTONDOWN/HTCAPTION，天然获得贴边
  分屏与拖拽还原等系统行为。
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from pathlib import Path

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
dwmapi = ctypes.windll.dwmapi

# ---- 窗口样式常量 ----
GWL_STYLE = -16
WS_POPUP = 0x80000000
WS_CAPTION = 0x00C00000
WS_SYSMENU = 0x00080000
WS_MINIMIZEBOX = 0x00020000
WS_MAXIMIZEBOX = 0x00010000
WS_THICKFRAME = 0x00040000

SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_FRAMECHANGED = 0x0020

WM_NCLBUTTONDOWN = 0x00A1
HTCAPTION = 2

# DWM 属性
DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMCP_ROUND = 2

PW_RENDERFULLCONTENT = 0x00000002


def _set_window_long(hwnd: int, index: int, value: int) -> int:
    """64 位用 SetWindowLongPtrW，缺失符号时回退 SetWindowLongW。"""
    try:
        func = user32.SetWindowLongPtrW
    except AttributeError:
        func = user32.SetWindowLongW
    if ctypes.sizeof(ctypes.c_void_p) == 8:
        func.restype = ctypes.c_longlong
        func.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_longlong]
        return func(hwnd, index, value)
    func.restype = ctypes.c_long
    func.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
    return func(hwnd, index, value)


def _get_window_long(hwnd: int, index: int) -> int:
    try:
        func = user32.GetWindowLongPtrW
    except AttributeError:
        func = user32.GetWindowLongW
    if ctypes.sizeof(ctypes.c_void_p) == 8:
        func.restype = ctypes.c_longlong
        func.argtypes = [wintypes.HWND, ctypes.c_int]
        return func(hwnd, index)
    func.restype = ctypes.c_long
    func.argtypes = [wintypes.HWND, ctypes.c_int]
    return func(hwnd, index)


def _dwm_set(hwnd: int, attr: int, value: int) -> bool:
    """设置 DWM 属性，失败（老系统无此属性）返回 False 并忽略。"""
    v = ctypes.c_int(value)
    try:
        return dwmapi.DwmSetWindowAttribute(
            wintypes.HWND(hwnd), ctypes.c_uint(attr),
            ctypes.byref(v), ctypes.sizeof(v)) == 0
    except Exception:
        return False


def get_toplevel_hwnd(widget) -> int:
    """tk 控件 → 顶层窗口 HWND（winfo_id 是内部子窗口，需取父句柄）。"""
    hwnd = widget.winfo_id()
    parent = user32.GetParent(hwnd)
    return parent if parent else hwnd


def apply_frameless(hwnd: int) -> None:
    """移除系统标题栏（caption），保留缩放边框、系统菜单与最小/最大化。"""
    style = _get_window_long(hwnd, GWL_STYLE)
    style = (style & ~WS_CAPTION) | WS_POPUP | WS_THICKFRAME | WS_SYSMENU \
        | WS_MINIMIZEBOX | WS_MAXIMIZEBOX
    _set_window_long(hwnd, GWL_STYLE, style)
    user32.SetWindowPos(
        wintypes.HWND(hwnd), None, 0, 0, 0, 0,
        SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_FRAMECHANGED)
    apply_dialog_chrome_hwnd(hwnd)


def apply_dialog_chrome_hwnd(hwnd: int) -> None:
    """保留系统标题栏的窗口套用深色标题栏 + DWM 圆角。

    供模态弹窗（Toplevel）使用：标题栏变深色、系统 ✕ 变浅色，与主窗口
    一体。老系统无这些 DWM 属性时静默降级（保持默认亮色标题栏）。
    """
    _dwm_set(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, 1)
    _dwm_set(hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, DWMCP_ROUND)


def apply_dialog_chrome(widget) -> None:
    """按 tk 控件定位顶层 HWND 并套用深色标题栏（失败静默降级）。"""
    try:
        apply_dialog_chrome_hwnd(get_toplevel_hwnd(widget))
    except Exception:
        pass


def begin_drag_move(hwnd: int) -> None:
    """把按下事件转成交给系统的标题栏拖动（含贴边分屏、双击最大化）。"""
    user32.ReleaseCapture()
    user32.SendMessageW(wintypes.HWND(hwnd), WM_NCLBUTTONDOWN,
                        wintypes.WPARAM(HTCAPTION),
                        wintypes.LPARAM(0))


def capture_window(hwnd: int, path: str | Path) -> bool:
    """PrintWindow 抓取整窗内容存为 PNG（通过 GDI 写 BMP 再转 PNG）。

    注意：PrintWindow(PW_RENDERFULLCONTENT) 会把非客户区（标题栏/边框）
    一起渲染进位图，因此必须按 GetWindowRect 的整窗尺寸取图，否则内容
    会被标题栏高度整体下移、底部被裁掉。
    """
    import struct

    rect = wintypes.RECT()
    if not user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
        return False
    w = rect.right - rect.left
    h = rect.bottom - rect.top
    if w <= 0 or h <= 0:
        return False

    hdc_window = user32.GetDC(wintypes.HWND(hwnd))
    hdc_mem = gdi32.CreateCompatibleDC(hdc_window)
    bmp = gdi32.CreateCompatibleBitmap(hdc_window, w, h)
    old_bmp = gdi32.SelectObject(hdc_mem, wintypes.HBITMAP(bmp))
    try:
        ok = user32.PrintWindow(wintypes.HWND(hwnd), hdc_mem,
                                PW_RENDERFULLCONTENT)
        if not ok:
            ok = user32.PrintWindow(wintypes.HWND(hwnd), hdc_mem, 0)
        if not ok:
            return False

        # GetDIBits 要求位图未被选入任何 DC，先取消选中
        gdi32.SelectObject(hdc_mem, wintypes.HBITMAP(old_bmp))

        # BITMAPINFOHEADER (biCompression=0，自底向上)
        bmi = struct.pack(
            "<IiiHHIIiiII", 40, w, -h, 1, 32, 0, w * h * 4, 0, 0, 0, 0)
        buf = ctypes.create_string_buffer(w * h * 4)
        lines = gdi32.GetDIBits(
            hdc_mem, wintypes.HBITMAP(bmp), 0, h, buf, bmi, 0)
        if lines != h:
            return False

        # BGRA → RGBA，写成 PNG（用 zlib 做 IDAT，避免引入第三方依赖）
        import zlib

        raw = bytearray()
        stride = w * 4
        data = buf.raw
        for y in range(h):
            row = data[y * stride:(y + 1) * stride]
            raw.append(0)  # filter: none
            for x in range(w):
                o = x * 4
                raw += bytes((row[o + 2], row[o + 1], row[o], 255))

        def chunk(tag: bytes, payload: bytes) -> bytes:
            return (struct.pack(">I", len(payload)) + tag + payload
                    + struct.pack(">I", zlib.crc32(tag + payload)))

        ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
        png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
               + chunk(b"IDAT", zlib.compress(bytes(raw), 6))
               + chunk(b"IEND", b""))
        Path(path).write_bytes(png)
        return True
    finally:
        gdi32.DeleteObject(wintypes.HBITMAP(bmp))
        gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(wintypes.HWND(hwnd), hdc_window)
