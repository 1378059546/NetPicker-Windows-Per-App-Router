"""NetPicker 单元级验证。

覆盖：storage 读写与 GUID/名称回退、adapters 枚举与分类、
launcher 的 PE 位数判断 / .lnk 解析 / 启动命令拼装（monkeypatch，不真正启动）、
app 的拖拽路径解析与非法输入健壮性。

运行：C:\\Python312\\python.exe -m unittest discover -s tests -v
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import adapters  # noqa: E402
import launcher  # noqa: E402
import storage  # noqa: E402

PY_EXE = Path(r"C:\Python312\python.exe")
WOW64_NOTEPAD = Path(r"C:\Windows\SysWOW64\notepad.exe")
SYSTEM_NOTEPAD = Path(r"C:\Windows\System32\notepad.exe")
PUBLIC_LNK = Path(r"C:\Users\Public\Desktop\Everything.lnk")
FBI32 = PROJECT_ROOT / "assets" / "ForceBindIP.exe"
FBI64 = PROJECT_ROOT / "assets" / "ForceBindIP64.exe"


def _make_lnk(path: Path, target: str, args: str = "",
              workdir: str = "") -> bool:
    """用 WScript.Shell 生成 .lnk；不可用时返回 False。"""
    try:
        import pythoncom
        import win32com.client

        pythoncom.CoInitialize()
        shell = win32com.client.Dispatch("WScript.Shell")
        sc = shell.CreateShortCut(str(path))
        sc.TargetPath = target
        sc.Arguments = args
        if workdir:
            sc.WorkingDirectory = workdir
        sc.Save()
        return path.is_file()
    except Exception:
        return False


class StorageTest(unittest.TestCase):
    """storage：持久化、GUID 命中、GUID 失效回退名称。"""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="netpicker_store_"))
        self._patcher = mock.patch.multiple(
            storage,
            CONFIG_DIR=self.tmp,
            CONFIG_PATH=self.tmp / "config.json",
        )
        self._patcher.start()
        self.config = {}
        self.apps = [{"name": "foo", "exe_path": r"D:\a\foo.exe", "args": []}]

    def tearDown(self) -> None:
        self._patcher.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_save_and_load_roundtrip(self) -> None:
        storage.set_apps(self.config, "{GUID-A}", "以太网", self.apps)
        storage.save_config(self.config)

        loaded = storage.load_config()
        self.assertEqual(
            loaded["{GUID-A}"], self.apps, "保存后读回的应用列表应完全一致")
        self.assertEqual(loaded[storage.NAMES_KEY]["{GUID-A}"], "以太网")

    def test_get_apps_by_guid_hit(self) -> None:
        storage.set_apps(self.config, "{GUID-A}", "以太网", self.apps)
        got = storage.get_apps(self.config, "{GUID-A}", "以太网")
        self.assertEqual(got, self.apps)

    def test_get_apps_guid_miss_falls_back_to_name(self) -> None:
        """网卡更换/驱动重装导致 GUID 变化时，应按名称回退命中。"""
        storage.set_apps(self.config, "{OLD-GUID}", "以太网", self.apps)
        got = storage.get_apps(self.config, "{NEW-GUID}", "以太网")
        self.assertEqual(got, self.apps, "GUID 失效时应回退到名称匹配")

    def test_get_apps_unknown_adapter_returns_empty(self) -> None:
        storage.set_apps(self.config, "{GUID-A}", "以太网", self.apps)
        self.assertEqual(storage.get_apps(self.config, "{X}", "Wi-Fi"), [])

    def test_set_apps_empty_clears_list(self) -> None:
        storage.set_apps(self.config, "{GUID-A}", "以太网", self.apps)
        storage.set_apps(self.config, "{GUID-A}", "以太网", [])
        self.assertEqual(storage.get_apps(self.config, "{GUID-A}", "以太网"), [])

    def test_load_config_missing_file(self) -> None:
        self.assertEqual(storage.load_config(), {})

    def test_load_config_corrupt_file(self) -> None:
        (self.tmp / "config.json").write_text("{{ not json", encoding="utf-8")
        self.assertEqual(storage.load_config(), {}, "损坏配置应返回空 dict 而非抛异常")

    def test_load_config_non_dict_json(self) -> None:
        (self.tmp / "config.json").write_text('["a"]', encoding="utf-8")
        self.assertEqual(storage.load_config(), {})

    def test_save_creates_dir_and_is_utf8(self) -> None:
        nested = self.tmp / "nested"
        with mock.patch.multiple(storage, CONFIG_DIR=nested,
                                 CONFIG_PATH=nested / "config.json"):
            storage.set_apps(self.config, "{G}", "无线网络", self.apps)
            storage.save_config(self.config)
            raw = (nested / "config.json").read_text(encoding="utf-8")
        self.assertIn("无线网络", raw, "中文名称应以 UTF-8 落盘、不被转义为 \\u")


class AdaptersClassifyTest(unittest.TestCase):
    """adapters：类型分类与状态判定。"""

    def test_classify_variants(self) -> None:
        cases = [
            ("以太网", "Intel(R) Ethernet Connection", "wired"),
            ("WLAN", "Intel Wi-Fi 6 AX201", "wifi"),
            ("Wi-Fi", "", "wifi"),
            ("USB 网卡", "Realtek USB GbE", "usb"),
            ("vEthernet (Default Switch)", "Hyper-V Virtual Ethernet", "virtual"),
            ("以太网 2", "VMware Virtual Ethernet Adapter", "virtual"),
            ("Microsoft Wi-Fi Direct Virtual Adapter", "", "virtual"),
        ]
        for name, desc, expected in cases:
            with self.subTest(name=name):
                self.assertEqual(adapters._classify(name, desc), expected)

    def test_full_classification_matrix(self) -> None:
        """第 2 轮：工程师修复后的 7 张真实网卡类型矩阵（含误伤检查）。"""
        cases = [
            ("本地连接", "TAP-Windows Adapter V9", "virtual"),
            ("以太网 2", "Remote NDIS based Internet Sharing Device", "usb"),
            ("USB 网卡", "Realtek USB GbE Family Controller", "usb"),
            ("WLAN", "Intel Wi-Fi 6 AX201", "wifi"),
            ("以太网", "Intel(R) Ethernet Connection I219-V", "wired"),
            ("以太网", "Realtek PCIe GbE Family Controller", "wired"),
            ("vEthernet (Default Switch)",
             "Hyper-V Virtual Ethernet Adapter", "virtual"),
            ("Local Area Connection",
             "Hyper-V Virtual Ethernet Adapter #2", "virtual"),
        ]
        for name, desc, expected in cases:
            with self.subTest(name=name, desc=desc):
                self.assertEqual(adapters._classify(name, desc), expected)

    def test_classify_order_wifi_before_usb(self) -> None:
        """判定顺序未被改动：虚拟 → Wi-Fi → USB → 有线。

        USB 无线网卡应判为 wifi（Wi-Fi 分支先于 USB），而不是 usb。
        """
        self.assertEqual(
            adapters._classify("Wi-Fi", "Realtek USB WLAN Adapter"), "wifi")
        self.assertEqual(
            adapters._classify("USB 网卡", "Realtek USB GbE"), "usb")
        self.assertEqual(
            adapters._classify("以太网", "USB 3.0 Virtual Ethernet"), "virtual",
            "虚拟关键字优先级最高（顺序未被改动）")

    def test_tap_and_rndis_classification(self) -> None:
        """P2 已修复的分类盲区回归测试。

        - TAP-Windows 适配器（OpenVPN）：命中 "tap-windows" 关键字，归为 virtual。
        - Remote NDIS（USB 手机共享）：命中 "rndis"/"remote ndis"，归为 usb。
        """
        self.assertEqual(
            adapters._classify("本地连接", "TAP-Windows Adapter V9"), "virtual")
        self.assertEqual(
            adapters._classify("以太网 2",
                               "Remote NDIS based Internet Sharing Device"),
            "usb")

    def test_is_up(self) -> None:
        mk = lambda status: adapters.Adapter(  # noqa: E731
            id="g", name="n", description="", ip="1.1.1.1",
            status=status, kind="wired")
        self.assertTrue(mk("Up").is_up)
        self.assertTrue(mk("Connected").is_up)
        self.assertFalse(mk("Down").is_up)
        self.assertFalse(mk("Disconnected").is_up)


class AdaptersEnumerateTest(unittest.TestCase):
    """adapters：枚举结果结构、GUID 主键、已连接优先、跳过无 IPv4。"""

    def test_live_enumeration(self) -> None:
        result = adapters.enumerate_adapters()
        self.assertIsInstance(result, list)
        self.assertGreaterEqual(len(result), 1, "本机应至少枚举到 1 张有 IPv4 的网卡")
        ids = [a.id for a in result]
        self.assertEqual(len(ids), len(set(ids)), "网卡 id 必须唯一（卡片按 id 索引）")
        for a in result:
            self.assertIsInstance(a, adapters.Adapter)
            self.assertTrue(a.ip, f"{a.name} 必须带 IPv4")
            self.assertNotIn("loopback", a.name.lower())
            self.assertIn(a.kind, ("wired", "wifi", "usb", "virtual", "other"))
        ups = [a.is_up for a in result]
        self.assertEqual(ups, sorted(ups, reverse=True), "已连接网卡必须排在前")
        print("\n[live] 枚举到网卡：")
        for a in result:
            print(f"  id={a.id} name={a.name} ip={a.ip} "
                  f"status={a.status} kind={a.kind}")

    def test_enumeration_uses_guid_and_falls_back_to_name(self) -> None:
        fake_addrs = {
            "以太网": [mock.Mock(family=2, address="192.168.1.10")],
            "WLAN": [mock.Mock(family=2, address="10.0.0.5")],
            "只有 IPv6": [mock.Mock(family=23, address="fe80::1")],
            "Loopback Pseudo-Interface 1": [
                mock.Mock(family=2, address="127.0.0.1")],
        }
        fake_meta = {"以太网": {"InterfaceGuid": "{REAL-GUID}",
                             "InterfaceDescription": "Intel Ethernet",
                             "Status": "Up"}}
        stats = {"以太网": mock.Mock(isup=True), "WLAN": mock.Mock(isup=True)}
        with mock.patch.object(adapters, "_ps_adapters", return_value=fake_meta), \
                mock.patch.object(adapters.psutil, "net_if_addrs",
                                  return_value=fake_addrs), \
                mock.patch.object(adapters.psutil, "net_if_stats",
                                  return_value=stats):
            result = adapters.enumerate_adapters()
        names = {a.name for a in result}
        self.assertEqual(names, {"以太网", "WLAN"},
                         "只保留有 IPv4 的非回环网卡")
        by_name = {a.name: a for a in result}
        self.assertEqual(by_name["以太网"].id, "{REAL-GUID}",
                         "有 GUID 时以 GUID 作为 id")
        self.assertEqual(by_name["WLAN"].id, "WLAN",
                         "缺少 GUID 元数据时回退用网卡名作 id")

    def test_down_adapter_sorted_last(self) -> None:
        fake_addrs = {
            "A-down": [mock.Mock(family=2, address="172.16.0.2")],
            "B-up": [mock.Mock(family=2, address="172.16.0.3")],
        }
        fake_meta = {
            "A-down": {"InterfaceGuid": "{A}", "Status": "Disconnected"},
            "B-up": {"InterfaceGuid": "{B}", "Status": "Up"},
        }
        with mock.patch.object(adapters, "_ps_adapters", return_value=fake_meta), \
                mock.patch.object(adapters.psutil, "net_if_addrs",
                                  return_value=fake_addrs):
            result = adapters.enumerate_adapters()
        self.assertEqual([a.name for a in result], ["B-up", "A-down"])

    def test_powershell_failure_falls_back_to_psutil(self) -> None:
        def boom(timeout=10):
            raise OSError("powershell 不可用")

        fake_addrs = {"以太网": [mock.Mock(family=2, address="192.168.1.20")]}
        stats = {"以太网": mock.Mock(isup=True)}
        with mock.patch.object(adapters, "_ps_adapters", side_effect=boom), \
                mock.patch.object(adapters.psutil, "net_if_addrs",
                                  return_value=fake_addrs), \
                mock.patch.object(adapters.psutil, "net_if_stats",
                                  return_value=stats):
            result = adapters.enumerate_adapters()
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].id, "以太网")
        self.assertEqual(result[0].status, "Up")


class CurrentIpTest(unittest.TestCase):
    """adapters.current_ip_for：启动前现查 IP。"""

    def test_prefers_live_ip_over_cached(self) -> None:
        ad = adapters.Adapter(id="g", name="以太网", description="",
                              ip="10.0.0.1", status="Up", kind="wired")
        with mock.patch.object(adapters.psutil, "net_if_addrs",
                               return_value={"以太网": [
                                   mock.Mock(family=2, address="10.0.0.99")]}):
            self.assertEqual(adapters.current_ip_for(ad), "10.0.0.99",
                             "应使用实时 IP，而不是卡片缓存")

    def test_falls_back_when_query_fails(self) -> None:
        ad = adapters.Adapter(id="g", name="以太网", description="",
                              ip="10.0.0.1", status="Up", kind="wired")
        with mock.patch.object(adapters.psutil, "net_if_addrs",
                               side_effect=OSError("boom")):
            self.assertEqual(adapters.current_ip_for(ad), "10.0.0.1",
                             "查询异常时保留旧契约：回退缓存 IP")

    def test_no_ipv4_returns_empty_string(self) -> None:
        """第 2 轮修复：查询成功但无 IPv4 → 返回 ''（不再回退缓存）。"""
        ad = adapters.Adapter(id="g", name="以太网", description="",
                              ip="10.0.0.1", status="Up", kind="wired")
        cases = {
            "只有 IPv6": [mock.Mock(family=23, address="fe80::1")],
            "空地址列表": [],
            "只有回环": [mock.Mock(family=2, address="127.0.0.1")],
        }
        for label, addrs in cases.items():
            with self.subTest(case=label):
                with mock.patch.object(adapters.psutil, "net_if_addrs",
                                       return_value={"以太网": addrs}):
                    got = adapters.current_ip_for(ad)
                self.assertEqual(got, "",
                                 f"{label} 时应返回空串，不得回退缓存 {ad.ip}")


class BitnessTest(unittest.TestCase):
    """launcher.get_bitness：PE 位数识别。"""

    def test_64bit_exes(self) -> None:
        for exe in (PY_EXE, FBI64, SYSTEM_NOTEPAD):
            if not exe.is_file():
                self.skipTest(f"缺少样本 {exe}")
            with self.subTest(exe=exe.name):
                self.assertEqual(launcher.get_bitness(exe), 64)

    def test_32bit_exes(self) -> None:
        for exe in (FBI32, WOW64_NOTEPAD):
            if not exe.is_file():
                self.skipTest(f"缺少样本 {exe}")
            with self.subTest(exe=exe.name):
                self.assertEqual(launcher.get_bitness(exe), 32)

    def test_non_pe_file_raises_friendly_error(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="netpicker_pe_"))
        try:
            txt = tmp / "note.txt"
            txt.write_text("not a pe file at all", encoding="utf-8")
            with self.assertRaises(launcher.LauncherError) as ctx:
                launcher.get_bitness(txt)
            self.assertIn("无法识别程序架构", str(ctx.exception))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_missing_file_raises_friendly_error(self) -> None:
        with self.assertRaises(launcher.LauncherError):
            launcher.get_bitness(Path(r"D:\definitely\not\here\x.exe"))


class ResolveShortcutTest(unittest.TestCase):
    """launcher.resolve_shortcut：真实 .lnk 解析。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = Path(tempfile.mkdtemp(prefix="netpicker_lnk_"))

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_real_public_desktop_lnk(self) -> None:
        self.assertTrue(PUBLIC_LNK.is_file(), f"样本缺失：{PUBLIC_LNK}")
        exe, args, workdir = launcher.resolve_shortcut(PUBLIC_LNK)
        self.assertTrue(exe, "应解析出目标 exe")
        self.assertTrue(exe.lower().endswith(".exe"), f"目标异常：{exe}")
        self.assertIsInstance(args, list)
        self.assertTrue(Path(exe).is_file(), f"目标应真实存在：{exe}")
        self.assertTrue(workdir, "应解析出工作目录")
        print(f"\n[lnk] {PUBLIC_LNK.name} -> exe={exe} args={args} "
              f"workdir={workdir}")

    def test_lnk_with_arguments_and_workdir(self) -> None:
        lnk = self.tmp / "with_args.lnk"
        if not _make_lnk(lnk, str(PY_EXE),
                         args='-c "print(1)"', workdir=r"C:\Windows"):
            self.skipTest("WScript.Shell 不可用，跳过")
        exe, args, workdir = launcher.resolve_shortcut(lnk)
        self.assertEqual(exe.lower(), str(PY_EXE).lower())
        self.assertEqual(args, ["-c", "print(1)"], "参数应被正确拆分")
        self.assertEqual(workdir.rstrip("\\").lower(),
                         r"c:\windows", "应解析出 .lnk 的工作目录")

    def test_lnk_pointing_to_missing_target(self) -> None:
        lnk = self.tmp / "broken_target.lnk"
        if not _make_lnk(lnk, r"D:\no\such\program.exe"):
            self.skipTest("WScript.Shell 不可用，跳过")
        exe, args, _workdir = launcher.resolve_shortcut(lnk)  # 不得抛异常
        self.assertEqual(args, [])
        self.assertFalse(Path(exe).is_file() if exe else False,
                         "目标不存在时 is_file 应为 False（上层据此提示）")

    def test_workdir_falls_back_to_exe_dir_when_missing(self) -> None:
        """workdir 兜底顺序：workdir → exe 所在目录 → lnk 所在目录。

        模拟"COM 取不到工作目录、PowerShell 只回显 target"的场景：
        此时应返回 exe 所在目录，而不是 lnk 所在目录。
        """
        lnk = self.tmp / "no_wd.lnk"
        lnk.write_bytes(b"stub")  # 内容无关紧要，subprocess 已被 mock

        class FakeOut:
            stdout = f"{PY_EXE}\n\n"   # 只有 target 一行，workdir 为空
            returncode = 0

        with mock.patch("win32com.client.Dispatch",
                        side_effect=RuntimeError("COM 不可用")), \
                mock.patch.object(launcher.subprocess, "run",
                                  return_value=FakeOut()):
            exe, args, workdir = launcher.resolve_shortcut(lnk)

        self.assertEqual(exe.lower(), str(PY_EXE).lower())
        self.assertEqual(args, [])
        self.assertEqual(os.path.normcase(workdir),
                         os.path.normcase(str(PY_EXE.parent)),
                         "workdir 缺失时应回退 exe 所在目录")

    def test_corrupt_lnk_does_not_raise(self) -> None:
        lnk = self.tmp / "corrupt.lnk"
        lnk.write_bytes(b"\x00\x01\x02 not a real shortcut")
        exe, args, workdir = launcher.resolve_shortcut(lnk)  # 不得抛异常
        self.assertIsInstance(exe, str)
        self.assertIsInstance(args, list)
        self.assertTrue(workdir, "解析失败时应回退为 lnk 所在目录")


class LaunchCommandTest(unittest.TestCase):
    """launcher.launch_bound：命令行拼装（monkeypatch Popen，不真正启动）。"""
    def _launch(self, ip: str, exe: Path, args: list):
        captured = {}

        class FakeProc:
            def poll(self):
                return 0

        def fake_popen(cmd, **kwargs):
            captured["cmd"] = cmd
            captured["kwargs"] = kwargs
            return FakeProc()

        with mock.patch.object(launcher.subprocess, "Popen",
                               side_effect=fake_popen):
            proc = launcher.launch_bound(ip, str(exe), args)
        return proc, captured

    def test_64bit_target_uses_forcebindip64(self) -> None:
        proc, cap = self._launch("192.168.1.10", PY_EXE, ["-c", "print(1)"])
        cmd = cap["cmd"]
        self.assertTrue(cmd[0].lower().endswith("forcebindip64.exe"),
                        f"64 位目标应使用 ForceBindIP64.exe，实际 {cmd[0]}")
        self.assertEqual(cmd[1], "192.168.1.10", "IP 必须在第 2 位")
        self.assertEqual(cmd[2], str(PY_EXE), "目标 exe 在第 3 位")
        self.assertEqual(cmd[3:], ["-c", "print(1)"], "附加参数顺序应保持")
        self.assertEqual(os.path.normcase(cap["kwargs"]["cwd"]),
                         os.path.normcase(str(PY_EXE.parent)))
        print(f"\n[cmd 64bit] {cmd}")

    def test_32bit_target_uses_forcebindip32(self) -> None:
        if not WOW64_NOTEPAD.is_file():
            self.skipTest("缺少 32 位样本")
        _proc, cap = self._launch("10.0.0.7", WOW64_NOTEPAD, [])
        cmd = cap["cmd"]
        self.assertTrue(cmd[0].lower().endswith("forcebindip.exe"),
                        f"32 位目标应使用 ForceBindIP.exe，实际 {cmd[0]}")
        self.assertFalse(cmd[0].lower().endswith("64.exe"))
        self.assertEqual(cmd[1], "10.0.0.7")
        print(f"[cmd 32bit] {cmd}")

    def test_missing_target_raises_before_popen(self) -> None:
        with mock.patch.object(launcher.subprocess, "Popen") as popen:
            with self.assertRaises(launcher.LauncherError) as ctx:
                launcher.launch_bound("1.2.3.4", r"D:\nope\app.exe", [])
            popen.assert_not_called()
        self.assertIn("找不到目标程序", str(ctx.exception))

    def test_missing_forcebindip_component(self) -> None:
        with mock.patch.object(launcher, "FORCEBIND64",
                               Path(r"D:\nope\ForceBindIP64.exe")):
            with self.assertRaises(launcher.LauncherError) as ctx:
                launcher.launch_bound("1.2.3.4", str(PY_EXE), [])
        self.assertIn("ForceBindIP", str(ctx.exception))

    def test_popen_oserror_wrapped(self) -> None:
        with mock.patch.object(launcher.subprocess, "Popen",
                               side_effect=OSError("拒绝访问")):
            with self.assertRaises(launcher.LauncherError) as ctx:
                launcher.launch_bound("1.2.3.4", str(PY_EXE), [])
        msg = str(ctx.exception)
        self.assertIn("ForceBindIP 启动失败", msg)
        self.assertIn("管理员", msg, "错误提示应给出可操作建议")

    def test_ip_is_plain_string_not_cached(self) -> None:
        """启动命令里的 IP 来自调用方传入的实时值。"""
        _p, cap = self._launch("172.20.32.1", PY_EXE, [])
        self.assertEqual(cap["cmd"][1], "172.20.32.1")


class LaunchWorkdirTest(unittest.TestCase):
    """第 2 轮新增：launch_bound 的 workdir 参数与 cwd 回退规则。"""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="netpicker_wd_"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _launch(self, workdir):
        cap = {}

        class FakeProc:
            def poll(self):
                return 0

        def fake_popen(cmd, **kwargs):
            cap["cmd"] = cmd
            cap["cwd"] = kwargs.get("cwd")
            return FakeProc()

        with mock.patch.object(launcher.subprocess, "Popen",
                               side_effect=fake_popen):
            launcher.launch_bound("192.168.1.10", str(PY_EXE), [],
                                  workdir=workdir)
        return cap

    def test_valid_workdir_used_as_cwd(self) -> None:
        wd = self.tmp / "appdir"
        wd.mkdir()
        cap = self._launch(str(wd))
        self.assertEqual(os.path.normcase(cap["cwd"]),
                         os.path.normcase(str(wd)),
                         "传合法 workdir 时 cwd 必须为该目录")
        print(f"\n[cwd] workdir={cap['cwd']}")

    def test_missing_workdir_falls_back_to_exe_dir(self) -> None:
        cap = self._launch(str(self.tmp / "no_such_dir"))
        self.assertEqual(os.path.normcase(cap["cwd"]),
                         os.path.normcase(str(PY_EXE.parent)),
                         "workdir 目录不存在时应回退 exe 所在目录")

    def test_empty_and_none_workdir_fall_back(self) -> None:
        for wd in (None, ""):
            with self.subTest(workdir=wd):
                cap = self._launch(wd)
                self.assertEqual(os.path.normcase(cap["cwd"]),
                                 os.path.normcase(str(PY_EXE.parent)))

    def test_file_as_workdir_falls_back(self) -> None:
        f = self.tmp / "not_a_dir.txt"
        f.write_text("x", encoding="utf-8")
        cap = self._launch(str(f))
        self.assertEqual(os.path.normcase(cap["cwd"]),
                         os.path.normcase(str(PY_EXE.parent)),
                         "workdir 指向文件（非目录）时应回退")

    def test_backward_compatible_three_arg_signature(self) -> None:
        """旧调用方式 launch_bound(ip, exe, args) 必须继续可用。"""
        cap = {}

        class FakeProc:
            def poll(self):
                return 0

        def fake_popen(cmd, **kwargs):
            cap["cwd"] = kwargs.get("cwd")
            return FakeProc()

        with mock.patch.object(launcher.subprocess, "Popen",
                               side_effect=fake_popen):
            launcher.launch_bound("1.1.1.1", str(PY_EXE), [])
        self.assertEqual(os.path.normcase(cap["cwd"]),
                         os.path.normcase(str(PY_EXE.parent)))


class LegacyConfigCompatTest(unittest.TestCase):
    """第 2 轮新增：旧版 config.json（条目无 workdir 键）向后兼容。"""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="netpicker_legacy_"))
        self._patcher = mock.patch.multiple(
            storage, CONFIG_DIR=self.tmp, CONFIG_PATH=self.tmp / "config.json")
        self._patcher.start()
        self.adapter = adapters.Adapter(id="{G-LEGACY}", name="以太网",
                                        description="", ip="10.0.0.1",
                                        status="Up", kind="wired")

    def tearDown(self) -> None:
        self._patcher.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _write_legacy(self) -> dict:
        legacy = {
            "{G-LEGACY}": [{"name": "旧条目", "exe_path": str(PY_EXE),
                            "args": ["-V"]}],
            storage.NAMES_KEY: {"{G-LEGACY}": "以太网"},
        }
        (self.tmp / "config.json").write_text(
            json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
        return legacy

    def test_legacy_entry_loads_without_workdir_key(self) -> None:
        self._write_legacy()
        cfg = storage.load_config()
        apps = storage.get_apps(cfg, self.adapter.id, self.adapter.name)
        self.assertEqual(len(apps), 1)
        entry = apps[0]
        self.assertNotIn("workdir", entry, "旧版条目确实没有 workdir 键")
        # 启动路径的取值方式：app.py 用 entry.get("workdir") or None
        self.assertIsNone(entry.get("workdir") or None, "不得抛 KeyError")
        self.assertEqual(entry.get("args"), ["-V"])

    def test_legacy_entry_launch_falls_back_to_exe_dir(self) -> None:
        self._write_legacy()
        cfg = storage.load_config()
        entry = storage.get_apps(cfg, self.adapter.id, self.adapter.name)[0]
        cap = {}

        class FakeProc:
            def poll(self):
                return 0

        def fake_popen(cmd, **kwargs):
            cap["cmd"] = cmd
            cap["cwd"] = kwargs.get("cwd")
            return FakeProc()

        with mock.patch.object(launcher.subprocess, "Popen",
                               side_effect=fake_popen):
            launcher.launch_bound("10.0.0.1", entry["exe_path"],
                                  entry.get("args", []),
                                  workdir=entry.get("workdir") or None)
        self.assertEqual(os.path.normcase(cap["cwd"]),
                         os.path.normcase(str(PY_EXE.parent)),
                         "旧条目无 workdir → cwd 回退 exe 目录")
        self.assertEqual(cap["cmd"][3:], ["-V"], "旧条目参数不丢失")

    def test_legacy_config_roundtrip_after_new_add(self) -> None:
        """旧配置 + 新增带 workdir 的条目混存后仍可读，旧条目不变形。"""
        self._write_legacy()
        cfg = storage.load_config()
        apps = storage.get_apps(cfg, self.adapter.id, self.adapter.name)
        apps.append({"name": "新条目", "exe_path": r"D:\a\new.exe",
                     "args": [], "workdir": r"D:\a"})
        storage.set_apps(cfg, self.adapter.id, self.adapter.name, apps)
        storage.save_config(cfg)

        reloaded = storage.get_apps(storage.load_config(), self.adapter.id,
                                   self.adapter.name)
        self.assertEqual(len(reloaded), 2)
        self.assertNotIn("workdir", reloaded[0], "旧条目不应被强行补键")
        self.assertEqual(reloaded[1]["workdir"], r"D:\a")


class ParseDndFilesTest(unittest.TestCase):
    """app.parse_dnd_files：tkdnd 丢弃数据解析。"""

    @classmethod
    def setUpClass(cls) -> None:
        import app
        cls.app = app

    def test_braced_paths_with_spaces(self) -> None:
        raw = "{C:/a b/foo.exe} {D:/x y/bar.lnk}"
        self.assertEqual(self.app.parse_dnd_files(raw),
                         ["C:/a b/foo.exe", "D:/x y/bar.lnk"])

    def test_mixed_braced_and_plain(self) -> None:
        raw = "{C:/a b/foo.exe} D:/plain/bar.lnk"
        self.assertEqual(self.app.parse_dnd_files(raw),
                         ["C:/a b/foo.exe", "D:/plain/bar.lnk"])

    def test_empty_and_whitespace(self) -> None:
        self.assertEqual(self.app.parse_dnd_files(""), [])
        self.assertEqual(self.app.parse_dnd_files("   \r\n "), [])

    def test_windows_path_with_backslashes(self) -> None:
        raw = r"{C:\Program Files\App\app.exe}"
        self.assertEqual(self.app.parse_dnd_files(raw),
                         [r"C:\Program Files\App\app.exe"])


class _FakeCard:
    def __init__(self) -> None:
        self.toasts: list = []
        self.reloads = 0
        self.apps: list = []
        self.running: set = set()
        self.proxy_warned: set = set()

    def set_proxy_warning(self, idx: int, warned: bool) -> None:
        if warned:
            self.proxy_warned.add(idx)
        else:
            self.proxy_warned.discard(idx)

    def set_running(self, idx: int, running: bool) -> None:
        if running:
            self.running.add(idx)
        else:
            self.running.discard(idx)

    def toast(self, text: str, ok: bool = True) -> None:
        self.toasts.append((text, ok))

    def reload(self, apps: list) -> None:
        self.reloads += 1
        self.apps = list(apps)


class _FakeHost:
    """仅供 app._add_paths/_on_remove/_add_paths 族发现使用的宿主替身。"""

    def __init__(self, adapter, config: dict) -> None:
        self.config_data = config
        self.card = _FakeCard()
        self.cards = {adapter.id: self.card}
        self.family_discoveries: list = []

    def _queue_family_discovery(self, adapter, app_entry) -> None:
        """记录族发现触发（不真正发现，避免测试里拉 PowerShell）。"""
        self.family_discoveries.append(
            {"adapter_id": adapter.id, "exe_path": app_entry.get("exe_path")})


class AddPathsRobustnessTest(unittest.TestCase):
    """app._add_paths：非法输入必须给友好提示且不抛异常。"""

    @classmethod
    def setUpClass(cls) -> None:
        import app
        cls.app_mod = app
        cls.adapter = adapters.Adapter(id="{G-TEST}", name="测试网卡",
                                       description="", ip="10.1.1.1",
                                       status="Up", kind="wired")

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="netpicker_add_"))
        self._cfg_path = self.tmp / "config.json"
        self._patcher = mock.patch.multiple(
            storage, CONFIG_DIR=self.tmp, CONFIG_PATH=self._cfg_path)
        self._patcher.start()
        self.host = _FakeHost(self.adapter, {})

    def tearDown(self) -> None:
        self._patcher.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _add(self, paths):
        return self.app_mod.NetPickerApp._add_paths(
            self.host, self.adapter, paths)

    def test_txt_file_rejected_friendly(self) -> None:
        txt = self.tmp / "readme.txt"
        txt.write_text("hi", encoding="utf-8")
        self._add([str(txt)])  # 不应抛异常
        self.assertTrue(self.host.card.toasts, "应有提示")
        msg, ok = self.host.card.toasts[-1]
        self.assertFalse(ok, "非法类型应作为错误提示")
        self.assertIn("仅支持", msg)
        self.assertEqual(self.host.config_data, {}, "非法输入不得写入配置")

    def test_missing_exe_rejected_friendly(self) -> None:
        self._add([r"D:\no\such\app.exe"])
        msg, ok = self.host.card.toasts[-1]
        self.assertFalse(ok)
        self.assertIn("文件不存在", msg)
        self.assertEqual(self.host.config_data, {})

    def test_broken_lnk_rejected_friendly(self) -> None:
        lnk = self.tmp / "broken.lnk"
        if not _make_lnk(lnk, r"D:\no\such\target.exe"):
            lnk.write_bytes(b"garbage")
        self._add([str(lnk)])
        self.assertTrue(self.host.card.toasts)
        msg, ok = self.host.card.toasts[-1]
        self.assertFalse(ok)
        self.assertIn("快捷方式目标不存在", msg)
        self.assertEqual(self.host.config_data, {})

    def test_valid_exe_added_and_persisted(self) -> None:
        self._add([str(PY_EXE)])
        apps = storage.get_apps(self.host.config_data, self.adapter.id,
                               self.adapter.name)
        self.assertEqual(len(apps), 1)
        self.assertEqual(apps[0]["exe_path"], str(PY_EXE))
        self.assertEqual(apps[0]["name"], PY_EXE.stem)
        self.assertEqual(apps[0].get("workdir"), "",
                         "exe 条目 workdir 应为空串（启动时回退 exe 目录）")
        self.assertTrue(self._cfg_path.is_file(), "应落盘到 config.json")
        self.assertEqual(self.host.card.reloads, 1)

    def test_lnk_workdir_persisted_and_reloaded(self) -> None:
        """第 2 轮修复：.lnk 的 workdir 写入绑定条目并落盘，读回不丢失。"""
        lnk = self.tmp / "with_wd.lnk"
        if not _make_lnk(lnk, str(PY_EXE), workdir=r"C:\Windows"):
            self.skipTest("WScript.Shell 不可用，跳过")
        self._add([str(lnk)])

        apps = storage.get_apps(self.host.config_data, self.adapter.id,
                               self.adapter.name)
        self.assertEqual(len(apps), 1)
        self.assertTrue(apps[0]["workdir"], "日志条目应带 workdir")

        on_disk = json.loads(self._cfg_path.read_text(encoding="utf-8"))
        entry = on_disk[self.adapter.id][0]
        self.assertIn("workdir", entry, "落盘 JSON 必须包含 workdir 键")
        self.assertEqual(entry["workdir"].rstrip("\\").lower(), r"c:\windows")

        reloaded = storage.get_apps(storage.load_config(), self.adapter.id,
                                   self.adapter.name)
        self.assertEqual(reloaded[0]["workdir"].rstrip("\\").lower(),
                         r"c:\windows", "读回后 workdir 不得丢失")

    def test_duplicate_add_rejected(self) -> None:
        self._add([str(PY_EXE)])
        self._add([str(PY_EXE)])
        apps = storage.get_apps(self.host.config_data, self.adapter.id,
                               self.adapter.name)
        self.assertEqual(len(apps), 1, "同一程序不得重复添加")
        msg, ok = self.host.card.toasts[-1]
        self.assertFalse(ok)
        self.assertIn("已存在", msg)

    def test_duplicate_within_single_drop(self) -> None:
        self._add([str(PY_EXE), str(PY_EXE)])
        apps = storage.get_apps(self.host.config_data, self.adapter.id,
                               self.adapter.name)
        self.assertEqual(len(apps), 1)

    def test_mixed_batch_keeps_only_valid(self) -> None:
        txt = self.tmp / "x.txt"
        txt.write_text("x", encoding="utf-8")
        self._add([str(txt), r"D:\no\missing.exe", str(PY_EXE)])
        apps = storage.get_apps(self.host.config_data, self.adapter.id,
                               self.adapter.name)
        self.assertEqual(len(apps), 1, "合法项应被加入，非法项被跳过")
        self.assertIn("已添加 1 个应用", self.host.card.toasts[-1][0])

    def test_quoted_path_from_dialog_trimmed(self) -> None:
        self._add([f'"{PY_EXE}"'])
        apps = storage.get_apps(self.host.config_data, self.adapter.id,
                               self.adapter.name)
        self.assertEqual(len(apps), 1, "带引号的路径应被正确清洗")

    def test_remove_out_of_range_is_safe(self) -> None:
        self.app_mod.NetPickerApp.on_remove(self.host, self.adapter, 5)
        # 未抛异常即通过

    def test_rename_adapter_keeps_bindings(self) -> None:
        """网卡 GUID 变化（重装驱动）后，名称回退仍能读到绑定。"""
        self._add([str(PY_EXE)])
        new_adapter = adapters.Adapter(id="{G-NEW}", name="测试网卡",
                                      description="", ip="10.1.1.2",
                                      status="Up", kind="wired")
        apps = storage.get_apps(self.host.config_data, new_adapter.id,
                               new_adapter.name)
        self.assertEqual(len(apps), 1)


class StorageRouteTest(unittest.TestCase):
    """storage.set_route / get_route：通道字段的读写与校验。"""

    def test_set_route_writes_value(self) -> None:
        app = {"name": "a", "exe_path": "x"}
        storage.set_route(app, "proxy")
        self.assertEqual(app["route"], "proxy")
        storage.set_route(app, "inject")
        self.assertEqual(app["route"], "inject")

    def test_set_route_auto_removes_key(self) -> None:
        """切回 auto 时移除键，不给条目留冗余字段。"""
        app = {"name": "a", "exe_path": "x", "route": "proxy"}
        storage.set_route(app, "auto")
        self.assertNotIn("route", app)
        self.assertEqual(storage.get_route(app), "auto")

    def test_set_route_invalid_raises_valueerror(self) -> None:
        app = {"name": "a", "exe_path": "x"}
        with self.assertRaises(ValueError):
            storage.set_route(app, "xxx")
        with self.assertRaises(ValueError):
            storage.set_route(app, "")
        self.assertNotIn("route", app, "非法值不得写入")

    def test_get_route_missing_and_invalid_fall_back_to_auto(self) -> None:
        self.assertEqual(storage.get_route({"name": "a"}), "auto")
        self.assertEqual(storage.get_route({"route": "xxx"}), "auto")
        self.assertEqual(storage.get_route({"route": None}), "auto")


class RouteBadgeTest(unittest.TestCase):
    """启动器卡片通道徽标：三态文本 + tooltip 来自 explain_route_mode。"""

    @classmethod
    def setUpClass(cls) -> None:
        import app
        from tkinterdnd2 import TkinterDnD

        cls.app_mod = app
        cls.root = TkinterDnD.Tk()
        cls.root.withdraw()
        cls.adapter = adapters.Adapter(id="{G-BADGE}", name="徽标网卡",
                                       description="", ip="10.1.1.3",
                                       status="Up", kind="wired")

    @classmethod
    def tearDownClass(cls) -> None:
        cls.root.destroy()

    def _card(self, apps: list):
        return self.app_mod.AdapterCard(self.root, self.adapter, apps,
                                        host=object())

    @staticmethod
    def _badge_text(card, idx: int) -> str:
        texts = [card.itemcget(item, "text")
                 for item in card.find_withtag(f"route{idx}")
                 if card.type(item) == "text"]
        return texts[0] if texts else ""

    def test_badge_texts_three_states(self) -> None:
        exe = str(PY_EXE)
        card = self._card([
            {"name": "A", "exe_path": exe, "args": []},
            {"name": "B", "exe_path": exe, "args": [], "route": "inject"},
            {"name": "C", "exe_path": exe, "args": [], "route": "proxy"},
        ])
        self.assertEqual(self._badge_text(card, 0), "自动")
        self.assertEqual(self._badge_text(card, 1), "注入")
        self.assertEqual(self._badge_text(card, 2), "代理")

    def test_badge_item_click_does_not_launch(self) -> None:
        """徽标上的 <Button-1> 绑定不得指向 _launch（与启动区分）。"""
        card = self._card([{"name": "A", "exe_path": str(PY_EXE), "args": []}])
        raw = card.tag_bind("route0", "<Button-1>")
        raw = raw.decode() if isinstance(raw, bytes) else raw
        handlers = [h for h in raw.split() if h != "<Button-1>"]
        self.assertTrue(handlers, "徽标应绑定自己的 <Button-1> 处理器")
        for h in handlers:
            h = h.decode() if isinstance(h, bytes) else h
            self.assertNotIn("launch", h.lower(),
                             "徽标点击不得触发启动")

    def test_tooltip_text_contains_explain_reason(self) -> None:
        exe = str(PY_EXE)
        card = self._card([
            {"name": "A", "exe_path": exe, "args": []},
            {"name": "B", "exe_path": exe, "args": [], "route": "proxy"},
        ])
        _mode, reason = launcher.explain_route_mode(exe)
        self.assertIn(reason, card.route_tooltip_text(0),
                      "auto 徽标 tooltip 必须包含 explain_route_mode 的理由")
        # 强制代理但检测结果为注入 → 提醒文案
        text = card.route_tooltip_text(1)
        self.assertIn("已强制代理", text)
        self.assertIn("改回注入", text)


class RouteSwitchConfigTest(unittest.TestCase):
    """on_set_route：写回配置只动目标条目，其他条目不凭空加键。"""

    @classmethod
    def setUpClass(cls) -> None:
        import app
        cls.app_mod = app
        cls.adapter = adapters.Adapter(id="{G-ROUTE}", name="通道网卡",
                                       description="", ip="10.1.1.4",
                                       status="Up", kind="wired")

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="netpicker_route_"))
        self._cfg_path = self.tmp / "config.json"
        self._patcher = mock.patch.multiple(
            storage, CONFIG_DIR=self.tmp, CONFIG_PATH=self._cfg_path)
        self._patcher.start()
        self.config = {
            "{G-ROUTE}": [
                {"name": "A", "exe_path": str(PY_EXE), "args": []},
                {"name": "B", "exe_path": str(PY_EXE), "args": [],
                 "route": "inject"},
            ],
            "{G-OTHER}": [{"name": "C", "exe_path": str(PY_EXE), "args": []}],
        }
        self.host = _FakeHost(self.adapter, self.config)

    def tearDown(self) -> None:
        self._patcher.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _on_disk(self) -> dict:
        return json.loads(self._cfg_path.read_text(encoding="utf-8"))

    def _switch(self, idx: int, route: str) -> None:
        self.app_mod.NetPickerApp.on_set_route(
            self.host, self.adapter, idx, route)

    def test_switch_proxy_persists_only_target(self) -> None:
        self._switch(0, "proxy")
        on_disk = self._on_disk()
        self.assertEqual(on_disk["{G-ROUTE}"][0].get("route"), "proxy")
        # 其他条目不受影响：B 保持原有 inject，其他网卡条目不凭空加键
        self.assertEqual(on_disk["{G-ROUTE}"][1].get("route"), "inject")
        self.assertNotIn("route", on_disk["{G-OTHER}"][0])
        # 卡片徽标同步刷新
        self.assertTrue(self.host.card.reloads >= 1)
        self.assertEqual(self.host.card.apps[0].get("route"), "proxy")
        msg, ok = self.host.card.toasts[-1]
        self.assertTrue(ok)
        self.assertIn("已切换为强制代理", msg)
        self.assertIn("通道网卡", msg, "toast 应写明出口网卡")

    def test_switch_auto_removes_key(self) -> None:
        self._switch(1, "auto")
        on_disk = self._on_disk()
        self.assertNotIn("route", on_disk["{G-ROUTE}"][1])
        msg, _ = self.host.card.toasts[-1]
        self.assertIn("已切换为自动", msg)

    def test_invalid_route_rejected_with_toast(self) -> None:
        self._switch(0, "xxx")
        msg, ok = self.host.card.toasts[-1]
        self.assertFalse(ok)
        self.assertIn("无效通道", msg)
        self.assertEqual(self.host.config_data, self.config, "内存配置不得被改动")
        self.assertFalse(self._cfg_path.exists(), "非法值不得落盘")

    def test_forced_proxy_on_non_chromium_warns(self) -> None:
        """python.exe 检测结果为注入，强制代理时 toast 必须带提醒。"""
        mode, _ = launcher.explain_route_mode(str(PY_EXE))
        self.assertEqual(mode, "inject", "前提：PY_EXE 应判定为注入通道")
        self._switch(0, "proxy")
        msg, _ = self.host.card.toasts[-1]
        self.assertIn("可能不认代理参数", msg)
        self.assertIn("改回注入", msg)

    def test_index_out_of_range_is_safe(self) -> None:
        self._switch(9, "proxy")  # 不抛异常，配置不变
        self.assertEqual(self.host.config_data, self.config)
        self.assertFalse(self._cfg_path.exists(), "越界操作不得落盘")


class FamilyDiscoveryRaceTest(unittest.TestCase):
    """发现完成时主窗口已销毁 → 回调必须静默丢弃，不抛异常。"""

    def test_callback_after_destroy_is_safe(self) -> None:
        import discovery
        import app as app_mod

        application = app_mod.NetPickerApp()
        application.update()
        application.destroy()
        application.update()  # 已销毁后再驱动一次事件循环

        adapter = adapters.Adapter(id="{G-RACE}", name="竞态网卡",
                                   description="", ip="10.1.1.6",
                                   status="Up", kind="wired")
        entry = {"name": "x", "exe_path": str(PY_EXE), "args": []}
        result = discovery.DiscoveryResult(main_exe=str(PY_EXE), members=[
            discovery.Member(match="path", value=str(PY_EXE).lower(),
                             label="x 主程序", source="user",
                             confidence="high"),
            discovery.Member(match="path", value=str(PY_EXE).lower() + ".x",
                             label="x 服务", source="same_dir",
                             confidence="high"),
        ])
        # 不应抛异常（窗口已销毁，结果丢弃）
        application._on_family_discovered(adapter, entry, result)


class FamilyUiTest(unittest.TestCase):
    """族视图行与确认卡的 UI 层断言。"""

    @classmethod
    def setUpClass(cls) -> None:
        import app
        import discovery
        from tkinterdnd2 import TkinterDnD

        cls.app_mod = app
        cls.discovery = discovery
        cls.root = TkinterDnD.Tk()
        cls.root.withdraw()
        cls.adapter = adapters.Adapter(id="{G-FAMUI}", name="族网卡",
                                       description="", ip="10.1.1.7",
                                       status="Up", kind="wired")

    @classmethod
    def tearDownClass(cls) -> None:
        cls.root.destroy()

    @staticmethod
    def _texts(card, pattern: str) -> list:
        return [card.itemcget(item, "text")
                for item in card.find_withtag(pattern)
                if card.type(item) == "text"]

    def _host(self, config: dict):
        class Host:
            pass

        host = Host()
        host.config_data = config
        host.cards = {}
        return host

    def test_family_line_rendered_for_family_app_only(self) -> None:
        exe = str(PY_EXE)
        fam = {"id": "fam_x", "name": "GameViewer",
               "members": [{"match": "path", "value": "d:/a/svc.exe",
                            "label": "svc"}]}
        config = {"__families": {"fam_x": fam}}
        card = self.app_mod.AdapterCard(self.root, self.adapter, [
            {"name": "A", "exe_path": exe, "args": [], "family": "fam_x"},
            {"name": "B", "exe_path": exe, "args": []},
        ], host=self._host(config))
        family_texts = self._texts(card, "family_tag")
        self.assertEqual(len(family_texts), 1, "只有带 family 键的条目渲染族行")
        text = family_texts[0]
        self.assertTrue(text.startswith("族："), text)
        self.assertTrue(text.endswith("+1"), text)
        # 名称放不下时按字符截断加省略号（如 族：Gam… +1），不允许信息丢失到无省略号
        self.assertIn("…" if "GameViewer" not in text else "GameViewer", text)
        # 绑定了点击事件（只读族视图入口）
        self.assertIsNotNone(card.tag_bind("family0", "<Button-1>"))

    def test_confirm_dialog_defaults_and_count(self) -> None:
        result = self.discovery.DiscoveryResult(main_exe=str(PY_EXE), members=[
            self.discovery.Member(match="path", value=str(PY_EXE).lower(),
                                  label="x 主程序", source="user",
                                  confidence="high"),
            self.discovery.Member(match="path", value=str(PY_EXE).lower(),
                                  label="svc", source="version_info",
                                  confidence="medium"),
            self.discovery.Member(match="service", value="svc",
                                  label="Windows 服务 svc", source="service",
                                  confidence="high"),
            self.discovery.Member(match="path", value="d:/x/uninstall.exe",
                                  label="Uninstall", source="same_dir",
                                  confidence="low"),
        ])
        confirmed: list = []
        dialog = self.app_mod.FamilyConfirmDialog(
            self.root, self.adapter, {"name": "x", "exe_path": str(PY_EXE)},
            result, lambda flags: confirmed.append(list(flags)))
        self.root.update()
        # 默认勾选：候选里 high/medium 勾、low 不勾（计数不含主程序）
        self.assertEqual(dialog._save_btn.cget("text"), "保存并绑定 (2)")
        dialog._vars[1].set(False)
        self.root.update()
        self.assertEqual(dialog._save_btn.cget("text"), "保存并绑定 (1)")
        dialog._save()
        self.root.update()
        self.assertEqual(confirmed, [[True, False, False]],
                         "保存应回传与候选顺序一致的勾选标志")
        self.assertFalse(dialog.winfo_exists())

    def test_family_info_dialog_covers_semantics(self) -> None:
        exe = str(PY_EXE)
        fam = {"id": "fam_y", "name": "GV", "members": [
            {"match": "path", "value": "d:/a/svc.exe", "label": "svc",
             "source": "version_info", "confidence": "high"}]}
        entry = {"name": "GV", "exe_path": exe, "args": [],
                 "family": "fam_y"}
        host = self._host({"__families": {"fam_y": fam}})
        dialog = self.app_mod.FamilyInfoDialog(
            self.root, self.adapter, entry, host.config_data)
        self.root.update()

        labels: list = []

        def _collect(widget) -> None:
            for child in widget.winfo_children():
                if isinstance(child, tk.Label):
                    labels.append(str(child.cget("text")))
                _collect(child)

        _collect(dialog)
        all_text = "\n".join(labels)
        self.assertIn("应用族：GV", all_text)
        self.assertIn("同目录 · 同一发布者", all_text, "来源列应为人话")
        self.assertIn("可靠", all_text, "置信度列应为人话")
        dialog.destroy()


if __name__ == "__main__":
    unittest.main(verbosity=2)


class _VerifyHost:
    """_verify_launch 的宿主替身：只需要窗口存活判断与句柄列表。"""

    def __init__(self, handles: list) -> None:
        self._launch_handles = list(handles)

    def winfo_exists(self) -> int:
        return 1


class LaunchVerifyTest(unittest.TestCase):
    """app._verify_launch：代理进程秒退时必须报错，不得谎报启动成功。"""

    @classmethod
    def setUpClass(cls) -> None:
        import app
        cls.app_mod = app
        cls.adapter = adapters.Adapter(id="{G-VERIFY}", name="校验网卡",
                                       description="", ip="10.1.1.9",
                                       status="Up", kind="wired")

    def test_dead_proxy_process_reports_failure(self) -> None:
        handle = mock.Mock()
        handle.alive.return_value = False
        handle.mode = "proxy"
        handle.stop = mock.Mock()
        host = _VerifyHost([handle])
        card = _FakeCard()
        entry = {"name": "Edge", "exe_path": str(PY_EXE), "args": []}

        self.app_mod.NetPickerApp._verify_launch(
            host, handle, card, 0, self.adapter, entry)

        self.assertNotIn(0, card.running, "秒退的进程不得标记为运行中")
        self.assertTrue(card.toasts, "必须给出失败提示")
        msg, ok = card.toasts[-1]
        self.assertFalse(ok)
        self.assertIn("代理参数未生效", msg)
        self.assertIn("请关闭该应用后重试", msg)
        handle.stop.assert_called_once()
        self.assertNotIn(handle, host._launch_handles, "失败句柄应从持有列表移除")

    def test_verified_failure_flags_badge_without_killing(self) -> None:
        """探测失败：只提示 + 红徽标，不动绿点、不结束进程。"""
        handle = mock.Mock()
        handle.mode = "proxy"
        handle.verified = False
        handle.verify_reason = ("进程在运行，但命令行里没有我们下发的代理参数"
                                "——可能被已有实例接管")
        handle.stop = mock.Mock()
        host = _VerifyHost([handle])
        card = _FakeCard()
        card.running.add(0)

        self.app_mod.NetPickerApp._verify_proxy_args(host, handle, card, 0)

        self.assertIn(0, card.running, "不能擅自判成未运行")
        self.assertIn(0, card.proxy_warned, "徽标应切到 ⚠ 代理未生效")
        msg, ok = card.toasts[-1]
        self.assertFalse(ok)
        self.assertTrue(msg.startswith("未检测到代理参数："), msg)
        self.assertIn("没有我们下发的代理参数", msg)
        handle.stop.assert_not_called()

    def test_verified_success_clears_badge(self) -> None:
        """探测成功：清掉告警徽标，不弹红字。"""
        handle = mock.Mock()
        handle.mode = "proxy"
        handle.verified = True
        handle.verify_reason = ""
        host = _VerifyHost([handle])
        card = _FakeCard()
        card.proxy_warned.add(0)

        self.app_mod.NetPickerApp._verify_proxy_args(host, handle, card, 0)

        self.assertNotIn(0, card.proxy_warned)
        self.assertEqual(card.toasts, [])
