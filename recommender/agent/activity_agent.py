#!/usr/bin/env python3
"""Activity agent: tells the recommender whether someone is using this machine.

One file, Python 3.8+, standard library only. Copy it to each machine (Windows, Linux, macOS)
and start it at login (see recommender/README.md, "Activity agent"). Once a minute it sends

    POST <url>/api/activity  {"machine": "htpc", "active": true, "idle_s": 12}

where idle_s is the seconds since the last keyboard or mouse input (on Linux, also typing in
an SSH or terminal session). Active = input in the last 5 minutes. With --report-app it
also sends the name of the program in front (e.g. "Code.exe", "kodi.exe"); off by default.
Nothing else leaves the machine.

Settings: command line, or ~/.config/recommender/agent.json:

    {"url": "https://imustai.tailc54221.ts.net:8448", "token": "...", "machine": "htpc"}

    python activity_agent.py                 run (Ctrl+C to stop)
    python activity_agent.py --once -v       one report, printed: a quick test
"""

import argparse
import json
import logging
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

CONFIG = Path.home() / ".config" / "recommender" / "agent.json"
log = logging.getLogger("activity_agent")


# --- idle time, per platform -------------------------------------------------------------

def idle_seconds():
    """Seconds since the last input, or None if this platform gives no way to tell."""
    system = platform.system()
    if system == "Windows":
        return _idle_windows()
    if system == "Darwin":
        return _idle_macos()
    return _idle_linux()


def _idle_windows():
    import ctypes
    from ctypes import wintypes

    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

    info = LASTINPUTINFO()
    info.cbSize = ctypes.sizeof(info)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
        return None
    # GetTickCount wraps every 49.7 days, like dwTime; compare in 32 bits.
    now = ctypes.windll.kernel32.GetTickCount() & 0xFFFFFFFF
    return ((now - info.dwTime) & 0xFFFFFFFF) / 1000


def _idle_macos():
    out = _run(["ioreg", "-c", "IOHIDSystem"])
    match = re.search(r'"HIDIdleTime" = (\d+)', out or "")
    return int(match.group(1)) / 1e9 if match else None


def _idle_linux():
    """The smallest idle time any source reports: the desktop, or typing in a terminal/SSH session."""
    found = []
    if os.environ.get("DISPLAY") and shutil.which("xprintidle"):
        out = _run(["xprintidle"])
        if out and out.strip().isdigit():
            found.append(int(out) / 1000)
    if not found and shutil.which("gdbus"):  # GNOME on Wayland or X11
        out = _run(["gdbus", "call", "--session", "--dest", "org.gnome.Mutter.IdleMonitor",
                    "--object-path", "/org/gnome/Mutter/IdleMonitor/Core",
                    "--method", "org.gnome.Mutter.IdleMonitor.GetIdletime"])
        match = re.search(r"uint64 (\d+)", out or "")
        if match:
            found.append(int(match.group(1)) / 1000)
    if not found and shutil.which("loginctl"):  # KDE and others that set IdleHint
        session = _graphical_session()
        if session:
            out = _run(["loginctl", "show-session", session, "-p", "IdleHint", "-p", "IdleSinceHint"]) or ""
            hint = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
            if hint.get("IdleHint") == "no":
                found.append(0)
            elif hint.get("IdleSinceHint", "0") not in ("", "0"):
                found.append(max(0, time.time() - int(hint["IdleSinceHint"]) / 1e6))
    tty = _tty_idle()
    if tty is not None:
        found.append(tty)
    return min(found) if found else None


def _graphical_session():
    out = _run(["loginctl", "list-sessions", "--no-legend"]) or ""
    user = os.environ.get("USER") or ""
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[2] == user:
            kind = _run(["loginctl", "show-session", parts[0], "-p", "Type", "--value"]) or ""
            if kind.strip() in ("x11", "wayland"):
                return parts[0]
    return None


def _tty_idle():
    """Typing in a terminal or SSH session updates its /dev/pts device's access time."""
    uid = os.getuid()
    ages = []
    for dev in Path("/dev/pts").glob("[0-9]*"):
        try:
            st = dev.stat()
        except OSError:
            continue
        if st.st_uid == uid:
            ages.append(time.time() - max(st.st_atime, st.st_mtime))
    return max(0, min(ages)) if ages else None


def front_app():
    """Name of the program in front, or None."""
    system = platform.system()
    try:
        if system == "Windows":
            import ctypes
            from ctypes import wintypes
            user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), ctypes.byref(pid))
            handle = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return None
            try:
                buf = ctypes.create_unicode_buffer(512)
                size = wintypes.DWORD(512)
                if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                    return Path(buf.value).name
            finally:
                kernel32.CloseHandle(handle)
        elif system == "Darwin":
            out = _run(["osascript", "-e", 'tell application "System Events" to get name of first process '
                                           'whose frontmost is true'])
            return (out or "").strip() or None
        elif os.environ.get("DISPLAY") and shutil.which("xdotool"):
            pid = (_run(["xdotool", "getactivewindow", "getwindowpid"]) or "").strip()
            if pid.isdigit():
                return Path(f"/proc/{pid}/comm").read_text().strip()
    except Exception:  # never let this stop the heartbeat
        return None
    return None


def _run(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return None


# --- reporting ---------------------------------------------------------------------------

def report(url, token, machine, idle_after, with_app):
    idle = idle_seconds()
    body = {"machine": machine,
            "active": idle is not None and idle < idle_after,
            "idle_s": round(idle) if idle is not None else None}
    if idle is None:
        body["state"] = "idle"
        body["note"] = "idle time unknown on this machine"
    if with_app and body["active"]:
        body["app"] = front_app()
    request = urllib.request.Request(url.rstrip("/") + "/api/activity", data=json.dumps(body).encode(),
                                     method="POST", headers={"Content-Type": "application/json",
                                                             "Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(request, timeout=15) as response:
        response.read()
    return body


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--url", help="the recommender's address")
    parser.add_argument("--token", help="RECOMMENDER_TOKEN (better: put it in the config file)")
    parser.add_argument("--machine", help="this machine's name in the data (default: its host name)")
    parser.add_argument("--interval", type=int, default=60, help="seconds between reports (default 60)")
    parser.add_argument("--idle-after", type=int, default=300, help="idle after this many seconds (default 300)")
    parser.add_argument("--report-app", action="store_true", help="also send the name of the program in front")
    parser.add_argument("--config", default=str(CONFIG))
    parser.add_argument("--once", action="store_true", help="send one report and print it")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose or args.once else logging.WARNING,
                        format="%(asctime)s %(levelname)s %(message)s")

    config = {}
    if Path(args.config).exists():
        config = json.loads(Path(args.config).read_text())
    url = args.url or config.get("url")
    token = args.token or config.get("token") or os.environ.get("RECOMMENDER_TOKEN")
    machine = args.machine or config.get("machine") or socket.gethostname().split(".")[0].lower()
    with_app = args.report_app or bool(config.get("report_app"))
    if not url or not token:
        parser.error(f"need the url and token (in {args.config}, or --url and --token)")

    failures = 0
    while True:
        try:
            body = report(url, token, machine, args.idle_after, with_app)
            log.info("sent %s", json.dumps(body))
            failures = 0
        except (urllib.error.URLError, OSError) as error:
            failures += 1
            # Away from home without Tailscale, or the workstation is down: say so once in a while.
            (log.warning if failures in (1, 10) or failures % 60 == 0 else log.info)("can't reach %s: %s", url, error)
            if args.once:
                return 1
        if args.once:
            return 0
        time.sleep(args.interval)


if __name__ == "__main__":
    sys.exit(main())
