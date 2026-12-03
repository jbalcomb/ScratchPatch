"""Date formatting that comes out the same on every platform the jobs run on.

``strftime`` is the platform's C library: ``%-d`` (a day without its leading zero) works on Android and
Linux but raises "Invalid format string" on Windows, where TaskDeck Desktop runs the same jobs. Jobs that
want ``%-d`` and the like call ``dates.strftime(when, fmt)`` instead of ``when.strftime(fmt)``.

This only makes a format portable. Which format a job shows is the job's choice.
"""

from __future__ import annotations

import re
from datetime import date

# The directives with a "no leading zero" form: %-d is the day of the month without a leading zero, etc.
_UNPADDED = {
    "d": lambda t: t.day,
    "m": lambda t: t.month,
    "y": lambda t: t.year % 100,
    "j": lambda t: t.timetuple().tm_yday,
    "H": lambda t: getattr(t, "hour", 0),
    "I": lambda t: getattr(t, "hour", 0) % 12 or 12,
    "M": lambda t: getattr(t, "minute", 0),
    "S": lambda t: getattr(t, "second", 0),
}
_DIRECTIVE = re.compile(r"%%|%[-#](.)")


def strftime(when: date, fmt: str) -> str:
    """``when.strftime(fmt)``, with ``%-d``, ``%-m``, ``%-y``, ``%-j``, ``%-H``, ``%-I``, ``%-M`` and ``%-S``
    (also written ``%#d`` and so on, Windows' spelling) supported everywhere."""

    def unpadded(m: re.Match) -> str:
        if m.group(0) == "%%":
            return "%%"
        value = _UNPADDED.get(m.group(1))
        if value is None:
            raise ValueError(f"Unsupported directive {m.group(0)!r} in {fmt!r}")
        return str(value(when))

    return when.strftime(_DIRECTIVE.sub(unpadded, fmt))
