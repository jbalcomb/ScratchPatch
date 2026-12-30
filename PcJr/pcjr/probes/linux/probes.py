"""Cross-platform testable Linux read-only probes for PcJr."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable

from pcjr.store import utc_now_iso

LINUX_AREAS = (
    "startup",
    "services",
    "policies",
    "security",
    "updates",
    "browsers",
    "sync",
    "storage",
    "perf",
)


def _run_cmd(cmd: list[str], timeout: int = 10) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except (subprocess.TimeoutExpired, OSError) as exc:
        return 1, "", str(exc)


def probe_startup(home: Path | None = None) -> dict[str, Any]:
    base = home or Path.home()
    items: list[dict[str, str]] = []
    autostart_dir = base / ".config" / "autostart"
    if autostart_dir.is_dir():
        for f in sorted(autostart_dir.glob("*.desktop")):
            items.append({"source": "xdg-autostart", "name": f.name, "value": str(f)})
    return {"area": "startup", "captured_at": utc_now_iso(), "status": "ok", "items": items}


def probe_services(run_cmd: Callable[..., tuple[int, str, str]] = _run_cmd) -> dict[str, Any]:
    if not shutil.which("systemctl") and run_cmd is _run_cmd:
        return {"area": "services", "captured_at": utc_now_iso(), "status": "unavailable", "error": "systemctl not found", "services": []}
    rc, out, err = run_cmd(["systemctl", "list-unit-files", "--type=service", "--no-pager", "--no-legend"])
    if rc != 0:
        return {"area": "services", "captured_at": utc_now_iso(), "status": "unavailable", "error": err.strip()[:300], "services": []}
    services = []
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 2:
            name = parts[0].removesuffix(".service")
            services.append({"name": name, "start_type": parts[1], "status": ""})
    return {"area": "services", "captured_at": utc_now_iso(), "status": "ok", "services": services}


def probe_policies(policies_spec: list[dict[str, Any]]) -> dict[str, Any]:
    results = []
    for rule in policies_spec:
        path = Path(str(rule.get("path", "")))
        key = str(rule.get("key", ""))
        val = None
        err = ""
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    val = data.get(key)
            except Exception as exc:
                err = str(exc)
        results.append({"id": str(rule.get("id", "")), "path": str(path), "name": key, "value": val, "error": err})
    return {"area": "policies", "captured_at": utc_now_iso(), "status": "ok", "os_edition": "linux", "policies": results}


def probe_security(run_cmd: Callable[..., tuple[int, str, str]] = _run_cmd) -> dict[str, Any]:
    fw_profiles = []
    fw_status = "unavailable"
    fw_error = "ufw not installed"
    if shutil.which("ufw") or run_cmd is not _run_cmd:
        rc, out, err = run_cmd(["ufw", "status"])
        if rc == 0:
            fw_status = "ok"
            fw_error = ""
            enabled = "status: active" in out.lower()
            fw_profiles.append({"name": "ufw", "enabled": enabled, "default_inbound": "", "default_outbound": ""})
        else:
            fw_error = err.strip()[:200] or "ufw query failed"
    return {
        "area": "security",
        "captured_at": utc_now_iso(),
        "status": "ok",
        "defender": {"status": "unavailable", "error": "not applicable on linux"},
        "firewall": {"status": fw_status, "error": fw_error, "profiles": fw_profiles},
    }


def probe_updates(reboot_flag_path: Path | None = None) -> dict[str, Any]:
    flag = reboot_flag_path or Path("/var/run/reboot-required")
    reasons = ["reboot-required"] if flag.is_file() else []
    return {
        "area": "updates",
        "captured_at": utc_now_iso(),
        "status": "ok",
        "os_edition": "linux",
        "pending_reboot": bool(reasons),
        "pending_reboot_reasons": reasons,
        "update_orchestrator_tasks": [],
    }


def probe_browsers(home: Path | None = None) -> dict[str, Any]:
    base = home or Path.home()
    roots = [
        ("chrome", base / ".config" / "google-chrome"),
        ("chromium", base / ".config" / "chromium"),
    ]
    pdf_exts = []
    for browser, root in roots:
        if not root.is_dir():
            continue
        for prof in root.iterdir():
            if not prof.is_dir() or not (prof.name == "Default" or prof.name.startswith("Profile ")):
                continue
            ext_root = prof / "Extensions"
            if not ext_root.is_dir():
                continue
            for ext_dir in ext_root.iterdir():
                if not ext_dir.is_dir():
                    continue
                versions = sorted([v for v in ext_dir.iterdir() if v.is_dir()], reverse=True)
                if not versions:
                    continue
                manifest_path = versions[0] / "manifest.json"
                if not manifest_path.is_file():
                    continue
                try:
                    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                    name = str(manifest.get("name", ""))
                    desc = str(manifest.get("description", ""))
                    if ext_dir.name == "efaidnbmnnnibpcajpcglclefindmkaj" or "pdf" in name.lower() or "acrobat" in name.lower() or " pdf " in f" {desc.lower()} ":
                        pdf_exts.append({"browser": browser, "profile": prof.name, "id": ext_dir.name, "name": name, "version": str(manifest.get("version", ""))})
                except Exception:
                    continue
    return {"area": "browsers", "captured_at": utc_now_iso(), "status": "ok", "pdf_extensions": pdf_exts}


def probe_sync() -> dict[str, Any]:
    clients = [
        {"id": "syncthing", "name": "Syncthing", "installed": shutil.which("syncthing") is not None, "running": False, "known_folder_move": False},
        {"id": "dropbox", "name": "Dropbox", "installed": shutil.which("dropbox") is not None, "running": False, "known_folder_move": False},
        {"id": "rclone", "name": "rclone", "installed": shutil.which("rclone") is not None, "running": False, "known_folder_move": False},
    ]
    return {"area": "sync", "captured_at": utc_now_iso(), "status": "ok", "clients": clients}


def _folder_size_gb(path: Path) -> tuple[float, int, str]:
    if not path.is_dir():
        return 0.0, 0, ""
    total = 0
    count = 0
    try:
        for item in path.rglob("*"):
            try:
                if item.is_file():
                    total += item.stat().st_size
                    count += 1
            except OSError:
                continue
    except OSError as exc:
        return 0.0, 0, str(exc)
    return round(total / (1024 ** 3), 3), count, ""


def probe_storage(roots: list[tuple[str, str, Path, str]] | None = None) -> dict[str, Any]:
    targets = roots or [
        ("tier1", "tmp", Path("/tmp"), "auto-prune-by-age"),
        ("tier1", "thumbnails", Path.home() / ".cache" / "thumbnails", "auto-prune-by-age"),
        ("tier2", "apt-cache", Path("/var/cache/apt/archives"), "tool-cleanup-only"),
    ]
    cats = []
    for tier, cid, path, policy in targets:
        gb, cnt, err = _folder_size_gb(path)
        cats.append({"tier": tier, "id": cid, "path": str(path), "size_gb": gb, "file_count": cnt, "policy": policy, "error": err})
    return {"area": "storage", "captured_at": utc_now_iso(), "status": "ok", "categories": cats}


def probe_perf() -> dict[str, Any]:
    mem_pct = None
    meminfo = Path("/proc/meminfo")
    if meminfo.is_file():
        vals: dict[str, int] = {}
        for line in meminfo.read_text(encoding="utf-8", errors="replace").splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                vals[parts[0].rstrip(":")] = int(parts[1])
        total = vals.get("MemTotal", 0)
        avail = vals.get("MemAvailable", vals.get("MemFree", 0))
        if total > 0:
            mem_pct = round(((total - avail) / total) * 100.0, 1)

    disk_free_gb = None
    try:
        usage = shutil.disk_usage("/")
        disk_free_gb = round(usage.free / (1024 ** 3), 2)
    except OSError:
        pass

    cpu_pct = None
    if hasattr(os, "getloadavg"):
        try:
            load1 = os.getloadavg()[0]
            cpus = os.cpu_count() or 1
            cpu_pct = round(min(100.0, (load1 / cpus) * 100.0), 1)
        except OSError:
            pass

    return {
        "area": "perf",
        "captured_at": utc_now_iso(),
        "status": "ok",
        "cpu_pct": cpu_pct,
        "mem_pct": mem_pct,
        "disk_free_gb": disk_free_gb,
        "defender_cpu_pct": None,
        "top_processes": [],
    }


def run_linux_probe(area: str, policies_spec: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    if area == "startup":
        return probe_startup()
    if area == "services":
        return probe_services()
    if area == "policies":
        return probe_policies(policies_spec or [])
    if area == "security":
        return probe_security()
    if area == "updates":
        return probe_updates()
    if area == "browsers":
        return probe_browsers()
    if area == "sync":
        return probe_sync()
    if area == "storage":
        return probe_storage()
    if area == "perf":
        return probe_perf()
    return {"area": area, "captured_at": utc_now_iso(), "status": "unavailable", "error": f"No Linux probe for area: {area}"}
