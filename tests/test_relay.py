"""relay / 双通道启动 单元级验证。

覆盖：SocksRelay 正常转发（echo server）、上游源地址强制、源网卡不存在
的硬失败路径、launch_proxied 参数构造与冲突回退、detect_route_mode 判定、
storage route 字段向后兼容、stop 幂等与端口释放。

运行：C:\\Python312\\python.exe -m unittest discover -s tests -v
"""
from __future__ import annotations

import json
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import launcher  # noqa: E402
import relay as relay_mod  # noqa: E402
import storage  # noqa: E402
from relay import SocksRelay, is_local_ipv4  # noqa: E402

PY_EXE = r"C:\Python312\python.exe"


def _free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class EchoServer:
    """本地回环 echo server：逐字节回显，并记录每个客户端的 peer 地址。"""

    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.port = self.sock.getsockname()[1]
        self.peer_ips = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self):
        self.sock.settimeout(0.2)
        while not self._stop.is_set():
            try:
                conn, addr = self.sock.accept()
            except (socket.timeout, OSError):
                continue
            self.peer_ips.append(addr[0])
            try:
                conn.settimeout(3)
                data = conn.recv(65536)
                conn.sendall(data)
            except OSError:
                pass
            finally:
                conn.close()

    def stop(self):
        self._stop.set()
        self._thread.join(timeout=2)
        self.sock.close()


def _socks_connect(port: int, target: bytes, timeout: float = 5.0):
    """作为 SOCKS5 客户端走完整握手 + CONNECT，返回 (reply, sock)。"""
    sock = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    sock.settimeout(timeout)
    sock.sendall(b"\x05\x01\x00")           # greeting: 无认证
    reply = sock.recv(2)
    assert reply == b"\x05\x00", f"方法协商失败: {reply!r}"
    sock.sendall(b"\x05\x01\x00" + target)  # CMD=CONNECT
    reply = sock.recv(32)
    return reply, sock


class SocksRelayTest(unittest.TestCase):
    """relay.SocksRelay：转发、源地址、硬失败、生命周期。"""

    def setUp(self):
        self.cleanup = []

    def tearDown(self):
        for item in self.cleanup:
            item()
        for relay in self._relays():
            relay.stop()

    def _relays(self):
        import gc
        for obj in gc.get_objects():
            if isinstance(obj, SocksRelay):
                yield obj

    def _track(self, close_fn):
        self.cleanup.append(close_fn)

    def test_relay_roundtrip_and_source_ip(self):
        """CONNECT 经 relay 到 echo server 正常收发，上游源地址=127.0.0.1。"""
        echo = EchoServer()
        self._track(echo.stop)
        relay = SocksRelay("127.0.0.1")
        self._track(relay.stop)
        port = relay.start()

        target = b"\x01" + socket.inet_aton("127.0.0.1") + \
            self.echo_port_bytes(echo.port)
        reply, sock = _socks_connect(port, target)
        self.assertEqual(reply[1], 0x00, f"CONNECT 应成功: {reply!r}")
        sock.sendall(b"hello-netpicker")
        self.assertEqual(sock.recv(1024), b"hello-netpicker")
        sock.close()
        self.assertIn("127.0.0.1", echo.peer_ips, "echo 看到的源地址应是 127.0.0.1")
        self.assertEqual(relay.stats["total"], 1)
        self.assertEqual(relay.stats["bind_failed"], 0)

    @staticmethod
    def echo_port_bytes(port):
        return port.to_bytes(2, "big")

    def test_hard_fail_when_source_ip_missing(self):
        """源 IP 不存在 → 回 0x01 失败码、bind_failed=1、无成功建连。"""
        echo = EchoServer()
        self._track(echo.stop)
        relay = SocksRelay("192.168.99.99")
        self._track(relay.stop)
        port = relay.start()

        target = b"\x01" + socket.inet_aton("127.0.0.1") + \
            self.echo_port_bytes(echo.port)
        reply, sock = _socks_connect(port, target)
        self.assertEqual(reply[1], 0x01, "应回 SOCKS general failure")
        sock.close()
        # 让事件循环处理完
        deadline = time.time() + 2
        while time.time() < deadline and relay.stats["bind_failed"] < 1:
            time.sleep(0.05)
        self.assertEqual(relay.stats["bind_failed"], 1)
        self.assertEqual(echo.peer_ips, [], "硬失败时不能有任何成功建连")
        self.assertTrue(relay.stats["last_error"])

    def test_ipv6_target_reply_08(self):
        """ATYP=0x04（IPv6）→ 回 0x08 地址类型不支持。"""
        relay = SocksRelay("127.0.0.1")
        self._track(relay.stop)
        port = relay.start()
        target = b"\x04" + b"\x00" * 16 + (80).to_bytes(2, "big")
        reply, sock = _socks_connect(port, target)
        self.assertEqual(reply[1], 0x08)
        sock.close()

    def test_stop_idempotent_and_port_released(self):
        """stop() 幂等；连续 start/stop 10 次不报 WinError 10048。"""
        relay = SocksRelay("127.0.0.1")
        self._track(relay.stop)
        for _ in range(10):
            port = relay.start()
            relay.stop()
            relay.stop()  # 幂等
            # 端口应已释放：可立即重新 bind
            probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            probe.bind(("127.0.0.1", port))
            probe.close()
        self.assertEqual(relay.stats["active"], 0)

    def test_reject_non_loopback_host(self):
        """host 非 127.x → 构造时直接拒绝。"""
        with self.assertRaises(ValueError):
            SocksRelay("127.0.0.1", host="0.0.0.0")

    def test_is_local_ipv4(self):
        self.assertTrue(is_local_ipv4("127.0.0.1"))
        self.assertFalse(is_local_ipv4("192.168.99.99"))


class LaunchProxiedTest(unittest.TestCase):
    """launch_proxied 参数构造、冲突回退与出口校验。"""

    NOTEPAD = Path(r"C:\Windows\System32\notepad.exe")

    def setUp(self):
        self.cleanup = []

    def tearDown(self):
        for item in self.cleanup:
            item()

    def _track(self, close_fn):
        self.cleanup.append(close_fn)

    def test_appends_proxy_args_and_keeps_user_args(self):
        """代理通道：追加 proxy 参数 + 独立 profile，且不破坏用户 args。"""
        captured = {}
        tmp_root = Path(tempfile.mkdtemp(prefix="np_profiles_"))
        self._track(lambda: shutil.rmtree(tmp_root, ignore_errors=True))
        self._track(launcher.stop_all)

        def fake_popen(cmd, cwd=None, **kw):
            captured["cmd"] = list(cmd)
            captured["cwd"] = cwd
            proc = mock.Mock()
            proc.pid = 4242
            proc.poll.return_value = 0
            proc.wait.return_value = 0
            return proc

        with mock.patch.object(launcher, "PROFILE_ROOT", tmp_root), \
                mock.patch.object(launcher.subprocess, "Popen", fake_popen):
            handle = launcher.launch_proxied(
                "127.0.0.1", str(self.NOTEPAD), ["--user-flag=1"],
                workdir=None, verify=False)
        try:
            port = handle.port
            cmd = captured["cmd"]
            self.assertEqual(cmd[0], str(self.NOTEPAD))
            self.assertEqual(cmd[1], "--user-flag=1")
            joined = " ".join(cmd[2:])
            self.assertIn(f"--proxy-server=socks5://127.0.0.1:{port}", joined)
            self.assertIn("--proxy-bypass-list=<-loopback>", joined)
            self.assertIn("--disable-quic", joined)
            self.assertIn("--user-data-dir=", joined, "必须强制独立 profile")
            self.assertIn("--disable-background-mode", joined)
            self.assertIn("--no-first-run", joined)
            self.assertIn("--no-default-browser-check", joined)
            self.assertIn("--new-window", joined)
            self.assertTrue(str(handle.profile).startswith(str(tmp_root)))
            self.assertRegex(Path(handle.profile).name,
                             r"^notepad-[0-9a-f]{8}$")
            self.assertTrue(Path(handle.profile).is_dir(), "profile 目录应已创建")
            self.assertTrue(handle.profile_created, "首次启动应标记为新建")
            self.assertEqual(handle.app_exe, str(self.NOTEPAD))
            self.assertEqual(handle.source_ip, "127.0.0.1")
            self.assertEqual(handle.mode, "proxy")
            self.assertGreater(port, 0)
            self.assertIsNotNone(handle.relay)
            self.assertEqual(handle.exe_path, str(self.NOTEPAD))
        finally:
            handle.stop()

    def test_user_supplied_profile_respected(self):
        """用户自带 --user-data-dir → 尊重不覆盖，也不额外追加首启参数。"""
        captured = {}
        self._track(launcher.stop_all)

        def fake_popen(cmd, cwd=None, **kw):
            captured["cmd"] = list(cmd)
            proc = mock.Mock()
            proc.pid = 4343
            proc.poll.return_value = 0
            return proc

        with mock.patch.object(launcher.subprocess, "Popen", fake_popen):
            handle = launcher.launch_proxied(
                "127.0.0.1", str(self.NOTEPAD),
                ["--user-data-dir=C:\\myprofile"], verify=False)
        try:
            joined = " ".join(captured["cmd"])
            self.assertEqual(joined.count("--user-data-dir"), 1, joined)
            self.assertIn("--user-data-dir=C:\\myprofile", joined)
            self.assertEqual(handle.profile, "")
        finally:
            handle.stop()

    def test_profile_dir_is_per_app_not_per_iface(self):
        """profile_dir_for：<stem 规整化>-<路径 sha1 前 8 位>，按应用固定。"""
        tmp_root = Path(tempfile.mkdtemp(prefix="np_profiles_"))
        self._track(lambda: shutil.rmtree(tmp_root, ignore_errors=True))
        with mock.patch.object(launcher, "PROFILE_ROOT", tmp_root):
            path = launcher.profile_dir_for(r"D:\Apps\My Browser.exe")
            self.assertTrue(path.is_dir(), "目录应被真实创建")
            self.assertRegex(path.name, r"^my-browser-[0-9a-f]{8}$")
            # 同一 exe（哪怕换了网卡）目录不变；不同 exe 目录不同
            self.assertEqual(launcher.profile_dir_for(
                r"D:\Apps\My Browser.exe"), path)
            other = launcher.profile_dir_for(r"D:\Apps\Other.exe")
            self.assertNotEqual(other, path)

    def test_relay_map_tracks_live_port(self):
        """relay_map：启动后含该端口，handle.stop() 后立即移除。"""
        self._track(launcher.stop_all)
        release = threading.Event()

        def fake_popen(cmd, cwd=None, **kw):
            proc = mock.Mock()
            proc.pid = 4646
            proc.poll.return_value = None
            proc.wait.side_effect = lambda: release.wait(5)
            return proc

        tmp_root = Path(tempfile.mkdtemp(prefix="np_profiles_"))
        self._track(lambda: shutil.rmtree(tmp_root, ignore_errors=True))
        with mock.patch.object(launcher, "PROFILE_ROOT", tmp_root), \
                mock.patch.object(launcher.subprocess, "Popen", fake_popen):
            handle = launcher.launch_proxied(
                "127.0.0.1", str(self.NOTEPAD), [], verify=False)
        try:
            self.assertEqual(launcher.relay_map().get(handle.port),
                             (str(self.NOTEPAD).lower(), "127.0.0.1"))
        finally:
            handle.stop()
            release.set()
        self.assertNotIn(handle.port, launcher.relay_map())

    def test_relay_start_oserror_becomes_egress_unavailable(self):
        """本地端口起不来（OSError）→ 转 EgressUnavailable 交给 UI 提示。"""
        fake_relay = mock.Mock()
        fake_relay.start.side_effect = OSError(10048, "address in use")
        with mock.patch.object(launcher, "SocksRelay",
                               return_value=fake_relay), \
                mock.patch.object(launcher.subprocess, "Popen") as fake_popen:
            with self.assertRaises(relay_mod.EgressUnavailable) as ctx:
                launcher.launch_proxied("127.0.0.1", str(self.NOTEPAD), [])
            fake_popen.assert_not_called()
        self.assertIn("127.0.0.1", str(ctx.exception))
        fake_relay.stop.assert_called()

    def test_duplicate_proxy_launch_rejected(self):
        """同一配置目录已有存活实例 → AlreadyRunning，且不起 relay/Popen。"""
        with mock.patch.object(launcher, "profile_instances",
                               return_value=[1234]), \
                mock.patch.object(launcher, "SocksRelay") as fake_relay, \
                mock.patch.object(launcher.subprocess, "Popen") as fake_popen:
            with self.assertRaises(launcher.AlreadyRunning) as ctx:
                launcher.launch_proxied("127.0.0.1", str(self.NOTEPAD), [])
            fake_popen.assert_not_called()
            fake_relay.assert_not_called()
        self.assertIn("已在运行", str(ctx.exception))
        self.assertIn("1234", str(ctx.exception))

    def test_profile_instances_filters_browser_role(self):
        """profile_instances：只认带该 --user-data-dir 的 browser 角色。"""
        root = Path(r"C:\Users\x\AppData\Local\NetPicker\profiles\msedge-ab12cd34")
        rows = [
            {"pid": 1, "cmdline": ["msedge.exe",
                                   f"--user-data-dir={root}"]},
            {"pid": 2, "cmdline": ["msedge.exe", f"--user-data-dir={root}",
                                   "--type=renderer"]},
            {"pid": 3, "cmdline": ["msedge.exe",
                                   "--user-data-dir=C:\\other"]},
        ]
        procs = [mock.Mock(info=row) for row in rows]
        with mock.patch.object(launcher.psutil, "process_iter",
                               return_value=procs):
            self.assertEqual(launcher.profile_instances(root), [1])

    def test_live_pids_merges_profile_and_launcher_process(self):
        """live_pids：目录里的 browser + 启动进程去重合并。"""
        proc = mock.Mock()
        proc.pid = 4321
        proc.poll.return_value = None
        handle = launcher.LaunchHandle(mode="proxy", proc=proc,
                                       profile_dir=Path(r"C:\p"))
        with mock.patch.object(launcher, "profile_instances",
                               return_value=[111, 4321]):
            self.assertEqual(handle.live_pids(), [111, 4321])
        proc.poll.return_value = 0
        with mock.patch.object(launcher, "profile_instances",
                               return_value=[]):
            self.assertEqual(handle.live_pids(), [])

    def test_verify_failure_cleans_up_and_unregisters(self):
        """自检失败：关 relay、kill_tree 一次、relay_map 无残留、verified=False。"""
        proc = mock.Mock()
        proc.pid = 8888
        proc.poll.return_value = None          # 进程还活着，但命令行没有代理参数
        handle = launcher.LaunchHandle(mode="proxy", proc=proc,
                                       relay=mock.Mock(), port=17998)
        launcher._RELAY_REGISTRY[17998] = ("x.exe", "127.0.0.1")
        try:
            with mock.patch.object(launcher, "_proxy_applied",
                                   return_value=False), \
                    mock.patch.object(launcher, "kill_tree") as fake_kill:
                ok = launcher._verify_handle(handle, timeout=0.3,
                                             interval=0.05)
            self.assertFalse(ok)
            self.assertFalse(handle.verified)
            self.assertIn("没有我们下发的代理参数", handle.verify_reason)
            fake_kill.assert_called_once_with(8888)
            handle.relay.stop.assert_called()
            self.assertNotIn(17998, launcher.relay_map())
        finally:
            launcher._RELAY_REGISTRY.pop(17998, None)

    def test_verify_handle_detects_stub_exit(self):
        """自检：Popen 进程提前退出（单实例 stub）→ 判定失败。"""
        proc = mock.Mock()
        proc.pid = 6666
        proc.poll.return_value = 0
        handle = launcher.LaunchHandle(mode="proxy", proc=proc,
                                       relay=mock.Mock(), port=17999)
        with mock.patch.object(launcher, "kill_tree") as fake_kill:
            ok = launcher._verify_handle(handle, timeout=0.5, interval=0.05)
        self.assertFalse(ok)
        self.assertFalse(handle.verified)
        self.assertIn("提前退出", handle.verify_reason)
        fake_kill.assert_called_once_with(6666)

    def test_verify_handle_ok_when_tree_has_proxy(self):
        """自检：进程树里存在带本 relay 端口的 proxy 参数 → verified=True。"""
        proc = mock.Mock()
        proc.pid = 7777
        proc.poll.return_value = None
        handle = launcher.LaunchHandle(mode="proxy", proc=proc,
                                       relay=mock.Mock(), port=17999)

        fake_root = mock.Mock()
        fake_root.cmdline.return_value = [
            "msedge.exe", "--proxy-server=socks5://127.0.0.1:17999"]
        fake_root.children.return_value = []
        with mock.patch.object(launcher.psutil, "Process",
                               return_value=fake_root):
            ok = launcher._verify_handle(handle, timeout=0.5, interval=0.05)
        self.assertTrue(ok, handle.verify_reason)
        self.assertTrue(handle.verified)
        self.assertEqual(handle.verify_reason, "")

    def test_verify_runs_in_background_by_default(self):
        """launch_proxied 默认不阻塞：只起后台探测线程，不等待结论。"""
        proc = mock.Mock()
        proc.pid = 9999
        proc.poll.return_value = None
        tmp_root = Path(tempfile.mkdtemp(prefix="np_profiles_"))
        self._track(lambda: shutil.rmtree(tmp_root, ignore_errors=True))
        with mock.patch.object(launcher, "PROFILE_ROOT", tmp_root), \
                mock.patch.object(launcher.subprocess, "Popen",
                                  return_value=proc), \
                mock.patch.object(launcher, "_start_verify") as fake_start, \
                mock.patch.object(launcher, "register_handle"):
            handle = launcher.launch_proxied("127.0.0.1", str(self.NOTEPAD), [])
        try:
            fake_start.assert_called_once_with(handle)
            self.assertFalse(handle.verified, "调用方返回时探测尚未出结论")
        finally:
            handle.stop()

    def test_kill_tree_returns_zero_when_process_missing(self):
        """kill_tree：psutil 拿不到进程 → 返回 0，且不调用任何外部命令。"""
        with mock.patch.object(launcher.psutil, "Process",
                               side_effect=launcher.psutil.NoSuchProcess(1)), \
                mock.patch.object(launcher.subprocess, "run") as fake_run:
            self.assertEqual(launcher.kill_tree(1234), 0)
        fake_run.assert_not_called()

    def test_relay_start_port_conflict_raises_egress(self):
        """监听端口被占用 → relay.start 抛 EgressUnavailable。"""
        blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        blocker.bind(("127.0.0.1", 0))
        port = blocker.getsockname()[1]
        blocker.listen(1)
        try:
            relay = SocksRelay("127.0.0.1", port=port)
            with self.assertRaises(relay_mod.EgressUnavailable):
                relay.start()
        finally:
            blocker.close()

    def test_user_proxy_server_falls_back_to_inject(self):
        """用户已给 --proxy-server → 不覆盖，回退注入通道并给出原因。"""
        with mock.patch.object(launcher, "launch_bound") as fake_bound:
            fake_bound.return_value = mock.Mock(pid=1, poll=lambda: 0,
                                                wait=lambda t=None: 0)
            handle = launcher.launch_proxied(
                "127.0.0.1", str(self.NOTEPAD),
                ["--proxy-server=http://127.0.0.1:8118"])
            self.assertEqual(handle.mode, "inject")
            self.assertIn("--proxy-server", handle.note)
            fake_bound.assert_called_once()
        # 用户给 --no-proxy-server 同样回退
        with mock.patch.object(launcher, "launch_bound") as fake_bound:
            fake_bound.return_value = mock.Mock(pid=1, poll=lambda: 0,
                                                wait=lambda t=None: 0)
            handle = launcher.launch_proxied(
                "127.0.0.1", str(self.NOTEPAD), ["--no-proxy-server"])
            self.assertEqual(handle.mode, "inject")

    def test_egress_unavailable_raises(self):
        """出口 IP 不在本机网卡 → 启动前直接抛 EgressUnavailable。"""
        with mock.patch.object(launcher.subprocess, "Popen") as fake_popen:
            with self.assertRaises(relay_mod.EgressUnavailable):
                launcher.launch_proxied("192.168.99.99", str(self.NOTEPAD),
                                        [])
            fake_popen.assert_not_called()

    def test_detect_route_mode(self):
        """Edge 目录 → proxy 且理由含特征文件；notepad → inject。"""
        edge_dir = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application")
        msedge = edge_dir / "msedge.exe"
        if msedge.is_file():
            mode, reason = launcher.explain_route_mode(msedge)
            self.assertEqual(mode, "proxy")
            self.assertTrue("chrome_elf.dll" in reason
                            or "icudtl.dat" in reason
                            or "特征文件" in reason, reason)
        mode, reason = launcher.explain_route_mode(self.NOTEPAD)
        self.assertEqual(mode, "inject", reason)
        self.assertEqual(launcher.detect_route_mode(self.NOTEPAD), "inject")


class KillTreeRealProcessTest(unittest.TestCase):
    """kill_tree：真实父子进程树必须一起被结束。"""

    def test_kill_tree_terminates_parent_and_child(self):
        import psutil
        parent = subprocess.Popen([
            PY_EXE, "-c",
            "import subprocess, sys, time; "
            "subprocess.Popen([sys.executable, '-c', "
            "'import time; time.sleep(120)']); "
            "time.sleep(120)",
        ])
        try:
            deadline = time.time() + 15
            child_pid = 0
            while time.time() < deadline and not child_pid:
                try:
                    kids = psutil.Process(parent.pid).children(recursive=True)
                except psutil.Error:
                    kids = []
                if kids:
                    child_pid = kids[0].pid
                else:
                    time.sleep(0.1)
            self.assertTrue(child_pid, "15 秒内未观察到子进程，无法验证进程树")

            count = launcher.kill_tree(parent.pid, timeout=5.0)
            self.assertGreaterEqual(count, 2, "父+子都应被处理")
            self.assertIsNotNone(parent.wait(timeout=10), "父进程应被结束")
            deadline = time.time() + 5
            while time.time() < deadline and psutil.pid_exists(child_pid):
                time.sleep(0.1)
            self.assertFalse(psutil.pid_exists(child_pid), "子进程应被结束")
        finally:
            if parent.poll() is None:
                parent.kill()


class StorageRouteCompatTest(unittest.TestCase):
    """storage route 字段：向后兼容，旧配置不得被改写塞键。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="netpicker_route_"))
        self._patcher = mock.patch.multiple(
            storage,
            CONFIG_DIR=self.tmp,
            CONFIG_PATH=self.tmp / "config.json",
        )
        self._patcher.start()

    def tearDown(self):
        self._patcher.stop()
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_legacy_config_roundtrip_without_route_key(self):
        """旧配置（无 route）读入再保存，文件不应多出 route 键。"""
        legacy = {
            "{GUID-A}": [{"name": "foo", "exe_path": r"D:\a\foo.exe",
                          "args": []}],
            storage.NAMES_KEY: {"{GUID-A}": "以太网"},
        }
        with open(storage.CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(legacy, f, ensure_ascii=False)

        loaded = storage.load_config()
        self.assertEqual(storage.get_route(loaded["{GUID-A}"][0]), "auto")
        storage.save_config(loaded)

        raw = json.loads(storage.CONFIG_PATH.read_text(encoding="utf-8"))
        self.assertNotIn("route", raw["{GUID-A}"][0],
                         "旧条目保存后不应凭空多出 route 键")

    def test_route_values(self):
        app = {"name": "x", "exe_path": "x.exe", "route": "proxy"}
        self.assertEqual(storage.get_route(app), "proxy")
        self.assertEqual(storage.get_route({"name": "y"}), "auto")
        self.assertEqual(storage.get_route({"route": "bogus"}), "auto")


if __name__ == "__main__":
    unittest.main()
