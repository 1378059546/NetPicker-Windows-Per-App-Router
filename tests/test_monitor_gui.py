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
from monitor.sampler import ConnInfo, ProcTraffic  # noqa: E402
from monitor.ui import _clip  # noqa: E402
import theme  # noqa: E402


def _conn(iface: str) -> ConnInfo:
    return ConnInfo(proto="tcp", laddr_ip="192.168.2.20", laddr_port=5000,
                    raddr_ip="1.1.1.1", raddr_port=443, status="ESTABLISHED",
                    bytes_in=0, bytes_out=0, estats_ok=False,
                    iface_name=iface, is_loopback=False)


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
        """进程集合不变时不重建行。

        本机其他程序随时可能新建连接（进程集合会自然变化），因此先等到
        连续两帧进程集合一致，再断言"集合稳定 → 行键不变"，避免误报。
        行键相等不足以证明未重绘（重绘后键内容不变），故同时断言画布
        元素 id 稳定：整行重建必然产生新的 canvas item id。
        """
        view = self.app.monitor_view
        self.assertTrue(self._wait_rows())
        last = view._last_snap
        if last is None:
            self.fail("没有已渲染的快照可比较")
        ts = last.ts
        deadline = time.time() + 20
        last_set = None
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
            cur_set = {p.key for p in snap.procs}
            cur_keys = view._row_keys
            cur_item = view._rows.get("row0", {}).get("name")
            if last_set is not None and cur_set == last_set:
                self.assertEqual(last_keys, cur_keys,
                                 "进程集合稳定时不应重建行")
                self.assertEqual(len(snap.procs), len(cur_keys))
                self.assertEqual(
                    last_item, cur_item,
                    "进程集合稳定时行画布元素 id 不应变化（行被重建）")
                return
            last_set, last_keys, last_item = cur_set, cur_keys, cur_item
        self.skipTest("采样窗口内进程集合始终在变化，无法验证增量重绘")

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
        for proc in view._view_procs:
            self.assertTrue(
                proc.bound_adapter_name == nic
                or any(c.iface_name == nic for c in proc.conns))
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

    def test_12_filter_badge_shows_default_route(self):
        """修复 3：筛选态下未绑定行的徽标显示"默认→{网卡}"。"""
        self._ensure_monitor()
        view = self.app.monitor_view
        snap = self._wait_snapshot()
        self.assertIsNotNone(snap)
        nic = next(iter(snap.nics))
        proc = ProcTraffic(pid=1, name="demo.exe", exe_path=r"C:\demo.exe",
                           bound_adapter_id="", bound_adapter_name="",
                           risk=RiskLevel.UNBOUND_DEFAULT, sent_bps=0.0,
                           recv_bps=0.0, session_sent=0, session_recv=0,
                           tcp_count=1, udp_count=0, conns=(_conn(nic),))
        view._toggle_filter(nic)
        self.app.update()
        try:
            # _draw_row：走统一徽标逻辑
            view._draw_row(0, proc, 0, 900)
            badge_item = view._rows["row0"]["badge"]
            expected = _clip(f"默认→{nic}", 12)
            self.assertEqual(expected,
                             view.list_canvas.itemcget(badge_item, "text"))
            # _update_rows：同样一致
            view._view_procs = (proc,)
            view._update_rows(None)
            self.assertEqual(expected,
                             view.list_canvas.itemcget(badge_item, "text"))
        finally:
            # 恢复真实行渲染与未筛选状态
            view._toggle_filter(None)
            self.app.update()
        text, color = view._badge(proc)
        self.assertEqual("未绑定", text)
        self.assertEqual(theme.TEXT_FAINT, color)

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


if __name__ == "__main__":
    unittest.main(verbosity=2)
