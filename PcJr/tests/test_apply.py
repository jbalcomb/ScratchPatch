from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from pcjr.apply import execute_actions, execute_rollback, plan_actions
from pcjr.config import load_config
from pcjr.store import PcJrStore

FIXTURES = Path(__file__).parent / "fixtures"


def _load_fixtures() -> dict[str, dict]:
    return {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in FIXTURES.glob("*.json")}


class TestApplyAndRollback(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = PcJrStore(Path(self._tmp.name) / "pcjr.sqlite3")
        self.cfg = load_config(os_name="windows", hostname="laptop-home")
        self.snaps = _load_fixtures()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_risk_gating_low_vs_medium(self) -> None:
        low_ids = {a.rule_id for a in plan_actions(self.cfg, self.snaps, max_risk="low")}
        med_ids = {a.rule_id for a in plan_actions(self.cfg, self.snaps, max_risk="medium")}
        self.assertIn("edge-pdf-external", low_ids)
        self.assertNotIn("svc-gupdate", low_ids)
        self.assertNotIn("defender-scan-cpu-cap", low_ids)
        self.assertIn("svc-gupdate", med_ids)
        self.assertIn("defender-scan-cpu-cap", med_ids)
        # Unsupported on Windows Home must never be planned
        self.assertNotIn("win-update-no-auto-reboot", med_ids)

    def test_dry_run_records_no_batch(self) -> None:
        actions = plan_actions(self.cfg, self.snaps, max_risk="low")
        called = 0

        def fake_apply(kind, target, new_state):
            nonlocal called
            called += 1
            return True, {"exists": False, "value": None}, ""

        batch_id, rows = execute_actions(self.cfg, actions, self.store, max_risk="low", dry_run=True, apply_fn=fake_apply)
        self.assertIsNone(batch_id)
        self.assertEqual(called, 0)
        self.assertTrue(all(r["result"] == "dry-run" for r in rows))
        self.assertEqual(self.store.list_change_batches(self.cfg.hostname), [])

    def test_apply_partial_failure_and_rollback(self) -> None:
        actions = plan_actions(self.cfg, self.snaps, max_risk="medium")
        state: dict[str, object] = {}

        def fake_apply(kind, target, new_state):
            key = f"{kind}:{target.get('name')}"
            if key == "service:gupdate":
                return False, {"start_type": "Automatic"}, "Access denied"
            old = state.get(key, {"exists": False, "value": None, "type": "DWORD"})
            state[key] = dict(new_state)
            return True, old, ""

        batch_id, rows = execute_actions(self.cfg, actions, self.store, max_risk="medium", dry_run=False, apply_fn=fake_apply)
        self.assertIsNotNone(batch_id)
        assert batch_id is not None
        self.assertTrue(any(r["result"] == "failed" for r in rows))
        self.assertTrue(any(r["result"] == "applied" for r in rows))

        # Roll back only applied entries
        rb_preview = execute_rollback(self.store, batch_id, dry_run=True, apply_fn=fake_apply)
        self.assertTrue(all(r["result"] == "dry-run" for r in rb_preview))
        self.assertFalse(any(r["rule_id"] == "svc-gupdate" for r in rb_preview))

        rb_done = execute_rollback(self.store, batch_id, dry_run=False, apply_fn=fake_apply)
        self.assertTrue(all(r["result"] == "reverted" for r in rb_done))
        batches = self.store.list_change_batches(self.cfg.hostname)
        self.assertIsNotNone(batches[0]["rolled_back_at"])


if __name__ == "__main__":
    unittest.main()
