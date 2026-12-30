from __future__ import annotations

import unittest

from helpers.windows.hotkeys.launcher import (
    MOD_ALT,
    MOD_CONTROL,
    MOD_NOREPEAT,
    build_task_xml,
    check_shortcut_entry,
    parse_hotkey,
    validate_elevation_target,
)


class TestHotkeys(unittest.TestCase):
    def test_parse_ctrl_alt_d(self) -> None:
        mods, vk = parse_hotkey("Ctrl+Alt+D")
        self.assertEqual(mods, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT)
        self.assertEqual(vk, ord("D"))

    def test_parse_invalid_hotkey(self) -> None:
        with self.assertRaises(ValueError):
            parse_hotkey("D")
        with self.assertRaises(ValueError):
            parse_hotkey("Hyper+D")

    def test_validate_elevation_target_blocks_user_writable(self) -> None:
        ok, _ = validate_elevation_target(r"C:\Program Files\Git\git-bash.exe")
        self.assertTrue(ok)
        ok_bad, _ = validate_elevation_target(r"C:\Users\tpric\Downloads\tool.exe")
        self.assertFalse(ok_bad)
        ok_script, _ = validate_elevation_target(r"C:\Program Files\Git\run.bat")
        self.assertFalse(ok_script)
        ok_trav, _ = validate_elevation_target(r"C:\Program Files\..\Temp\evil.exe")
        self.assertFalse(ok_trav)

    def test_build_task_xml_escapes_and_uses_highest_available(self) -> None:
        xml = build_task_xml(
            {
                "name": "Git Bash (Admin)",
                "target": r"C:\Program Files\Git\git-bash.exe",
                "arguments": "--cd-to-home",
                "working_dir": r"C:\develai\ScratchPatch",
                "notes": "Test <task> & launch",
            }
        )
        self.assertIn("<RunLevel>HighestAvailable</RunLevel>", xml)
        self.assertIn("&lt;task&gt; &amp; launch", xml)
        self.assertIn("<AllowStartOnDemand>true</AllowStartOnDemand>", xml)

    def test_check_shortcut_entry(self) -> None:
        res = check_shortcut_entry(
            {
                "id": "git-bash-admin",
                "hotkey": "Ctrl+Alt+D",
                "target": r"C:\Program Files\Git\git-bash.exe",
                "run_as_admin": True,
                "elevation_mode": "scheduled-task",
                "task_name": r"\PcJr\Launch-GitBash-Admin",
            }
        )
        self.assertTrue(res["valid"])


if __name__ == "__main__":
    unittest.main()
