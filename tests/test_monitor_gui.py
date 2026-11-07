"""监控视图 GUI 冒烟：视图切换、采样生命周期、行渲染与状态点对应。

只验证"能跑、能切换、能停"，不做像素级断言，便于在无桌面环境下跳过。
"""
from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import NetPickerApp  # noqa: E402
from monitor import RiskLevel  # noqa: E402
from monitor.sampler import ConnInfo, ProcTraffic, judge  # noqa: E402
from monitor.ui import _badge_for, _clip, _filter_procs  # noqa: E402
import theme  # noqa: E402


def _conn(iface: str) -> ConnInfo:
    return ConnInfo(proto="tcp", laddr_ip="192.168.2.20", laddr_port=5000,
                    raddr_ip="1.1.1.1", raddr_port=443, status="ESTABLISHED",
                    bytes_in=0, bytes_out=0, estats_ok=False,
                    iface_name=iface, is_loopback=False)


def _proc(name: str, iface: str,
          risk: RiskLevel = RiskLevel.UNBOUND_DEFAULT) -> ProcTraffic:
    """未绑定、且有一条连接经由 `iface` 的假进程，用于徽标/筛选取证。"""
    return ProcTraffic(pid=1, name=name, exe_path="C:\\" + name,
                       bound_adapter_id="", bound_adapter_name="",
                       risk=risk, sent_bps=0.0,
                       recv_bps=0.0, session_sent=0, session_recv=0,
                       tcp_count=1, udp_count=0, conns=(_conn(iface),))


def _proxy_conn(iface: str) -> ConnInfo:
    """代理出口的合成连接（本地是回环端点，出口网卡由 iface 表达）。"""
    return ConnInfo(proto="tcp", laddr_ip="127.0.0.1", laddr_port=50001,
                    raddr_ip="", raddr_port=0, status="ESTABLISHED",
                    bytes_in=-1, bytes_out=-1, estats_ok=False,
                    iface_name=iface, is_loopback=True, via_proxy=True)


def _unbound_proc(name: str, ifaces, default_ifname: str) -> ProcTraffic:
    """未绑定进程，risk 由真实 `judge()` 依据其连接算出（与采样同源）。"""
    conns = tuple(_conn(iface) for iface in ifaces)
    risk, _note = judge(None, conns, {}, 0, default_ifname=default_ifname)
    return ProcTraffic(pid=1, name=name, exe_path="C:\\" + name,
                       bound_adapter_id="", bound_adapter_name="",
                       risk=risk, sent_bps=0.0, recv_bps=0.0,
                       session_sent=0, session_recv=0,
                       tcp_count=len(conns), udp_count=0, conns=conns)


class MonitorViewSmokeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = NetPickerApp()
        cls.app.update()
        # 等网卡枚举完成
        deadline = time.time() + 12
        while time.time() < deadline and not cls.app.cards:
            cls.app.update()
            time.sleep(0.1)

    @classmethod
    def tearDownClass(cls):
        cls.app._on_close()

    def _wait_snapshot(self, timeout=10):
        deadline = time.time() + timeout
        while time.time() < deadline:
            self.app.update()
            snap = self.app.monitor_snapshot()
            if snap is not None:
                return snap
            time.sleep(0.2)
        return None

    def _wait_rows(self, timeout=8):
        """等待 UI 轮询把快照渲染成行（轮询在 1s 节拍上）。"""
        deadline = time.time() + timeout
        view = self.app.monitor_view
        while time.time() < deadline:
            self.app.update()
            if view is not None and view._rows:
                return view._rows
            time.sleep(0.2)
        return {}

    def test_01_switch_to_monitor_starts_sampling(self):
        self.app._toggle_view("monitor")
        self.app.update()
        self.assertEqual("monitor", self.app.current_view)
        self.assertIsNotNone(self.app.monitor_view)
        self.assertTrue(self.app.monitor_thread.is_alive())
        self.assertIsNotNone(self._wait_snapshot())
        self.assertTrue(self._wait_rows())

    def test_02_snapshot_has_nics_and_rows(self):
        snap = self._wait_snapshot()
        self.assertIsNotNone(snap)
        self.assertGreaterEqual(len(snap.nics), 1)
        view = self.app.monitor_view
        rows = self._wait_rows()
        self.assertEqual(len(snap.procs), len(rows))
        self.assertGreaterEqual(len(view._nic_cards), 1)

    def test_03_risk_colors_cover_all_levels(self):
        for level in RiskLevel:
            self.assertIn(level.value, theme.RISK_COLOR)
            self.assertIn(level.value, theme.RISK_LABEL)

    def test_04_unverified_levels_use_hollow_dot(self):
        for level in (RiskLevel.UDP_UNVERIFIED, RiskLevel.CANT_VERIFY_NO_IP,
                      RiskLevel.CANT_VERIFY_NO_ADMIN,
                      RiskLevel.UNBOUND_DEFAULT, RiskLevel.NOT_APPLICABLE_LOOPBACK):
            self.assertIn(level.value, theme.HOLLOW_RISK)
        self.assertNotIn(RiskLevel.OK.value, theme.HOLLOW_RISK)

    def test_05_row_diff_does_not_rebuild_when_set_stable(self):
        """行集合与顺序都不变时，只做原位更新、不重建行。

        本机其他程序随时可能新建/断开连接，进程集合会自然变化；风险等级
        变化还会让行合法重排。因此只在"有序行键完全一致"的相邻两帧上
        断言行不重建（画布元素 id 稳定），并始终校验行键与快照一致。
        """
        view = self.app.monitor_view
        self.assertTrue(self._wait_rows())
        last = view._last_snap
        if last is None:
            self.fail("没有已渲染的快照可比较")
        ts = last.ts
        deadline = time.time() + 20
        last_keys = None
        last_item = None
        while time.time() < deadline:
            # 等到视图真正渲染出下一帧（保证相邻两次比较之间至少经历
            # 一次渲染回调，否则每秒重建的回归可能落在比较窗口之外）
            snap = None
            render_end = time.time() + 10
            while time.time() < render_end:
                self.app.update()
                cur = view._last_snap
                if cur is not None and cur.ts != ts and view._rows:
                    snap = cur
                    break
                time.sleep(0.05)
            if snap is None:
                self.fail("超时内未见监控视图渲染新的采样帧")
            ts = snap.ts
            cur_keys = view._row_keys
            cur_item = view._rows.get("row0", {}).get("name")
            expected = tuple(f"{p.exe_path.lower()}|{p.name.lower()}|{p.pid}"
                             for p in view._filtered(snap))
            self.assertEqual(expected, cur_keys,
                             "行键必须与当前渲染的快照筛选结果一致")
            self.assertEqual(len(view._view_procs), len(cur_keys))
            if last_keys is not None and cur_keys == last_keys:
                self.assertEqual(
                    last_item, cur_item,
                    "有序行键不变时行画布元素 id 不应变化（行被重建）")
                return
            last_keys, last_item = cur_keys, cur_item
        self.skipTest("采样窗口内行集合一直在变化，无法验证增量重绘")

    def test_06_switch_back_stops_sampling(self):
        self.app._toggle_view("launcher")
        self.app.update()
        self.assertEqual("launcher", self.app.current_view)
        self.assertIsNone(self.app.monitor_thread)
        self.assertFalse(self.app.monitor_view.list_canvas.winfo_ismapped())

    def _ensure_monitor(self):
        if self.app.current_view != "monitor":
            self.app._toggle_view("monitor")
            self.app.update()
        self._wait_snapshot()
        self._wait_rows()

    def test_08_nic_cards_show_kind_badge(self):
        self._ensure_monitor()
        view = self.app.monitor_view
        self.assertTrue(view._nic_cards)
        for name, card in view._nic_cards.items():
            badge = card.badge.cget("text")
            self.assertIn(badge, ("有线", "Wi-Fi", "USB", "虚拟", "其他"),
                          f"{name} 缺少类型徽标")

    def test_09_click_nic_card_filters_rows(self):
        self._ensure_monitor()
        view = self.app.monitor_view
        snap = self.app.monitor_snapshot()
        nic = next(iter(snap.nics))
        before = len(view._view_procs)
        view._toggle_filter(nic)
        self.app.update()
        self.assertEqual(nic, view._filter_nic)
        self.assertIn("筛选", view.filter_lbl.cget("text"))
        self.assertTrue(view._nic_cards[nic]._selected)
        after = len(view._view_procs)
        self.assertLessEqual(after, before)
        # 新语义：默认线 = 绑定到它 + 全部未绑定；非默认线 = 只含绑定到它的
        if nic == snap.default_ifname:
            for proc in view._view_procs:
                self.assertIn(proc.bound_adapter_name, (nic, ""),
                              f"{proc.name} 不应出现在默认线筛选里")
        else:
            for proc in view._view_procs:
                self.assertEqual(nic, proc.bound_adapter_name,
                                 f"{proc.name} 未绑定却混入非默认线筛选")
        view._toggle_filter(nic)
        self.app.update()
        self.assertIsNone(view._filter_nic)
        self.assertEqual(before, len(view._view_procs))
        self.assertEqual("全部应用", view.filter_lbl.cget("text"))

    def test_10_rebind_app_updates_config_and_restores(self):
        import shutil

        import storage

        backup = Path(str(storage.CONFIG_PATH) + ".unittest_bak")
        if storage.CONFIG_PATH.exists():
            shutil.copyfile(storage.CONFIG_PATH, backup)
        try:
            self._ensure_monitor()
            view = self.app.monitor_view
            proc = next((p for p in view._view_procs if p.exe_path), None)
            self.assertIsNotNone(proc, "缺少可用于改绑的进程")
            adapter = next(a for a in self.app.adapters if a.ip)
            self.assertTrue(self.app.rebind_app(proc.exe_path, proc.name,
                                                adapter))
            apps = storage.get_apps(self.app.config_data, adapter.id,
                                    adapter.name)
            self.assertTrue(any(a["exe_path"].lower() == proc.exe_path.lower()
                                for a in apps))
            self.assertTrue(self.app.rebind_app(proc.exe_path, proc.name, None))
            apps = storage.get_apps(self.app.config_data, adapter.id,
                                    adapter.name)
            self.assertFalse(any(a["exe_path"].lower() == proc.exe_path.lower()
                                 for a in apps))
        finally:
            if backup.exists():
                shutil.copyfile(backup, storage.CONFIG_PATH)
                backup.unlink()
            # 关键：同步内存中的配置，否则 tearDownClass 的 _on_close
            # 会用改动过的内存数据覆盖刚恢复的文件。
            self.app.config_data = storage.load_config()
            self.app._reload_cards()

    def test_18_proxy_row_shows_badge(self):
        """代理归因行：应用名后出现「代理出口」标记，颜色用 proxy 徽标色。"""
        self._ensure_monitor()
        view = self.app.monitor_view
        snap = self._wait_snapshot()
        default_name = snap.default_ifname
        other = next((n for n in snap.nics if n != default_name), None)
        if other is None:
            self.skipTest("本机只有一张网卡，无法构造代理出口网卡")
        proc = ProcTraffic(pid=1, name="msedge.exe", exe_path="C:\\msedge.exe",
                           bound_adapter_id="{proxy}", bound_adapter_name=other,
                           risk=RiskLevel.OK, sent_bps=0.0, recv_bps=0.0,
                           session_sent=0, session_recv=0,
                           tcp_count=1, udp_count=0,
                           conns=(_proxy_conn(other),))
        try:
            view._draw_row(0, proc, 0, 900, default_name)
            items = view._rows["row0"]
            self.assertIn("proxy", items, "代理归因行缺少「代理出口」标记")
            text = view.list_canvas.itemcget(items["proxy"], "text")
            self.assertIn("代理出口", text)
            self.assertEqual(theme.ROUTE_BADGE["proxy"][1],
                             view.list_canvas.itemcget(items["proxy"], "fill"),
                             "标记颜色必须用 proxy 徽标的 fg")
        finally:
            view.list_canvas.delete("row0")
            view._rows.pop("row0", None)
            view._row_keys = ()

    def test_07_switch_again_restarts_cleanly(self):
        self.app._toggle_view("monitor")
        self.app.update()
        self.assertTrue(self.app.monitor_thread.is_alive())
        self.assertIsNotNone(self._wait_snapshot())
        self.app._toggle_view("launcher")
        self.app.update()

    def _wait_rendered_tick(self, prev_ts, timeout=10):
        """等待视图轮询渲染出一帧 ts 不同的新快照，并让几何布局稳定。"""
        deadline = time.time() + timeout
        while time.time() < deadline:
            self.app.update()
            last = self.app.monitor_view._last_snap
            if last is not None and last.ts != prev_ts:
                self.app.update()
                self.app.update_idletasks()
                return last.ts
            time.sleep(0.05)
        self.fail("超时内未见监控视图渲染新的采样帧")

    def test_11_nic_card_widths_stable_across_ticks(self):
        """修复 4：uniform 列宽下，连续 3 个采样间隔卡片宽度完全一致。"""
        self._ensure_monitor()
        view = self.app.monitor_view
        snap = self._wait_snapshot()
        self.assertTrue(view._nic_cards, "缺少网卡卡片")
        ts = snap.ts
        series = []
        for _ in range(3):
            ts = self._wait_rendered_tick(ts)
            series.append({name: card.winfo_width()
                           for name, card in view._nic_cards.items()})
        for widths in series:
            for name, value in widths.items():
                self.assertGreater(value, 1, f"{name} 未完成布局")
        self.assertEqual(series[0], series[1], "第 1→2 个 tick 卡片宽度变化")
        self.assertEqual(series[1], series[2], "第 2→3 个 tick 卡片宽度变化")

    def test_12_filter_badge_shows_actual_route(self):
        """徽标按"连接实际走哪条线"表达，不再把筛选网卡当成默认路由。"""
        self._ensure_monitor()
        view = self.app.monitor_view
        snap = self._wait_snapshot()
        self.assertIsNotNone(snap)
        default_name = snap.default_ifname
        self.assertTrue(default_name, "快照缺少默认线路")
        other = next((n for n in snap.nics if n != default_name), None)
        unbound_default = _proc("on_default.exe", default_name)

        # 未筛选：只走默认线的未绑定应用 → "未绑定"
        text, color = view._badge(unbound_default, default_name)
        self.assertEqual("未绑定", text)
        self.assertEqual(theme.TEXT_FAINT, color)

        unbound_other = None
        if other is not None:
            unbound_other = _proc("on_usb.exe", other)
            # 未筛选：有连接走了非默认线 → "未绑定·{other}" + 橙色
            text, color = view._badge(unbound_other, default_name)
            self.assertEqual(f"未绑定·{other}", text)
            self.assertEqual(theme.RISK_COLOR["wrong_idle"], color)
            # 真实渲染取证：canvas item 的 text 与 fill
            view._draw_row(0, unbound_other, 0, 900, default_name)
            item = view._rows["row0"]["badge"]
            self.assertEqual(_clip(f"未绑定·{other}", 14),
                             view.list_canvas.itemcget(item, "text"))
            self.assertEqual(theme.RISK_COLOR["wrong_idle"],
                             view.list_canvas.itemcget(item, "fill"))
            # 筛选非默认线并展开 → "未绑定·走了{other}"
            view._toggle_filter(other)
            view._show_rogue_unbound = True
            self.app.update()
            text, color = view._badge(unbound_other, default_name)
            self.assertEqual(f"未绑定·走了{other}", text)
            self.assertEqual(theme.RISK_COLOR["wrong_idle"], color)
            view._toggle_filter(None)
            self.app.update()

        # 筛选默认线：未绑定应用 = "未绑定·默认线"
        view._toggle_filter(default_name)
        self.app.update()
        try:
            text, color = view._badge(unbound_default, default_name)
            self.assertEqual("未绑定·默认线", text)
            self.assertEqual(theme.TEXT_FAINT, color)
            view._draw_row(0, unbound_default, 0, 900, default_name)
            item = view._rows["row0"]["badge"]
            self.assertEqual("未绑定·默认线",
                             view.list_canvas.itemcget(item, "text"))
        finally:
            view._toggle_filter(None)
            self.app.update()

    def test_14_rogue_unbound_folded_and_chip(self):
        """非默认线筛选默认折叠未绑定应用；chip 文案与展开/收起、重置。"""
        self._ensure_monitor()
        view = self.app.monitor_view
        snap = self._wait_snapshot()
        default_name = snap.default_ifname
        other = next((n for n in snap.nics if n != default_name), None)
        if other is None:
            self.skipTest("本机只有一张网卡，无法测试非默认线筛选")
        view._toggle_filter(other)
        self.app.update()
        self.assertFalse(view._show_rogue_unbound)
        # 折叠态：只含绑定到该网卡的应用
        for proc in view._view_procs:
            self.assertEqual(other, proc.bound_adapter_name,
                             f"{proc.name} 未绑定却混入非默认线筛选")
        rogues = view._rogue_procs(snap)
        chip = view.rogue_lbl
        try:
            if not rogues:
                self.assertEqual("", chip.winfo_manager())
                return
            self.assertEqual("pack", chip.winfo_manager())
            self.assertIn(f"另有 {len(rogues)} 个未绑定应用",
                          chip.cget("text"))
            self.assertIn("展开", chip.cget("text"))
            view._toggle_rogue()
            self.app.update()
            self.assertTrue(view._show_rogue_unbound)
            self.assertIn("收起", chip.cget("text"))
            names = {p.name for p in view._view_procs}
            for rogue in rogues:
                self.assertIn(rogue.name, names)
            index = next(i for i, p in enumerate(view._view_procs)
                         if p.name == rogues[0].name)
            item = view._rows[f"row{index}"]["badge"]
            self.assertEqual(_clip(f"未绑定·走了{other}", 14),
                             view.list_canvas.itemcget(item, "text"))
            self.assertEqual(theme.RISK_COLOR["wrong_idle"],
                             view.list_canvas.itemcget(item, "fill"))
            # 切换筛选网卡 → 展开态必须重置
            view._toggle_filter(default_name)
            self.app.update()
            self.assertFalse(view._show_rogue_unbound)
            self.assertEqual("", chip.winfo_manager())
        finally:
            view._toggle_filter(None)
            self.app.update()

    def test_13_default_route_badge_on_nic_card(self):
        """增强：默认线路网卡卡片显示"默认路由"小标。"""
        self._ensure_monitor()
        view = self.app.monitor_view
        snap = self._wait_snapshot()
        self.assertIsNotNone(snap)
        default_name = snap.default_ifname
        self.assertTrue(default_name, "快照缺少默认线路")
        self.assertIn(default_name, view._nic_cards)
        card = view._nic_cards[default_name]
        self.assertEqual("默认路由", card.default_lbl.cget("text"))
        self.assertTrue(card.default_lbl.winfo_manager(),
                        "默认线路卡片未显示'默认路由'小标")
        other = next((n for n in view._nic_cards if n != default_name), None)
        if other is not None:
            self.assertFalse(view._nic_cards[other].default_lbl.winfo_manager())

    def test_15_off_default_risk_column_is_solid_orange(self):
        """未绑定但走非默认线的行：风险列 = 未绑定·非默认线，实心橙点。"""
        self._ensure_monitor()
        view = self.app.monitor_view
        snap = self._wait_snapshot()
        default_name = snap.default_ifname
        other = next((n for n in snap.nics if n != default_name), None)
        if other is None:
            self.skipTest("本机只有一张网卡，无法构造非默认线场景")
        rogue = _proc("off_default.exe", other,
                      risk=RiskLevel.UNBOUND_OFF_DEFAULT)
        view._draw_row(0, rogue, 0, 900, default_name)
        items = view._rows["row0"]
        status = view.list_canvas.itemcget(items["status"], "text")
        color = view.list_canvas.itemcget(items["status"], "fill")
        self.assertEqual("未绑定·非默认线", status,
                         "风险列文案必须与徽标一致，不能写'默认线路'")
        self.assertEqual("#ffb347", color)
        # 实心点：HOLLOW_RISK 会画成空心（fill=""），这里必须实心
        self.assertEqual("#ffb347",
                         view.list_canvas.itemcget(items["dot"], "fill"),
                         "未绑定·非默认线 必须是实心点")
        # 清理测试画的行（行 tag 为 row0），避免干扰后续帧
        view.list_canvas.delete("row0")
        view._rows.pop("row0", None)
        view._row_keys = ()

    def test_16_default_filter_badge_matches_risk_column(self):
        """筛选默认线时：有 USB 连接的未绑定行，徽标与风险列必须同为"非默认线"。"""
        self._ensure_monitor()
        view = self.app.monitor_view
        snap = self._wait_snapshot()
        default_name = snap.default_ifname
        other = next((n for n in snap.nics if n != default_name), None)
        if other is None:
            self.skipTest("本机只有一张网卡，无法构造非默认线场景")
        rogue = _unbound_proc("rogue_on_usb.exe", (default_name, other),
                              default_name)
        pure = _unbound_proc("pure_default.exe", (default_name,), default_name)
        view._toggle_filter(default_name)
        self.app.update()
        try:
            # 有 USB 连接 → 徽标橙色"未绑定·走了{other}"，风险列同口径
            view._draw_row(0, rogue, 0, 900, default_name)
            items = view._rows["row0"]
            self.assertEqual(_clip(f"未绑定·走了{other}", 14),
                             view.list_canvas.itemcget(items["badge"], "text"))
            self.assertEqual("#ffb347",
                             view.list_canvas.itemcget(items["badge"], "fill"))
            self.assertEqual("未绑定·非默认线",
                             view.list_canvas.itemcget(items["status"], "text"))
            self.assertEqual("#ffb347",
                             view.list_canvas.itemcget(items["status"], "fill"))
            # 只在默认线 → 徽标仍灰"未绑定·默认线"，风险列"默认线路"
            view._draw_row(1, pure, 42, 900, default_name)
            items = view._rows["row1"]
            self.assertEqual("未绑定·默认线",
                             view.list_canvas.itemcget(items["badge"], "text"))
            self.assertEqual("#5c6570",
                             view.list_canvas.itemcget(items["badge"], "fill"))
            self.assertEqual("默认线路",
                             view.list_canvas.itemcget(items["status"], "text"))
            self.assertEqual("#8ea6c8",
                             view.list_canvas.itemcget(items["status"], "fill"))
        finally:
            view._toggle_filter(None)
            self.app.update()

    def test_17_badge_never_contradicts_risk_level(self):
        """不变量：徽标灰色 ⇔ risk 不是 off_default；徽标橙"走了*" ⇔ risk 不是 unbound_default。"""
        self._ensure_monitor()
        view = self.app.monitor_view
        snap = self._wait_snapshot()
        default_name = snap.default_ifname
        other = next((n for n in snap.nics if n != default_name), None)
        if other is None:
            self.skipTest("本机只有一张网卡，无法构造非默认线场景")
        virtual = next((n for n in snap.nics
                        if n not in (default_name, other)), other)
        probes = (
            _unbound_proc("p_default.exe", (default_name,), default_name),
            _unbound_proc("p_usb.exe", (other,), default_name),
            _unbound_proc("p_mixed.exe", (default_name, default_name, other),
                          default_name),
            _unbound_proc("p_virtual.exe", (virtual,), default_name),
        )
        original_filter = view._filter_nic
        try:
            for nic in (None, default_name, other):
                # 只检查该筛选态下真实会出现在列表里的行
                visible = [p for p in _filter_procs(probes, nic, default_name,
                                                    show_rogue=True)
                           if not p.bound_adapter_name]
                self.assertTrue(visible, f"nic={nic} 没有可用于校验的未绑定进程")
                view._filter_nic = nic      # 让视图处在被测的筛选态
                for proc in visible:
                    self._assert_badge_matches_risk(view, proc, nic,
                                                    default_name)
            # 同一帧真实快照也过一遍（只看未绑定行）
            for nic in (None, default_name, other):
                view._filter_nic = nic
                for proc in _filter_procs(snap.procs, nic, default_name,
                                          show_rogue=True):
                    if proc.bound_adapter_name:
                        continue
                    self._assert_badge_matches_risk(view, proc, nic,
                                                    default_name)
        finally:
            view._filter_nic = original_filter

    def _assert_badge_matches_risk(self, view, proc, nic, default_name):
        """单个进程：徽标颜色与 risk 等级不得互相矛盾。"""
        gray = theme.TEXT_FAINT
        orange = theme.RISK_COLOR["wrong_idle"]
        text, color = view._badge(proc, default_name)
        self.assertEqual(_badge_for(proc, nic, default_name), (text, color),
                         "MonitorView._badge 必须与 _badge_for 同源")
        # 1) 灰徽标（未绑定 / 未绑定·默认线）不得配 off_default
        if color == gray:
            self.assertIn(text, ("未绑定", "未绑定·默认线"))
            self.assertIsNot(
                proc.risk, RiskLevel.UNBOUND_OFF_DEFAULT,
                f"[nic={nic}] {proc.name} 灰徽标 '{text}' 却是 off_default")
        # 2) 橙"走了*"徽标不得配 unbound_default
        if color == orange and text.startswith("未绑定·走了"):
            self.assertIsNot(
                proc.risk, RiskLevel.UNBOUND_DEFAULT,
                f"[nic={nic}] {proc.name} 橙徽标 '{text}' 却是 unbound_default")


if __name__ == "__main__":
    unittest.main(verbosity=2)
