"""监控模块单测：ESTATS 结构编码、风险判定矩阵、格式化与快照统计。"""
from __future__ import annotations

import socket
import unittest
from types import SimpleNamespace
from unittest import mock

from adapters import Adapter, _classify
from monitor import estats
from monitor.sampler import (
    ConnInfo,
    MonitorThread,
    NicRate,
    ProcTraffic,
    RiskLevel,
    SampleSnapshot,
    format_bytes,
    format_rate,
    judge,
)


def conn(lip="192.168.1.10", lport=5000, rip="1.1.1.1", rport=443,
         proto="tcp", iface="以太网", out=0, inn=0, ok=True, loop=False):
    return ConnInfo(
        proto=proto, laddr_ip=lip, laddr_port=lport, raddr_ip=rip,
        raddr_port=rport, status="ESTABLISHED", bytes_in=inn, bytes_out=out,
        estats_ok=ok, iface_name=iface, is_loopback=loop,
    )


def adapter(name="以太网", ip="192.168.1.10", kind="wired"):
    return Adapter(id="{" + name + "}", name=name, description="",
                   ip=ip, status="Up", kind=kind)


IP_MAP = {
    "192.168.1.10": ("以太网", False),
    "192.168.2.20": ("以太网 2", False),
    "172.20.32.1": ("vEthernet (Default Switch)", True),
}


class JudgeTest(unittest.TestCase):
    """风险判定规则表（设计文档 §4）。"""

    def test_all_conns_on_bound_iface_is_ok(self):
        risk, note = judge(adapter(), (conn(), conn(lport=5001)), IP_MAP, 0)
        self.assertIs(risk, RiskLevel.OK)
        self.assertIn("以太网", note)

    def test_wrong_iface_with_traffic_is_critical(self):
        bad = conn(lip="192.168.2.20", iface="以太网 2", out=1024, inn=2048)
        risk, note = judge(adapter(), (bad,), IP_MAP, 0)
        self.assertIs(risk, RiskLevel.WRONG_IFACE_ACTIVE)
        self.assertIn("以太网 2", note)
        self.assertIn("以太网", note)

    def test_wrong_iface_without_traffic_is_warning(self):
        bad = conn(lip="192.168.2.20", iface="以太网 2")
        risk, note = judge(adapter(), (bad,), IP_MAP, 0)
        self.assertIs(risk, RiskLevel.WRONG_IFACE_IDLE)
        self.assertIn("以太网 2", note)

    def test_wrong_iface_without_admin_cannot_claim_active(self):
        bad = conn(lip="192.168.2.20", iface="以太网 2", out=999999)
        risk, note = judge(adapter(), (bad,), IP_MAP, 1)
        self.assertIs(risk, RiskLevel.WRONG_IFACE_IDLE)
        self.assertIn("管理员", note)

    def test_udp_only_is_unverified(self):
        udp = conn(proto="udp", iface="以太网", rip="", rport=0)
        risk, note = judge(adapter(), (udp,), IP_MAP, 0)
        self.assertIs(risk, RiskLevel.UDP_UNVERIFIED)
        self.assertIn("UDP", note)

    def test_no_ipv4_on_bound_adapter(self):
        risk, _ = judge(adapter(ip=""), (conn(),), IP_MAP, 0)
        self.assertIs(risk, RiskLevel.CANT_VERIFY_NO_IP)

    def test_only_loopback(self):
        risk, _ = judge(adapter(), (conn(lip="127.0.0.1", loop=True),), IP_MAP, 0)
        self.assertIs(risk, RiskLevel.NOT_APPLICABLE_LOOPBACK)

    def test_unbound_process_shows_default_line(self):
        risk, note = judge(None, (conn(),), IP_MAP, 0)
        self.assertIs(risk, RiskLevel.UNBOUND_DEFAULT)
        self.assertIn("以太网", note)

    def test_non_admin_ok_still_says_line_verified(self):
        risk, note = judge(adapter(), (conn(),), IP_MAP, 1)
        self.assertIs(risk, RiskLevel.OK)
        self.assertIn("管理员", note)

    def test_virtual_iface_connections_are_not_leak(self):
        # VM 内部流量（虚拟网卡 IP）不算走错线
        vm = conn(lip="172.20.32.1", iface="vEthernet (Default Switch)")
        risk, _ = judge(adapter(), (conn(), vm), IP_MAP, 0)
        self.assertIn(risk, (RiskLevel.OK,))

    def test_priority_active_beats_ok(self):
        good = conn()
        bad = conn(lip="192.168.2.20", iface="以太网 2", inn=10)
        risk, _ = judge(adapter(), (good, bad), IP_MAP, 0)
        self.assertIs(risk, RiskLevel.WRONG_IFACE_ACTIVE)


class FormatTest(unittest.TestCase):
    def test_format_bytes(self):
        self.assertEqual(format_bytes(0), "0 B")
        self.assertEqual(format_bytes(1536), "1.5 KB")
        self.assertEqual(format_bytes(-1), "—")

    def test_format_rate(self):
        self.assertEqual(format_rate(2048), "2.0 KB/s")
        self.assertEqual(format_rate(-1.0), "—")


class SnapshotTest(unittest.TestCase):
    def test_totals_skip_virtual(self):
        nics = {
            "以太网": NicRate("以太网", "1.1.1.1", "wired", False, True,
                             100.0, 200.0, 0, 0, 3),
            "vEthernet": NicRate("vEthernet", "172.20.32.1", "virtual", True,
                                 True, 999.0, 999.0, 0, 0, 1),
        }
        snap = SampleSnapshot(0.0, nics, (), (), True, 0, "以太网", 0, 0, 0)
        self.assertEqual(snap.total_recv_bps, 200.0)
        self.assertEqual(snap.total_sent_bps, 100.0)


class EstatsEncodingTest(unittest.TestCase):
    def test_row_size_matches_win32(self):
        self.assertEqual(20, __import__("ctypes").sizeof(estats.MIB_TCPROW))

    def test_addr_roundtrip(self):
        dword = estats._addr_to_dword("192.168.1.10")
        raw = dword.to_bytes(4, "little")
        self.assertEqual(socket.inet_aton("192.168.1.10"), raw)

    def test_port_is_network_order(self):
        # 443 → 低 16 位为网络字节序
        self.assertEqual(0xBB01, estats._port_to_dword(443))

    def test_bad_addr_returns_negative_rc(self):
        rc, out, inn = estats.read_data_bytes(("不是IP", 1), ("1.1.1.1", 443))
        self.assertNotEqual(0, rc)
        self.assertEqual(-1, out)
        self.assertEqual(-1, inn)

    def test_ifindex_map_shape(self):
        mapping = estats.get_ifindex_map()
        self.assertIsInstance(mapping, dict)
        for ifindex, value in mapping.items():
            self.assertIsInstance(ifindex, int)
            self.assertEqual(2, len(value))


class ProcTrafficTest(unittest.TestCase):
    def test_key_groups_same_exe_case_insensitive(self):
        a = ProcTraffic(1, "Chrome.exe", r"C:\x\chrome.exe", "", "",
                        RiskLevel.OK, 0, 0, 0, 0, 1, 0)
        b = ProcTraffic(2, "chrome.exe", r"c:\X\Chrome.exe", "", "",
                        RiskLevel.OK, 0, 0, 0, 0, 1, 0)
        self.assertEqual(a.key, b.key)


class MonitorThreadTest(unittest.TestCase):
    def test_latest_none_before_start_and_stop_works(self):
        thread = MonitorThread(lambda: {})
        self.assertIsNone(thread.latest())
        thread.stop()
        self.assertFalse(thread.is_alive())


def _fake_counter(sent=10, recv=20):
    return SimpleNamespace(bytes_sent=sent, bytes_recv=recv)


class NicKindMapTest(unittest.TestCase):
    """修复 1：网卡类型优先取自适配器列表（含 description 判定）。"""

    def _sample_nics(self, thread, counters):
        with mock.patch("monitor.sampler.psutil.net_io_counters",
                        return_value=counters), \
             mock.patch("monitor.sampler.psutil.net_if_stats", return_value={}):
            nics, _ = thread._sample_nics({})
        return nics

    def test_rndis_usb_nic_uses_adapter_kind(self):
        # Remote NDIS（USB 手机共享）仅凭名称匹配不到，需用适配器描述判定
        thread = MonitorThread(lambda: {}, get_adapters=lambda: [
            Adapter(id="{rndis}", name="以太网 2",
                    description="Remote NDIS based Internet Sharing Device",
                    ip="192.168.2.20", status="Up", kind="usb")])
        nics = self._sample_nics(
            thread, {"以太网 2": _fake_counter()})
        self.assertEqual("usb", nics["以太网 2"].kind)

    def test_falls_back_to_classify_without_adapters(self):
        thread = MonitorThread(lambda: {})
        nics = self._sample_nics(
            thread, {"以太网 2": _fake_counter()})
        self.assertEqual(_classify("以太网 2", ""), nics["以太网 2"].kind)

    def test_kind_map_preferred_over_classify(self):
        thread = MonitorThread(lambda: {}, get_adapters=lambda: [
            Adapter(id="{w}", name="以太网", description="", ip="",
                    status="Up", kind="wifi")])
        nics = self._sample_nics(
            thread, {"以太网": _fake_counter()})
        self.assertEqual("wifi", nics["以太网"].kind)


class DefaultRouteRefreshTest(unittest.TestCase):
    """修复 2：ifindex 映射与默认线路不可永久缓存首次结果。"""

    MAP = {9: ("以太网", ""), 24: ("以太网 2", "")}

    def test_refresh_route_updates_stale_default(self):
        thread = MonitorThread(lambda: {})
        thread._default_ifname = "以太网 2"   # 脏缓存
        with mock.patch("monitor.sampler.estats.get_ifindex_map",
                        return_value=self.MAP), \
             mock.patch("monitor.sampler.estats.default_ifindex",
                        return_value=9):
            thread._refresh_route()
        self.assertEqual("以太网", thread._default_ifname)
        self.assertEqual(self.MAP, thread._ifindex_map)

    def test_refresh_route_keeps_old_value_on_error(self):
        thread = MonitorThread(lambda: {})
        thread._default_ifname = "以太网"
        with mock.patch("monitor.sampler.estats.get_ifindex_map",
                        side_effect=RuntimeError("boom")):
            thread._refresh_route()
        self.assertEqual("以太网", thread._default_ifname)
        self.assertIn("boom", thread.error)

    def test_sample_nics_refreshes_on_nic_set_change(self):
        thread = MonitorThread(lambda: {})
        counters = iter([
            {"以太网": _fake_counter()},
            {"以太网 2": _fake_counter()},
        ])
        with mock.patch("monitor.sampler.psutil.net_io_counters",
                        side_effect=lambda *a, **k: next(counters)), \
             mock.patch("monitor.sampler.psutil.net_if_stats", return_value={}), \
             mock.patch("monitor.sampler.estats.get_ifindex_map",
                        return_value=self.MAP), \
             mock.patch("monitor.sampler.estats.default_ifindex",
                        side_effect=[9, 24]):
            thread._sample_nics({})
            self.assertEqual("以太网", thread._default_ifname)
            thread._sample_nics({})
            self.assertEqual("以太网 2", thread._default_ifname)

    def test_sample_nics_periodically_refreshes_same_set(self):
        thread = MonitorThread(lambda: {})
        counters = {"以太网": _fake_counter()}
        with mock.patch("monitor.sampler.psutil.net_io_counters",
                        return_value=counters), \
             mock.patch("monitor.sampler.psutil.net_if_stats", return_value={}), \
             mock.patch("monitor.sampler.estats.get_ifindex_map",
                        return_value=self.MAP), \
             mock.patch("monitor.sampler.estats.default_ifindex",
                        side_effect=[9, 24]):
            # 第 1 tick 首次刷新，2-4 不刷新，第 5 tick（%5==0）强制刷新
            # （default_ifindex 仅在刷新时被调用：第 1 次→9，第 2 次→24）
            for expected in ("以太网", "以太网", "以太网", "以太网",
                             "以太网 2"):
                thread._sample_nics({})
                self.assertEqual(expected, thread._default_ifname)


if __name__ == "__main__":
    unittest.main()
