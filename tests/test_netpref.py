"""netpref 单测：前缀策略解析、开关判定、泄漏风险判定。

这些用例守的是"什么时候该建议用户开 IPv4 优先"和"解析不依赖界面语言"，
不测真实 netsh 调用（那属于 PoC 的活，见 poc/verify_ipv4_prefer.py）。
"""
from __future__ import annotations

import socket
import unittest
from types import SimpleNamespace
from unittest import mock

import netpref


SHOW_TEXT = """\ufeff查询活动状态...
优先顺序    标签   前缀
----------  -----  --------------------------------
        50      0  ::1/128
        40      1  ::/0
        35      4  ::ffff:0:0/96
        30      2  2002::/16
         5      5  2001::/32
"""

SHOW_TEXT_PREFER_V4 = SHOW_TEXT.replace("        35      4",
                                        "        60      4")

# 英文系统：列标题不同，前缀串不变
SHOW_TEXT_EN = """Querying active state...
Precedence  Label  Prefix
----------  -----  --------------------------------
          50      0  ::1/128
          40      1  ::/0
          60      4  ::ffff:0:0/96
"""


def addr(family, address):
    return SimpleNamespace(family=family, address=address)


class ParsePrecedenceTest(unittest.TestCase):

    def test_reads_default_precedence(self):
        self.assertEqual(netpref.parse_precedence(SHOW_TEXT), 35)

    def test_reads_without_depending_on_column_width(self):
        self.assertEqual(netpref.parse_precedence(SHOW_TEXT_EN), 60)

    def test_returns_none_when_prefix_missing(self):
        self.assertIsNone(netpref.parse_precedence("优先顺序 标签 前缀\n"))

    def test_handles_empty_text(self):
        self.assertIsNone(netpref.parse_precedence(""))


class PreferredStateTest(unittest.TestCase):

    def test_default_table_is_not_preferred(self):
        with mock.patch.object(netpref, "current_precedence", return_value=35):
            self.assertFalse(netpref.is_ipv4_preferred())

    def test_higher_than_ipv6_any_means_preferred(self):
        with mock.patch.object(netpref, "current_precedence", return_value=60):
            self.assertTrue(netpref.is_ipv4_preferred())

    def test_tie_with_ipv6_any_is_not_preferred(self):
        with mock.patch.object(netpref, "current_precedence", return_value=40):
            self.assertFalse(netpref.is_ipv4_preferred())

    def test_unreadable_policy_is_not_preferred(self):
        with mock.patch.object(netpref, "current_precedence", return_value=None):
            self.assertFalse(netpref.is_ipv4_preferred())


class GlobalIPv6Test(unittest.TestCase):

    def _table(self, table):
        return mock.patch.object(netpref, "psutil_if_addrs", return_value=table)

    def test_link_local_only_is_not_global(self):
        table = {"以太网 2": [addr(socket.AF_INET, "192.168.100.100"),
                             addr(socket.AF_INET6, "fe80::c501:e30e%24")]}
        with self._table(table):
            self.assertFalse(netpref.interface_has_global_ipv6("以太网 2"))

    def test_router_advertised_address_is_global(self):
        table = {"以太网": [addr(socket.AF_INET6,
                                "240e:394:3010:8131::1%9")]}
        with self._table(table):
            self.assertTrue(netpref.interface_has_global_ipv6("以太网"))

    def test_unique_local_is_treated_as_private(self):
        table = {"以太网": [addr(socket.AF_INET6, "fd00::1")]}
        with self._table(table):
            self.assertFalse(netpref.interface_has_global_ipv6("以太网"))

    def test_unknown_interface_has_no_ipv6(self):
        with self._table({}):
            self.assertFalse(netpref.interface_has_global_ipv6("以太网 2"))


class NeedsPreferenceTest(unittest.TestCase):
    """判定口径：绑定网卡没全局 IPv6、而系统别处有 → 该提示。"""

    def setUp(self):
        self.table = {
            "以太网": [addr(socket.AF_INET6, "240e:394:3010:8131::1")],
            "以太网 2": [addr(socket.AF_INET, "192.168.100.100"),
                         addr(socket.AF_INET6, "fe80::1")],
        }
        patcher = mock.patch.object(netpref, "psutil_if_addrs",
                                    return_value=self.table)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_usb_nic_without_ipv6_needs_preference(self):
        self.assertTrue(netpref.needs_ipv4_preference("以太网 2"))

    def test_bound_nic_with_ipv6_needs_nothing(self):
        self.assertFalse(netpref.needs_ipv4_preference("以太网"))

    def test_empty_name_never_warns(self):
        self.assertFalse(netpref.needs_ipv4_preference(""))

    def test_no_global_ipv6_anywhere_needs_nothing(self):
        with mock.patch.object(netpref, "global_ipv6_ifaces",
                               return_value=set()):
            self.assertFalse(netpref.needs_ipv4_preference("以太网 2"))


class SetPreferenceTest(unittest.TestCase):

    def test_requires_admin(self):
        with mock.patch.object(netpref, "is_elevated", return_value=False):
            ok, msg = netpref.set_ipv4_preferred(True)
        self.assertFalse(ok)
        self.assertIn("管理员", msg)

    def test_enable_writes_60_and_confirms(self):
        calls = []

        def fake_netsh(args, timeout=6.0):
            calls.append(args)
            return ""

        with mock.patch.object(netpref, "is_elevated", return_value=True), \
                mock.patch.object(netpref, "_netsh", side_effect=fake_netsh), \
                mock.patch.object(netpref, "current_precedence",
                                  return_value=60):
            ok, _ = netpref.set_ipv4_preferred(True)
        self.assertTrue(ok)
        self.assertEqual(calls[0], ["int", "ipv6", "set", "prefixpolicy",
                                    netpref.PREFIX, "60", "4"])

    def test_disable_restores_factory_value(self):
        calls = []

        def fake_netsh(args, timeout=6.0):
            calls.append(args)
            return ""

        with mock.patch.object(netpref, "is_elevated", return_value=True), \
                mock.patch.object(netpref, "_netsh", side_effect=fake_netsh), \
                mock.patch.object(netpref, "current_precedence",
                                  return_value=35):
            ok, _ = netpref.set_ipv4_preferred(False)
        self.assertTrue(ok)
        self.assertEqual(calls[0][-2:], ["35", "4"])

    def test_enable_reports_when_group_policy_blocks_it(self):
        with mock.patch.object(netpref, "is_elevated", return_value=True), \
                mock.patch.object(netpref, "_netsh", return_value=""), \
                mock.patch.object(netpref, "current_precedence",
                                  return_value=35):
            ok, msg = netpref.set_ipv4_preferred(True)
        self.assertFalse(ok)
        self.assertIn("35", msg)


if __name__ == "__main__":
    unittest.main()
