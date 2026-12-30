from __future__ import annotations

import json
import unittest

from pcjr.formats import format_rows


class TestFormats(unittest.TestCase):
    def setUp(self) -> None:
        self.rows = [
            {"id": "a", "status": "ok", "detail": "fine"},
            {"id": "b-item", "status": "drift", "detail": "has\ttab\nand line"},
        ]
        self.cols = ["id", "status", "detail"]

    def test_tsv(self) -> None:
        out = format_rows(self.rows, self.cols, "tsv")
        lines = out.splitlines()
        self.assertEqual(lines[0], "id\tstatus\tdetail")
        self.assertEqual(len(lines[2].split("\t")), 3)
        self.assertNotIn("\n", lines[2])

    def test_fwv(self) -> None:
        out = format_rows(self.rows, self.cols, "fwv")
        lines = out.splitlines()
        self.assertEqual(len(lines), 3)
        self.assertTrue(lines[0].startswith("id"))
        # Columns align at same offset
        self.assertEqual(lines[0].index("status"), lines[1].index("ok"))
        self.assertEqual(lines[0].index("status"), lines[2].index("drift"))

    def test_json(self) -> None:
        out = format_rows(self.rows, self.cols, "json")
        parsed = json.loads(out)
        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[0]["id"], "a")

    def test_table_and_invalid(self) -> None:
        out = format_rows(self.rows, self.cols, "table")
        self.assertIn("ID", out)
        self.assertIn("---", out)
        with self.assertRaises(ValueError):
            format_rows(self.rows, self.cols, "csv")


if __name__ == "__main__":
    unittest.main()
