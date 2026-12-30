"""Windows Win32 watcher for window-on-open monitor/maximize rules.

Uses QueryDisplayConfig to detect the built-in internal laptop display stably
(independent of \\\\.\\DISPLAYx renumbering) and falls back to the current
primary monitor (Option A) when the lid is closed or internal display is absent.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any

from helpers.windows.window_rules.rules import MonitorInfo, WindowTracker, choose_monitor, matches_rule
from pcjr.config import load_config

# DisplayConfig constants
QDC_ONLY_ACTIVE_PATHS = 0x00000002
DISPLAYCONFIG_DEVICE_INFO_GET_SOURCE_NAME = 1
DISPLAYCONFIG_DEVICE_INFO_GET_TARGET_NAME = 2

INTERNAL_OUTPUT_TECHS = {
    0x00000006: "LVDS",
    0x0000000B: "DisplayPortEmbedded",
    0x0000000D: "UDIEmbedded",
    0x80000000: "Internal",
}

SW_RESTORE = 9
SW_MAXIMIZE = 3
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
MONITORINFOF_PRIMARY = 1
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
EVENT_OBJECT_SHOW = 0x8002
EVENT_SYSTEM_FOREGROUND = 0x0003
WINEVENT_OUTOFCONTEXT = 0x0000
WINEVENT_SKIPOWNPROCESS = 0x0002
OBJID_WINDOW = 0
PM_REMOVE = 0x0001
WM_QUIT = 0x0012


def _setup_win32_types() -> None:
    if os.name != "nt":
        raise RuntimeError("window_rules watcher requires Windows")


def _detect_internal_display_names() -> dict[str, str]:
    """Return mapping of GDI device name (e.g. \\\\.\\DISPLAY1) -> output tech for internal displays."""
    if os.name != "nt":
        return {}

    class LUID(ctypes.Structure):
        _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]

    class RATIONAL(ctypes.Structure):
        _fields_ = [("Numerator", wintypes.UINT), ("Denominator", wintypes.UINT)]

    class PATH_SOURCE_INFO(ctypes.Structure):
        _fields_ = [
            ("adapterId", LUID),
            ("id", wintypes.UINT),
            ("modeInfoIdx", wintypes.UINT),
            ("statusFlags", wintypes.UINT),
        ]

    class PATH_TARGET_INFO(ctypes.Structure):
        _fields_ = [
            ("adapterId", LUID),
            ("id", wintypes.UINT),
            ("modeInfoIdx", wintypes.UINT),
            ("outputTechnology", wintypes.UINT),
            ("rotation", wintypes.UINT),
            ("scaling", wintypes.UINT),
            ("refreshRate", RATIONAL),
            ("scanLineOrdering", wintypes.UINT),
            ("targetAvailable", wintypes.BOOL),
            ("statusFlags", wintypes.UINT),
        ]

    class PATH_INFO(ctypes.Structure):
        _fields_ = [
            ("sourceInfo", PATH_SOURCE_INFO),
            ("targetInfo", PATH_TARGET_INFO),
            ("flags", wintypes.UINT),
        ]

    class DISPLAYCONFIG_DEVICE_INFO_HEADER(ctypes.Structure):
        _fields_ = [
            ("type", wintypes.UINT),
            ("size", wintypes.UINT),
            ("adapterId", LUID),
            ("id", wintypes.UINT),
        ]

    class SOURCE_DEVICE_NAME(ctypes.Structure):
        _fields_ = [
            ("header", DISPLAYCONFIG_DEVICE_INFO_HEADER),
            ("viewGdiDeviceName", wintypes.WCHAR * 32),
        ]

    user32 = ctypes.windll.user32
    path_count = wintypes.UINT(0)
    mode_count = wintypes.UINT(0)
    if user32.GetDisplayConfigBufferSizes(QDC_ONLY_ACTIVE_PATHS, ctypes.byref(path_count), ctypes.byref(mode_count)) != 0:
        return {}
    if path_count.value == 0:
        return {}

    paths = (PATH_INFO * path_count.value)()
    # MODE_INFO is 64 bytes per entry on x64 Windows
    modes = (ctypes.c_byte * (64 * max(1, mode_count.value)))()
    rc = user32.QueryDisplayConfig(
        QDC_ONLY_ACTIVE_PATHS,
        ctypes.byref(path_count),
        paths,
        ctypes.byref(mode_count),
        modes,
        None,
    )
    if rc != 0:
        return {}

    internal: dict[str, str] = {}
    for i in range(path_count.value):
        tech_code = int(paths[i].targetInfo.outputTechnology)
        if tech_code not in INTERNAL_OUTPUT_TECHS:
            continue
        src = SOURCE_DEVICE_NAME()
        src.header.type = DISPLAYCONFIG_DEVICE_INFO_GET_SOURCE_NAME
        src.header.size = ctypes.sizeof(SOURCE_DEVICE_NAME)
        src.header.adapterId = paths[i].sourceInfo.adapterId
        src.header.id = paths[i].sourceInfo.id
        if user32.DisplayConfigGetDeviceInfo(ctypes.byref(src)) == 0:
            internal[str(src.viewGdiDeviceName)] = INTERNAL_OUTPUT_TECHS[tech_code]
    return internal


def enumerate_monitors() -> list[MonitorInfo]:
    """Enumerate active Windows monitors with work area, primary, and internal flags."""
    _setup_win32_types()
    internal_map = _detect_internal_display_names()

    class RECT(ctypes.Structure):
        _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG), ("right", wintypes.LONG), ("bottom", wintypes.LONG)]

    class MONITORINFOEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("rcMonitor", RECT),
            ("rcWork", RECT),
            ("dwFlags", wintypes.DWORD),
            ("szDevice", wintypes.WCHAR * 32),
        ]

    monitors: list[MonitorInfo] = []
    MONITORENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(RECT), wintypes.LPARAM)

    def cb(hmon: int, hdc: int, lprect: object, lparam: int) -> bool:
        info = MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(MONITORINFOEXW)
        if ctypes.windll.user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            dev = str(info.szDevice)
            tech = internal_map.get(dev, "external")
            monitors.append(
                MonitorInfo(
                    device_name=dev,
                    left=int(info.rcWork.left),
                    top=int(info.rcWork.top),
                    right=int(info.rcWork.right),
                    bottom=int(info.rcWork.bottom),
                    is_primary=bool(info.dwFlags & MONITORINFOF_PRIMARY),
                    is_internal=(dev in internal_map),
                    output_tech=tech,
                )
            )
        return True

    ctypes.windll.user32.EnumDisplayMonitors(0, None, MONITORENUMPROC(cb), 0)
    return monitors


def _window_info(hwnd: int) -> tuple[str, str, str]:
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    cls_buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, cls_buf, 256)
    wclass = cls_buf.value

    title_buf = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, title_buf, 512)
    title = title_buf.value

    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    proc_name = ""
    if pid.value:
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if handle:
            try:
                path_buf = ctypes.create_unicode_buffer(1024)
                size = wintypes.DWORD(1024)
                if kernel32.QueryFullProcessImageNameW(handle, 0, path_buf, ctypes.byref(size)):
                    proc_name = Path(path_buf.value).name
            finally:
                kernel32.CloseHandle(handle)
    return proc_name, wclass, title


def apply_rule_to_window(hwnd: int, mon: MonitorInfo, state: str = "maximized", dry_run: bool = False) -> bool:
    if dry_run:
        return True
    user32 = ctypes.windll.user32
    # Restore first so SetWindowPos cleanly moves maximized windows to the target monitor
    if user32.IsZoomed(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    w = min(1000, max(400, mon.width - 80))
    h = min(700, max(300, mon.height - 80))
    user32.SetWindowPos(hwnd, 0, mon.left + 20, mon.top + 20, w, h, SWP_NOZORDER | SWP_NOACTIVATE)
    if state.lower() == "maximized":
        user32.ShowWindow(hwnd, SW_MAXIMIZE)
    return True


def _apply_rules_for_hwnd(
    hwnd: int,
    rules: list[dict[str, Any]],
    tracker: WindowTracker,
    dry_run: bool = False,
) -> dict[str, Any] | None:
    user32 = ctypes.windll.user32
    if not hwnd or not user32.IsWindowVisible(hwnd):
        return None
    proc_name, wclass, title = _window_info(hwnd)
    for rule in rules:
        if not matches_rule(rule, proc_name, wclass, title):
            continue
        if not tracker.should_apply(hwnd):
            return None
        monitors = enumerate_monitors()
        target = choose_monitor(
            monitors,
            target_monitor=str(rule.get("target_monitor", "internal")),
            fallback=str(rule.get("fallback", "primary")),
        )
        if target is None:
            return None
        apply_rule_to_window(hwnd, target, state=str(rule.get("state", "maximized")), dry_run=dry_run)
        return {
            "rule_id": rule.get("id", ""),
            "hwnd": hwnd,
            "process": proc_name,
            "window_class": wclass,
            "title": title,
            "monitor": target.device_name,
            "is_internal": target.is_internal,
            "is_primary": target.is_primary,
            "state": rule.get("state", "maximized"),
            "dry_run": dry_run,
        }
    return None


def scan_existing_windows(rules: list[dict[str, Any]], tracker: WindowTracker, dry_run: bool = False) -> list[dict[str, Any]]:
    _setup_win32_types()
    hits: list[dict[str, Any]] = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd: int, lparam: int) -> bool:
        hit = _apply_rules_for_hwnd(int(hwnd), rules, tracker, dry_run=dry_run)
        if hit:
            hits.append(hit)
        return True

    ctypes.windll.user32.EnumWindows(WNDENUMPROC(cb), 0)
    return hits


def run_watcher(
    rules: list[dict[str, Any]],
    stop_event: threading.Event | None = None,
    dry_run: bool = False,
) -> None:
    """Block and enforce window-on-open rules until interrupted or stop_event is set."""
    _setup_win32_types()
    tracker = WindowTracker()
    user32 = ctypes.windll.user32

    # Mark already-open windows as seen on startup? Apply only to newly opened windows after watcher starts.
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def seed_cb(hwnd: int, lparam: int) -> bool:
        if user32.IsWindowVisible(hwnd):
            proc_name, wclass, title = _window_info(int(hwnd))
            if any(matches_rule(r, proc_name, wclass, title) for r in rules):
                tracker.should_apply(int(hwnd))
        return True

    user32.EnumWindows(WNDENUMPROC(seed_cb), 0)

    WINEVENTPROC = ctypes.WINFUNCTYPE(
        None,
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.HWND,
        wintypes.LONG,
        wintypes.LONG,
        wintypes.DWORD,
        wintypes.DWORD,
    )

    def on_event(hook: int, event: int, hwnd: int, id_obj: int, id_child: int, thread_id: int, time_ms: int) -> None:
        if id_obj != OBJID_WINDOW or not hwnd:
            return
        hit = _apply_rules_for_hwnd(int(hwnd), rules, tracker, dry_run=dry_run)
        if hit:
            print(json.dumps(hit, ensure_ascii=False), flush=True)

    proc = WINEVENTPROC(on_event)
    flags = WINEVENT_OUTOFCONTEXT | WINEVENT_SKIPOWNPROCESS
    h1 = user32.SetWinEventHook(EVENT_OBJECT_SHOW, EVENT_OBJECT_SHOW, 0, proc, 0, 0, flags)
    h2 = user32.SetWinEventHook(EVENT_SYSTEM_FOREGROUND, EVENT_SYSTEM_FOREGROUND, 0, proc, 0, 0, flags)

    msg = wintypes.MSG()
    try:
        while True:
            if stop_event is not None and stop_event.is_set():
                break
            while user32.PeekMessageW(ctypes.byref(msg), 0, 0, 0, PM_REMOVE):
                if msg.message == WM_QUIT:
                    return
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
            time.sleep(0.05)
    finally:
        if h1:
            user32.UnhookWinEvent(h1)
        if h2:
            user32.UnhookWinEvent(h2)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PcJr window-on-open placement helper")
    parser.add_argument("--list-monitors", action="store_true", help="Print active monitors and internal-display detection")
    parser.add_argument("--once", action="store_true", help="Evaluate currently open windows once")
    parser.add_argument("--dry-run", action="store_true", help="Report matches without moving windows")
    args = parser.parse_args(argv)

    if args.list_monitors:
        mons = enumerate_monitors()
        print(json.dumps([m.__dict__ for m in mons], indent=2))
        return 0

    cfg = load_config(os_name="windows")
    rules = list(cfg.window_rules)
    if args.once:
        hits = scan_existing_windows(rules, WindowTracker(), dry_run=args.dry_run)
        print(json.dumps(hits, indent=2))
        return 0

    run_watcher(rules, dry_run=args.dry_run)
    return 0


if __name__ == "__main__":
    sys.exit(main())
