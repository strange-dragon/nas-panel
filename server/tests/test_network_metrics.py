"""Interface selection and timestamps using only synthetic psutil counters."""
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from app import config
from app.collectors import system


def counters(down, up):
    return SimpleNamespace(bytes_recv=down * system.MB, bytes_sent=up * system.MB)


class NetworkMetricsTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(system, "_live_rates", system.RateCounters()))

    def test_selecting_a_nic_ignores_loopback_bridges_and_virtual_interfaces(self):
        before = {"wlan0": counters(10, 20), "lo": counters(100, 200), "docker0": counters(400, 500)}
        after = {"wlan0": counters(14, 22), "lo": counters(400, 600), "docker0": counters(800, 1000)}
        with patch.object(config, "NET_INTERFACES", ("wlan0",)), \
             patch.object(system.psutil, "net_io_counters", side_effect=[before, after]) as poll, \
             patch.object(system.time, "monotonic", side_effect=[100.0, 102.0]):
            self.assertIsNone(system.read_net())
            self.assertEqual(system.read_net(), {"down": 2.0, "up": 1.0})
            poll.assert_called_with(pernic=True, nowrap=False)

    def test_default_keeps_non_loopback_total_and_true_zero(self):
        before = {"wlan0": counters(10, 20), "lo": counters(100, 200), "eth0": counters(400, 500)}
        after = {"wlan0": counters(14, 22), "lo": counters(999, 999), "eth0": counters(402, 504)}
        with patch.object(config, "NET_INTERFACES", ()), \
             patch.object(system.psutil, "net_io_counters", side_effect=[before, after, after]), \
             patch.object(system.time, "monotonic", side_effect=[100.0, 102.0, 104.0]):
            self.assertIsNone(system.read_net())
            self.assertEqual(system.read_net(), {"down": 3.0, "up": 3.0})
            self.assertEqual(system.read_net(), {"down": 0.0, "up": 0.0})

    def test_missing_selection_stays_unknown_without_bridge_fallback(self):
        before = {"wlan0": counters(10, 20), "eth0": counters(100, 200), "docker0": counters(1, 1)}
        missing = {"wlan0": counters(12, 21), "docker0": counters(900, 1000)}
        recovered = {"wlan0": counters(14, 24), "eth0": counters(110, 210), "docker0": counters(905, 1005)}
        with patch.object(config, "NET_INTERFACES", ("wlan0", "eth0")), \
             patch.object(system.psutil, "net_io_counters", side_effect=[before, missing, recovered, recovered]), \
             patch.object(system.time, "monotonic", side_effect=[100.0, 104.0, 106.0]):
            self.assertIsNone(system.read_net())
            self.assertIsNone(system.read_net())
            self.assertIsNone(system.read_net())
            self.assertEqual(system.read_net(), {"down": 0.0, "up": 0.0})

    def test_counter_reset_cannot_be_masked_by_another_interface(self):
        before = {"eth0": counters(100, 100), "eth1": counters(100, 100)}
        reset = {"eth0": counters(2, 1), "eth1": counters(300, 400)}
        after = {"eth0": counters(4, 2), "eth1": counters(302, 401)}
        with patch.object(config, "NET_INTERFACES", ()), \
             patch.object(system.psutil, "net_io_counters", side_effect=[before, reset, after]), \
             patch.object(system.time, "monotonic", side_effect=[100.0, 102.0, 104.0]):
            self.assertIsNone(system.read_net())
            self.assertIsNone(system.read_net())
            self.assertEqual(system.read_net(), {"down": 2.0, "up": 1.0})

    def test_new_interface_or_counter_read_error_requires_new_sample_pair(self):
        a = {"eth0": counters(1, 1)}
        b = {**a, "wlan0": counters(5, 5)}
        with patch.object(config, "NET_INTERFACES", ()), \
             patch.object(system.psutil, "net_io_counters", side_effect=[a, b, OSError(), b, b]), \
             patch.object(system.time, "monotonic", side_effect=[100.0, 102.0, 104.0, 106.0]):
            for _ in range(4):
                self.assertIsNone(system.read_net())
            self.assertEqual(system.read_net(), {"down": 0.0, "up": 0.0})

    def test_zero_elapsed_time_is_not_a_valid_rate(self):
        a = {"eth0": counters(1, 1)}
        b = {"eth0": counters(2, 2)}
        with patch.object(config, "NET_INTERFACES", ("eth0",)), \
             patch.object(system.psutil, "net_io_counters", side_effect=[a, b]), \
             patch.object(system.time, "monotonic", return_value=100.0):
            self.assertIsNone(system.read_net())
            self.assertIsNone(system.read_net())
