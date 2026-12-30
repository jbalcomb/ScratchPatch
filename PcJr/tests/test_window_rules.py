from __future__ import annotations

import unittest

from helpers.windows.window_rules.rules import MonitorInfo, WindowTracker, choose_monitor, matches_rule


class TestWindowRules(unittest.TestCase):
    def setUp(self) -> None:
        self.external_primary = MonitorInfo(
            device_name=r"\\.\DISPLAY2",
            left=0,
            top=0,
            right=2560,
            bottom=1440,
            is_primary=True,
            is_internal=False,
            output_tech="external",
        )
        self.internal_secondary = MonitorInfo(
            device_name=r"\\.\DISPLAY1",
            left=-1920,
            top=0,
            right=0,
            bottom=1080,
            is_primary=False,
            is_internal=True,
            output_tech="Internal",
        )

    def test_prefers_internal_over_primary(self) -> None:
        chosen = choose_monitor([self.external_primary, self.internal_secondary], "internal", "primary")
        self.assertIsNotNone(chosen)
        assert chosen is not None
        self.assertTrue(chosen.is_internal)
        self.assertEqual(chosen.device_name, r"\\.\DISPLAY1")

    def test_option_a_fallback_to_primary_when_lid_closed(self) -> None:
        chosen = choose_monitor([self.external_primary], "internal", "primary")
        self.assertIsNotNone(chosen)
        assert chosen is not None
        self.assertTrue(chosen.is_primary)
        self.assertEqual(chosen.device_name, r"\\.\DISPLAY2")

    def test_matches_explorer_rule(self) -> None:
        rule = {"enabled": True, "process": "explorer.exe", "window_class": "CabinetWClass"}
        self.assertTrue(matches_rule(rule, "explorer.exe", "CabinetWClass", "Downloads"))
        self.assertTrue(matches_rule(rule, "EXPLORER", "cabinetwclass", ""))
        self.assertFalse(matches_rule(rule, "chrome.exe", "Chrome_WidgetWin_1", "Google"))

    def test_tracker_applies_once_on_open(self) -> None:
        tracker = WindowTracker()
        self.assertTrue(tracker.should_apply(101))
        self.assertFalse(tracker.should_apply(101))
        tracker.prune({202})
        self.assertTrue(tracker.should_apply(101))


if __name__ == "__main__":
    unittest.main()
