"""监控模块单测：ESTATS 结构编码、风险判定矩阵、格式化与快照统计。"""
from __future__ import annotations

import socket
import unittest
from types import SimpleNamespace
from unittest import mock

from adapters import Adapter, _classify
from monitor import estats
from monitor.sampler import (
    RISK_PRIORITY,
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
from monitor.ui import _badge_for, _filter_procs, _rogue_unbounds

import theme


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


class JudgeUnboundLineTest(unittest.TestCase):
    """未绑定应用必须按"连接实际走哪条线"区分默认线/非默认线。"""

    DEFAULT = "以太网"
    OTHER = "以太网 2"

    def test_unbound_on_default_line_is_unbound_default(self):
        risk, note = judge(None, (conn(),), IP_MAP, 0,
                           default_ifname=self.DEFAULT)
        self.assertIs(risk, RiskLevel.UNBOUND_DEFAULT)
        self.assertIn("默认线路", note)

    def test_unbound_on_non_default_line_is_off_default(self):
        usb = conn(lip="192.168.2.20", iface=self.OTHER)
        risk, note = judge(None, (usb,), IP_MAP, 0,
                           default_ifname=self.DEFAULT)
        self.assertIs(risk, RiskLevel.UNBOUND_OFF_DEFAULT)
        self.assertIn(f"非默认线路 {self.OTHER}", note)

    def test_majority_non_default_wins(self):
        conns = (conn(lip="192.168.2.20", iface=self.OTHER),
                 conn(lip="192.168.2.20", lport=5001, iface=self.OTHER),
                 conn())
        risk, _ = judge(None, conns, IP_MAP, 0, default_ifname=self.DEFAULT)
        self.assertIs(risk, RiskLevel.UNBOUND_OFF_DEFAULT)

    def test_minority_non_default_conn_still_off_default(self):
        # 浏览器这类应用可能多条连接走默认线、少数走非默认线；
        # 只要有连接走了非默认线，就不能声称"默认线路"（否则与徽标矛盾）
        conns = (conn(), conn(lport=5001), conn(lport=5002),
                 conn(lip="192.168.2.20", iface=self.OTHER))
        risk, note = judge(None, conns, IP_MAP, 0,
                           default_ifname=self.DEFAULT)
        self.assertIs(risk, RiskLevel.UNBOUND_OFF_DEFAULT)
        self.assertIn(f"非默认线路 {self.OTHER}", note)

    def test_tie_prefers_non_default_line(self):
        # 平票（各一条）时必须提示"走了非默认线"，不能沉默成默认线路
        tie = (conn(), conn(lip="192.168.2.20", iface=self.OTHER))
        risk, note = judge(None, tie, IP_MAP, 0,
                           default_ifname=self.DEFAULT)
        self.assertIs(risk, RiskLevel.UNBOUND_OFF_DEFAULT)
        self.assertIn(self.OTHER, note)

    def test_missing_default_line_degrades_to_unbound_default(self):
        usb = conn(lip="192.168.2.20", iface=self.OTHER)
        risk, note = judge(None, (usb,), IP_MAP, 0)   # 拿不到默认线路
        self.assertIs(risk, RiskLevel.UNBOUND_DEFAULT)
        self.assertIn("走默认线路", note)

    def test_off_default_priority_floats_above_unbound_default(self):
        self.assertLess(RISK_PRIORITY[RiskLevel.UNBOUND_OFF_DEFAULT],
                        RISK_PRIORITY[RiskLevel.UNBOUND_DEFAULT])
        self.assertLess(RISK_PRIORITY[RiskLevel.WRONG_IFACE_IDLE],
                        RISK_PRIORITY[RiskLevel.UNBOUND_OFF_DEFAULT])
        self.assertLess(RISK_PRIORITY[RiskLevel.UNBOUND_OFF_DEFAULT],
                        RISK_PRIORITY[RiskLevel.CANT_VERIFY_NO_IP])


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


DEFAULT = "以太网"
USB = "以太网 2"


def proc(conns=(), bound="", name="demo.exe"):
    """构造测试用进程快照（默认未绑定）。"""
    return ProcTraffic(
        pid=1, name=name, exe_path="C:\\" + name,
        bound_adapter_id=("{%s}" % bound) if bound else "",
        bound_adapter_name=bound,
        risk=RiskLevel.UNBOUND_DEFAULT, sent_bps=0.0, recv_bps=0.0,
        session_sent=0, session_recv=0, tcp_count=len(conns),
        udp_count=0, conns=tuple(conns),
    )


class BadgeRuleTest(unittest.TestCase):
    """徽标文案：按"连接实际走哪条线"表达，不把筛选网卡当默认路由。"""

    def test_unbound_on_default_line_shows_plain_unbound(self):
        only_default = proc((conn(iface=DEFAULT),))
        self.assertEqual(("未绑定", theme.TEXT_FAINT),
                         _badge_for(only_default, None, DEFAULT))

    def test_unbound_filtered_by_default_line(self):
        only_default = proc((conn(iface=DEFAULT),))
        self.assertEqual(("未绑定·默认线", theme.TEXT_FAINT),
                         _badge_for(only_default, DEFAULT, DEFAULT))

    def test_unbound_with_non_default_conn_is_orange(self):
        on_usb = proc((conn(lip="192.168.100.100", iface=USB),))
        text, color = _badge_for(on_usb, None, DEFAULT)
        self.assertEqual(f"未绑定·{USB}", text)
        self.assertEqual(theme.RISK_COLOR["wrong_idle"], color)

    def test_unbound_filtered_by_non_default_line_says_went_there(self):
        on_usb = proc((conn(lip="192.168.100.100", iface=USB),))
        text, color = _badge_for(on_usb, USB, DEFAULT)
        self.assertEqual(f"未绑定·走了{USB}", text)
        self.assertEqual(theme.RISK_COLOR["wrong_idle"], color)

    def test_mixed_conns_pick_first_non_default(self):
        mixed = proc((conn(iface=DEFAULT),
                      conn(lip="192.168.100.100", iface=USB)))
        self.assertEqual(f"未绑定·{USB}",
                         _badge_for(mixed, None, DEFAULT)[0])

    def test_bound_keeps_adapter_name(self):
        bound = proc((conn(iface=DEFAULT),), bound=USB)
        self.assertEqual((USB, theme.ACCENT),
                         _badge_for(bound, DEFAULT, DEFAULT))

    def test_virtual_iface_counts_as_non_default(self):
        virtual = proc((conn(lip="172.20.32.1",
                             iface="vEthernet (Default Switch)"),))
        self.assertEqual("未绑定·vEthernet (Default Switch)",
                         _badge_for(virtual, None, DEFAULT)[0])


class FilterRuleTest(unittest.TestCase):
    """筛选规则：默认线含全部未绑定；非默认线的 rogue 应用默认折叠。"""

    def setUp(self):
        self.rogue = proc((conn(lip="192.168.100.100", iface=USB),),
                          name="rogue.exe")
        self.default_unbound = proc((conn(iface=DEFAULT),),
                                    name="default_unbound.exe")
        self.bound_usb = proc(bound=USB, name="bound_usb.exe")
        self.bound_default = proc(bound=DEFAULT, name="bound_default.exe")
        self.procs = (self.rogue, self.default_unbound,
                      self.bound_usb, self.bound_default)

    def test_non_default_filter_excludes_rogue_unbound(self):
        result = _filter_procs(self.procs, USB, DEFAULT)
        self.assertEqual((self.bound_usb,), result)

    def test_show_rogue_includes_unbound_rogue(self):
        result = _filter_procs(self.procs, USB, DEFAULT, show_rogue=True)
        self.assertIn(self.bound_usb, result)
        self.assertIn(self.rogue, result)
        self.assertNotIn(self.default_unbound, result)
        self.assertNotIn(self.bound_default, result)

    def test_default_filter_includes_all_unbound(self):
        result = _filter_procs(self.procs, DEFAULT, DEFAULT)
        self.assertIn(self.bound_default, result)
        self.assertIn(self.default_unbound, result)
        self.assertIn(self.rogue, result)       # 未绑定天然走默认线
        self.assertNotIn(self.bound_usb, result)

    def test_no_filter_returns_all(self):
        self.assertEqual(tuple(self.procs),
                         _filter_procs(self.procs, None, DEFAULT))

    def test_rogue_unbounds_only_non_default_filter(self):
        self.assertEqual((self.rogue,),
                         _rogue_unbounds(self.procs, USB, DEFAULT))
        self.assertEqual((), _rogue_unbounds(self.procs, DEFAULT, DEFAULT))
        self.assertEqual((), _rogue_unbounds(self.procs, None, DEFAULT))


if __name__ == "__main__":
    unittest.main()
