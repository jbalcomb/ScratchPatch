"""Windows hotkey daemon launching allowlisted elevated Scheduled Tasks or normal apps."""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import subprocess
import sys
import tempfile
from ctypes import wintypes
from pathlib import Path
from typing import Any

from helpers.windows.hotkeys.launcher import (
    build_schtasks_register_cmd,
    build_task_xml,
    check_shortcut_entry,
    parse_hotkey,
)
from pcjr.config import load_config

WM_HOTKEY = 0x0312
SW_SHOWNORMAL = 1


def _task_exists(task_name: str) -> bool:
    if os.name != "nt" or not task_name:
        return False
    proc = subprocess.run(
        ["schtasks", "/query", "/tn", task_name],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    return proc.returncode == 0


def launch_shortcut(shortcut: dict[str, Any], allow_uac_fallback: bool = True) -> tuple[bool, str]:
    target = str(shortcut.get("target") or "")
    args = str(shortcut.get("arguments") or "")
    workdir = str(shortcut.get("working_dir") or "") or None
    run_admin = bool(shortcut.get("run_as_admin", False))
    elev_mode = str(shortcut.get("elevation_mode", "uac")).lower()
    task_name = str(shortcut.get("task_name") or "")

    if run_admin and elev_mode == "scheduled-task" and task_name and _task_exists(task_name):
        proc = subprocess.run(
            ["schtasks", "/run", "/tn", task_name],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if proc.returncode == 0:
            return True, f"launched task {task_name}"
        if not allow_uac_fallback:
            return False, (proc.stderr or proc.stdout).strip()

    if run_admin and allow_uac_fallback and os.name == "nt":
        rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", target, args, workdir, SW_SHOWNORMAL)
        return (rc > 32), f"ShellExecuteW(runas) rc={rc}"

    try:
        subprocess.Popen([target] + ([args] if args else []), cwd=workdir)
        return True, "launched normally"
    except OSError as exc:
        return False, str(exc)


def install_tasks(shortcuts: list[dict[str, Any]], dry_run: bool = True) -> list[dict[str, Any]]:
    results = []
    for sc in shortcuts:
        if not sc.get("enabled", True) or not sc.get("run_as_admin") or str(sc.get("elevation_mode", "")).lower() != "scheduled-task":
            continue
        task_name = str(sc.get("task_name") or "")
        xml = build_task_xml(sc)
        if dry_run:
            results.append({"id": sc.get("id", ""), "task_name": task_name, "action": "dry-run", "cmd": build_schtasks_register_cmd(task_name, "<temp.xml>")})
            continue
        with tempfile.NamedTemporaryFile("w", suffix=".xml", encoding="utf-16", delete=False) as tf:
            tf.write(xml)
            xml_path = tf.name
        try:
            cmd = build_schtasks_register_cmd(task_name, xml_path)
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15, check=False)
            results.append(
                {
                    "id": sc.get("id", ""),
                    "task_name": task_name,
                    "action": "installed" if proc.returncode == 0 else "error",
                    "error": (proc.stderr or proc.stdout).strip() if proc.returncode != 0 else "",
                }
            )
        finally:
            Path(xml_path).unlink(missing_ok=True)
    return results


def run_daemon(shortcuts: list[dict[str, Any]]) -> int:
    if os.name != "nt":
        raise RuntimeError("hotkey daemon requires Windows")
    user32 = ctypes.windll.user32
    id_map: dict[int, dict[str, Any]] = {}
    registered: list[int] = []
    next_id = 1
    for sc in shortcuts:
        if not sc.get("enabled", True) or not sc.get("hotkey"):
            continue
        mods, vk = parse_hotkey(str(sc["hotkey"]))
        if user32.RegisterHotKey(None, next_id, mods, vk):
            id_map[next_id] = sc
            registered.append(next_id)
            print(f"Registered {sc['hotkey']} -> {sc.get('id')}", flush=True)
        else:
            print(f"WARNING: failed to register {sc['hotkey']} -> {sc.get('id')} (conflict?)", file=sys.stderr, flush=True)
        next_id += 1

    if not registered:
        print("No hotkeys registered; exiting.", file=sys.stderr)
        return 1

    msg = wintypes.MSG()
    try:
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_HOTKEY and msg.wParam in id_map:
                sc = id_map[msg.wParam]
                ok, info = launch_shortcut(sc)
                print(json.dumps({"hotkey": sc.get("hotkey"), "id": sc.get("id"), "ok": ok, "info": info}), flush=True)
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
    except KeyboardInterrupt:
        pass
    finally:
        for hid in registered:
            user32.UnregisterHotKey(None, hid)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PcJr hotkey daemon & elevated scheduled-task launcher")
    parser.add_argument("--check", action="store_true", help="Validate shortcut rules and task security")
    parser.add_argument("--install-tasks", action="store_true", help="Register elevated Scheduled Tasks (requires Admin)")
    parser.add_argument("--yes", action="store_true", help="Actually install tasks (default is dry-run)")
    parser.add_argument("--run", action="store_true", help="Run global hotkey daemon")
    args = parser.parse_args(argv)

    cfg = load_config(os_name="windows")
    shortcuts = list(cfg.shortcuts)

    if args.install_tasks:
        res = install_tasks(shortcuts, dry_run=not args.yes)
        print(json.dumps(res, indent=2))
        return 0

    if args.run:
        return run_daemon(shortcuts)

    report = []
    for sc in shortcuts:
        entry = check_shortcut_entry(sc)
        if entry["task_name"] and os.name == "nt":
            entry["task_registered"] = _task_exists(entry["task_name"])
        report.append(entry)
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
