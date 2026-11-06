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
import theme  # noqa: E402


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
        snap = self._wait_snapshot()
        view = self.app.monitor_view
        self._wait_rows()
        keys = view._row_keys
        self.assertEqual(len(snap.procs), len(keys))
        time.sleep(1.2)
        self.app.update()
        self.assertEqual(keys, view._row_keys,
                         "进程集合稳定时不应重建行")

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


if __name__ == "__main__":
    unittest.main(verbosity=2)
