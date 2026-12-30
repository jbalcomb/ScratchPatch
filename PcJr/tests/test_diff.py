from __future__ import annotations

import json
import unittest
from pathlib import Path

from pcjr.config import load_config
from pcjr.diff import evaluate_all

FIXTURES = Path(__file__).parent / "fixtures"


def _load_fixtures() -> dict[str, dict]:
    out = {}
    for p in FIXTURES.glob("*.json"):
        out[p.stem] = json.loads(p.read_text(encoding="utf-8"))
    return out


class TestDiff(unittest.TestCase):
    def test_evaluates_windows_home_fixtures(self) -> None:
        cfg = load_config(os_name="windows", hostname="laptop-home")
        snaps = _load_fixtures()
        findings = {f.id: f for f in evaluate_all(cfg, snaps)}

        # Home-unsupported policy is reported honestly as unsupported
        self.assertEqual(findings["win-update-no-auto-reboot"].status, "unsupported")
        self.assertEqual(findings["chrome-pdf-external"].status, "ok")
        self.assertEqual(findings["edge-pdf-external"].status, "drift")
        self.assertEqual(findings["svc-gupdate"].status, "drift")
        self.assertEqual(findings["defender-realtime"].status, "ok")
        self.assertEqual(findings["defender-cpu-cap"].status, "drift")
        self.assertEqual(findings["firewall-public"].status, "drift")
        self.assertEqual(findings["updates-pending-reboot"].status, "warn")
        # Pending reboot + TiWorker in top processes triggers misbehavior watch
        self.assertEqual(findings["updates-misbehavior-watch"].status, "warn")
        self.assertEqual(findings["browser-pdf-extensions"].status, "drift")
        self.assertEqual(findings["sync-onedrive"].status, "drift")
        self.assertEqual(findings["storage-user-temp"].status, "warn")
        self.assertEqual(findings["storage-win-installer"].status, "ok")


if __name__ == "__main__":
    unittest.main()
