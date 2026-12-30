"""Pure-stdlib Win32 system tray app for PcJr (no external GUI packages required)."""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import subprocess
import sys
import threading
from ctypes import wintypes
from typing import Any

from pcjr.config import default_data_dir, load_config
from pcjr.diff import evaluate_all
from pcjr.runner import WINDOWS_AREAS, run_probe
from pcjr.store import PcJrStore

# Win32 constants
WM_DESTROY = 0x0002
WM_COMMAND = 0x0111
WM_USER = 0x0400
WM_TRAYICON = WM_USER + 20
WM_RBUTTONUP = 0x0205
WM_LBUTTONDBLCLK = 0x0203

NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002
NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004

MF_STRING = 0x00000000
MF_GRAYED = 0x00000001
MF_SEPARATOR = 0x00000800
TPM_RETURNCMD = 0x0100
TPM_NONOTIFY = 0x0080
TPM_RIGHTBUTTON = 0x0002

IDI_INFORMATION = 32516
IDI_WARNING = 32515
IDI_ERROR = 32513

ID_STATUS_LINE = 1000
ID_RUN_INVENTORY = 1001
ID_SHOW_DIFF = 1002
ID_UPDATES_STATUS = 1003
ID_LIST_MONITORS = 1004
ID_TOGGLE_WATCHER = 1005
ID_OPEN_DATA_DIR = 1006
ID_EXIT = 1007


def compute_status_summary() -> dict[str, Any]:
    cfg = load_config(os_name="windows")
    store = PcJrStore(default_data_dir() / "pcjr.sqlite3")
    snaps = store.latest_snapshots(cfg.hostname)
    findings = evaluate_all(cfg, snaps)
    counts = {"ok": 0, "drift": 0, "warn": 0, "unknown": 0}
    for f in findings:
        if f.status in counts:
            counts[f.status] += 1
    pending = bool(snaps.get("updates", {}).get("pending_reboot"))
    if pending:
        level = "warn"
    elif counts["drift"] > 0:
        level = "warn"
    else:
        level = "ok"
    tip = f"PcJr: {counts['ok']} ok, {counts['drift']} drift, {counts['warn']} warn"
    if pending:
        tip += " [REBOOT]"
    return {
        "hostname": cfg.hostname,
        "level": level,
        "pending_reboot": pending,
        "tooltip": tip[:127],
        **counts,
    }


def _open_powershell_view(command: str) -> None:
    if os.name != "nt":
        return
    subprocess.Popen(
        ["powershell.exe", "-NoExit", "-NoProfile", "-Command", command],
        creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0),
    )


def run_tray() -> int:
    if os.name != "nt":
        raise RuntimeError("PcJr tray app requires Windows")

    user32 = ctypes.windll.user32
    shell32 = ctypes.windll.shell32
    kernel32 = ctypes.windll.kernel32

    WNDPROC = ctypes.WINFUNCTYPE(wintypes.LPARAM, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [
            ("style", wintypes.UINT),
            ("lpfnWndProc", WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
        ]

    class NOTIFYICONDATAW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("hWnd", wintypes.HWND),
            ("uID", wintypes.UINT),
            ("uFlags", wintypes.UINT),
            ("uCallbackMessage", wintypes.UINT),
            ("hIcon", wintypes.HICON),
            ("szTip", wintypes.WCHAR * 128),
        ]

    state: dict[str, Any] = {
        "summary": compute_status_summary(),
        "hwnd": 0,
        "watcher_stop": None,
        "watcher_thread": None,
    }

    def pick_icon(level: str) -> int:
        res_id = IDI_INFORMATION if level == "ok" else (IDI_WARNING if level == "warn" else IDI_ERROR)
        return user32.LoadIconW(0, res_id)

    def update_tray(nid_action: int = NIM_MODIFY) -> None:
        summary = state["summary"]
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = state["hwnd"]
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAYICON
        nid.hIcon = pick_icon(summary["level"])
        nid.szTip = summary["tooltip"]
        shell32.Shell_NotifyIconW(nid_action, ctypes.byref(nid))

    def refresh_inventory_bg() -> None:
        def job() -> None:
            cfg = load_config(os_name="windows")
            store = PcJrStore(default_data_dir() / "pcjr.sqlite3")
            for area in WINDOWS_AREAS:
                payload = run_probe(area)
                store.save_snapshot(area, cfg.hostname, str(payload.get("status", "unknown")), payload)
            state["summary"] = compute_status_summary()
            update_tray(NIM_MODIFY)

        threading.Thread(target=job, daemon=True).start()

    def toggle_watcher() -> None:
        thread = state.get("watcher_thread")
        if thread is not None and thread.is_alive():
            stop_ev: threading.Event = state["watcher_stop"]
            stop_ev.set()
            state["watcher_stop"] = None
            state["watcher_thread"] = None
            return
        from helpers.windows.window_rules.watcher import run_watcher

        cfg = load_config(os_name="windows")
        stop_ev = threading.Event()
        t = threading.Thread(target=run_watcher, args=(list(cfg.window_rules), stop_ev, False), daemon=True)
        t.start()
        state["watcher_stop"] = stop_ev
        state["watcher_thread"] = t

    def show_menu(hwnd: int) -> None:
        menu = user32.CreatePopupMenu()
        summary = state["summary"]
        user32.AppendMenuW(menu, MF_GRAYED | MF_STRING, ID_STATUS_LINE, summary["tooltip"])
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(menu, MF_STRING, ID_RUN_INVENTORY, "Run Inventory")
        user32.AppendMenuW(menu, MF_STRING, ID_SHOW_DIFF, "Show Diff (Issues)")
        user32.AppendMenuW(menu, MF_STRING, ID_UPDATES_STATUS, "Pending Updates Status")
        user32.AppendMenuW(menu, MF_STRING, ID_LIST_MONITORS, "Inspect Monitors")
        watcher_on = state.get("watcher_thread") is not None and state["watcher_thread"].is_alive()
        user32.AppendMenuW(menu, MF_STRING, ID_TOGGLE_WATCHER, "Stop Window Watcher" if watcher_on else "Start Window Watcher")
        user32.AppendMenuW(menu, MF_STRING, ID_OPEN_DATA_DIR, "Open Data Folder")
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(menu, MF_STRING, ID_EXIT, "Exit")

        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        user32.SetForegroundWindow(hwnd)
        cmd = user32.TrackPopupMenu(menu, TPM_RETURNCMD | TPM_NONOTIFY | TPM_RIGHTBUTTON, pt.x, pt.y, 0, hwnd, None)
        user32.DestroyMenu(menu)

        py = sys.executable
        if cmd == ID_RUN_INVENTORY:
            refresh_inventory_bg()
        elif cmd == ID_SHOW_DIFF:
            _open_powershell_view(f'& "{py}" -m pcjr diff --only-issues --format fwv')
        elif cmd == ID_UPDATES_STATUS:
            _open_powershell_view(f'& "{py}" -m pcjr updates status')
        elif cmd == ID_LIST_MONITORS:
            _open_powershell_view(f'& "{py}" -m helpers.windows.window_rules.watcher --list-monitors')
        elif cmd == ID_TOGGLE_WATCHER:
            toggle_watcher()
        elif cmd == ID_OPEN_DATA_DIR:
            data_dir = default_data_dir()
            data_dir.mkdir(parents=True, exist_ok=True)
            os.startfile(str(data_dir))  # type: ignore[attr-defined]
        elif cmd == ID_EXIT:
            user32.PostMessageW(hwnd, WM_DESTROY, 0, 0)

    def wnd_proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if msg == WM_TRAYICON:
            if lparam == WM_RBUTTONUP:
                show_menu(hwnd)
            elif lparam == WM_LBUTTONDBLCLK:
                py = sys.executable
                _open_powershell_view(f'& "{py}" -m pcjr status')
            return 0
        if msg == WM_DESTROY:
            if state.get("watcher_stop") is not None:
                state["watcher_stop"].set()
            nid = NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
            nid.hWnd = hwnd
            nid.uID = 1
            shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
            user32.PostQuitMessage(0)
            return 0
        return int(user32.DefWindowProcW(hwnd, msg, wparam, lparam))

    hinst = kernel32.GetModuleHandleW(None)
    cls_name = "PcJrTrayWindow"
    proc_cb = WNDPROC(wnd_proc)
    wc = WNDCLASSW()
    wc.lpfnWndProc = proc_cb
    wc.hInstance = hinst
    wc.lpszClassName = cls_name
    user32.RegisterClassW(ctypes.byref(wc))

    hwnd = user32.CreateWindowExW(0, cls_name, "PcJr Tray", 0, 0, 0, 0, 0, 0, 0, hinst, None)
    state["hwnd"] = hwnd
    update_tray(NIM_ADD)

    msg = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(msg), 0, 0, 0) > 0:
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PcJr Windows system tray companion")
    parser.add_argument("--check", action="store_true", help="Print tray tooltip/status summary and exit")
    args = parser.parse_args(argv)
    if args.check:
        print(json.dumps(compute_status_summary(), indent=2))
        return 0
    return run_tray()


if __name__ == "__main__":
    sys.exit(main())
