"""Pure, cross-platform logic for PcJr window-on-open placement rules."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence


@dataclass(frozen=True)
class MonitorInfo:
    device_name: str
    left: int
    top: int
    right: int
    bottom: int
    is_primary: bool = False
    is_internal: bool = False
    output_tech: str = "unknown"

    @property
    def width(self) -> int:
        return max(0, self.right - self.left)

    @property
    def height(self) -> int:
        return max(0, self.bottom - self.top)


def choose_monitor(
    monitors: Sequence[MonitorInfo],
    target_monitor: str = "internal",
    fallback: str = "primary",
) -> MonitorInfo | None:
    """Select desired monitor with Option A fallback to current primary monitor."""
    if not monitors:
        return None
    target = target_monitor.strip().lower()
    if target == "internal":
        for mon in monitors:
            if mon.is_internal:
                return mon
    elif target == "primary":
        for mon in monitors:
            if mon.is_primary:
                return mon
    else:
        for mon in monitors:
            if mon.device_name.lower() == target:
                return mon

    fb = fallback.strip().lower()
    if fb == "primary":
        for mon in monitors:
            if mon.is_primary:
                return mon
    return monitors[0]


def matches_rule(
    rule: dict[str, Any],
    process_name: str,
    window_class: str,
    title: str = "",
) -> bool:
    """Return True if a window matches a window-on-open rule."""
    if not rule.get("enabled", True):
        return False
    want_proc = str(rule.get("process") or "").strip().lower()
    want_class = str(rule.get("window_class") or "").strip().lower()
    want_title = str(rule.get("title_contains") or "").strip().lower()

    if not want_proc and not want_class and not want_title:
        return False
    if want_proc:
        got_proc = process_name.strip().lower()
        if got_proc != want_proc and got_proc != want_proc.removesuffix(".exe"):
            return False
    if want_class and window_class.strip().lower() != want_class:
        return False
    if want_title and want_title not in title.strip().lower():
        return False
    return True


def rect_contains_center(mon: MonitorInfo, left: int, top: int, right: int, bottom: int) -> bool:
    cx = (left + right) // 2
    cy = (top + bottom) // 2
    return mon.left <= cx < mon.right and mon.top <= cy < mon.bottom


class WindowTracker:
    """Tracks already-handled window handles so rules apply once on open."""

    def __init__(self) -> None:
        self._seen: set[int] = set()

    def should_apply(self, hwnd: int) -> bool:
        if hwnd in self._seen:
            return False
        self._seen.add(hwnd)
        return True

    def prune(self, alive_hwnds: set[int]) -> None:
        self._seen.intersection_update(alive_hwnds)

    def clear(self) -> None:
        self._seen.clear()
