"""Manual maintenance helpers: Tier 1/2 transient cleanup & winget updates."""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path
from typing import Any


def default_tier1_paths() -> list[tuple[str, Path]]:
    paths: list[tuple[str, Path]] = []
    if os.name == "nt":
        temp = os.environ.get("TEMP")
        if temp:
            paths.append(("user-temp", Path(temp)))
        paths.append(("win-temp", Path(r"C:\Windows\Temp")))
        local = os.environ.get("LOCALAPPDATA")
        if local:
            paths.append(("crash-dumps", Path(local) / "CrashDumps"))
    return paths


def plan_tier1_cleanup(
    roots: list[tuple[str, Path]],
    max_age_days: int = 14,
    now: float | None = None,
) -> list[dict[str, Any]]:
    """Return Tier 1 files older than max_age_days. Never deletes directories or Tier 4 paths."""
    cutoff = (time.time() if now is None else now) - (max_age_days * 86400.0)
    candidates: list[dict[str, Any]] = []
    for cat_id, root in roots:
        if not root.is_dir():
            continue
        # Explicit safety guard: never touch Windows\Installer even if misconfigured.
        if "windows\\installer" in str(root).lower() or "windows/installer" in str(root).lower():
            continue
        try:
            for item in root.rglob("*"):
                try:
                    if not item.is_file():
                        continue
                    st = item.stat()
                    if st.st_mtime <= cutoff:
                        candidates.append(
                            {
                                "category": cat_id,
                                "path": str(item),
                                "size_bytes": int(st.st_size),
                                "age_days": round(((time.time() if now is None else now) - st.st_mtime) / 86400.0, 1),
                            }
                        )
                except OSError:
                    continue
        except OSError:
            continue
    return candidates


def execute_tier1_cleanup(candidates: list[dict[str, Any]], dry_run: bool = True) -> dict[str, Any]:
    deleted = 0
    skipped = 0
    freed_bytes = 0
    for item in candidates:
        path = Path(item["path"])
        size = int(item.get("size_bytes", 0))
        if dry_run:
            freed_bytes += size
            continue
        try:
            path.unlink()
            deleted += 1
            freed_bytes += size
        except OSError:
            skipped += 1
    return {
        "mode": "dry-run" if dry_run else "applied",
        "tier": "tier1",
        "candidates": len(candidates),
        "deleted": deleted,
        "skipped_locked": skipped,
        "mb": round(freed_bytes / (1024 * 1024), 2),
    }


def build_tier2_dism_cmd() -> list[str]:
    return ["dism.exe", "/Online", "/Cleanup-Image", "/StartComponentCleanup"]


def build_winget_upgrade_cmd() -> list[str]:
    return [
        "winget",
        "upgrade",
        "--all",
        "--accept-source-agreements",
        "--accept-package-agreements",
        "--disable-interactivity",
    ]


def run_tool_command(cmd: list[str], dry_run: bool = True, timeout_seconds: int = 600) -> dict[str, Any]:
    if dry_run:
        return {"mode": "dry-run", "cmd": " ".join(cmd), "returncode": 0, "output": ""}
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
        out = (proc.stdout or proc.stderr or "").strip()
        return {"mode": "applied", "cmd": " ".join(cmd), "returncode": proc.returncode, "output": out[:1000]}
    except (subprocess.TimeoutExpired, OSError) as exc:
        return {"mode": "error", "cmd": " ".join(cmd), "returncode": 1, "output": str(exc)}
