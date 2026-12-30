"""Pure logic & security checks for PcJr hotkeys and elevated Scheduled Tasks."""

from __future__ import annotations

import os
import re
from pathlib import PureWindowsPath
from typing import Any
from xml.sax.saxutils import escape

# Win32 RegisterHotKey modifier flags
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

_SPECIAL_VKS = {
    "SPACE": 0x20,
    "ENTER": 0x0D,
    "TAB": 0x09,
    "ESC": 0x1B,
    "ESCAPE": 0x1B,
    "BACKSPACE": 0x08,
    "DELETE": 0x2E,
    "INSERT": 0x2D,
    "HOME": 0x24,
    "END": 0x23,
    "PGUP": 0x21,
    "PGDN": 0x22,
}

# Prefixes that are normally protected by Admin/TrustedInstaller ACLs on Windows.
PROTECTED_PREFIXES = (
    r"c:\program files\\",
    r"c:\program files (x86)\\",
    r"c:\windows\system32\\",
    r"c:\windows\syswow64\\",
)


def parse_hotkey(hotkey: str) -> tuple[int, int]:
    """Parse strings like 'Ctrl+Alt+D' into (win32_modifiers, virtual_key_code)."""
    raw = hotkey.strip()
    if not raw:
        raise ValueError("Empty hotkey")
    parts = [p.strip().upper() for p in raw.split("+") if p.strip()]
    if len(parts) < 2:
        raise ValueError(f"Hotkey must include at least one modifier and one key: {hotkey!r}")

    mods = 0
    key_token = parts[-1]
    for token in parts[:-1]:
        if token in {"CTRL", "CONTROL"}:
            mods |= MOD_CONTROL
        elif token == "ALT":
            mods |= MOD_ALT
        elif token == "SHIFT":
            mods |= MOD_SHIFT
        elif token in {"WIN", "SUPER"}:
            mods |= MOD_WIN
        else:
            raise ValueError(f"Unknown modifier {token!r} in hotkey {hotkey!r}")

    if mods == 0:
        raise ValueError(f"Hotkey missing modifier: {hotkey!r}")

    if len(key_token) == 1 and ("A" <= key_token <= "Z" or "0" <= key_token <= "9"):
        vk = ord(key_token)
    elif re.fullmatch(r"F([1-9]|1[0-9]|2[0-4])", key_token):
        vk = 0x70 + int(key_token[1:]) - 1
    elif key_token in _SPECIAL_VKS:
        vk = _SPECIAL_VKS[key_token]
    else:
        raise ValueError(f"Unsupported key token {key_token!r} in hotkey {hotkey!r}")

    return mods | MOD_NOREPEAT, vk


def validate_elevation_target(target_path: str) -> tuple[bool, str]:
    """Verify target executable sits under an admin-protected directory.

    Using a no-UAC elevated Scheduled Task on a user-writable target allows
    privilege escalation if the file is swapped or tampered with.
    """
    raw = target_path.strip()
    if not raw:
        return False, "empty target path"
    if ".." in PureWindowsPath(raw).parts:
        return False, "path traversal not allowed"
    normalized = os.path.normpath(raw).replace("/", "\\").lower()
    if not normalized.endswith(".exe"):
        return False, "elevated scheduled-task target must be an .exe binary"
    if any(normalized.startswith(prefix.replace("\\\\", "\\")) for prefix in PROTECTED_PREFIXES):
        return True, "admin-protected directory"
    return False, "target is not in an admin-protected directory (Program Files / System32)"


def build_task_xml(shortcut: dict[str, Any]) -> str:
    """Build a Windows Task Scheduler XML definition for on-demand elevated launch."""
    target = str(shortcut.get("target") or "")
    ok, reason = validate_elevation_target(target)
    if not ok:
        raise ValueError(f"Refusing to build elevated task for {target!r}: {reason}")

    args = str(shortcut.get("arguments") or "")
    workdir = str(shortcut.get("working_dir") or "")
    desc = str(shortcut.get("notes") or shortcut.get("name") or "PcJr elevated shortcut")

    args_xml = f"\n      <Arguments>{escape(args)}</Arguments>" if args else ""
    dir_xml = f"\n      <WorkingDirectory>{escape(workdir)}</WorkingDirectory>" if workdir else ""

    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>{escape(desc)}</Description>
  </RegistrationInfo>
  <Triggers />
  <Principals>
    <Principal id="Author">
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>HighestAvailable</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>Parallel</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>false</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(target)}</Command>{args_xml}{dir_xml}
    </Exec>
  </Actions>
</Task>
"""


def check_shortcut_entry(shortcut: dict[str, Any]) -> dict[str, Any]:
    sid = str(shortcut.get("id", ""))
    hotkey = str(shortcut.get("hotkey", ""))
    target = str(shortcut.get("target", ""))
    elev_mode = str(shortcut.get("elevation_mode", "uac")).lower()
    run_admin = bool(shortcut.get("run_as_admin", False))

    issues: list[str] = []
    if hotkey:
        try:
            parse_hotkey(hotkey)
        except ValueError as exc:
            issues.append(str(exc))

    target_exists = os.path.isfile(target) if (os.name == "nt" and target) else None
    if run_admin and elev_mode == "scheduled-task":
        safe, reason = validate_elevation_target(target)
        if not safe:
            issues.append(reason)
        if not shortcut.get("task_name"):
            issues.append("missing task_name")

    return {
        "id": sid,
        "hotkey": hotkey,
        "target": target,
        "target_exists": target_exists,
        "elevation_mode": elev_mode if run_admin else "normal",
        "task_name": str(shortcut.get("task_name", "")),
        "valid": len(issues) == 0,
        "issues": "; ".join(issues),
    }


def build_schtasks_register_cmd(task_name: str, xml_path: str) -> list[str]:
    return ["schtasks", "/create", "/tn", task_name, "/xml", xml_path, "/f"]
