"""NetPicker 主 GUI：网卡卡片、拖拽投放、应用启动与持久化。"""
from __future__ import annotations

import math
import queue
import sys
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from pathlib import Path
from tkinter import filedialog, messagebox

from tkinterdnd2 import DND_FILES, TkinterDnD

import chrome
import discovery
import family_sentinel
import launcher
import netpref
import storage
import theme
from adapters import Adapter, current_ip_for, enumerate_adapters
from icons import get_app_icon
from launcher import (ASSETS_DIR, AlreadyRunning, LaunchHandle,
                      LauncherError, detect_route_mode, explain_route_mode,
                      launch_bound, launch_proxied, normalize_exe_path,
                      resolve_shortcut)
from relay import EgressUnavailable

APP_EXTS = (".exe", ".lnk")

# ---- 应用族展示辅助 ----

# 成员来源 → 用户能看懂的说法
SOURCE_TEXT = {
    "user": "主程序",
    "same_dir": "同目录",
    "version_info": "同目录 · 同一发布者",
    "service": "Windows 服务",
}
# 通道预判 → 徽标颜色（verify=WebView2 内嵌，需黄色警示）
CHANNEL_COLORS = {
    "proxy": "#3ddc84",
    "inject": "#7aa9ff",
    "verify": "#ffd54f",
}
CHANNEL_TEXT = {"proxy": "代理", "inject": "注入", "verify": "需验证"}
CONFIDENCE_TEXT = {"high": "可靠", "medium": "较可靠", "low": "待确认"}


def family_candidates(result) -> list:
    """主程序之外的候选成员（发现结果中 source=user 的是主程序登记）。"""
    return [m for m in result.members if getattr(m, "source", "") != "user"]


def default_family_selection(candidates: list) -> list:
    """默认勾选：high/medium 勾选，low 不勾。"""
    return [getattr(m, "confidence", "low") in ("high", "medium")
            for m in candidates]


def save_family_selection(config: dict, app_entry: dict, result,
                          checked: list) -> tuple | None:
    """按勾选结果创建应用族：写 __families + 主程序条目挂 family 键。

    只动主程序条目本身；一个都没勾（=仅绑定主程序）返回 None 不建族。
    返回 (fid, 成员数)。
    """
    candidates = family_candidates(result)
    selected = [m for m, ok in zip(candidates, checked) if ok]
    if not selected:
        return None
    family = {
        "main_exe": result.main_exe,
        "members": [m.to_schema() for m in selected],
    }
    fid = storage.save_family(config, family)
    app_entry[storage.FAMILY_KEY] = fid
    return fid, len(selected)


def family_toast_suffix(mode: str, member_count: int,
                        adapter_name: str) -> str:
    """启动成功后按主程序通道生成族覆盖摘要（第二行）。"""
    if mode == "proxy":
        return f"族覆盖：{member_count} 个成员随主程序走代理（全树覆盖）"
    return (f"族覆盖：仅主程序本身；其余成员不会自动走 {adapter_name}，"
            "联网时会告警")


def parse_dnd_files(raw: str) -> list:
    """解析 tkdnd 丢弃的文件列表：花括号包裹含空格路径，其余按空白分隔。"""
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
    return parts


def round_rect(canvas: tk.Canvas, x1, y1, x2, y2, radius=14, **kwargs):
    """在 Canvas 上绘制圆角矩形（smooth 多边形）。"""
    r = radius
    points = [
        x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r,
        x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2,
        x1, y2, x1, y2 - r, x1, y1 + r, x1, y1,
    ]
    return canvas.create_polygon(points, smooth=True, **kwargs)


class Tooltip:
    """轻量提示气泡。"""

    def __init__(self, widget: tk.Widget, text: str):
        self.tw = tk.Toplevel(widget)
        self.tw.wm_overrideredirect(True)
        x = widget.winfo_pointerx() + 12
        y = widget.winfo_pointery() + 16
        self.tw.wm_geometry(f"+{x}+{y}")
        self.tw.attributes("-topmost", True)
        tk.Label(
            self.tw, text=text, justify="left", bg=theme.TOOLTIP_BG,
            fg=theme.TEXT, font=theme.FONT_TINY, bd=1, relief="solid",
            padx=6, pady=4, wraplength=400,
        ).pack()


class FamilyConfirmDialog(tk.Toplevel):
    """族确认卡：后台发现完成后弹出的模态勾选框（深色主题，约 520px 宽）。"""

    def __init__(self, host, adapter, app_entry, result, on_confirm):
        super().__init__(host)
        self.configure(bg=theme.BG)
        chrome.apply_dialog_chrome(self, theme.TITLEBAR_BG)
        self.title("发现应用族")
        self.transient(host)
        self.resizable(False, False)
        self._on_confirm = on_confirm
        candidates = family_candidates(result)
        self._candidates = candidates
        self._flags = default_family_selection(candidates)
        self._vars = [tk.BooleanVar(value=f) for f in self._flags]
        for var in self._vars:
            var.trace_add("write", lambda *_: self._update_count())

        main_stem = Path(result.main_exe or app_entry.get("exe_path", "")).stem \
            or app_entry.get("name", "?")
        head = tk.Frame(self, bg=theme.CARD_BG)
        head.pack(fill="x", padx=20, pady=(16, 8))
        try:
            head_icon = tk.Label(head, image=get_app_icon(
                result.main_exe, 32, master=self),
                                 bg=theme.CARD_BG)
            head_icon.pack(side="left", padx=(0, 10))
        except Exception:
            pass
        tk.Label(head, text=f"{main_stem} 可能还包含这些一起工作的程序",
                 font=theme.FONT_NAME, bg=theme.CARD_BG,
                 fg=theme.TEXT, anchor="w", justify="left").pack(anchor="w")
        tk.Label(head, text=f"绑定「{adapter.name}」时，勾选的程序会尽量走"
                 "同一条线路。", font=theme.FONT_SUB, bg=theme.CARD_BG,
                 fg=theme.TEXT_DIM, anchor="w", justify="left").pack(anchor="w")

        body = tk.Frame(self, bg=theme.CARD_BG)
        body.pack(fill="both", expand=True, padx=20, pady=4)
        hi = [i for i, m in enumerate(candidates)
              if m.confidence in ("high", "medium")]
        lo = [i for i, m in enumerate(candidates)
              if m.confidence not in ("high", "medium")]
        for i in hi:
            self._member_row(body, i)
        if lo:
            self._more_btn = tk.Label(
                body, text=f"▸ 其他候选 ({len(lo)})", font=theme.FONT_SUB,
                bg=theme.CARD_BG, fg=theme.ACCENT, cursor="hand2")
            self._more_btn.pack(anchor="w", pady=(4, 2))
            self._more_frame = tk.Frame(body, bg=theme.CARD_BG)
            for i in lo:
                self._member_row(self._more_frame, i)
            self._more_open = False
            self._more_btn.bind(
                "<Button-1>", lambda e: self._toggle_more())

        btns = tk.Frame(self, bg=theme.CARD_BG)
        btns.pack(fill="x", padx=20, pady=(8, 16))
        self._save_btn = tk.Button(
            btns, text="", font=theme.FONT_BTN, bd=0, cursor="hand2",
            bg=theme.ACCENT, fg="#0f1115", padx=14, pady=6,
            command=self._save)
        self._save_btn.pack(side="right")
        tk.Button(
            btns, text="仅绑定主程序", font=theme.FONT_BTN, bd=0,
            cursor="hand2", bg="#2a3140", fg=theme.TEXT, padx=14, pady=6,
            command=self.destroy).pack(side="right", padx=(0, 8))
        tk.Button(
            btns, text="取消", font=theme.FONT_BTN, bd=0, cursor="hand2",
            bg="#2a3140", fg=theme.TEXT_DIM, padx=14, pady=6,
            command=self.destroy).pack(side="right", padx=(0, 8))
        self._update_count()
        self.grab_set()

    def _toggle_more(self) -> None:
        self._more_open = not self._more_open
        if self._more_open:
            self._more_frame.pack(fill="x", pady=(0, 2))
            self._more_btn.configure(text=f"▾ 其他候选 "
                                         f"({len(self._more_frame.winfo_children())})")
        else:
            self._more_frame.pack_forget()
            self._more_btn.configure(text=f"▸ 其他候选 "
                                         f"({len(self._more_frame.winfo_children())})")

    def _member_row(self, parent, i: int) -> None:
        m = self._candidates[i]
        var = self._vars[i]
        row = tk.Frame(parent, bg=theme.CARD_BG)
        row.pack(fill="x", pady=2)
        cb = tk.Checkbutton(row, variable=var, bg=theme.CARD_BG,
                            fg=theme.TEXT, selectcolor="#2a3140",
                            activebackground=theme.CARD_BG,
                            highlightthickness=0, bd=0)
        cb.pack(side="left", anchor="n", pady=(6, 0))
        try:
            icon_src = m.value if m.match == "path" else m.label
            icon = tk.Label(row, image=get_app_icon(icon_src, 28, master=self),
                            bg=theme.CARD_BG)
            icon.pack(side="left", padx=(0, 8))
        except Exception:
            pass

        info = tk.Frame(row, bg=theme.CARD_BG)
        info.pack(side="left", fill="x", expand=True)
        tk.Label(info, text=m.label, font=theme.FONT_BTN, bg=theme.CARD_BG,
                 fg=theme.TEXT, anchor="w").pack(anchor="w")
        basis = SOURCE_TEXT.get(m.source, m.source)
        if m.channel == "verify":
            basis += "；需验证：代理参数可能不作用于其网络进程"
        elif m.channel_reason:
            basis += f"；{m.channel_reason}"
        tk.Label(info, text=f"依据：{basis}", font=theme.FONT_TINY,
                 bg=theme.CARD_BG, fg=theme.TEXT_DIM, anchor="w",
                 justify="left").pack(anchor="w")

        color = CHANNEL_COLORS.get(m.channel, "#7aa9ff")
        badge = f"[{CHANNEL_TEXT.get(m.channel, m.channel)}]"
        tk.Label(row, text=badge, font=theme.FONT_BADGE, bg=theme.CARD_BG,
                 fg=color).pack(side="right", anchor="n", pady=(8, 0))
        # 点文字也能切换勾选
        for w in (info, ):
            w.bind("<Button-1>",
                   lambda e, v=var: v.set(not v.get()))

    def _update_count(self) -> None:
        n = sum(1 for v in self._vars if v.get())
        self._save_btn.configure(text=f"保存并绑定 ({n})")

    def _save(self) -> None:
        checked = [v.get() for v in self._vars]
        self.destroy()
        self._on_confirm(checked)


class FamilyInfoDialog(tk.Toplevel):
    """只读族视图：成员 label / 来源 / 通道 / 置信度 + 覆盖语义说明。"""

    def __init__(self, master, adapter, app_entry, config: dict,
                 member_status: dict | None = None):
        super().__init__(master)
        self.configure(bg=theme.BG)
        chrome.apply_dialog_chrome(self, theme.TITLEBAR_BG)
        self.title("应用族")
        self.transient(master)
        self.resizable(False, False)

        fid = storage.family_for_app(app_entry)
        fam = storage.load_families(config).get(fid) or {}
        members = fam.get("members") or []
        name = fam.get("name", "族")
        tk.Label(self, text=f"应用族：{name}（{len(members)} 个成员）",
                 font=theme.FONT_NAME, bg=theme.CARD_BG,
                 fg=theme.TEXT).pack(anchor="w", padx=20, pady=(16, 8))

        # 哨兵最近一轮 classify：label → [pid 状态]，无数据 = 未运行
        by_label: dict = {}
        for info in (member_status or {}).values():
            by_label.setdefault(info.get("label"), []).append(info)

        route = storage.get_route(app_entry)
        main_mode = route if route in ("inject", "proxy") \
            else detect_route_mode(app_entry.get("exe_path", ""))
        for m in members:
            r = m.get("route")
            ch = r if r in ("inject", "proxy") else main_mode
            ch_color = CHANNEL_COLORS.get(ch, "#7aa9ff")
            source = SOURCE_TEXT.get(m.get("source"), m.get("source", ""))
            conf = CONFIDENCE_TEXT.get(m.get("confidence"), "待确认")
            entries = by_label.get(m.get("label")) or []
            if entries and any(e.get("covered") for e in entries):
                state, state_color = "已覆盖", "#3ddc84"
            elif entries and any(e.get("online") for e in entries):
                state, state_color = "未覆盖且联网", "#ff6b6b"
            else:
                state, state_color = "未运行", theme.TEXT_FAINT
            row = tk.Frame(self, bg=theme.CARD_BG)
            row.pack(fill="x", padx=20, pady=2)
            tk.Label(row, text=m.get("label", "?"), font=theme.FONT_BTN,
                     bg=theme.CARD_BG, fg=theme.TEXT, width=22,
                     anchor="w").pack(side="left")
            tk.Label(row, text=source, font=theme.FONT_TINY, bg=theme.CARD_BG,
                     fg=theme.TEXT_DIM, width=16, anchor="w").pack(side="left")
            tk.Label(row, text=CHANNEL_TEXT.get(ch, ch), font=theme.FONT_BADGE,
                     bg=theme.CARD_BG, fg=ch_color,
                     width=6, anchor="w").pack(side="left")
            tk.Label(row, text=state, font=theme.FONT_BADGE,
                     bg=theme.CARD_BG, fg=state_color,
                     width=12, anchor="e").pack(side="right")
            tk.Label(row, text=conf, font=theme.FONT_TINY, bg=theme.CARD_BG,
                     fg=theme.TEXT_FAINT, anchor="e").pack(side="right",
                                                           padx=(0, 8))
        if not members:
            tk.Label(self, text="（族内暂无其他成员）", font=theme.FONT_SUB,
                     bg=theme.CARD_BG, fg=theme.TEXT_DIM).pack(padx=20, pady=8)

        note = ("这些程序会随主程序一起走同一条线路。" if main_mode == "proxy"
                else "仅主程序本身受绑定保护，其余成员联网时会告警。")
        tk.Label(self, text=note, font=theme.FONT_TINY, bg=theme.CARD_BG,
                 fg=theme.TEXT_DIM, wraplength=480, justify="left"
                 ).pack(anchor="w", padx=20, pady=(10, 16))


class SlimScrollbar(tk.Canvas):
    """深色主题自绘纵向滚动条（替代原生 tk.Scrollbar）。

    原生 Scrollbar 的 thumb/箭头在 Windows 上由系统主题绘制、无视
    自定义颜色（实测渲染近白 RGB 240,240,240），与深色主题冲突，故自绘：
    - thumb #3d4658、悬停 #4a566e，最小高度 30px；
    - 内容无需滚动时自动隐藏（pack_forget），出现滚动空间时恢复；
    - thumb 可拖拽（B1-Motion），点击 thumb 外区域翻页。
    """

    PACK_KW = {"side": "right", "fill": "y", "padx": (0, 4)}

    def __init__(self, master, canvas: tk.Canvas, width: int = 10,
                 thumb_color: str = "#3d4658", hover_color: str = "#4a566e",
                 min_thumb: int = 30, **kw):
        super().__init__(master, width=width, bg=theme.BG,
                         highlightthickness=0, **kw)
        self.canvas = canvas
        self.thumb_color = thumb_color
        self.hover_color = hover_color
        self.min_thumb = min_thumb
        self._first, self._last = 0.0, 1.0
        self._hovering = False
        self._dragging = False
        self._drag_offset = 0.0

        canvas.configure(yscrollcommand=self.set)
        self.pack(**self.PACK_KW)
        self.bind("<Configure>", lambda e: self._redraw())
        self.bind("<Enter>", lambda e: self._set_hover(True))
        self.bind("<Leave>", lambda e: self._set_hover(False))
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<B1-Motion>", self._on_drag)
        self.bind("<ButtonRelease-1>", self._on_release)

    # ---- 与目标画布同步（含自动隐藏） ----

    def set(self, first, last) -> None:
        """canvas yscrollcommand 回调：同步 thumb 并按需显示/隐藏。"""
        self._first, self._last = float(first), float(last)
        if self._first <= 0 and self._last >= 1:
            if self.winfo_manager():
                self.pack_forget()
        elif not self.winfo_ismapped():
            self.pack(**self.PACK_KW)
        self._redraw()

    # ---- 绘制 ----

    def _set_hover(self, hovering: bool) -> None:
        self._hovering = hovering
        self._redraw()

    def _redraw(self) -> None:
        self.delete("all")
        w = self.winfo_width()
        h = self.winfo_height()
        if h <= 1 or self._last <= self._first:
            return
        ratio = self._last - self._first
        thumb_h = max(ratio * h, min(self.min_thumb, h))
        if ratio * h < thumb_h:
            # thumb 触底最小高度：按滚动进度在剩余轨道内定位
            progress = self._first / max(1.0 - ratio, 1e-9)
            y0 = progress * (h - thumb_h)
        else:
            y0 = self._first * h
        color = self.hover_color if (self._hovering or self._dragging) \
            else self.thumb_color
        self.create_rectangle(2, y0, w - 2, y0 + thumb_h, fill=color,
                              outline="")

    # ---- 鼠标交互 ----

    def _on_press(self, event) -> None:
        h = max(self.winfo_height(), 1)
        y0, y1 = self._first * h, self._last * h
        if y0 <= event.y <= y1:
            self._dragging = True
            self._drag_offset = event.y - y0
            self._redraw()
        else:
            # 点击 thumb 外区域：向点击方向翻一页
            self.canvas.yview_scroll(1 if event.y > y1 else -1, "pages")

    def _on_drag(self, event) -> None:
        if not self._dragging:
            return
        h = max(self.winfo_height(), 1)
        ratio = self._last - self._first
        max_first = 1.0 - ratio
        new_first = (event.y - self._drag_offset) / max(h - ratio * h, 1e-9) \
            * max_first
        self.canvas.yview_moveto(max(0.0, min(new_first, max_first)))

    def _on_release(self, event) -> None:
        self._dragging = False
        self._redraw()


class AdapterCard(tk.Canvas):
    """单张网卡卡片：信息区 + 应用图标网格 + 拖拽投放区。"""

    W = theme.CARD_W

    def __init__(self, master, adapter: Adapter, apps: list, host, **kw):
        self._rows = max(1, math.ceil(max(len(apps), 1) / theme.GRID_COLS))
        height = theme.GRID_Y0 + max(self._rows * theme.CELL_H, 118) + 56
        super().__init__(
            master, width=self.W, height=height, bg=theme.BG,
            highlightthickness=0, **kw,
        )
        self.adapter = adapter
        self.apps = list(apps)
        self.host = host
        self.dropping = False
        self.running = set()          # 运行中的应用下标
        self.proxy_warned = set()     # 代理参数未生效的应用下标（红徽标）
        self._toast_text = ""
        self._toast_ok = True
        self._toast_job = None
        self._tooltip = None
        self._tooltip_job = None
        self._add_btn = None

        self._draw()
        self.bind("<Enter>", lambda e: self._set_hover(True))
        self.bind("<Leave>", lambda e: self._set_hover(False))
        self.drop_target_register(DND_FILES)
        self.bind("<<DropEnter>>", lambda e: self._set_drop(True))
        self.bind("<<DropLeave>>", lambda e: self._set_drop(False))
        self.bind("<<Drop>>", self._on_drop)

    # ---- 交互状态 ----

    def _set_hover(self, hovering: bool) -> None:
        self.hovering = hovering
        self._draw()

    def _set_drop(self, dropping: bool) -> None:
        self.dropping = dropping
        self._draw()

    def _on_drop(self, event) -> None:
        self.dropping = False
        files = parse_dnd_files(event.data)
        if files:
            self.host.on_drop_files(self.adapter, files)
        else:
            self.toast("无法识别拖入的文件", ok=False)

    def reload(self, apps: list) -> None:
        """外部（宿主）更新应用列表后重绘卡片。"""
        self._cancel_tooltip()
        self.apps = list(apps)
        self.running = {i for i in self.running if i < len(self.apps)}
        self.proxy_warned = {i for i in self.proxy_warned if i < len(self.apps)}
        self._draw()

    def set_running(self, idx: int, running: bool) -> None:
        """更新应用"运行中"绿点状态。"""
        if running:
            self.running.add(idx)
        else:
            self.running.discard(idx)
        self._draw()

    def set_proxy_warning(self, idx: int, warned: bool) -> None:
        """通道徽标切换为「⚠ 代理未生效」红色告警（或恢复）。"""
        if warned:
            self.proxy_warned.add(idx)
        else:
            self.proxy_warned.discard(idx)
        self._draw()

    def toast(self, text: str, ok: bool = True) -> None:
        """卡片底部轻量提示，2.4 秒后自动消失。"""
        self._toast_text = text
        self._toast_ok = ok
        self._draw()
        if self._toast_job:
            self.after_cancel(self._toast_job)
        self._toast_job = self.after(2400, self._clear_toast)

    def _clear_toast(self) -> None:
        self._toast_text = ""
        self._toast_job = None
        self._draw()

    # ---- 绘制 ----

    def _draw(self) -> None:
        self.delete("all")
        a = self.adapter
        self._rows = max(1, math.ceil(max(len(self.apps), 1) / theme.GRID_COLS))
        height = theme.GRID_Y0 + max(self._rows * theme.CELL_H, 118) + 56
        if int(self.cget("height")) != height:
            self.configure(height=height)
        w, h = self.W, height

        bg = theme.CARD_BG_HOVER if getattr(self, "hovering", False) else theme.CARD_BG
        border = theme.DROP if self.dropping else (
            theme.CARD_BORDER_HOVER if getattr(self, "hovering", False)
            else theme.CARD_BORDER
        )
        round_rect(self, 6, 6, w - 6, h - 6, theme.CARD_RADIUS,
                   fill=bg, outline=border, width=2 if self.dropping else 1)

        # 顶部：状态点 + 网卡名 + 类型徽标
        dot_color = "#3ddc84" if a.is_up else theme.TEXT_FAINT
        self.create_oval(26, 24, 36, 34, fill=dot_color, outline="")
        self.create_text(44, 29, text=a.name, anchor="w",
                         font=theme.FONT_NAME, fill=theme.TEXT)
        self.create_text(w - 26, 24, text=a.description[:34] or " ", anchor="e",
                         font=theme.FONT_TINY, fill=theme.TEXT_FAINT)

        badge_bg, badge_fg = theme.BADGE.get(a.kind, theme.BADGE["other"])
        label = theme.KIND_LABEL.get(a.kind, "其他")
        round_rect(self, 26, 46, 74, 66, 10, fill=badge_bg, outline="")
        self.create_text(50, 56, text=label, font=theme.FONT_BADGE, fill=badge_fg)

        # IP 大字
        self.create_text(26, 92, text=a.ip, anchor="w",
                         font=theme.FONT_IP, fill=theme.TEXT)

        # 应用区
        if not self.apps:
            round_rect(self, theme.GRID_X0, theme.GRID_Y0,
                       w - theme.GRID_X0, theme.GRID_Y0 + 118, 12,
                       fill="", outline=theme.TEXT_FAINT, dash=(4, 4), width=1)
            self.create_text(
                w / 2, theme.GRID_Y0 + 59,
                text="拖拽应用图标到此处\n或点击右下角 ＋ 添加",
                font=theme.FONT_APP, fill=theme.TEXT_FAINT, justify="center",
            )
        else:
            self._draw_apps()

        # 右下角 ＋ 按钮（toast 显示期间隐藏，避免重叠）
        if self._add_btn is not None:
            self._add_btn.destroy()
            self._add_btn = None
        if not self._toast_text:
            self._add_btn = tk.Button(
                self, text="＋ 添加", font=theme.FONT_BTN, bd=0, cursor="hand2",
                bg="#2a3140", fg=theme.TEXT, activebackground="#343d4d",
                activeforeground=theme.TEXT,
                command=lambda: self.host.on_add(self.adapter),
            )
            self.create_window(w - 30, h - 28, window=self._add_btn,
                               width=72, height=28, anchor="e")

        # 底部 toast
        if self._toast_text:
            color = theme.ACCENT if self._toast_ok else theme.DANGER
            round_rect(self, w / 2 - 175, h - 52, w / 2 + 175, h - 10, 10,
                       fill=theme.TOOLTIP_BG, outline=color)
            self.create_text(w / 2, h - 31, text=self._toast_text,
                             font=theme.FONT_TINY, justify="center",
                             width=330,
                             fill=theme.TEXT if self._toast_ok else theme.DANGER)

    def _draw_apps(self) -> None:
        for i, app in enumerate(self.apps):
            col = i % theme.GRID_COLS
            row = i // theme.GRID_COLS
            cx = theme.GRID_X0 + col * theme.CELL_W + theme.CELL_W // 2
            cy = theme.GRID_Y0 + row * theme.CELL_H
            tags = ("app", f"app{i}")

            photo = get_app_icon(app["exe_path"], 40, master=self)
            self.create_image(cx, cy + 24, image=photo, tags=tags)

            name = app.get("name", "?")
            short = name if len(name) <= 12 else name[:11] + "…"
            self.create_text(cx, cy + 56, text=short,
                             font=theme.FONT_APP, fill=theme.TEXT_DIM, tags=tags)

            if i in self.running:
                gx = cx + 20
                self.create_oval(gx - 5, cy + 6, gx + 5, cy + 16,
                                 fill="#3ddc84", outline=theme.CARD_BG, width=2,
                                 tags=("run", f"run{i}"))

            # 通道徽标（名称下方小胶囊）：点击/悬停显示判定理由，不触发启动
            route = storage.get_route(app)
            warned = i in self.proxy_warned
            if warned:
                badge_bg = theme.RISK_COLOR["wrong_idle"]
                badge_fg = theme.CARD_BG
                label = "⚠ 代理未生效"
                half = 34
            else:
                badge_bg, badge_fg = theme.ROUTE_BADGE.get(
                    route, theme.ROUTE_BADGE["auto"])
                label = theme.ROUTE_LABEL[route]
                half = 24
            # 族视图行：族：{族名} +N（点击弹只读成员列表）
            fam = self._family_of(app)
            if fam is not None and not warned:
                self._draw_family_tag(cx, cy, fam, i)
                # 族行占用左侧，徽标右移，避免重叠
                round_rect(self, cx + 18, cy + 64, cx + 44, cy + 80, 8,
                           fill=badge_bg, outline="", tags=("route_badge",
                                                            f"route{i}"))
                self.create_text(cx + 31, cy + 72,
                                 text=label,
                                 font=theme.FONT_BADGE, fill=badge_fg,
                                 tags=("route_badge", f"route{i}"))
            else:
                round_rect(self, cx - half, cy + 64, cx + half, cy + 80, 8,
                           fill=badge_bg, outline="", tags=("route_badge",
                                                            f"route{i}"))
                self.create_text(cx, cy + 72, text=label,
                                 font=theme.FONT_BADGE, fill=badge_fg,
                                 tags=("route_badge", f"route{i}"))

            self.tag_bind(f"app{i}", "<Button-1>",
                          lambda e, idx=i: self._launch(idx))
            self.tag_bind(f"app{i}", "<Button-3>",
                          lambda e, idx=i: self._show_menu(idx, e))
            self.tag_bind(f"app{i}", "<Enter>",
                          lambda e, idx=i: self._schedule_tooltip(idx))
            self.tag_bind(f"app{i}", "<Leave>",
                          lambda e: self._cancel_tooltip())
            self.tag_bind(f"route{i}", "<Button-1>",
                          lambda e, idx=i: self._show_route_tooltip(idx))
            self.tag_bind(f"route{i}", "<Enter>",
                          lambda e, idx=i: self._schedule_route_tooltip(idx))
            self.tag_bind(f"route{i}", "<Leave>",
                          lambda e: self._cancel_tooltip())
            if fam is not None:
                self.tag_bind(f"family{i}", "<Button-1>",
                              lambda e, idx=i: self.host.on_show_family(
                                  self.adapter, idx))

    # ---- 应用交互 ----

    def _launch(self, idx: int) -> None:
        self._cancel_tooltip()
        self.host.on_launch(self.adapter, self.apps[idx], self, idx)

    def _show_menu(self, idx: int, event) -> None:
        self._cancel_tooltip()
        menu = tk.Menu(self, tearoff=0, bg=theme.CARD_BG, fg=theme.TEXT,
                       activebackground="#2a3140", activeforeground=theme.TEXT,
                       font=theme.FONT_BTN, bd=1)
        menu.add_command(label="▶  启动",
                         command=lambda: self._launch(idx))
        menu.add_command(label="✕  移除此应用",
                         command=lambda: self.host.on_remove(self.adapter, idx))
        menu.add_separator()

        # 通道子菜单：auto / inject / proxy，当前值打 ✓
        route = storage.get_route(self.apps[idx])
        route_menu = tk.Menu(menu, tearoff=0, bg=theme.CARD_BG, fg=theme.TEXT,
                             activebackground="#2a3140",
                             activeforeground=theme.TEXT,
                             font=theme.FONT_BTN, bd=1)
        for value, label in (("auto", "自动（默认）"), ("inject", "强制注入"),
                             ("proxy", "强制代理")):
            mark = "✓ " if route == value else "    "
            route_menu.add_command(
                label=mark + label,
                command=lambda v=value, i=idx: self.host.on_set_route(
                    self.adapter, i, v))
        menu.add_cascade(label="通道 ▸", menu=route_menu)

        menu.add_command(label="打开文件位置",
                         command=lambda: self._reveal(idx))
        menu.add_separator()
        finder = getattr(self.host, "handle_for", None)
        try:
            handle = finder(self.adapter, idx) if finder else None
        except Exception:
            handle = None
        menu.add_command(
            label="⏹  结束进程树",
            state="normal" if handle is not None else "disabled",
            command=lambda: self.host.on_kill_tree(self.adapter, idx))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _reveal(self, idx: int) -> None:
        exe = self.apps[idx].get("exe_path", "")
        if exe:
            import subprocess
            subprocess.Popen(["explorer", "/select,", exe],
                             creationflags=0x08000000)

    def _schedule_tooltip(self, idx: int) -> None:
        self._cancel_tooltip()
        app = self.apps[idx]
        args = app.get("args") or []
        text = f"{app.get('name', '?')}\n{app.get('exe_path', '')}"
        if args:
            text += "\n参数: " + " ".join(args)
        self._tooltip_job = self.after(
            550, lambda: self._show_tooltip(text))

    def _show_tooltip(self, text: str) -> None:
        self._tooltip_job = None
        self._tooltip = Tooltip(self, text)

    def _cancel_tooltip(self) -> None:
        if self._tooltip_job:
            self.after_cancel(self._tooltip_job)
            self._tooltip_job = None
        if self._tooltip is not None:
            try:
                self._tooltip.tw.destroy()
            except Exception:
                pass
            self._tooltip = None

    # ---- 通道徽标 tooltip ----

    def route_tooltip_text(self, idx: int) -> str:
        """徽标悬停文案：来自 explain_route_mode 的判定理由。"""
        app = self.apps[idx]
        route = storage.get_route(app)
        detected, reason = explain_route_mode(app.get("exe_path", ""))
        det = theme.ROUTE_LABEL.get(detected, detected)
        if route == "auto":
            return f"自动通道（将走{det}）：{reason}"
        if route == detected:
            return f"强制{theme.ROUTE_LABEL[route]}通道：{reason}"
        return (f"已强制{theme.ROUTE_LABEL[route]}通道"
                f"（检测结果为{det}）：{reason}；如无法上网请改回注入")

    def _schedule_route_tooltip(self, idx: int) -> None:
        self._cancel_tooltip()
        self._tooltip_job = self.after(
            550, lambda: self._show_route_tooltip(idx))

    def _show_route_tooltip(self, idx: int) -> None:
        self._tooltip_job = None
        self._tooltip = Tooltip(self, self.route_tooltip_text(idx))

    # ---- 族视图行 ----

    def _family_of(self, app: dict) -> dict | None:
        """应用条目所属族（读宿主 config）；无族或宿主无配置返回 None。"""
        fid = storage.family_for_app(app)
        if not fid:
            return None
        config = getattr(self.host, "config_data", None)
        return storage.load_families(config).get(fid)

    def _draw_family_tag(self, cx: int, cy: int, fam: dict, i: int) -> None:
        """名称下左侧画「族：{族名} +N」小字（点击弹只读族视图）。"""
        fname = str(fam.get("name") or "族")
        plus = len(fam.get("members") or [])
        suffix = f" +{plus}" if plus else ""
        font = tkfont.Font(font=theme.FONT_TINY)
        text = f"族：{fname}{suffix}"
        # 可用宽度约 58px（cx-46..cx+12），超宽按字符截断加省略号
        max_w = 58
        while len(fname) > 1 and font.measure(
                f"族：{fname}…{suffix}") > max_w:
            fname = fname[:-1]
        text = f"族：{fname}…{suffix}" if len(fname) < len(
            fam.get("name") or "") else f"族：{fname}{suffix}"
        self.create_text(cx - 46, cy + 72, text=text, anchor="w",
                         font=theme.FONT_TINY, fill="#7aa9ff",
                         tags=("family_tag", f"family{i}"))


class NetPickerApp(TkinterDnD.Tk):
    """NetPicker 主窗口。"""

    CARD_GAP = 16

    def __init__(self):
        super().__init__()
        self.title("NetPicker · 按网卡启动应用")
        self.geometry("980x700")
        self.minsize(700, 480)
        self.configure(bg=theme.BG)
        try:
            ico = ASSETS_DIR / "FBI.ico"
            if ico.is_file():
                self.iconbitmap(str(ico))
        except Exception:
            pass

        self.config_data = storage.load_config()
        # 老配置里可能存着 …\Application\<版本号>\msedge.exe 这类版本目录
        # 路径（从任务管理器「打开文件所在位置」拖进来的常见入口）：启动时
        # 统一还原成启动存根，标记脏后随 _on_close 的保存落盘。
        fixed_paths = storage.normalize_config_paths(self.config_data)
        self._config_dirty = fixed_paths > 0
        if fixed_paths:
            print(f"[NetPicker] 已修正 {fixed_paths} 条应用的启动入口路径，"
                  "退出时落盘")
        self.adapters: list = []
        self.cards: dict = {}
        self.current_view = "launcher"
        self.monitor_view = None
        self.monitor_thread = None
        self._view_buttons = {}
        self._ui_queue = queue.Queue()
        self._frameless_hwnd = None
        self._dragging = False            # 原生拖拽防重入标志
        self._launch_handles: list = []   # 运行中的 LaunchHandle（双通道）
        self._family_sentinel = None      # 应用族运行期哨兵（族主程序启动时开）

        self._build_titlebar()
        self._build_header()
        self._build_body()
        self.bind_all("<MouseWheel>", self._on_wheel)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._pump_ui_queue()
        # 窗口映射后再去掉系统标题栏（保留句柄与任务栏行为）
        self.after(60, self._apply_frameless_chrome)

        self.refresh()

    # ---- 无边框窗口（自绘标题栏） ----

    def _apply_frameless_chrome(self) -> None:
        """去掉系统标题栏与 Win11 焦点边框，保留缩放边框/任务栏行为。

        非 Windows 或 ctypes 失败时静默降级为原生标题栏。
        """
        if sys.platform != "win32":
            return
        try:
            hwnd = chrome.get_toplevel_hwnd(self)
            chrome.apply_frameless(hwnd, theme.TITLEBAR_BG)
            self._frameless_hwnd = hwnd
        except Exception:
            self._frameless_hwnd = None

    def _on_titlebar_press(self, event) -> None:
        """标题栏空白处按下 → 交给系统做原生拖动（贴边分屏等）。

        防重入：原生移动循环会阻塞在 SendMessage 内，期间仍可能派发
        Tk 事件；用 _dragging 标志保证同一时刻只有一次拖动，且失败时
        静默退化为不可拖动，绝不崩溃。
        """
        if self._dragging or not self._frameless_hwnd:
            return
        if event.widget not in (self.titlebar, self._titlebar_left,
                                getattr(self, "tb_title", None),
                                getattr(self, "tb_sub", None)):
            return
        self._dragging = True
        try:
            chrome.begin_drag_move(self._frameless_hwnd)
        finally:
            self._dragging = False

    def _on_titlebar_double(self, event) -> None:
        self._toggle_maximize()

    def _toggle_maximize(self) -> None:
        try:
            if self.state() == "zoomed":
                self.state("normal")
            else:
                self.state("zoomed")
        except tk.TclError:
            pass
        self._update_max_button()

    def _update_max_button(self) -> None:
        try:
            zoomed = self.state() == "zoomed"
        except tk.TclError:
            zoomed = False
        self._max_btn.configure(text="❐" if zoomed else "□")

    # ---- 线程 → 主线程的任务队列（避免后台线程直接调用 tkinter） ----

    def _ui(self, func) -> None:
        """后台线程投递回调，由主线程执行。"""
        self._ui_queue.put(func)

    def _pump_ui_queue(self) -> None:
        while True:
            try:
                func = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                func()
            except Exception:
                pass
        try:
            self.after(60, self._pump_ui_queue)
        except tk.TclError:
            pass

    # ---- 界面搭建 ----

    def _build_titlebar(self) -> None:
        """自绘标题栏：左侧标题，右侧视图切换与窗口控制按钮。"""
        scaling = float(self.tk.call("tk", "scaling"))
        self._titlebar_h = max(32, round(theme.TITLEBAR_H_PT * scaling))
        tb = tk.Frame(self, bg=theme.TITLEBAR_BG, height=self._titlebar_h)
        tb.pack(fill="x")
        tb.pack_propagate(False)
        self.titlebar = tb

        left = tk.Frame(tb, bg=theme.TITLEBAR_BG)
        left.pack(side="left", padx=(14, 0))
        self._titlebar_left = left
        self.tb_title = tk.Label(left, text="NetPicker", font=theme.FONT_TITLE,
                                 bg=theme.TITLEBAR_BG, fg=theme.TEXT)
        self.tb_title.pack(side="left")
        self.tb_sub = tk.Label(left, text="· 按网卡启动应用",
                               font=theme.FONT_SUB, bg=theme.TITLEBAR_BG,
                               fg=theme.TEXT_DIM)
        self.tb_sub.pack(side="left", padx=(8, 0))

        # 只有标题栏空白处可拖；按钮/控件不受影响
        for w in (tb, left, self.tb_title, self.tb_sub):
            w.bind("<ButtonPress-1>", self._on_titlebar_press)
            w.bind("<Double-Button-1>", self._on_titlebar_double)

        btns = tk.Frame(tb, bg=theme.TITLEBAR_BG)
        btns.pack(side="right", padx=(0, 4))

        def flat_btn(text, cmd, hover_bg, padx=12, pady=4,
                     base_bg=theme.TITLEBAR_BTN_BG, font=theme.FONT_BTN):
            b = tk.Button(btns, text=text, font=font, bd=0, cursor="hand2",
                          bg=base_bg, fg=theme.TEXT, activebackground=hover_bg,
                          activeforeground=theme.TEXT, padx=padx, pady=pady,
                          command=cmd)
            b.bind("<Enter>", lambda e, w=b, c=hover_bg: w.configure(bg=c))
            b.bind("<Leave>", lambda e, w=b, c=base_bg: w.configure(bg=c))
            return b

        refresh_btn = flat_btn("↻ 刷新网卡", self.refresh,
                               theme.TITLEBAR_BTN_HOVER, padx=14, pady=6,
                               font=theme.FONT_BTN_BIG)
        refresh_btn.pack(side="left", padx=(0, 10))

        # IPv4 优先芯片：注入通道只绑得住 IPv4，绑到没有全局 IPv6 的网卡时
        # 双栈应用会从默认线路走 IPv6。开这个开关把系统前缀策略改成 IPv4
        # 优先，应用就落回 IPv4 —— 不用装驱动，一条命令可逆。
        self._v4pref_on = False
        self._v4pref_btn = flat_btn("IPv4 优先·关", self._toggle_ipv4_prefer,
                                    theme.TITLEBAR_BTN_HOVER, padx=12, pady=6)
        self._v4pref_btn.pack(side="left", padx=(0, 10))
        self._v4pref_btn.unbind("<Enter>")
        self._v4pref_btn.unbind("<Leave>")
        self._paint_v4pref(False)
        # 读前缀策略要起一次 netsh，等窗口出来再做，别拖慢首屏
        self.after(800, self._refresh_v4pref_async)

        for key, label in (("launcher", "启动器"), ("monitor", "流量监控")):
            btn = tk.Button(
                btns, text=label, font=theme.FONT_BTN, bd=0, cursor="hand2",
                padx=12, pady=5, command=lambda k=key: self._toggle_view(k),
            )
            btn.pack(side="left", padx=(0, 6))
            btn.bind("<Enter>",
                     lambda e, b=btn: b.configure(bg=theme.TITLEBAR_BTN_HOVER))
            btn.bind("<Leave>", lambda e, b=btn: self._paint_view_buttons())
            self._view_buttons[key] = btn
        self._paint_view_buttons()

        self._min_btn = flat_btn("—", self.iconify,
                                 theme.TITLEBAR_BTN_HOVER, padx=12, pady=6)
        self._min_btn.pack(side="left", padx=(6, 0))

        self._max_btn = flat_btn("□", self._toggle_maximize,
                                 theme.TITLEBAR_BTN_HOVER, padx=12, pady=6)
        self._max_btn.pack(side="left", padx=(2, 0))

        close_btn = flat_btn("✕", self._on_close,
                             theme.TITLEBAR_CLOSE_HOVER, padx=14, pady=6)
        close_btn.bind("<Enter>",
                       lambda e, w=close_btn: w.configure(
                           bg=theme.TITLEBAR_CLOSE_HOVER, fg="#ffffff"))
        close_btn.bind("<Leave>",
                       lambda e, w=close_btn: w.configure(
                           bg=theme.TITLEBAR_BTN_BG, fg=theme.TEXT))
        close_btn.pack(side="left", padx=(2, 0))

    def _build_header(self) -> None:
        header = tk.Frame(self, bg=theme.BG)
        self.header_frame = header
        header.pack(fill="x", padx=20, pady=(16, 8))

        self.status_var = tk.StringVar(value="正在枚举网卡…")
        tk.Label(header, textvariable=self.status_var, font=theme.FONT_STATUS,
                 bg=theme.BG, fg=theme.TEXT_DIM).pack(side="right", padx=12)

    def _paint_view_buttons(self) -> None:
        """当前视图按钮高亮，其余保持低对比。"""
        for key, btn in self._view_buttons.items():
            active = key == self.current_view
            btn.configure(
                bg="#2a3140" if active else theme.TITLEBAR_BTN_BG,
                fg=theme.TEXT if active else theme.TEXT_DIM,
                activebackground="#343d4d", activeforeground=theme.TEXT,
            )

    # ---- IPv4 优先开关 --------------------------------------------------

    def _paint_v4pref(self, state: bool, hint: bool = False) -> None:
        """芯片配色：开=强调色实心，建议开启=橙色，关=低对比。"""
        self._v4pref_on = state
        if state:
            text, bg, fg = "IPv4 优先·开", theme.ACCENT, "#0b1220"
        elif hint:
            text, bg, fg = ("IPv4 优先·建议开启",
                            theme.RISK_COLOR["wrong_idle"], "#1a1205")
        else:
            text, bg, fg = "IPv4 优先·关", theme.TITLEBAR_BTN_BG, theme.TEXT_DIM
        self._v4pref_btn.configure(text=text, bg=bg, fg=fg,
                                   activebackground=bg, activeforeground=fg)

    def _refresh_v4pref_async(self) -> None:
        def worker():
            state = netpref.is_ipv4_preferred()
            self._ui(lambda: self._paint_v4pref(state))
        threading.Thread(target=worker, daemon=True).start()

    def _toggle_ipv4_prefer(self) -> None:
        """切换系统前缀策略（需管理员），完成后按真实状态回读。"""
        target = not getattr(self, "_v4pref_on", False)

        def worker():
            ok, msg = netpref.set_ipv4_preferred(target)
            # 失败时也要按真实状态回读，避免芯片画出与实际相反的状态
            state = netpref.is_ipv4_preferred()
            self._ui(lambda: self._after_toggle_v4pref(ok, msg, state))

        threading.Thread(target=worker, daemon=True).start()

    def _after_toggle_v4pref(self, ok: bool, msg: str, state: bool) -> None:
        self._paint_v4pref(state)
        self.status_var.set(msg)
        if not ok:
            messagebox.showwarning("IPv4 优先", msg, parent=self)

    def _hint_ipv6_leak(self, iface: str) -> None:
        """绑定网卡没有全局 IPv6：说清这是 IPv6 绑不住，不是注入没生效。"""
        if getattr(self, "_v4pref_on", False):
            return
        self._paint_v4pref(False, hint=True)
        self.status_var.set(
            f"{iface} 没有全局 IPv6：该应用的 IPv6 连接会从默认线路泄漏，"
            "点标题栏「IPv4 优先」可让它改走 IPv4 并被绑定")

    def _build_body(self) -> None:
        container = tk.Frame(self, bg=theme.BG)
        container.pack(fill="both", expand=True)
        self.view_container = container

        body = tk.Frame(container, bg=theme.BG)
        self.launcher_view = body
        body.pack(fill="both", expand=True)

        self.body_canvas = tk.Canvas(body, bg=theme.BG, highlightthickness=0)
        # 自绘深色滚动条：原生 Scrollbar 在 Windows 上无视 thumb 颜色（渲染近白）
        self.slim_scrollbar = SlimScrollbar(body, self.body_canvas, width=10)
        self.body_canvas.pack(side="left", fill="both", expand=True)

        self.cards_frame = tk.Frame(self.body_canvas, bg=theme.BG)
        self.body_canvas.create_window((14, 14), window=self.cards_frame,
                                       anchor="nw", tags="inner")
        self.cards_frame.bind(
            "<Configure>", lambda e: self._update_scrollregion())
        self.body_canvas.bind("<Configure>", self._regrid)

    def _on_wheel(self, event) -> None:
        """滚轮作用于当前视图的滚动区。"""
        if self.current_view == "monitor" and self.monitor_view is not None:
            self.monitor_view.list_canvas.yview_scroll(
                -1 * (event.delta // 120), "units")
        else:
            self.body_canvas.yview_scroll(-1 * (event.delta // 120), "units")

    def _update_scrollregion(self) -> None:
        """滚动区域底部补 20px 内边距，滚到底时最后一张卡不贴窗口边缘。"""
        bbox = self.body_canvas.bbox("all")
        if bbox:
            self.body_canvas.configure(
                scrollregion=(bbox[0], bbox[1], bbox[2], bbox[3] + 20))

    def _cols_for_width(self, width: int) -> int:
        """根据可用宽度计算每行卡片数。"""
        return max(1, (width - 28) // (AdapterCard.W + self.CARD_GAP))

    def _fit_window_height(self) -> None:
        """按卡片行数自适应窗口高度：仅在内容放不下时放大（≤屏幕 90%）。"""
        if not self.cards:
            return
        width = self.body_canvas.winfo_width()
        if width <= 1:  # 窗口尚未映射时用默认宽度估算
            width = max(self.winfo_width(), 980)
        cols = self._cols_for_width(width)
        rows = math.ceil(len(self.cards) / cols)
        card_h = max((c.winfo_reqheight() for c in self.cards.values()),
                     default=0)
        header_h = self.header_frame.winfo_reqheight()
        # 标题栏 + 头部 pady(16,8) + 画布内偏移 14 + 每行卡片+pady + 底部 20px 内边距
        need = self._titlebar_h + header_h + 24 + 14 \
            + rows * (card_h + self.CARD_GAP) + 20 + 6
        need = min(need, int(self.winfo_screenheight() * 0.9))
        if need > self.winfo_height() + 4:
            win_w = self.winfo_width() if self.winfo_width() > 1 else 980
            self.geometry(f"{win_w}x{need}")

    # ---- 视图切换与监控 ----

    def _toggle_view(self, name: str) -> None:
        """启动器 / 流量监控 两视图互斥切换，监控采样只在显示时运行。"""
        if name == self.current_view:
            return
        # 切换视图时停掉族哨兵（回到启动器且有族运行时会随下次启动重建）
        self._stop_family_sentinel()
        if name == "monitor":
            self._ensure_monitor()
            self.launcher_view.pack_forget()
            self.monitor_view.pack(fill="both", expand=True)
            self._start_monitor()
            self.monitor_view.on_show()
            self.status_var.set("流量监控 · 每秒采样")
        else:
            self._stop_monitor()
            self.monitor_view.on_hide()
            self.monitor_view.pack_forget()
            self.launcher_view.pack(fill="both", expand=True)
            up = sum(1 for a in self.adapters if a.is_up)
            self.status_var.set(
                f"{len(self.adapters)} 个网卡 · {up} 个已连接 · "
                f"{time.strftime('%H:%M:%S')}")
        self.current_view = name
        self._paint_view_buttons()

    def _ensure_monitor(self) -> None:
        if self.monitor_view is not None:
            return
        from monitor.ui import MonitorView

        self.monitor_view = MonitorView(self.view_container, self)

    def _start_monitor(self) -> None:
        if self.monitor_thread is not None and self.monitor_thread.is_alive():
            return
        from monitor import MonitorThread

        self.monitor_thread = MonitorThread(
            self.get_bindings, get_adapters=lambda: self.adapters,
            get_relay_map=launcher.relay_map)
        self.monitor_thread.start()

    def _stop_monitor(self) -> None:
        thread = self.monitor_thread
        if thread is None:
            return
        thread.stop()
        thread.join(timeout=1.5)
        self.monitor_thread = None

    def monitor_snapshot(self):
        """供监控视图轮询读取最新快照。"""
        thread = self.monitor_thread
        return thread.latest() if thread is not None else None

    def get_bindings(self) -> dict:
        """exe 路径（小写）→ 绑定的网卡，实时反映配置变化。

        同时登记文件名（如 gameviewer.exe）作为兜底键：同一应用可能从
        子目录（bin\\）启动，路径不同但文件名一致，仍应视为已绑定。
        """
        result = {}
        for adapter in self.adapters:
            apps = storage.get_apps(self.config_data, adapter.id, adapter.name)
            for app in apps:
                exe = (app.get("exe_path") or "").lower()
                if not exe:
                    continue
                result.setdefault(exe, adapter)
                name = exe.rsplit("\\", 1)[-1]
                result.setdefault(name, adapter)
        return result

    # ---- 网卡刷新 ----

    def refresh(self) -> None:
        """后台线程枚举网卡，完成后回主线程重建卡片。"""
        self.status_var.set("正在枚举网卡…")
        threading.Thread(target=self._refresh_worker, daemon=True).start()

    def _refresh_worker(self) -> None:
        error = ""
        adapters = []
        try:
            adapters = enumerate_adapters()
        except Exception as exc:
            error = f"网卡枚举失败：{exc}"
        self._ui(lambda: self._apply_adapters(adapters, error))

    def _apply_adapters(self, adapters: list, error: str) -> None:
        for child in self.cards_frame.winfo_children():
            child.destroy()
        self.cards = {}
        self.adapters = adapters

        if error:
            self.status_var.set(error)
        else:
            up_count = sum(1 for a in adapters if a.is_up)
            self.status_var.set(
                f"{len(adapters)} 个网卡 · {up_count} 个已连接 · "
                f"{time.strftime('%H:%M:%S')}")

        for adapter in adapters:
            apps = storage.get_apps(self.config_data, adapter.id, adapter.name)
            card = AdapterCard(self.cards_frame, adapter, apps, self)
            self.cards[adapter.id] = card
        self._regrid(force=True)
        self.update_idletasks()
        self._fit_window_height()

    def _regrid(self, event=None, force: bool = False) -> None:
        """根据窗口宽度决定每行卡片数并重新排布。"""
        width = self.body_canvas.winfo_width() or 980
        cols = self._cols_for_width(width)
        for i, card in enumerate(self.cards.values()):
            card.grid_configure(row=i // cols, column=i % cols,
                                padx=self.CARD_GAP // 2,
                                pady=self.CARD_GAP // 2, sticky="n")
        self.cards_frame.configure(
            width=max(cols * (AdapterCard.W + self.CARD_GAP), 200))

    # ---- 卡片回调（增删启动） ----

    def rebind_app(self, exe_path: str, app_name: str, target) -> bool:
        """把应用从原网卡解绑并绑到 target（target=None 表示取消绑定）。

        保留原有的启动参数与工作目录；监控页右键改绑即调用此方法。
        """
        exe_lower = (exe_path or "").lower()
        if not exe_lower:
            return False

        entry = None
        changed = False
        for adapter in self.adapters:
            apps = storage.get_apps(self.config_data, adapter.id, adapter.name)
            keep = []
            for app in apps:
                if (app.get("exe_path") or "").lower() == exe_lower:
                    if entry is None:
                        entry = dict(app)
                    changed = True
                    continue
                keep.append(app)
            if len(keep) != len(apps):
                storage.set_apps(self.config_data, adapter.id, adapter.name,
                                 keep)

        if target is not None:
            apps = storage.get_apps(self.config_data, target.id, target.name)
            if not any((a.get("exe_path") or "").lower() == exe_lower
                       for a in apps):
                apps.append(entry or {"name": app_name, "exe_path": exe_path,
                                      "args": [], "workdir": ""})
                storage.set_apps(self.config_data, target.id, target.name, apps)
                changed = True

        if changed:
            storage.save_config(self.config_data)
            self._reload_cards()
        return changed

    def _reload_cards(self) -> None:
        """配置变更后刷新启动器卡片上的应用列表。"""
        for adapter in self.adapters:
            card = self.cards.get(adapter.id)
            if card is not None:
                card.reload(storage.get_apps(self.config_data, adapter.id,
                                             adapter.name))

    def on_add(self, adapter: Adapter) -> None:
        path = filedialog.askopenfilename(
            parent=self, title="选择程序或快捷方式",
            filetypes=[("程序 / 快捷方式", "*.exe *.lnk"),
                       ("所有文件", "*.*")])
        if path:
            self._add_paths(adapter, [path])

    def on_drop_files(self, adapter: Adapter, paths: list) -> None:
        self._add_paths(adapter, paths)

    def _add_paths(self, adapter: Adapter, paths: list) -> None:
        card = self.cards.get(adapter.id)
        if card is None:
            return
        apps = storage.get_apps(self.config_data, adapter.id, adapter.name)
        added = 0
        added_entries = []
        located = []                    # 路径被还原成启动存根时的提示
        for raw in paths:
            path = Path(raw.strip('"'))
            ext = path.suffix.lower()
            if ext == ".lnk":
                exe, args, workdir = resolve_shortcut(path)
                if not exe or not Path(exe).is_file():
                    card.toast(f"快捷方式目标不存在：{path.name}", ok=False)
                    continue
                exe_path, app_args, name = exe, list(args), path.stem
            elif ext == ".exe":
                if not path.is_file():
                    card.toast(f"文件不存在：{path.name}", ok=False)
                    continue
                exe_path, app_args, name = str(path), [], path.stem
                workdir = ""
            else:
                card.toast(f"仅支持 .exe 或 .lnk 文件：{path.name}", ok=False)
                continue
            # 版本目录（…\Application\<版本号>\msedge.exe）里的 exe 能启动，
            # 但启动入口是外层 Application 下的存根，统一还原后再登记。
            normalized = normalize_exe_path(exe_path)
            if normalized and normalized != exe_path:
                located.append(f"已自动定位到启动入口：{normalized}")
                exe_path = normalized
            if any(a["exe_path"].lower() == exe_path.lower() for a in apps):
                card.toast(f"已存在：{name}", ok=False)
                continue
            entry = {"name": name, "exe_path": exe_path,
                     "args": app_args, "workdir": workdir}
            apps.append(entry)
            added_entries.append(entry)
            added += 1
        if added:
            storage.set_apps(self.config_data, adapter.id, adapter.name, apps)
            storage.save_config(self.config_data)
            card.reload(storage.get_apps(self.config_data, adapter.id,
                                         adapter.name))
            card.toast(f"已添加 {added} 个应用到 {adapter.name}")
            for note in located:        # 后发覆盖先发，用户看到的是路径纠正
                card.toast(note)
            # 后台发现应用族（PowerShell 扫描不卡 UI），完成后弹确认卡
            for entry in added_entries:
                self._queue_family_discovery(adapter, entry)

    def on_remove(self, adapter: Adapter, idx: int) -> None:
        card = self.cards.get(adapter.id)
        if card is None:
            return
        apps = storage.get_apps(self.config_data, adapter.id, adapter.name)
        if not 0 <= idx < len(apps):
            return
        removed = apps.pop(idx)
        storage.set_apps(self.config_data, adapter.id, adapter.name, apps)
        storage.save_config(self.config_data)
        card.reload(apps)
        card.toast(f"已移除 {removed.get('name', '')}")

    def on_set_route(self, adapter: Adapter, idx: int, route: str) -> None:
        """右键菜单切换某应用的启动通道（写回配置并刷新徽标）。

        只修改被操作的条目；auto 时移除 route 键，不给其他条目凭空加键。
        """
        card = self.cards.get(adapter.id)
        if card is None:
            return
        apps = storage.get_apps(self.config_data, adapter.id, adapter.name)
        if not 0 <= idx < len(apps):
            return
        app = apps[idx]
        try:
            storage.set_route(app, route)
        except ValueError:
            card.toast(f"无效通道设置：{route}", ok=False)
            return
        storage.set_apps(self.config_data, adapter.id, adapter.name, apps)
        storage.save_config(self.config_data)
        card.reload(storage.get_apps(self.config_data, adapter.id,
                                     adapter.name))

        name = app.get("name", "")
        raw_exe = str(app.get("exe_path") or "")
        exe_path = normalize_exe_path(raw_exe) or raw_exe
        label = {"auto": "自动", "inject": "强制注入", "proxy": "强制代理"}.get(
            route, route)
        if route == "auto":
            mode = detect_route_mode(exe_path)
            card.toast(f"已切换为自动：{name} 将按类型走"
                       f"{theme.ROUTE_LABEL[mode]}通道（{adapter.name}）")
            return
        msg = (f"已切换为{label}：{name} 将通过"
               f"{theme.ROUTE_LABEL[route]}走 {adapter.name}")
        if route == "proxy" and detect_route_mode(exe_path) != "proxy":
            msg += "；该应用可能不认代理参数，若无法上网请改回注入"
        card.toast(msg)

    # ---- 应用族：后台发现 → 确认卡 → 保存 ----

    def _queue_family_discovery(self, adapter: Adapter, app_entry: dict) -> None:
        """登记完成后后台跑静态发现；PowerShell 扫描不卡 UI。

        已有族或条目已失效时跳过；主窗口销毁后结果直接丢弃。
        """
        if storage.family_for_app(app_entry):
            return
        exe = app_entry.get("exe_path") or ""
        if not exe:
            return

        def worker():
            result = discovery.discover_family(exe)
            self._ui(lambda: self._on_family_discovered(
                adapter, app_entry, result))

        threading.Thread(target=worker, daemon=True,
                         name="family-discover").start()

    def _on_family_discovered(self, adapter: Adapter, app_entry: dict,
                              result) -> None:
        """发现完成回调（主线程）：窗口已销毁则丢弃；无候选不打扰。"""
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        # 条目可能已被用户移除
        apps = storage.get_apps(self.config_data, adapter.id, adapter.name)
        exe_lower = (app_entry.get("exe_path") or "").lower()
        if not any((a.get("exe_path") or "").lower() == exe_lower
                   for a in apps):
            return
        if not family_candidates(result):
            return  # 单进程应用：不弹卡，行为与之前一致
        FamilyConfirmDialog(self, adapter, app_entry, result,
                            lambda checked: self.confirm_family(
                                adapter, app_entry, result, checked))

    def confirm_family(self, adapter: Adapter, app_entry: dict,
                       result, checked: list) -> None:
        """确认卡「保存并绑定」：建族 + 主程序挂 family 键 + 刷新 + toast。"""
        saved = save_family_selection(self.config_data, app_entry, result,
                                      checked)
        if saved is None:
            return
        fid, count = saved
        storage.save_config(self.config_data)
        self._reload_cards()
        name = storage.load_families(self.config_data).get(fid, {}).get(
            "name", "")
        card = self.cards.get(adapter.id)
        if card is not None:
            card.toast(f"已创建应用族：{name}（{count} 个成员）")

    def on_show_family(self, adapter: Adapter, idx: int) -> None:
        """点击卡片「族：X +N」小字 → 只读族成员列表。"""
        card = self.cards.get(adapter.id)
        if card is None or not 0 <= idx < len(card.apps):
            return
        member_status = {}
        sentinel = self._family_sentinel
        if sentinel is not None:
            fid = storage.family_for_app(card.apps[idx])
            if fid and sentinel.family.get("id") == fid:
                member_status = sentinel.status
        FamilyInfoDialog(self, adapter, card.apps[idx], self.config_data,
                         member_status=member_status)

    # ---- 应用族运行期哨兵 ----

    def _start_family_sentinel(self, fam: dict, main_pid: int, main_exe: str,
                               mode: str, adapter: Adapter) -> None:
        """族主程序启动后开始盯防；先停掉旧哨兵（同屏只盯一族）。"""
        self._stop_family_sentinel()

        def on_alerts(alerts):
            self._ui(lambda: self._show_family_alerts(alerts, fam, adapter))

        sentinel = family_sentinel.FamilySentinel(
            family=fam, main_pid=main_pid, main_exe=main_exe, mode=mode,
            bound_adapter=adapter, on_alerts=on_alerts)
        sentinel.start()
        self._family_sentinel = sentinel

    def _stop_family_sentinel(self) -> None:
        sentinel = self._family_sentinel
        if sentinel is not None:
            sentinel.stop()
            self._family_sentinel = None

    def _show_family_alerts(self, alerts: list, fam: dict,
                            adapter: Adapter) -> None:
        """族告警 → 绑定网卡的卡片 toast（sentinel 已按 60s 去重）。"""
        card = self.cards.get(adapter.id)
        if card is None:
            return
        fam_name = fam.get("name", "")
        for alert in alerts:
            card.toast(f"⚠ {alert.message}（族：{fam_name}）")

    def on_launch(self, adapter: Adapter, app: dict,
                  card: AdapterCard, idx: int) -> None:
        """启动前现查现用网卡 IP，按 route 选择双通道并给出反馈。

        route="auto" 时按 exe 类型自动判定：Chromium 系走本地代理通道
        （launch_proxied），其余走 ForceBindIP 注入通道（launch_bound）。
        """

        def worker():
            ip = current_ip_for(adapter)
            if not ip:
                self._ui(lambda: card.toast(
                    f"{adapter.name} 当前没有可用 IPv4，已拒绝启动——"
                    "若放任启动，流量会静默走默认线路", ok=False))
                return
            # 防御老配置：判通道前先把版本目录路径还原成启动存根，
            # 否则 Chromium 会被误判成注入通道（流量真的不按网卡走）。
            raw_exe = str(app.get("exe_path") or "")
            exe_path = normalize_exe_path(raw_exe) or raw_exe
            route = storage.get_route(app)
            if route == "auto":
                mode = detect_route_mode(exe_path)
            else:
                mode = route
            if mode == "inject" and netpref.needs_ipv4_preference(adapter.name):
                self._ui(lambda: self._hint_ipv6_leak(adapter.name))
            try:
                if mode == "proxy":
                    handle = launch_proxied(
                        ip, exe_path, app.get("args", []),
                        workdir=app.get("workdir") or None)
                else:
                    proc = launch_bound(
                        ip, exe_path, app.get("args", []),
                        workdir=app.get("workdir") or None)
                    handle = LaunchHandle(mode="inject", proc=proc,
                                          app_exe=str(exe_path),
                                          source_ip=ip)
            except AlreadyRunning as exc:
                msg = str(exc)
                self._ui(lambda: card.toast(msg, ok=False))
                return
            except EgressUnavailable as exc:
                err = str(exc)
                self._ui(lambda: card.toast(
                    f"{err}——已取消启动，避免流量走默认线路", ok=False))
                return
            except LauncherError as exc:
                msg = str(exc)
                self._ui(lambda: messagebox.showerror(
                    "启动失败", msg + "\n\n提示：也可尝试以管理员身份运行 "
                    "NetPicker。", parent=self))
                return

            self._launch_handles.append(handle)
            self._ui(lambda: self._after_launch(handle, card, idx,
                                                adapter, app))

        threading.Thread(target=worker, daemon=True).start()

    # ---- 启动后自检 ----------------------------------------------------

    def _after_launch(self, handle, card, idx: int, adapter: Adapter,
                      app: dict) -> None:
        """注入通道立即报成功；代理通道等自检通过再报，避免谎报。"""
        if not self.winfo_exists():
            return
        if handle.mode != "proxy":
            self._announce_launch(handle, card, idx, adapter, app)
        self.after(1500, lambda: self._verify_launch(handle, card, idx,
                                                     adapter, app))

    def _verify_launch(self, handle, card, idx: int, adapter: Adapter,
                       app: dict) -> None:
        """1.5 秒后确认进程仍在：代理参数最常死在「被已有实例接管」。"""
        if not self.winfo_exists() or handle not in self._launch_handles:
            return
        if not handle.alive():
            try:
                handle.stop()
            except Exception:
                pass
            try:
                self._launch_handles.remove(handle)
            except ValueError:
                pass
            card.set_running(idx, False)
            if handle.mode == "proxy":
                card.toast("浏览器进程已提前退出，代理参数未生效（可能被已在运行的"
                           "实例接管）；请关闭该应用后重试", ok=False)
            else:
                card.toast("进程已立即退出，未能确认启动成功；请重试",
                           ok=False)
            return
        if handle.mode == "proxy":
            self._announce_launch(handle, card, idx, adapter, app)
            # 命令行探测窗口 3 秒：到点后再给结论，只提示/告警，不动进程
            self.after(3500, lambda: self._verify_proxy_args(handle, card, idx))

    def _verify_proxy_args(self, handle, card, idx: int) -> None:
        """3.5 秒后看命令行探测结论：没下发代理参数就红字 + 红徽标。

        用户可能正在用这个浏览器，所以不结束进程、不动绿点，只做视觉与
        文案；徽标在 handle.verified 为真时恢复成正常通道徽标。
        """
        if not self.winfo_exists():
            return
        if handle.mode != "proxy":
            return
        set_warning = getattr(card, "set_proxy_warning", None)
        if handle.verified:
            if set_warning is not None:
                set_warning(idx, False)
            return
        reason = handle.verify_reason or "代理参数未生效"
        if set_warning is not None:
            set_warning(idx, True)
        card.toast(f"未检测到代理参数：{reason}", ok=False)

    def _announce_launch(self, handle, card, idx: int, adapter: Adapter,
                         app: dict) -> None:
        """启动成功：绿点、通道 toast、族摘要、哨兵、退出轮询。"""
        card.set_running(idx, True)
        set_warning = getattr(card, "set_proxy_warning", None)
        if set_warning is not None:
            set_warning(idx, False)   # 重新启动时清掉上一次的告警徽标
        channel = "本地代理" if handle.mode == "proxy" else "注入"
        text = f"已通过 {channel} 启动（出口 {adapter.name}）"
        if handle.note:
            text += f"——{handle.note}"
        # 有族的主程序：追加覆盖摘要（按主程序通道语义）
        fid = storage.family_for_app(app)
        fam = storage.load_families(self.config_data).get(fid) if fid else None
        if fam is not None:
            text += "\n" + family_toast_suffix(
                handle.mode, len(fam.get("members") or []), adapter.name)
        if handle.profile_created and handle.profile_dir is not None:
            text += ("\n已使用独立配置目录，首次启动需在该应用里登录一次"
                     f"（路径：{handle.profile_dir}）")
        card.toast(text)
        # 族运行期哨兵：盯未受保护的成员联网
        if fam is not None:
            self._start_family_sentinel(fam, handle.pid,
                                        app["exe_path"], handle.mode, adapter)
        threading.Thread(target=self._poll_handle,
                         args=(handle, card, idx), daemon=True).start()

    def _poll_handle(self, handle, card, idx: int) -> None:
        """进程树还有活口就不算退出（独立 profile 下可能自拉起新主进程）。"""
        while handle in self._launch_handles:
            if handle.proc.poll() is not None and not handle.live_pids():
                break
            time.sleep(2)
        try:
            self._launch_handles.remove(handle)
        except ValueError:
            return                    # 已被自检/结束进程树移除，别重复翻状态
        self._ui(lambda: card.set_running(idx, False))

    # ---- 退出 ----

    def _on_close(self) -> None:
        live_proxy = [h for h in list(self._launch_handles)
                      if h.mode == "proxy" and h.alive()]
        if live_proxy and not messagebox.askyesno(
                "确认退出",
                "关闭 NetPicker 会断开本地代理，正在通过代理上网的应用将无法"
                "联网。\n仍要退出吗？", parent=self):
            return
        self._stop_monitor()
        self._stop_family_sentinel()
        for handle in list(self._launch_handles):  # 停所有本地代理，不留端口
            try:
                handle.stop()
            except Exception:
                pass
        self._launch_handles.clear()
        launcher.stop_all()   # 兜底：登记表里可能还有未入列表的句柄
        storage.save_config(self.config_data)
        self.destroy()

    # ---- 结束进程树 ----------------------------------------------------

    def handle_for(self, adapter: Adapter, idx: int):
        """该卡片位置当前受管的启动句柄；没有则 None（菜单据此置灰）。

        代理实例登记在 launcher 的全局表里；注入实例只在本窗口的
        _launch_handles 中，按 exe 路径兜底匹配。
        """
        apps = storage.get_apps(self.config_data, adapter.id, adapter.name)
        if not 0 <= idx < len(apps):
            return None
        exe = (apps[idx].get("exe_path") or "").lower()
        handle = launcher.find_active(exe)
        if handle is not None:
            return handle
        for item in list(self._launch_handles):
            try:
                if (item.app_exe or "").lower() == exe and item.alive():
                    return item
            except Exception:
                continue
        return None

    def on_kill_tree(self, adapter: Adapter, idx: int) -> None:
        """右键菜单：按进程树结束该应用的受管实例（含自拉起子进程）。"""
        card = self.cards.get(adapter.id)
        apps = storage.get_apps(self.config_data, adapter.id, adapter.name)
        if card is None or not 0 <= idx < len(apps):
            return
        app = apps[idx]
        handle = self.handle_for(adapter, idx)

        def worker():
            count = 0
            if handle is not None:
                count = handle.terminate_tree()
                handle.stop()
                try:
                    self._launch_handles.remove(handle)
                except ValueError:
                    pass
                try:
                    launcher.unregister_handle(handle)
                except Exception:
                    pass
            self._ui(lambda: card.set_running(idx, False))
            if count:
                msg = f"已结束 {app.get('name', '')} 的进程树（{count} 个进程）"
            else:
                msg = f"{app.get('name', '')} 当前没有受管进程"
            self._ui(lambda: card.toast(msg, ok=bool(count)))

        threading.Thread(target=worker, daemon=True).start()
