"""应用图标提取模块：从 exe 提取图标，失败时生成首字母圆形色块兜底。"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageTk

try:
    import win32con
    import win32gui
    import win32ui
    _HAS_WIN32 = True
except Exception:
    _HAS_WIN32 = False

_ICON_CACHE = {}  # (exe路径小写, 尺寸) -> ImageTk.PhotoImage

_PALETTE = ["#4f8cff", "#2fae6d", "#d9832f", "#8b5cf6", "#e05260", "#2aa8a8"]


def get_app_icon(exe_path: str, size: int = 40, master=None):
    """获取应用的 Tk PhotoImage（带缓存）；提取失败返回首字母色块。

    master：发起调用的控件。PhotoImage 属于创建它的 Tk 解释器，缓存
    必须按解释器区分，否则同一进程内多个 Tk root 会取到已失效的图像。
    """
    interp = None
    if master is not None:
        try:
            interp = str(master.tk)
        except Exception:
            interp = None
    key = (str(exe_path).lower(), size, interp)
    if key in _ICON_CACHE:
        return _ICON_CACHE[key]

    img = None
    if _HAS_WIN32 and Path(exe_path).is_file():
        try:
            img = _extract_icon(str(exe_path), size)
        except Exception:
            img = None
    if img is None:
        img = _letter_avatar(Path(exe_path).stem or "?", size)

    photo = ImageTk.PhotoImage(img, master=master)
    _ICON_CACHE[key] = photo
    return photo


def _extract_icon(path: str, size: int) -> Image:
    """通过 ExtractIconEx 取 HICON 并转为 RGBA PIL 图像。"""
    large, small = win32gui.ExtractIconEx(path, 0, 1)
    hicon = large[0] if large else (small[0] if small else None)
    if not hicon:
        raise ValueError("exe 中没有内嵌图标")
    try:
        return _hicon_to_image(hicon, size)
    finally:
        for h in large + small:
            try:
                win32gui.DestroyIcon(h)
            except Exception:
                pass


def _hicon_to_image(hicon, size: int) -> Image:
    """把 HICON 渲染到内存位图再转 PIL RGBA（黑色背景按透明处理兜底）。"""
    width = height = 32
    screen_dc_handle = win32gui.GetDC(0)
    screen_dc = win32ui.CreateDCFromHandle(screen_dc_handle)
    bmp = win32ui.CreateBitmap()
    bmp.CreateCompatibleBitmap(screen_dc, width, height)
    mem_dc = screen_dc.CreateCompatibleDC()
    mem_dc.SelectObject(bmp)
    try:
        win32gui.DrawIconEx(
            mem_dc.GetSafeHdc(), 0, 0, hicon, width, height, 0, None,
            win32con.DI_NORMAL,
        )
        bmp_info = bmp.GetInfo()
        bmp_bits = bmp.GetBitmapBits(True)
        img = Image.frombuffer(
            "RGBA",
            (bmp_info["bmWidth"], bmp_info["bmHeight"]),
            bmp_bits, "raw", "BGRA", 0, 1,
        )
    finally:
        mem_dc.DeleteDC()
        screen_dc.DeleteDC()
        win32gui.ReleaseDC(0, screen_dc_handle)

    # 旧式图标（无 alpha 通道）alpha 全为 0：把黑色背景视为透明
    if img.getchannel("A").getextrema() == (0, 0):
        gray = ImageOps.grayscale(img.convert("RGB"))
        mask = gray.point(lambda v: 255 if v > 8 else 0)
        img.putalpha(mask)

    return img.resize((size, size), Image.LANCZOS)


def _letter_avatar(name: str, size: int) -> Image:
    """生成首字母圆形色块作为兜底图标。"""
    initial = (name.strip()[:1] or "?").upper()
    color = _PALETTE[sum(map(ord, name)) % len(_PALETTE)]
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.ellipse([0, 0, size - 1, size - 1], fill=color)

    font = None
    for candidate in ("C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/segoeui.ttf"):
        try:
            font = ImageFont.truetype(candidate, size // 2)
            break
        except Exception:
            continue
    if font is None:
        font = ImageFont.load_default()

    bbox = draw.textbbox((0, 0), initial, font=font)
    text_w = bbox[2] - bbox[0]
    text_h = bbox[3] - bbox[1]
    draw.text(
        (size / 2 - text_w / 2 - bbox[0], size / 2 - text_h / 2 - bbox[1]),
        initial, fill="white", font=font,
    )
    return img
