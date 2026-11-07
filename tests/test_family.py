"""应用族数据模型 + 静态发现引擎 单元级验证。

覆盖：storage.__families 读写/删除/成员 route 三态/旧配置兼容；
discovery 的 S1/S2/S3/S5/S8（全部离线，PowerShell 服务扫描 mock）。

运行：C:\\Python312\\python.exe -m unittest discover -s tests -v
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import discovery  # noqa: E402
import family_sentinel  # noqa: E402
import launcher  # noqa: E402
import storage  # noqa: E402
from types import SimpleNamespace  # noqa: E402

NOTEPAD = Path(r"C:\Windows\System32\notepad.exe")


def _copy_exe(src: Path, dst: Path) -> bool:
    try:
        shutil.copy2(src, dst)
        return dst.is_file()
    except OSError:
        return False


class FamilyStoreTest(unittest.TestCase):
    """storage 族数据模型（纯函数，不碰真实配置文件）。"""

    def setUp(self):
        self.config = {}

    def test_save_family_roundtrip_and_timestamps(self):
        fid = storage.save_family(self.config, {
            "name": "Demo",
            "main_exe": r"D:\G\Demo.exe",
            "icon_exe": r"D:\G\Demo.exe",
            "members": [{"match": "path", "value": r"D:\G\DEMO.EXE",
                         "label": "Demo 主程序", "source": "user",
                         "confidence": "high"}],
        })
        self.assertTrue(fid.startswith("fam_") and len(fid) == 12, fid)
        fam = storage.load_families(self.config)[fid]
        self.assertEqual(fam["schema"], 1)
        self.assertEqual(fam["main_exe"], r"d:\g\demo.exe", "main_exe 应小写化")
        self.assertEqual(fam["members"][0]["value"], r"d:\g\demo.exe",
                         "path 成员 value 应小写化")
        self.assertNotIn("route", fam["members"][0], "成员缺省不写 route 键")
        created = fam["created"]

        # 更新同名族：id 不变、created 保留、updated 刷新
        import time as _t
        _t.sleep(0.01)
        storage.save_family(self.config, {
            "id": fid, "name": "Demo2", "main_exe": r"D:\G\Demo.exe",
            "members": []})
        fam2 = storage.load_families(self.config)[fid]
        self.assertEqual(fam2["name"], "Demo2")
        self.assertEqual(fam2["created"], created)
        self.assertGreaterEqual(fam2["updated"], fam["updated"])

    def test_delete_family_clears_app_reference(self):
        fid = storage.save_family(self.config, {
            "name": "X", "main_exe": r"D:\X\X.exe", "members": []})
        storage.set_apps(self.config, "{GUID-A}", "以太网", [
            {"name": "X", "exe_path": r"D:\X\X.exe", "args": [],
             "family": fid},
            {"name": "Y", "exe_path": r"D:\Y\Y.exe", "args": []},
        ])
        storage.delete_family(self.config, fid)
        self.assertNotIn(fid, storage.load_families(self.config))
        apps = self.config["{GUID-A}"]
        self.assertNotIn("family", apps[0], "引用该族的应用应移除 family 键")
        self.assertNotIn("family", apps[1])

    def test_member_route_three_states(self):
        member = {"match": "path", "value": "a.exe"}
        self.assertEqual(storage.get_member_route(member), "family",
                         "缺省应回 family")
        self.assertEqual(storage.get_member_route({"route": "bogus"}), "family",
                         "非法值应回 family")
        self.assertEqual(storage.get_member_route({"route": "proxy"}), "proxy")
        self.assertEqual(
            storage.get_member_route({"route": "inject"}, "proxy"), "inject")

        storage.set_member_route(member, "proxy")
        self.assertEqual(member["route"], "proxy")
        storage.set_member_route(member, "family")
        self.assertNotIn("route", member, "family 应删除 route 键")
        storage.set_member_route(member, "inject")
        self.assertEqual(member["route"], "inject")
        storage.set_member_route(member, "auto")
        self.assertNotIn("route", member, "auto 应删除 route 键")
        with self.assertRaises(ValueError):
            storage.set_member_route(member, "bogus")

    def test_family_for_app(self):
        self.assertEqual(storage.family_for_app({"family": "fam_1"}), "fam_1")
        self.assertIsNone(storage.family_for_app({"name": "x"}))
        self.assertIsNone(storage.family_for_app({"family": ""}))
        self.assertIsNone(storage.family_for_app(None))

    def test_legacy_config_without_families(self):
        legacy = {
            "{GUID-A}": [{"name": "foo", "exe_path": r"D:\a\foo.exe",
                          "args": []}],
            storage.NAMES_KEY: {"{GUID-A}": "以太网"},
        }
        self.assertEqual(storage.load_families(legacy), {})
        fid = storage.save_family(legacy, {"name": "F",
                                           "main_exe": r"D:\F\F.exe",
                                           "members": []})
        self.assertIn(fid, legacy[storage.FAMILIES_KEY])
        self.assertEqual(legacy["{GUID-A}"][0]["name"], "foo", "旧条目不受影响")
        # 空 __families 也能往返序列化
        empty = {storage.FAMILIES_KEY: {}}
        text = json.dumps(empty, ensure_ascii=False)
        self.assertEqual(json.loads(text), empty)


class FamilyStorageFileTest(unittest.TestCase):
    """save_config 落盘往返（含 __families）。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="netpicker_fam_"))
        self._patcher = mock.patch.multiple(
            storage, CONFIG_DIR=self.tmp,
            CONFIG_PATH=self.tmp / "config.json")
        self._patcher.start()

    def tearDown(self):
        self._patcher.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_save_load_family_file_roundtrip(self):
        config = storage.load_config()
        fid = storage.save_family(config, {
            "name": "F", "main_exe": r"D:\F\F.exe",
            "members": [{"match": "service", "value": "FSvc",
                         "confidence": "high"}]})
        storage.save_config(config)
        loaded = storage.load_config()
        self.assertIn(fid, loaded[storage.FAMILIES_KEY])
        self.assertEqual(loaded[storage.FAMILIES_KEY][fid]["members"][0]
                         ["value"], "FSvc")


class DiscoveryTest(unittest.TestCase):
    """discovery：S1/S2/S3/S5/S8 全离线。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="netpicker_disc_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self._svc_patch = mock.patch.object(discovery, "_ps_services",
                                            return_value=[])
        self._svc_patch.start()
        self.addCleanup(self._svc_patch.stop)

    def _make_main(self) -> Path:
        main = self.tmp / "app_main.exe"
        if not _copy_exe(NOTEPAD, main):
            self.skipTest("无法复制 notepad.exe 作样本")
        return main

    def test_s1_s2_s3_same_dir_same_publisher(self):
        main = self._make_main()
        side = self.tmp / "app_side.exe"
        _copy_exe(NOTEPAD, side)          # 同发布者版本信息
        (self.tmp / "readme.txt").write_text("x", encoding="utf-8")

        result = discovery.discover_family(str(main))
        labels = {m.label for m in result.members}
        self.assertIn("app_main 主程序", labels)
        self.assertIn("app_side", labels)
        main_members = [m for m in result.members if m.label.endswith("主程序")]
        side_members = [m for m in result.members if m.label == "app_side"]
        self.assertEqual(main_members[0].match, "path")
        self.assertEqual(main_members[0].source, "user")
        self.assertEqual(main_members[0].confidence, "high")
        self.assertEqual(side_members[0].source, "version_info")
        self.assertEqual(side_members[0].confidence, "high")
        self.assertEqual(result.main_exe, str(main))
        self.assertEqual(result.members, sorted(
            result.members, key=discovery._member_sort_key), "成员应已排序")

    def test_noise_names_excluded(self):
        main = self._make_main()
        for name in ("uninstall.exe", "update.exe", "setup_helper.exe",
                     "Crashpad.exe"):
            _copy_exe(NOTEPAD, self.tmp / name)
        result = discovery.discover_family(str(main))
        lowered = {m.value.rsplit("\\", 1)[-1] for m in result.members}
        for noise in ("uninstall.exe", "update.exe", "setup_helper.exe",
                      "crashpad.exe"):
            self.assertNotIn(noise, lowered, f"{noise} 应被噪音规则排除")

    def test_system_dir_excluded(self):
        """主程序位于 System32 时，同目录样本全部被系统目录规则排除。"""
        self.assertTrue(discovery._is_system_path(
            r"C:\Windows\System32\notepad.exe"))
        result = discovery.discover_family(str(NOTEPAD))
        self.assertEqual(len(result.members), 1,
                         "系统目录下不应产生同目录成员")
        self.assertEqual(result.members[0].match, "path")

    def test_webview2_marker_sets_verify(self):
        main = self._make_main()
        side = self.tmp / "app_side.exe"
        _copy_exe(NOTEPAD, side)
        (self.tmp / "WebView2Loader.dll").write_bytes(b"MZ")

        result = discovery.discover_family(str(main))
        by_label = {m.label: m for m in result.members}
        self.assertEqual(by_label["app_main 主程序"].channel in ("proxy",
                                                                 "inject"),
                         True, "主程序本身不因 WebView2 标 verify")
        side_member = by_label["app_side"]
        self.assertEqual(side_member.channel, "verify")
        self.assertIn("WebView2", side_member.channel_reason)

    def test_service_scan_filters_outside(self):
        main = self._make_main()
        inside = self.tmp / "svc.exe"
        _copy_exe(NOTEPAD, inside)
        outside = Path(r"C:\Windows\System32\notepad.exe")
        discovery._ps_services.return_value = [
            {"Name": "InsideSvc", "PathName": f'"{inside}" -run'},
            {"Name": "OutsideSvc", "PathName": f'"{outside}"'},
        ]
        result = discovery.discover_family(str(main))
        services = [m for m in result.members if m.match == "service"]
        self.assertEqual([m.value for m in services], ["InsideSvc"],
                         "只有落在主程序目录内的服务入选")
        self.assertEqual(services[0].source, "service")
        self.assertEqual(services[0].confidence, "high")

    def test_channel_follows_explain_route_mode(self):
        main = self._make_main()
        side = self.tmp / "app_side.exe"
        _copy_exe(NOTEPAD, side)
        with mock.patch.object(launcher, "explain_route_mode",
                               return_value=("proxy", "固定理由")):
            result = discovery.discover_family(str(main))
        for member in result.members:
            self.assertEqual(member.channel, "proxy")
            self.assertIn("固定理由", member.channel_reason)

    def test_never_raises_on_bad_input(self):
        result = discovery.discover_family("")
        self.assertTrue(result.warnings)
        result = discovery.discover_family(r"D:\not\exist\app.exe")
        self.assertTrue(result.warnings)
        self.assertEqual(result.members, [])

    def test_member_to_schema(self):
        member = discovery.Member(match="path", value=r"d:\a\a.exe",
                                  label="a", confidence="high", route="proxy")
        schema = member.to_schema()
        self.assertEqual(schema["route"], "proxy")
        self.assertNotIn("channel", schema, "展示字段不写入 schema")


class FamilyConfirmLogicTest(unittest.TestCase):
    """app.py 族确认卡逻辑：默认勾选、落盘范围、toast 摘要。"""

    @classmethod
    def setUpClass(cls):
        import app
        cls.app = app

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="netpicker_famui_"))
        self._cfg_path = self.tmp / "config.json"
        self._patcher = mock.patch.multiple(
            storage, CONFIG_DIR=self.tmp, CONFIG_PATH=self._cfg_path)
        self._patcher.start()
        self.result = discovery.DiscoveryResult(
            main_exe=r"d:\apps\GameViewer\gv.exe", members=[
                discovery.Member(match="path",
                                 value=r"d:\apps\gameviewer\gv.exe",
                                 label="gv 主程序", source="user",
                                 confidence="high"),
                discovery.Member(match="path",
                                 value=r"d:\apps\gameviewer\gvsvc.exe",
                                 label="gvsvc", source="version_info",
                                 confidence="medium"),
                discovery.Member(match="service", value="gvsvc",
                                 label="Windows 服务 gvsvc", source="service",
                                 confidence="high"),
                discovery.Member(match="path",
                                 value=r"d:\apps\gameviewer\uninstall.exe",
                                 label="Uninstall", source="same_dir",
                                 confidence="low"),
            ])
        self.config = {
            "{G-A}": [{"name": "gv", "exe_path": r"d:\apps\GameViewer\gv.exe",
                       "args": []}],
            "{G-B}": [{"name": "other", "exe_path": str(NOTEPAD),
                       "args": []}],
        }
        self.main_entry = self.config["{G-A}"][0]

    def tearDown(self):
        self._patcher.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_default_selection_high_medium_checked_low_not(self) -> None:
        candidates = self.app.family_candidates(self.result)
        self.assertEqual([m.label for m in candidates],
                         ["gvsvc", "Windows 服务 gvsvc", "Uninstall"],
                         "候选不含主程序登记")
        flags = self.app.default_family_selection(candidates)
        self.assertEqual(flags, [True, True, False])

    def test_save_writes_families_and_family_key_only_target(self) -> None:
        flags = [True, True, False]
        fid, count = self.app.save_family_selection(
            self.config, self.main_entry, self.result, flags)
        storage.save_config(self.config)

        self.assertEqual(count, 2)
        on_disk = json.loads(self._cfg_path.read_text(encoding="utf-8"))
        self.assertIn("__families", on_disk, "落盘必须出现 __families")
        fam = on_disk["__families"][fid]
        self.assertEqual(fam["main_exe"], r"d:\apps\gameviewer\gv.exe")
        self.assertEqual(len(fam["members"]), 2, "只保存勾选的候选")
        self.assertEqual(fam["members"][0]["label"], "gvsvc")
        self.assertNotIn("channel", fam["members"][0], "展示字段不入库")
        # 主程序条目挂 family 键，其他条目不受影响
        self.assertEqual(on_disk["{G-A}"][0].get("family"), fid)
        self.assertNotIn("family", on_disk["{G-B}"][0])

    def test_no_selection_means_no_family(self) -> None:
        saved = self.app.save_family_selection(
            self.config, self.main_entry, self.result, [False, False, False])
        self.assertIsNone(saved)
        self.assertNotIn("__families", self.config)
        self.assertNotIn("family", self.main_entry)

    def test_toast_suffix_by_main_channel(self) -> None:
        proxy = self.app.family_toast_suffix("proxy", 2, "以太网")
        self.assertIn("2 个成员随主程序走代理", proxy)
        self.assertIn("全树覆盖", proxy)
        inject = self.app.family_toast_suffix("inject", 2, "以太网 2")
        self.assertIn("仅主程序本身", inject)
        self.assertIn("以太网 2", inject)
        self.assertIn("告警", inject)
        # 禁止绝对化表述
        for text in (proxy, inject):
            self.assertNotIn("隔离", text)
            self.assertNotIn("保证不走", text)


def _proc(pid, name, exe, conns=()):
    return SimpleNamespace(pid=pid, ppid=0, name=name, exe_path=exe,
                           conns=tuple(conns))


def _conn(iface="以太网", raddr="1.2.3.4", laddr="192.168.1.10"):
    return SimpleNamespace(iface_name=iface, laddr_ip=laddr, raddr_ip=raddr)


_FAM = {
    "id": "fam_sentinel", "name": "GameViewer",
    "main_exe": r"d:\apps\gv.exe",
    "members": [
        {"match": "path", "value": r"d:\apps\gvsvc.exe",
         "label": "GameViewerService", "confidence": "high"},
        {"match": "service", "value": "gvsvc",
         "label": "Windows 服务 gvsvc", "confidence": "high"},
        {"match": "name", "value": "gv.exe", "label": "主程序本体",
         "confidence": "high"},
    ],
}


class FamilySentinelTest(unittest.TestCase):
    """运行期哨兵：覆盖判定 / 告警产出 / 去重 / 线程健壮性（全部离线）。"""

    def test_proxy_mode_covers_same_exe_alerts_other_members(self) -> None:
        """proxy：同 exe 名子进程已覆盖；其他 exe 成员联网 → 告警。"""
        procs = [
            _proc(100, "gv.exe", r"d:\apps\gv.exe", [_conn()]),
            _proc(101, "gv.exe", r"d:\apps\gv.exe", [_conn()]),   # renderer
            _proc(200, "gvsvc.exe", r"d:\apps\gvsvc.exe", [_conn()]),
        ]
        alerts = family_sentinel.evaluate(
            procs, _FAM, main_pid=100, main_exe=r"d:\apps\gv.exe",
            mode="proxy")
        self.assertEqual([a.pid for a in alerts], [200])
        self.assertEqual(alerts[0].member_label, "GameViewerService")
        self.assertEqual(alerts[0].egress_ifaces, ["以太网"])
        self.assertEqual(
            alerts[0].message,
            "GameViewerService 未受绑定保护，正从 以太网 联网")

    def test_inject_mode_only_main_pid_covered(self) -> None:
        """inject：仅 main_pid 已覆盖；其他成员（含同名进程）联网 → 告警。"""
        procs = [
            _proc(100, "gv.exe", r"d:\apps\gv.exe", [_conn()]),
            _proc(105, "gv.exe", r"d:\apps\gv.exe", [_conn()]),
            _proc(200, "gvsvc.exe", r"d:\apps\gvsvc.exe", [_conn()]),
        ]
        alerts = family_sentinel.evaluate(
            procs, _FAM, main_pid=100, main_exe=r"d:\apps\gv.exe",
            mode="inject")
        self.assertEqual(sorted(a.pid for a in alerts), [105, 200])

    def test_no_external_conn_no_alert(self) -> None:
        """未覆盖成员只有回环/未指定地址连接 → 不告警（避免噪音）。"""
        procs = [_proc(200, "gvsvc.exe", r"d:\apps\gvsvc.exe", [
            _conn(raddr="127.0.0.1"), _conn(raddr="0.0.0.0"),
            _conn(raddr=""), _conn(raddr="::1"),
        ])]
        alerts = family_sentinel.evaluate(
            procs, _FAM, main_pid=100, main_exe=r"d:\apps\gv.exe",
            mode="proxy")
        self.assertEqual(alerts, [])

    def test_service_member_matched_by_process_name(self) -> None:
        """match=service 的成员按"服务名 ⊆ 进程名"近似命中。"""
        procs = [_proc(300, "gvsvc.exe", "", [_conn()])]   # exe 未知
        alerts = family_sentinel.evaluate(
            procs, _FAM, main_pid=1, main_exe=r"d:\apps\gv.exe",
            mode="proxy")
        self.assertEqual([a.member_label for a in alerts],
                         ["Windows 服务 gvsvc"])

    def test_dedupe_window_and_pid_reset(self) -> None:
        """同一 (pid, member) 60 秒内只产出一次；超窗后再产出。"""
        alert = family_sentinel.SentryAlert(
            member_label="GameViewerService", pid=200, name="gvsvc.exe",
            egress_ifaces=["以太网"], message="m")
        fresh, seen = family_sentinel.dedupe([alert], now=1000.0, last_seen={})
        self.assertEqual(len(fresh), 1)
        fresh2, seen2 = family_sentinel.dedupe(
            [alert], now=1030.0, last_seen=seen)
        self.assertEqual(fresh2, [], "窗口内不得重复")
        fresh3, _ = family_sentinel.dedupe([alert], now=1061.0, last_seen=seen2)
        self.assertEqual(len(fresh3), 1, "超窗后应再次提醒")
        # pid 消失 → 调用方剔除该 pid 的键后可立即再报（与哨兵剪枝语义一致）
        alive_keys = {k: t for k, t in seen2.items() if k[0] != 200}
        fresh4, _ = family_sentinel.dedupe([alert], now=1005.0,
                                           last_seen=alive_keys)
        self.assertEqual(len(fresh4), 1)

    def test_sentinel_thread_stop_idempotent_and_swallows_errors(self) -> None:
        """线程异常必须吞掉；stop() 幂等；异常不逃逸。"""
        import time as _time

        sentinel = family_sentinel.FamilySentinel(
            family=_FAM, main_pid=1, main_exe=r"d:\apps\gv.exe", mode="inject",
            tick=0.05, ip2iface_provider=lambda: (1 / 0 if False else {}))
        calls = {"n": 0}

        def boom():
            calls["n"] += 1
            raise RuntimeError("psutil exploded")

        sentinel._collect = boom
        sentinel.start()
        deadline = _time.time() + 3
        while _time.time() < deadline and calls["n"] < 2:
            _time.sleep(0.05)
        self.assertGreaterEqual(calls["n"], 2, "异常后应继续下一轮而不是退出")
        self.assertTrue(sentinel.is_alive())
        sentinel.stop()
        sentinel.join(timeout=2)
        self.assertFalse(sentinel.is_alive())
        sentinel.stop()  # 幂等，不抛

    def test_classify_status_for_dialog(self) -> None:
        """classify：给只读族视图提供 已覆盖/未覆盖且联网/未运行 数据。"""
        procs = [
            _proc(100, "gv.exe", r"d:\apps\gv.exe", [_conn()]),
            _proc(200, "gvsvc.exe", r"d:\apps\gvsvc.exe", [_conn()]),
            _proc(201, "gvsvc.exe", r"d:\apps\gvsvc.exe", []),
        ]
        status = family_sentinel.classify(
            procs, _FAM, main_pid=100, main_exe=r"d:\apps\gv.exe",
            mode="proxy")
        self.assertTrue(status[100]["covered"])
        self.assertFalse(status[200]["covered"])
        self.assertTrue(status[200]["online"])
        self.assertFalse(status[201]["online"])
        # 没出现的成员 → UI 层按"未运行"处理（status 里没有该条目）


if __name__ == "__main__":
    unittest.main()
