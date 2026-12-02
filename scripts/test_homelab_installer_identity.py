"""Synthetic iproute2 projection regression; no network, guest or key access."""

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
import time
import unittest
from unittest.mock import patch


SOURCE = Path(__file__).resolve().parent.parent / "infra/lab/installer-identity.py"
SPEC = importlib.util.spec_from_file_location("installer_identity", SOURCE)
helper = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(helper)


class InstallerAddressProjectionTests(unittest.TestCase):
    def test_unfiltered_address_query_retains_mac_while_ipv6_is_excluded_from_identity(self):
        calls = []

        def ip(arguments, **_):
            calls.append(arguments)
            link = dict(ifname="enp1s0", operstate="UP", address="52:54:00:ab:cd:ef", addr_info=[
                dict(family="inet6", scope="global", local="2001:db8::10"),
                dict(family="inet", scope="global", local="192.168.100.10"),
            ])
            # The actual pinned ip -4 projection omits link-layer fields.
            if "-4" in arguments:
                del link["address"]
            return SimpleNamespace(returncode=0, stdout=json.dumps([link]))

        with patch.object(helper.subprocess, "run", side_effect=ip), \
             patch.object(helper.Path, "resolve", return_value=Path("/drivers/virtio_net")):
            observed = helper.active_network(time.monotonic() + 10)
        self.assertEqual(observed, dict(interface="enp1s0", mac="52:54:00:ab:cd:ef", ipv4="192.168.100.10"))
        self.assertEqual(calls, [[helper.IP, "-json", "address", "show", "up", "scope", "global"]])

    def test_unfiltered_query_still_requires_exactly_one_valid_global_ipv4_address(self):
        cases = [([dict(family="inet6", scope="global", local="2001:db8::10")], "network-not-ready"),
                 ([dict(family="inet", scope="global", local="192.168.100.10"),
                   dict(family="inet", scope="global", local="192.168.100.11")], "ambiguous-network"),
                 ([dict(family="inet", scope="global", local="127.0.0.1")], "invalid-network-address")]
        for addresses, reason in cases:
            link = dict(ifname="enp1s0", operstate="UP", address="52:54:00:ab:cd:ef", addr_info=addresses)
            with self.subTest(reason=reason), \
                 patch.object(helper.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout=json.dumps([link]))), \
                 patch.object(helper.Path, "resolve", return_value=Path("/drivers/virtio_net")), \
                 self.assertRaisesRegex(helper.NotReady, reason):
                helper.active_network(time.monotonic() + 10)


if __name__ == "__main__":
    unittest.main()
