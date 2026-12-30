"""Probe runner: executes Windows PowerShell 5.1 read-only probes or loads fixtures."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from pcjr.config import default_repo_root, detect_os_name
from pcjr.probes.linux.probes import LINUX_AREAS, run_linux_probe
from pcjr.store import utc_now_iso

WINDOWS_AREAS = (
    "startup",
    "services",
    "policies",
    "security",
    "updates",
    "updaters",
    "browsers",
    "sync",
    "storage",
    "perf",
    "shortcuts",
)


def _find_powershell() -> str | None:
    if os.name == "nt":
        found = shutil.which("powershell.exe") or shutil.which("powershell")
        if found:
            return found
        fallback = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        if fallback.is_file():
            return str(fallback)
    return shutil.which("pwsh")


def _extract_json(stdout: str) -> dict[str, Any]:
    text = stdout.strip().lstrip("\ufeff")
    if not text:
        raise ValueError("probe emitted empty stdout")
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError(f"probe emitted {type(data).__name__}, expected JSON object")
    return data


def areas_for_os(os_name: str | None = None) -> tuple[str, ...]:
    target = (os_name or detect_os_name()).lower()
    if target == "linux":
        return LINUX_AREAS
    return WINDOWS_AREAS


def run_probe(
    area: str,
    repo_root: Path | None = None,
    fixture_dir: Path | None = None,
    timeout_seconds: int = 30,
    os_name: str | None = None,
    policies_spec: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    target_os = (os_name or detect_os_name()).lower()
    if fixture_dir is None and target_os == "linux":
        return run_linux_probe(area, policies_spec=policies_spec)

    if area not in WINDOWS_AREAS:
        return {"area": area, "captured_at": utc_now_iso(), "status": "error", "error": f"Unknown area: {area}"}

    if fixture_dir is not None:
        fixture_path = fixture_dir / f"{area}.json"
        if not fixture_path.is_file():
            return {"area": area, "captured_at": utc_now_iso(), "status": "unavailable", "error": f"Missing fixture: {fixture_path.name}"}
        with fixture_path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
        data.setdefault("area", area)
        data.setdefault("captured_at", utc_now_iso())
        data.setdefault("status", "ok")
        return data

    root = repo_root or default_repo_root()
    script_path = root / "pcjr" / "probes" / "windows" / f"{area}.ps1"
    if not script_path.is_file():
        return {"area": area, "captured_at": utc_now_iso(), "status": "unavailable", "error": f"Probe script not found: {script_path}"}

    shell = _find_powershell()
    if not shell:
        return {"area": area, "captured_at": utc_now_iso(), "status": "unavailable", "error": "PowerShell not found on this OS"}

    cmd = [
        shell,
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(script_path),
    ]
    if area == "policies":
        policies_file = root / "config" / "os" / "windows_policies.json"
        if policies_file.is_file():
            cmd.extend(["-PoliciesFile", str(policies_file)])

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"area": area, "captured_at": utc_now_iso(), "status": "error", "error": f"Probe timed out after {timeout_seconds}s"}
    except OSError as exc:
        return {"area": area, "captured_at": utc_now_iso(), "status": "error", "error": f"{type(exc).__name__}: {exc}"}

    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()
        return {"area": area, "captured_at": utc_now_iso(), "status": "error", "error": err[:500]}

    try:
        data = _extract_json(proc.stdout)
    except Exception as exc:
        return {"area": area, "captured_at": utc_now_iso(), "status": "error", "error": f"Invalid JSON: {exc}"}

    data.setdefault("area", area)
    data.setdefault("captured_at", utc_now_iso())
    data.setdefault("status", "ok")
    return data
