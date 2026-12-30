from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from pcjr.config import load_config, load_tsv


class TestConfig(unittest.TestCase):
    def test_layered_ini_precedence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "os").mkdir(parents=True)
            (root / "roles").mkdir(parents=True)
            (root / "devices").mkdir(parents=True)

            (root / "global.ini").write_text("[alerts]\ncooldown_minutes = 60\n[general]\nenforcement_mode = report-only\n", encoding="utf-8")
            (root / "os" / "windows.ini").write_text("[alerts]\ncooldown_minutes = 120\n", encoding="utf-8")
            (root / "roles" / "laptop.ini").write_text("[display]\nfallback_mode = primary-maximized\n", encoding="utf-8")
            (root / "devices" / "mybox.ini").write_text("[device]\nrole = laptop\n[alerts]\ncooldown_minutes = 15\n", encoding="utf-8")

            cfg = load_config(config_dir=root, os_name="windows", hostname="MyBox")
            self.assertEqual(cfg.role, "laptop")
            self.assertEqual(cfg.get_int("alerts", "cooldown_minutes"), 15)
            self.assertEqual(cfg.get("general", "enforcement_mode"), "report-only")
            self.assertEqual(cfg.get("display", "fallback_mode"), "primary-maximized")

    def test_loads_repo_tsv_and_policies(self) -> None:
        cfg = load_config(os_name="windows", hostname="test-host")
        self.assertGreaterEqual(len(cfg.policies), 1)
        self.assertGreaterEqual(len(cfg.services), 1)
        self.assertGreaterEqual(len(cfg.updaters), 1)
        self.assertGreaterEqual(len(cfg.sync_apps), 1)
        self.assertEqual(cfg.get("general", "enforcement_mode"), "report-only")
        self.assertEqual(cfg.get("general", "maintenance_cadence"), "manual")

    def test_load_tsv_missing_file(self) -> None:
        self.assertEqual(load_tsv(Path("does_not_exist.tsv")), [])


if __name__ == "__main__":
    unittest.main()
