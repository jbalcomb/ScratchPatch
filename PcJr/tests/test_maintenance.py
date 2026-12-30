from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path

from pcjr.maintenance import (
    build_tier2_dism_cmd,
    build_winget_upgrade_cmd,
    execute_tier1_cleanup,
    plan_tier1_cleanup,
    run_tool_command,
)


class TestMaintenance(unittest.TestCase):
    def test_tier1_cleanup_respects_age_and_protects_installer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            temp_dir = root / "temp"
            installer_dir = root / "Windows" / "Installer"
            temp_dir.mkdir(parents=True)
            installer_dir.mkdir(parents=True)

            old_file = temp_dir / "old.tmp"
            new_file = temp_dir / "new.tmp"
            msi_file = installer_dir / "keep.msi"
            old_file.write_bytes(b"a" * 2048)
            new_file.write_bytes(b"b" * 1024)
            msi_file.write_bytes(b"c" * 4096)

            now = time.time()
            old_ts = now - (30 * 86400)
            os.utime(old_file, (old_ts, old_ts))
            os.utime(msi_file, (old_ts, old_ts))

            candidates = plan_tier1_cleanup(
                [("user-temp", temp_dir), ("win-installer", installer_dir)],
                max_age_days=14,
                now=now,
            )
            paths = [c["path"] for c in candidates]
            self.assertEqual(paths, [str(old_file)])

            dry = execute_tier1_cleanup(candidates, dry_run=True)
            self.assertEqual(dry["deleted"], 0)
            self.assertTrue(old_file.exists())

            done = execute_tier1_cleanup(candidates, dry_run=False)
            self.assertEqual(done["deleted"], 1)
            self.assertFalse(old_file.exists())
            self.assertTrue(new_file.exists())
            self.assertTrue(msi_file.exists())

    def test_tier2_and_winget_dry_run(self) -> None:
        dism_res = run_tool_command(build_tier2_dism_cmd(), dry_run=True)
        self.assertEqual(dism_res["mode"], "dry-run")
        self.assertIn("/StartComponentCleanup", dism_res["cmd"])

        wg_res = run_tool_command(build_winget_upgrade_cmd(), dry_run=True)
        self.assertEqual(wg_res["mode"], "dry-run")
        self.assertIn("winget upgrade --all", wg_res["cmd"])


if __name__ == "__main__":
    unittest.main()
