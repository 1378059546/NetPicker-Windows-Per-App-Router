"""无边框窗口外观封装：去掉系统标题栏、保留可缩放边框与任务栏行为。

思路：不使用 overrideredirect(True)（会让窗口脱离任务栏、无法分屏与
正常最小化），而是保留原生窗口句柄，仅移除 WS_CAPTION 样式位：

- WS_THICKFRAME / WS_SYSMENU / WS_MINIMIZEBOX / WS_MAXIMIZEBOX 全部保留，
  因此拖边改大小、双击标题栏最大化、任务栏图标还原都由系统原生处理；
- DWM 圆角、沉浸式深色标题栏、去掉 Win11 强调色边框，老系统静默降级；
- 拖动走 ReleaseCapture + WM_NCLBUTTONDOWN/HTCAPTION，天然获得贴边
  分屏与拖拽还原等系统行为。

栈安全（0xc0000409 事故根因）：SendMessageW(HTCAPTION) 会进入 Windows
原生的模态移动循环，期间 Tk 会把 <Configure>/<Expose> 等回调派发回
Python。若 ctypes 在调用期间释放了 GIL（WinDLL 的默认行为），嵌套回调
经 PyGILState 机制释放后 thread state 被销毁，SendMessageW 返回时
PyEval_RestoreThread 拿到 NULL → CRT fail-fast。因此：
- 消息类调用统一用 PyDLL（调用期间不释放 GIL）；
- 所有 WinAPI 显式声明 argtypes/restype，杜绝 64 位句柄被截断；
- 调用点全部吞异常，失败时退化为“不支持原生拖动”而不是崩溃。
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from pathlib import Path

# GIL 语义：user32 普通调用用 WinDLL；阻塞式 SendMessage/ReleaseCapture 用
# PyDLL（不释放 GIL），避免嵌套 Tk 回调破坏线程状态（见模块 docstring）。
user32 = ctypes.WinDLL("user32", use_last_error=True)
user32_msg = ctypes.PyDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)

_IS_64 = ctypes.sizeof(ctypes.c_void_p) == 8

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
DWMWA_BORDER_COLOR = 34
DWMWA_CAPTION_COLOR = 35
DWMCP_ROUND = 2
DWMWA_COLOR_NONE = 0xFFFFFFFE   # DWM 取消绘制该颜色区域（去强调色边框）

PW_RENDERFULLCONTENT = 0x00000002

# ---- WinAPI 原型声明（64 位句柄/指针必须声明，否则被截断） ----
_LONG_PTR = ctypes.c_longlong if _IS_64 else ctypes.c_long

user32.GetParent.argtypes = [wintypes.HWND]
user32.GetParent.restype = wintypes.HWND

user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                wintypes.UINT]
user32.SetWindowPos.restype = wintypes.BOOL

user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.GetWindowRect.restype = wintypes.BOOL

user32.ReleaseCapture.argtypes = []
user32.ReleaseCapture.restype = wintypes.BOOL

user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT,
                                wintypes.WPARAM, wintypes.LPARAM]
user32.SendMessageW.restype = wintypes.LPARAM

user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT,
                                wintypes.WPARAM, wintypes.LPARAM]
user32.PostMessageW.restype = wintypes.BOOL

user32_msg.ReleaseCapture.argtypes = []
user32_msg.ReleaseCapture.restype = wintypes.BOOL
user32_msg.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT,
                                    wintypes.WPARAM, wintypes.LPARAM]
user32_msg.SendMessageW.restype = wintypes.LPARAM
user32_msg.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT,
                                    wintypes.WPARAM, wintypes.LPARAM]
user32_msg.PostMessageW.restype = wintypes.BOOL

user32.GetDC.argtypes = [wintypes.HWND]
user32.GetDC.restype = wintypes.HDC
user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
user32.ReleaseDC.restype = ctypes.c_int
user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
user32.PrintWindow.restype = wintypes.BOOL

gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int,
                                         ctypes.c_int]
gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.DeleteObject.restype = wintypes.BOOL
gdi32.DeleteDC.argtypes = [wintypes.HDC]
gdi32.DeleteDC.restype = wintypes.BOOL
gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT,
                            wintypes.UINT, ctypes.c_void_p, ctypes.c_void_p,
                            wintypes.UINT]
gdi32.GetDIBits.restype = ctypes.c_int

dwmapi.DwmSetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD,
                                         ctypes.c_void_p, wintypes.DWORD]
dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long

if _IS_64:
    user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int,
                                         ctypes.c_void_p]
    user32.SetWindowLongPtrW.restype = ctypes.c_void_p
    user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongPtrW.restype = ctypes.c_void_p
else:  # pragma: no cover - 32 位环境
    user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int,
                                      wintypes.LONG]
    user32.SetWindowLongW.restype = wintypes.LONG
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongW.restype = wintypes.LONG


def _set_window_long(hwnd: int, index: int, value: int) -> int:
    """64 位用 SetWindowLongPtrW，缺失符号时回退 SetWindowLongW。"""
    if _IS_64:
        try:
            return int(user32.SetWindowLongPtrW(
                wintypes.HWND(hwnd), index, ctypes.c_void_p(value)) or 0)
        except Exception:
            pass
    return int(user32.SetWindowLongW(
        wintypes.HWND(hwnd), index, ctypes.c_long(value)) or 0)


def _get_window_long(hwnd: int, index: int) -> int:
    if _IS_64:
        try:
            return int(user32.GetWindowLongPtrW(wintypes.HWND(hwnd),
                                                index) or 0)
        except Exception:
            pass
    return int(user32.GetWindowLongW(wintypes.HWND(hwnd), index) or 0)


def _dwm_set(hwnd: int, attr: int, value: int) -> bool:
    """设置 DWM 属性，失败（老系统无此属性）返回 False 并忽略。"""
    v = ctypes.c_uint(value & 0xFFFFFFFF)
    try:
        return dwmapi.DwmSetWindowAttribute(
            wintypes.HWND(hwnd), attr, ctypes.byref(v),
            ctypes.sizeof(v)) == 0
    except Exception:
        return False


def _colorref(hex_color: str) -> int:
    """#RRGGBB → COLORREF(0x00BBGGRR)。"""
    text = hex_color.lstrip("#")
    r, g, b = int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)
    return (b << 16) | (g << 8) | r


def get_toplevel_hwnd(widget) -> int:
    """tk 控件 → 顶层窗口 HWND（winfo_id 是内部子窗口，需取父句柄）。"""
    hwnd = widget.winfo_id()
    parent = user32.GetParent(wintypes.HWND(hwnd))
    return int(parent or hwnd)


def apply_frameless(hwnd: int, caption_bg: str | None = None) -> None:
    """移除系统标题栏（caption），保留缩放边框、系统菜单与最小/最大化。

    caption_bg：DWM 标题条颜色（#RRGGBB）。实测 Win11（26100）在移除
    WS_CAPTION 后 DWM 仍在窗口顶部画一条强调色标题条（只受
    DWMWA_CAPTION_COLOR 控制，DWMWA_BORDER_COLOR 对它无效），需染成
    主题底色才能视觉上完全消失。
    """
    style = _get_window_long(hwnd, GWL_STYLE)
    style = (style & ~WS_CAPTION) | WS_POPUP | WS_THICKFRAME | WS_SYSMENU \
        | WS_MINIMIZEBOX | WS_MAXIMIZEBOX
    _set_window_long(hwnd, GWL_STYLE, style & 0xFFFFFFFF)
    user32.SetWindowPos(wintypes.HWND(hwnd), None, 0, 0, 0, 0,
                        SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER
                        | SWP_FRAMECHANGED)
    apply_dialog_chrome_hwnd(hwnd, caption_bg)


def apply_dialog_chrome_hwnd(hwnd: int, caption_bg: str | None = None) -> None:
    """深色标题栏 + DWM 圆角 + 去掉 Win11 强调色边框（老系统静默降级）。

    供主窗口与模态弹窗共用：标题栏变深色、系统 ✕ 变浅色，外圈不再画
    强调色（蓝）边框，视觉上与自绘标题栏一体。
    """
    _dwm_set(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, 1)
    _dwm_set(hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, DWMCP_ROUND)
    # 去掉 1px 强调色边框（Win11）；不支持时返回非 0，忽略
    _dwm_set(hwnd, DWMWA_BORDER_COLOR, DWMWA_COLOR_NONE)
    if caption_bg:
        _dwm_set(hwnd, DWMWA_CAPTION_COLOR, _colorref(caption_bg))


def apply_dialog_chrome(widget, caption_bg: str | None = None) -> None:
    """按 tk 控件定位顶层 HWND 并套用深色标题栏（失败静默降级）。"""
    try:
        apply_dialog_chrome_hwnd(get_toplevel_hwnd(widget), caption_bg)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 拖动：必须 PostMessageW，绝不能改回 SendMessageW（代码评审的守护注释）
#
# SendMessageW(WM_NCLBUTTONDOWN, HTCAPTION) 是**同步**调用：它会在当前
# ctypes 栈帧内直接进入 Windows 原生的模态移动循环（拖动期间系统自己跑
# 消息泵）。模态循环收到 WM_* 就回调 Tk 的窗口过程，Tk 再重入 Python 解释
# 器；这一次重入走的是 PyGILState_Ensure/Release，返回时把主线程原本的
# thread state 释放掉了。等 SendMessage 终于返回、栈回到我们这层 ctypes
# 帧，解释器发现主线程 thread state 已是 NULL，PyEval_RestoreThread 直接
# 触发 CRT fail-fast：退出码 0xC0000409（BEX64，ucrtbase.dll），
# pythonw 下无任何提示就消失。本项目已实际复现 30 次以上；只补 argtypes
# 或改用 PyDLL 仍然崩，唯一有效解是不让自己处在「同步模态循环」的栈里。
#
# PostMessageW 只是把消息塞进队列就立即返回，模态循环由窗口过程在后续的
# 消息泵回合里启动（那时我们的 ctypes 帧早已退出），因此不会破坏线程状态。
# 代价：PostMessage 的返回值只代表「入队成功」，拖动实际是否发生无法感知，
# 所以调用方必须有 re-entrancy 保护并容忍失败。
# ---------------------------------------------------------------------------
def begin_drag_move(hwnd: int) -> bool:
    """把按下事件交给系统的标题栏拖动（含贴边分屏、双击最大化）。

    用 PostMessageW 而不是 SendMessageW：SendMessage 会在 ctypes 调用栈
    帧内同步进入 Windows 原生模态移动循环，循环中 Tk 回调重入 Python
    并经 PyGILState 销毁主线程 thread state，返回时 PyEval_RestoreThread
    拿到 NULL → CRT fail-fast（0xc0000409，实际复现过）。PostMessage 入队
    即返回，模态循环由系统消息泵在 Tk 栈帧之外启动，不会破坏线程状态。
    失败返回 False，调用方退化为不支持拖动，绝不抛出。
    """
    try:
        user32.ReleaseCapture()
        return bool(user32_msg.PostMessageW(
            wintypes.HWND(hwnd), WM_NCLBUTTONDOWN,
            wintypes.WPARAM(HTCAPTION), wintypes.LPARAM(0)))
    except Exception:
        return False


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
    old_bmp = gdi32.SelectObject(hdc_mem, bmp)
    try:
        ok = user32.PrintWindow(wintypes.HWND(hwnd), hdc_mem,
                                PW_RENDERFULLCONTENT)
        if not ok:
            ok = user32.PrintWindow(wintypes.HWND(hwnd), hdc_mem, 0)
        if not ok:
            return False

        # GetDIBits 要求位图未被选入任何 DC，先取消选中
        gdi32.SelectObject(hdc_mem, old_bmp)

        # BITMAPINFOHEADER (biCompression=0，自底向上)
        bmi = ctypes.create_string_buffer(
            struct.pack("<IiiHHIIiiII", 40, w, -h, 1, 32, 0, w * h * 4,
                        0, 0, 0, 0))
        buf = ctypes.create_string_buffer(w * h * 4)
        lines = gdi32.GetDIBits(hdc_mem, bmp, 0, h, buf, bmi, 0)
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
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(wintypes.HWND(hwnd), hdc_window)
