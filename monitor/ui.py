"""监控视图：网卡速率总览 + 应用流量列表 + 走错线告警。

只负责展示，所有数据来自 `MonitorThread.latest()` 的不可变快照。
每秒轮询一次，进程集合不变时只做 itemconfigure 原位更新。
"""
from __future__ import annotations

import tkinter as tk

import theme
from icons import get_app_icon
from monitor.sampler import (
    ProcTraffic,
    RiskLevel,
    SampleSnapshot,
    format_bytes,
    format_rate,
)


class ThinScrollbar(tk.Canvas):
    """监控列表用的细滚动条（与主界面同款，避免循环导入故独立实现）。"""

    PACK_KW = {"side": "right", "fill": "y", "padx": (0, 4)}

    def __init__(self, master, canvas: tk.Canvas, **kw):
        super().__init__(master, width=10, bg=theme.BG,
                         highlightthickness=0, **kw)
        self.canvas = canvas
        self._first, self._last = 0.0, 1.0
        canvas.configure(yscrollcommand=self.set)
        self.pack(**self.PACK_KW)
        self.bind("<Configure>", lambda e: self._redraw())
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<B1-Motion>", self._on_drag)

    def set(self, first, last) -> None:
        self._first, self._last = float(first), float(last)
        if self._first <= 0 and self._last >= 1:
            if self.winfo_manager():
                self.pack_forget()
        elif not self.winfo_ismapped():
            self.pack(**self.PACK_KW)
        self._redraw()

    def _redraw(self) -> None:
        self.delete("all")
        h = self.winfo_height()
        if h <= 1 or self._last <= self._first:
            return
        ratio = self._last - self._first
        thumb_h = max(ratio * h, min(30, h))
        y0 = (self._first / max(1.0 - ratio, 1e-9)) * (h - thumb_h) \
            if ratio * h < thumb_h else self._first * h
        self.create_rectangle(2, y0, self.winfo_width() - 2, y0 + thumb_h,
                              fill="#3d4658", outline="")

    def _on_press(self, event) -> None:
        h = max(self.winfo_height(), 1)
        if not (self._first * h <= event.y <= self._last * h):
            self.canvas.yview_scroll(1 if event.y > self._last * h else -1,
                                     "pages")

    def _on_drag(self, event) -> None:
        h = max(self.winfo_height(), 1)
        ratio = self._last - self._first
        max_first = max(1.0 - ratio, 0.0)
        new_first = (event.y / max(h - ratio * h, 1e-9)) * max_first
        self.canvas.yview_moveto(max(0.0, min(new_first, max_first)))


class NicCard(tk.Frame):
    """单张网卡卡片：类型徽标（有线/USB/Wi-Fi/虚拟）+ 实时速率 + 走势。

    整卡可点击：点击后筛选出经由该网卡的应用，再次点击取消筛选。
    """

    def __init__(self, master, on_click=None, **kw):
        super().__init__(master, bg=theme.CARD_BG, bd=0,
                         highlightthickness=2,
                         highlightbackground=theme.CARD_BG, **kw)
        self._on_click = on_click
        self._selected = False

        inner = tk.Frame(self, bg=theme.CARD_BG)
        inner.pack(fill="both", expand=True, padx=12, pady=10)

        top = tk.Frame(inner, bg=theme.CARD_BG)
        top.pack(fill="x")
        self.dot = tk.Canvas(top, width=8, height=8, bg=theme.CARD_BG,
                             highlightthickness=0)
        self.dot.pack(side="left", padx=(0, 6))
        self.dot.create_oval(0, 0, 8, 8, fill="#3ddc84", outline="")
        self.name_lbl = tk.Label(top, text="—", font=theme.FONT_BTN_BIG,
                                 bg=theme.CARD_BG, fg=theme.TEXT)
        self.name_lbl.pack(side="left")

        self.badge = tk.Label(top, text="", font=theme.FONT_BADGE,
                              bg=theme.BADGE["other"][0],
                              fg=theme.BADGE["other"][1], padx=7, pady=1)
        self.badge.pack(side="right")
        # "默认路由"小标：显示在类型徽标左侧，仅在 update_data 时按需展示
        self.default_lbl = tk.Label(top, text="默认路由",
                                    font=theme.FONT_BADGE,
                                    bg="#2a3140", fg=theme.TEXT_DIM,
                                    padx=7, pady=1)

        body = tk.Frame(inner, bg=theme.CARD_BG)
        body.pack(fill="x", pady=(6, 0))
        # 固定宽度 + 左对齐：速率文本每秒变化时不撑动卡片宽度
        self.rate_lbl = tk.Label(body, text="—", font=theme.FONT_MON_BIG,
                                 bg=theme.CARD_BG, fg=theme.TEXT,
                                 width=12, anchor="w")
        self.rate_lbl.pack(side="left")
        self.spark = tk.Canvas(body, width=110, height=30, bg=theme.CARD_BG,
                               highlightthickness=0)
        self.spark.pack(side="right")

        self.sub_lbl = tk.Label(inner, text="", font=theme.FONT_TINY,
                                bg=theme.CARD_BG, fg=theme.TEXT_DIM)
        self.sub_lbl.pack(anchor="w", pady=(2, 0))

        for widget in (self, inner, top, self.dot, self.name_lbl, self.badge,
                       self.default_lbl, body, self.rate_lbl, self.spark,
                       self.sub_lbl):
            widget.configure(cursor="hand2")
            widget.bind("<Button-1>", self._click)

    def _click(self, _event=None) -> None:
        if self._on_click is not None:
            self._on_click()

    def set_selected(self, selected: bool) -> None:
        self._selected = selected
        self.configure(
            highlightbackground=theme.ACCENT if selected else theme.CARD_BG)

    def update_data(self, nic, default_ifname: str = "") -> None:
        self.name_lbl.config(text=nic.name)
        bg, fg = theme.BADGE.get(nic.kind, theme.BADGE["other"])
        self.badge.config(text=theme.KIND_LABEL.get(nic.kind, "其他"),
                          bg=bg, fg=fg)
        if default_ifname and nic.name == default_ifname:
            self.default_lbl.pack(side="right", padx=(0, 6))
        else:
            self.default_lbl.pack_forget()
        self.rate_lbl.config(text=format_rate(nic.recv_bps))
        self.sub_lbl.config(
            text=f"{nic.ip or '无 IPv4'} · ↑ {format_rate(nic.sent_bps)} · "
                 f"累计 {format_bytes(nic.session_recv)} · 连接 {nic.conn_count}")
        self._draw_spark(nic.history)

    def _draw_spark(self, points) -> None:
        self.spark.delete("all")
        w, h = 110, 30
        if len(points) < 2:
            return
        peak = max(max(points), 1)
        step = w / max(len(points) - 1, 1)
        coords = []
        for i, value in enumerate(points):
            coords.extend([i * step, h - 2 - (value / peak) * (h - 6)])
        self.spark.create_line(*coords, fill=theme.ACCENT, width=1.4,
                               smooth=True)


class MonitorView(tk.Frame):
    """流量监控视图。"""

    def __init__(self, master, host):
        super().__init__(master, bg=theme.BG)
        self.host = host
        self._running = False
        self._job = None
        self._nic_cards = {}
        self._rows = {}
        self._row_keys = ()
        self._photos = {}
        self._last_snap = None
        self._filter_nic = None      # 点击网卡卡片后的筛选条件
        self._view_procs = ()        # 当前渲染（可能已筛选）的进程
        # 非默认线筛选时，"未绑定但确有连接走这条线"的应用默认折叠，
        # 用户点提示 chip 后才并入列表。
        self._show_rogue_unbound = False

        self._build()

    # ---- 界面 ----

    def _build(self) -> None:
        self.banner = tk.Frame(self, bg="#2a1618")
        self.banner.pack(fill="x", padx=14, pady=(10, 0))
        self.banner_title = tk.Label(
            self.banner, text="", font=theme.FONT_BTN_BIG, bg="#2a1618",
            fg="#ff8a8a", anchor="w")
        self.banner_title.pack(fill="x", padx=12, pady=(8, 0))
        self.banner_detail = tk.Label(
            self.banner, text="", font=theme.FONT_TINY, bg="#2a1618",
            fg=theme.TEXT_DIM, anchor="w")
        self.banner_detail.pack(fill="x", padx=12, pady=(2, 8))
        self.banner.pack_forget()

        self.nic_area = tk.Frame(self, bg=theme.BG)
        self.nic_area.pack(fill="x", padx=14, pady=(10, 6))

        head = tk.Frame(self, bg=theme.BG)
        head.pack(fill="x", padx=16, pady=(4, 2))
        tk.Label(head, text="应用", font=theme.FONT_TINY, bg=theme.BG,
                 fg=theme.TEXT_FAINT).pack(side="left")
        self.filter_lbl = tk.Label(
            head, text="", font=theme.FONT_TINY, bg=theme.BG,
            fg=theme.ACCENT, cursor="hand2")
        self.filter_lbl.pack(side="left", padx=(8, 0))
        self.filter_lbl.bind("<Button-1>", lambda e: self._toggle_filter(None))
        # 展开/收起"未绑定但走这条线"应用的提示 chip（无折叠项时隐藏）
        self.rogue_lbl = tk.Label(
            head, text="", font=theme.FONT_TINY, bg=theme.BG,
            fg=theme.RISK_COLOR["wrong_idle"], cursor="hand2")
        self.rogue_lbl.bind("<Button-1>", lambda e: self._toggle_rogue())
        self.summary_lbl = tk.Label(head, text="", font=theme.FONT_TINY,
                                    bg=theme.BG, fg=theme.TEXT_FAINT)
        self.summary_lbl.pack(side="right")

        body = tk.Frame(self, bg=theme.BG)
        body.pack(fill="both", expand=True, padx=14, pady=(0, 8))
        self.list_canvas = tk.Canvas(body, bg=theme.BG, highlightthickness=0)
        self.scrollbar = ThinScrollbar(body, self.list_canvas)
        self.list_canvas.pack(side="left", fill="both", expand=True)
        self.list_canvas.bind("<Configure>", lambda e: self._redraw_rows())
        self.list_canvas.bind("<Button-1>", self._on_click)
        self.list_canvas.bind(
            "<Configure>",
            lambda e: self.list_canvas.configure(
                scrollregion=self.list_canvas.bbox("all")), add="+")

        self.legend = tk.Label(
            self, text="点击网卡卡片可筛选该线路应用 · 右键应用可改绑网卡 · "
                       "绿=正常 红=走错线 橙=疑走错 空心黄=无法确认 灰=未运行/默认线路",
            font=theme.FONT_TINY, bg=theme.BG, fg=theme.TEXT_FAINT, anchor="w")
        self.legend.pack(fill="x", padx=16, pady=(0, 8))

        self._placeholder = tk.Label(
            self.list_canvas, text="正在采集…", font=theme.FONT_SUB,
            bg=theme.BG, fg=theme.TEXT_FAINT)
        self.list_canvas.create_window(20, 40, window=self._placeholder,
                                       anchor="nw", tags="placeholder")

    # ---- 生命周期 ----

    def start(self) -> None:
        self._running = True
        self._poll()

    def stop(self) -> None:
        self._running = False
        if self._job:
            try:
                self.after_cancel(self._job)
            except Exception:
                pass
            self._job = None

    def _poll(self) -> None:
        if not self._running:
            return
        snap = None
        try:
            snap = self.host.monitor_snapshot()
        except Exception as exc:
            self._placeholder.config(text=f"采样异常：{exc}")
        if snap is not None:
            self._render(snap)
        self._job = self.after(1000, self._poll)

    # ---- 渲染 ----

    def _render(self, snap: SampleSnapshot) -> None:
        self._last_snap = snap
        self._render_banner(snap)
        self._render_nics(snap)
        self._render_rows(snap)
        self.summary_lbl.config(text=self._summary_text(snap))

    def _summary_text(self, snap: SampleSnapshot) -> str:
        """顶部统计文案（筛选态附带折叠/展开的未绑定应用数量）。"""
        shown = len(self._view_procs)
        if self._filter_nic:
            scope = f"筛选 {shown} / 共 {snap.proc_count} 个应用"
            rogues = self._rogue_procs(snap)
            if rogues:
                state = "已展开" if self._show_rogue_unbound else "已折叠"
                scope += f" · 未绑定走这条线 {len(rogues)} 个{state}"
        else:
            scope = f"{snap.proc_count} 个应用"
        return (f"{scope} · {snap.conn_count} 条连接"
                f" · 异常 {snap.alert_count}"
                f" · 合计 ↓ {format_rate(snap.total_recv_bps)}"
                f" ↑ {format_rate(snap.total_sent_bps)}"
                f" · 默认 {snap.default_ifname or '—'}")

    def _render_banner(self, snap: SampleSnapshot) -> None:
        if not snap.alerts:
            if snap.estats_mode != 0:
                self.banner.configure(bg="#2a2415")
                self.banner_title.configure(
                    text="未以管理员身份运行：可以检测走错线的连接，但无法统计各应用速率",
                    bg="#2a2415", fg="#ffd54f")
                self.banner_detail.configure(
                    text="右键 NetPicker → 以管理员身份运行，可启用连接级流量统计",
                    bg="#2a2415")
                self.banner.pack(fill="x", padx=14, pady=(10, 0),
                                 before=self.nic_area)
            else:
                self.banner.pack_forget()
            return

        worst = snap.alerts[0]
        active = any(a.level is RiskLevel.WRONG_IFACE_ACTIVE for a in snap.alerts)
        bg = "#2a1618" if active else "#2a2415"
        self.banner.configure(bg=bg)
        count = len(snap.alerts)
        prefix = "检测到" if active else "疑似"
        self.banner_title.configure(
            text=f"{prefix} {count} 个应用走错线路",
            bg=bg, fg="#ff8a8a" if active else "#ffd54f")
        self.banner_detail.configure(text=worst.message, bg=bg)
        self.banner.pack(fill="x", padx=14, pady=(10, 0), before=self.nic_area)

    def _render_nics(self, snap: SampleSnapshot) -> None:
        names = list(snap.nics.keys())
        if set(names) != set(self._nic_cards):
            for child in self.nic_area.winfo_children():
                child.destroy()
            self._nic_cards = {}
            for index, name in enumerate(names):
                card = NicCard(self.nic_area,
                               on_click=lambda n=name: self._toggle_filter(n))
                card.grid(row=0, column=index, sticky="ew", padx=(0, 10))
                self._nic_cards[name] = card
            for index in range(len(names)):
                # uniform 让各列等宽：卡片内文本长度变化不再互相撑动列宽
                self.nic_area.grid_columnconfigure(index, weight=1,
                                                   uniform="niccards")
        if self._filter_nic and self._filter_nic not in self._nic_cards:
            self._filter_nic = None
            self._show_rogue_unbound = False
            self.rogue_lbl.pack_forget()
        for name, card in self._nic_cards.items():
            nic = snap.nics.get(name)
            if nic:
                card.update_data(nic, default_ifname=snap.default_ifname)
            card.set_selected(name == self._filter_nic)

    def _filtered(self, snap: SampleSnapshot) -> tuple:
        """按选中的网卡筛选（规则见 `_filter_procs`）。

        默认线：绑定到它的 + 所有未绑定应用（未绑定天然走默认线）；
        非默认线：只列绑定到它的应用，未绑定但确有连接走这条线的应用
        由 `_show_rogue_unbound` 控制是否并入。
        """
        return _filter_procs(snap.procs, self._filter_nic,
                             snap.default_ifname, self._show_rogue_unbound)

    def _toggle_filter(self, name) -> None:
        """点击网卡卡片筛选；再次点击同一张或点筛选标签可取消。"""
        self._filter_nic = None if name in (None, self._filter_nic) else name
        self._show_rogue_unbound = False   # 换筛选网卡必须重置展开态
        label = "全部应用" if not self._filter_nic else \
            f"筛选：{self._filter_nic} ✕"
        self.filter_lbl.config(text=label)
        self._row_keys = ()
        if self._last_snap is not None:
            self._redraw_rows(self._last_snap)
            self._sync_rogue_chip(self._last_snap)
            for nic_name, card in self._nic_cards.items():
                card.set_selected(nic_name == self._filter_nic)

    def _rogue_procs(self, snap: SampleSnapshot) -> tuple:
        """当前筛选下被折叠的"未绑定但走这条线"的应用。"""
        return _rogue_unbounds(snap.procs, self._filter_nic,
                               snap.default_ifname)

    def _sync_rogue_chip(self, snap: SampleSnapshot) -> None:
        """刷新提示 chip：有折叠项才显示，文案带数量与当前展开状态。"""
        rogues = self._rogue_procs(snap)
        if not rogues:
            self.rogue_lbl.pack_forget()
            return
        action = "收起" if self._show_rogue_unbound else "展开"
        self.rogue_lbl.config(
            text=f"⚠ 另有 {len(rogues)} 个未绑定应用有连接走这条线 {action}")
        if not self.rogue_lbl.winfo_manager():
            self.rogue_lbl.pack(side="left", padx=(8, 0))

    def _toggle_rogue(self) -> None:
        """展开/收起"未绑定但走这条线"的应用（仅非默认线筛选下有意义）。"""
        if not self._filter_nic or self._last_snap is None:
            return
        self._show_rogue_unbound = not self._show_rogue_unbound
        self._row_keys = ()
        self._redraw_rows(self._last_snap)
        self._sync_rogue_chip(self._last_snap)
        self._render_summary_only(self._last_snap)

    def _render_summary_only(self, snap: SampleSnapshot) -> None:
        """仅刷新顶部统计文案（展开/收起后行数变化，不必整帧重绘）。"""
        self.summary_lbl.config(text=self._summary_text(snap))

    def _render_rows(self, snap: SampleSnapshot) -> None:
        self._view_procs = self._filtered(snap)
        self._sync_rogue_chip(snap)
        keys = tuple(f"{p.exe_path.lower()}|{p.name.lower()}|{p.pid}"
                     for p in self._view_procs)
        if keys != self._row_keys:
            self._row_keys = keys
            self._redraw_rows(snap)
        else:
            self._update_rows(snap)
        bbox = self.list_canvas.bbox("all")
        if bbox:
            self.list_canvas.configure(
                scrollregion=(bbox[0], bbox[1], bbox[2], bbox[3] + 12))

    def _row_width(self) -> int:
        width = self.list_canvas.winfo_width()
        return width if width > 1 else 900

    def _redraw_rows(self, snap: SampleSnapshot | None = None) -> None:
        snap = snap or self._last_snap
        self.list_canvas.delete("row")
        self._rows = {}
        if snap is None:
            return
        procs = self._filtered(snap)
        self._view_procs = procs
        if procs:
            self.list_canvas.itemconfigure("placeholder", state="hidden")

        width = self._row_width()
        for index, proc in enumerate(procs):
            y0 = index * theme.MON_ROW_H
            self._draw_row(index, proc, y0, width, snap.default_ifname)

    def _badge(self, proc: ProcTraffic, default_ifname: str) -> tuple:
        """行内线路徽标的 (文本, 颜色)，_draw_row 与 _update_rows 共用。

        如实表达"这条应用的连接实际走了哪条线"（规则见 `_badge_for`），
        避免把"当前筛选的网卡"误当成默认路由。
        """
        return _badge_for(proc, self._filter_nic, default_ifname)

    def _draw_row(self, index: int, proc: ProcTraffic, y0: int,
                  width: int, default_ifname: str = "") -> None:
        tag = f"row{index}"
        risk = proc.risk.value
        color = theme.RISK_COLOR.get(risk, theme.TEXT_DIM)
        items = {}

        if proc.risk is RiskLevel.WRONG_IFACE_ACTIVE:
            self.list_canvas.create_rectangle(
                4, y0 + 2, width - 8, y0 + theme.MON_ROW_H - 4,
                fill="#25171a", outline="#5c2a2e", tags=(tag, "row"))
        elif index % 2 == 1:
            self.list_canvas.create_rectangle(
                4, y0 + 2, width - 8, y0 + theme.MON_ROW_H - 4,
                fill="#181b21", outline="", tags=(tag, "row"))

        icon_x = 20
        photo = None
        if proc.exe_path:
            try:
                photo = get_app_icon(proc.exe_path, 24)
                self._photos[tag] = photo
            except Exception:
                photo = None
        if photo is not None:
            self.list_canvas.create_image(icon_x, y0 + 21, image=photo,
                                          tags=(tag, "row"))
        else:
            self.list_canvas.create_oval(icon_x - 11, y0 + 10, icon_x + 11,
                                         y0 + 32, fill="#2a3140", outline="",
                                         tags=(tag, "row"))

        items["name"] = self.list_canvas.create_text(
            42, y0 + 21,
            text=_clip(proc.name, 14 if has_proxy_egress(proc) else 22),
            anchor="w", font=theme.FONT_BTN_BIG, fill=theme.TEXT,
            tags=(tag, "row"))
        if has_proxy_egress(proc):
            items["proxy"] = self._create_proxy_badge(tag, items["name"], y0)

        badge, badge_color = self._badge(proc, default_ifname)
        items["badge"] = self.list_canvas.create_text(
            210, y0 + 21, text=_clip(badge, 14), anchor="w",
            font=theme.FONT_TINY, fill=badge_color, tags=(tag, "row"))

        items["rate"] = self.list_canvas.create_text(
            330, y0 + 21, text=_rate_text(proc), anchor="w",
            font=theme.FONT_TINY, fill=theme.TEXT_DIM, tags=(tag, "row"))

        items["total"] = self.list_canvas.create_text(
            470, y0 + 21, text=f"累计 {format_bytes(proc.session_recv)}",
            anchor="w", font=theme.FONT_TINY, fill=theme.TEXT_FAINT,
            tags=(tag, "row"))

        items["conn"] = self.list_canvas.create_text(
            590, y0 + 21, text=f"TCP {proc.tcp_count} · UDP {proc.udp_count}",
            anchor="w", font=theme.FONT_TINY, fill=theme.TEXT_FAINT,
            tags=(tag, "row"))

        dot_x = 700
        if risk in theme.HOLLOW_RISK:
            items["dot"] = self.list_canvas.create_oval(
                dot_x - 4, y0 + 17, dot_x + 4, y0 + 25, fill="",
                outline=color, width=1.5, tags=(tag, "row"))
        else:
            items["dot"] = self.list_canvas.create_oval(
                dot_x - 4, y0 + 17, dot_x + 4, y0 + 25, fill=color,
                outline="", tags=(tag, "row"))

        items["status"] = self.list_canvas.create_text(
            dot_x + 10, y0 + 21,
            text=_clip(theme.RISK_LABEL.get(risk, risk), 24), anchor="w",
            font=theme.FONT_TINY, fill=color, tags=(tag, "row"))

        self._rows[tag] = items
        self.list_canvas.tag_bind(tag, "<Button-1>",
                                  lambda e, p=proc: self._show_detail(p))
        self.list_canvas.tag_bind(tag, "<Button-3>",
                                  lambda e, p=proc: self._show_row_menu(p, e))

    def _create_proxy_badge(self, tag: str, anchor_item, y0: int):
        """在应用名后画「⇢ 代理出口」小标记（代理通道归因行专用）。"""
        box = self.list_canvas.bbox(anchor_item) or (42, y0 + 10, 120, y0 + 32)
        return self.list_canvas.create_text(
            box[2] + 6, y0 + 21, text="⇢ 代理出口", anchor="w",
            font=theme.FONT_TINY, fill=theme.ROUTE_BADGE["proxy"][1],
            tags=(tag, "row"))

    def _sync_proxy_badge(self, tag: str, items: dict, proc: ProcTraffic,
                          y0: int) -> None:
        """原位更新代理标记：增删/挪位，不重建整行。"""
        proxy = has_proxy_egress(proc)
        item = items.get("proxy")
        if proxy and item is None:
            items["proxy"] = self._create_proxy_badge(tag, items["name"], y0)
        elif not proxy and item is not None:
            self.list_canvas.delete(item)
            items.pop("proxy", None)
        elif proxy and item is not None:
            box = self.list_canvas.bbox(items["name"])
            if box:
                self.list_canvas.coords(item, box[2] + 6, y0 + 21)

    def _update_rows(self, snap: SampleSnapshot) -> None:
        for index, proc in enumerate(self._view_procs):
            tag = f"row{index}"
            items = self._rows.get(tag)
            if not items:
                continue
            risk = proc.risk.value
            color = theme.RISK_COLOR.get(risk, theme.TEXT_DIM)
            self.list_canvas.itemconfigure(
                items["name"], text=_clip(
                    proc.name, 14 if has_proxy_egress(proc) else 22))
            self._sync_proxy_badge(tag, items, proc, index * theme.MON_ROW_H)
            badge, badge_color = self._badge(proc, snap.default_ifname)
            self.list_canvas.itemconfigure(
                items["badge"], text=_clip(badge, 14), fill=badge_color)
            self.list_canvas.itemconfigure(
                items["rate"], text=_rate_text(proc))
            self.list_canvas.itemconfigure(
                items["total"], text=f"累计 {format_bytes(proc.session_recv)}")
            self.list_canvas.itemconfigure(
                items["conn"],
                text=f"TCP {proc.tcp_count} · UDP {proc.udp_count}")
            self.list_canvas.itemconfigure(items["status"], text=theme.RISK_LABEL.get(risk, risk),
                                           fill=color)
            self.list_canvas.itemconfigure(items["dot"], outline=color,
                                           fill="" if risk in theme.HOLLOW_RISK else color)

    # ---- 交互 ----

    def _row_at(self, event):
        index = int(self.list_canvas.canvasy(event.y) // theme.MON_ROW_H)
        if 0 <= index < len(self._view_procs):
            return self._view_procs[index]
        return None

    def _on_click(self, event) -> None:
        proc = self._row_at(event)
        if proc is not None:
            self._show_detail(proc)

    def _show_row_menu(self, proc: ProcTraffic, event) -> None:
        """应用行右键：直接改绑网卡 / 查看明细 / 打开文件位置。"""
        menu = tk.Menu(self, tearoff=0, bg=theme.CARD_BG, fg=theme.TEXT,
                       activebackground="#2a3140", activeforeground=theme.TEXT,
                       font=theme.FONT_BTN, bd=1)
        bind_menu = tk.Menu(menu, tearoff=0, bg=theme.CARD_BG, fg=theme.TEXT,
                            activebackground="#2a3140",
                            activeforeground=theme.TEXT, font=theme.FONT_BTN)
        adapters = list(getattr(self.host, "adapters", None) or [])
        for adapter in adapters:
            label = (f"{adapter.name}  ({theme.KIND_LABEL.get(adapter.kind, '其他')}"
                     f" · {adapter.ip or '无 IPv4'})")
            if adapter.name == proc.bound_adapter_name:
                label = "✓ " + label
            bind_menu.add_command(
                label=label, command=lambda a=adapter: self._rebind(proc, a))
        if proc.bound_adapter_name:
            bind_menu.add_separator()
            bind_menu.add_command(label="取消绑定（走默认线路）",
                                  command=lambda: self._rebind(proc, None))
        has_exe = bool(proc.exe_path)
        if not adapters:
            bind_menu.add_command(label="（未检测到可用网卡）", state="disabled")
        menu.add_cascade(label="改绑到网卡", menu=bind_menu,
                         state="normal" if has_exe else "disabled")
        menu.add_command(label="查看连接明细",
                         command=lambda: self._show_detail(proc))
        menu.add_command(label="打开文件位置",
                         command=lambda: self._reveal(proc),
                         state="normal" if has_exe else "disabled")
        menu.add_separator()
        menu.add_command(label="复制连接信息",
                         command=lambda: self._copy(proc))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _rebind(self, proc: ProcTraffic, adapter) -> None:
        """调用宿主改绑，成功后提示并让下一帧刷新。"""
        try:
            changed = self.host.rebind_app(proc.exe_path, proc.name, adapter)
        except Exception as exc:
            self._toast(f"改绑失败：{exc}")
            return
        if changed:
            target = adapter.name if adapter is not None else "默认线路"
            self._toast(f"已将 {proc.name} 改为：{target}")
            self._row_keys = ()

    def _toast(self, text: str) -> None:
        """底部临时提示，2.4 秒后恢复图例。"""
        base = self.legend.cget("text")
        self.legend.config(text=text, fg=theme.ACCENT)
        self.after(2400, lambda: self.legend.config(text=base,
                                                    fg=theme.TEXT_FAINT))

    def _reveal(self, proc: ProcTraffic) -> None:
        import subprocess

        if proc.exe_path:
            subprocess.Popen(["explorer", "/select,", proc.exe_path],
                             creationflags=0x08000000)

    def _copy(self, proc: ProcTraffic) -> None:
        lines = [f"{proc.name}  线路={proc.bound_adapter_name or '未绑定'}  "
                 f"风险={theme.RISK_LABEL.get(proc.risk.value, proc.risk.value)}"]
        for conn in proc.conns:
            lines.append(conn.endpoint + f"  [{conn.iface_name or '未知'}]")
        self.clipboard_clear()
        self.clipboard_append("\n".join(lines))
        self._toast("连接信息已复制到剪贴板")

    def _show_detail(self, proc: ProcTraffic) -> None:
        win = tk.Toplevel(self)
        win.title(f"{proc.name} · 连接明细")
        win.configure(bg=theme.BG)
        win.geometry("760x420")
        win.transient(self.winfo_toplevel())

        head = tk.Frame(win, bg=theme.BG)
        head.pack(fill="x", padx=14, pady=(12, 6))
        tk.Label(head, text=proc.name, font=theme.FONT_TITLE, bg=theme.BG,
                 fg=theme.TEXT).pack(anchor="w")
        tk.Label(head, text=proc.exe_path or "（无法读取路径）",
                 font=theme.FONT_TINY, bg=theme.BG,
                 fg=theme.TEXT_FAINT).pack(anchor="w")
        risk_color = theme.RISK_COLOR.get(proc.risk.value, theme.TEXT_DIM)
        tk.Label(head, text=f"{theme.RISK_LABEL.get(proc.risk.value)} · {proc.note}",
                 font=theme.FONT_SUB, bg=theme.BG,
                 fg=risk_color).pack(anchor="w", pady=(4, 0))

        text = tk.Text(win, bg=theme.TOOLTIP_BG, fg=theme.TEXT_DIM,
                       font=theme.FONT_MONO, bd=0, padx=10, pady=8,
                       insertbackground=theme.TEXT)
        text.pack(fill="both", expand=True, padx=14, pady=(4, 14))
        text.insert("1.0", _conn_table(proc))
        text.configure(state="disabled")

    def on_show(self) -> None:
        self.start()

    def on_hide(self) -> None:
        self.stop()


def has_proxy_egress(proc: ProcTraffic) -> bool:
    """该应用是否有连接经本地代理出口（采样合成的 via_proxy 连接）。"""
    return any(getattr(conn, "via_proxy", False) for conn in proc.conns)


def _first_non_default_iface(proc: ProcTraffic, default_ifname: str) -> str:
    """进程连接里第一条走非默认线路的网卡名（无则空串）。"""
    for conn in proc.conns:
        if conn.iface_name and conn.iface_name != default_ifname:
            return conn.iface_name
    return ""


def _badge_for(proc: ProcTraffic, filter_nic, default_ifname: str) -> tuple:
    """线路徽标的 (文本, 颜色)：按"连接实际走哪条线"表达，不猜默认路由。

    口径与 `sampler.judge()` 严格一致 —— **存在任一非默认线连接即成立**
    （不看连接数量多数），否则同一行的徽标与风险列会自相矛盾。

    - 已绑定 → 绑定的网卡名（蓝色强调）；
    - 未绑定，筛选默认线但有连接走非默认线 → "未绑定·走了{网卡}"（橙）；
    - 未绑定，筛选默认线且只在默认线 → "未绑定·默认线"（灰）；
    - 未绑定，筛选非默认线（展开态可见）→ "未绑定·走了{网卡}"（橙）；
    - 未绑定，无筛选但存在连接走非默认网卡 → "未绑定·{网卡}"（橙）；
    - 未绑定，其余 → "未绑定"（灰）。
    """
    if proc.bound_adapter_name:
        return proc.bound_adapter_name, theme.ACCENT
    if filter_nic:
        if filter_nic == default_ifname:
            rogue = _first_non_default_iface(proc, default_ifname)
            if rogue:
                return (f"未绑定·走了{rogue}",
                        theme.RISK_COLOR["wrong_idle"])
            return "未绑定·默认线", theme.TEXT_FAINT
        return (f"未绑定·走了{filter_nic}",
                theme.RISK_COLOR["wrong_idle"])
    rogue = _first_non_default_iface(proc, default_ifname)
    if rogue:
        return f"未绑定·{rogue}", theme.RISK_COLOR["wrong_idle"]
    return "未绑定", theme.TEXT_FAINT


def _rogue_unbounds(procs, filter_nic, default_ifname: str) -> tuple:
    """未绑定、但确有连接走 `filter_nic`（非默认线）的应用。"""
    if not filter_nic or filter_nic == default_ifname:
        return ()
    return tuple(
        proc for proc in procs
        if not proc.bound_adapter_name
        and any(conn.iface_name == filter_nic for conn in proc.conns))


def _filter_procs(procs, filter_nic, default_ifname: str,
                  show_rogue: bool = False) -> tuple:
    """按网卡筛选应用集合（纯函数，便于单测）。

    默认线：绑定到它的 + 所有未绑定应用（未绑定天然走默认线）。
    非默认线：只列绑定到它的应用；`show_rogue` 为真时并入
    "未绑定但确有连接走这条线"的应用。
    """
    if not filter_nic:
        return tuple(procs)
    if filter_nic == default_ifname:
        return tuple(
            proc for proc in procs
            if proc.bound_adapter_name == filter_nic
            or not proc.bound_adapter_name)
    result = [proc for proc in procs
              if proc.bound_adapter_name == filter_nic]
    if show_rogue:
        result.extend(_rogue_unbounds(procs, filter_nic, default_ifname))
    return tuple(result)


def _clip(text: str, limit: int) -> str:
    text = text or ""
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _rate_text(proc: ProcTraffic) -> str:
    if proc.recv_bps < 0:
        return "↓ —  ↑ —"
    return f"↓ {format_rate(proc.recv_bps)}  ↑ {format_rate(proc.sent_bps)}"


def _conn_table(proc: ProcTraffic) -> str:
    if not proc.conns:
        return "该应用当前没有网络连接。"
    lines = [
        f"{'协议':<5}{'本地地址':<26}{'远端地址':<30}{'网卡':<18}{'发送':>10}{'接收':>10}",
        "-" * 100,
    ]
    for conn in proc.conns:
        local = f"{conn.laddr_ip}:{conn.laddr_port}"
        remote = f"{conn.raddr_ip}:{conn.raddr_port}" if conn.raddr_ip else "—"
        sent = format_bytes(conn.bytes_out) if conn.estats_ok else "—"
        recv = format_bytes(conn.bytes_in) if conn.estats_ok else "—"
        lines.append(
            f"{conn.proto.upper():<5}{local:<26}{remote:<30}"
            f"{(conn.iface_name or '未知'):<18}{sent:>10}{recv:>10}")
    lines.append("")
    lines.append("说明：发送/接收为连接级累计字节（TCP ESTATS）；UDP 不提供字节统计。")
    return "\n".join(lines)
