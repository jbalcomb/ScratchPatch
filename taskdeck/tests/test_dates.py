"""shared/dates.py, and a guard: no job may hand %-d (and the like) to the platform's strftime."""

import ast
from datetime import date, datetime
from pathlib import Path

import pytest

from taskdeck.shared import dates

SRC = Path(__file__).resolve().parents[1] / "src" / "taskdeck"


def test_unpadded_directives():
    when = datetime(2026, 5, 7, 9, 3, 4)
    assert dates.strftime(when, "%b %-d, %H:%M") == "May 7, 09:03"
    assert dates.strftime(when, "%-m/%-d/%Y") == "5/7/2026"
    assert dates.strftime(when, "%#m/%#d/%-y %-H:%-M:%-S") == "5/7/26 9:3:4"
    assert dates.strftime(datetime(2026, 5, 7, 0, 30), "%-I:%M %p") == "12:30 AM"
    assert dates.strftime(datetime(2026, 5, 7, 13, 30), "%-I:%M") == "1:30"
    assert dates.strftime(date(2026, 2, 1), "day %-j") == "day 32"


def test_everything_else_is_the_platforms():
    when = datetime(2026, 11, 21, 14, 2)
    assert dates.strftime(when, "%Y-%m-%d %H:%M") == when.strftime("%Y-%m-%d %H:%M")
    assert dates.strftime(when, "100%% on %-d %b") == "100% on 21 Nov"
    assert dates.strftime(when, "%%-d") == "%-d"  # a literal percent sign, then "-d"


def test_unsupported_directive():
    with pytest.raises(ValueError, match="Unsupported"):
        dates.strftime(date(2026, 5, 7), "%-B")


def _platform_only(text: str) -> bool:
    """A format with %-x or %#x that isn't a literal "%%-x"."""
    return any(m.group(0) != "%%" for m in dates._DIRECTIVE.finditer(text))


def test_no_job_hands_unpadded_directives_to_strftime():
    """They work on the phone and in CI (Linux) but raise "Invalid format string" on Windows, where TaskDeck
    Desktop runs the same jobs. Use shared.dates.strftime: a format string with them may only appear in a
    module that calls it, and never in an f-string's format spec ({d:%-d})."""
    found = []
    for path in sorted(SRC.rglob("*.py")):
        if path.name == "dates.py" and path.parent.name == "shared":
            continue
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        uses_helper = "dates.strftime(" in source
        specs = {id(node.format_spec) for node in ast.walk(tree)
                 if isinstance(node, ast.FormattedValue) and node.format_spec is not None}
        for node in ast.walk(tree):
            if isinstance(node, ast.JoinedStr) and id(node) in specs:
                text = "".join(v.value for v in node.values if isinstance(v, ast.Constant))
                if _platform_only(text):
                    found.append(f"{path.relative_to(SRC)}:{node.lineno}: f-string spec {text!r}")
            elif (isinstance(node, ast.Constant) and isinstance(node.value, str) and not uses_helper
                  and "strftime" in source and _platform_only(node.value)):
                found.append(f"{path.relative_to(SRC)}:{node.lineno}: {node.value!r}")
    assert not found, "Use taskdeck.shared.dates.strftime for these:\n" + "\n".join(found)
