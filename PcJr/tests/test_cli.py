from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from pcjr import cli

FIXTURES = Path(__file__).parent / "fixtures"


class TestCLI(unittest.TestCase):
    def _run(self, argv: list[str]) -> tuple[int, str]:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli.main(argv)
        return code, buf.getvalue()

    def test_end_to_end_inventory_diff_perf_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = ["--data-dir", tmp, "--host", "test-laptop"]

            code, out = self._run(base + ["--format", "json", "inventory", "--fixtures", str(FIXTURES)])
            self.assertEqual(code, 0)
            inv = json.loads(out)
            self.assertEqual(len(inv), 11)
            self.assertTrue(all(row["status"] == "ok" for row in inv))

            code, out = self._run(base + ["diff", "--only-issues", "--format", "fwv"])
            self.assertEqual(code, 0)
            self.assertIn("edge-pdf-external", out)
            self.assertIn("updates-misbehavior-watch", out)
            self.assertNotIn("chrome-pdf-external", out)

            code, out = self._run(base + ["--format", "fwv", "status"])
            self.assertEqual(code, 0)
            self.assertIn("test-laptop", out)

            code, out = self._run(base + ["--format", "json", "perf", "capture", "--fixtures", str(FIXTURES)])
            self.assertEqual(code, 0)
            cap = json.loads(out)
            self.assertTrue(cap[0]["pending_reboot"])

            code, out = self._run(base + ["--format", "json", "perf", "report"])
            self.assertEqual(code, 0)
            self.assertEqual(len(json.loads(out)), 1)

            code, out = self._run(base + ["--format", "tsv", "cleanup", "report", "--tier", "1"])
            self.assertEqual(code, 0)
            self.assertIn("user-temp", out)
            self.assertNotIn("win-installer", out)

            code, out = self._run(base + ["launch", "list", "--format", "json"])
            self.assertEqual(code, 0)
            launch_rows = json.loads(out)
            ids = {r["id"] for r in launch_rows}
            self.assertIn("git-bash-admin", ids)
            self.assertIn("explorer-laptop-maximized", ids)

            code, out = self._run(base + ["launch", "check", "--format", "json"])
            self.assertEqual(code, 0)
            checked = json.loads(out)
            self.assertTrue(all(r["valid"] for r in checked))


if __name__ == "__main__":
    unittest.main()
