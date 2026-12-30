"""Compare desired configuration against latest captured snapshots."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from pcjr.config import PcJrConfig


@dataclass
class Finding:
    id: str
    area: str
    status: str  # ok | drift | warn | unknown | unsupported
    risk: str  # low | medium | high
    mode: str  # report-only | prompt | enforce
    expected: str
    actual: str
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _is_windows_home(snapshots: dict[str, dict[str, Any]]) -> bool | None:
    for area in ("policies", "updates"):
        edition = str(snapshots.get(area, {}).get("os_edition") or "").lower()
        if "home" in edition:
            return True
        if any(tok in edition for tok in ("pro", "enterprise", "education", "workstation")):
            return False
    return None


def _eval_policies(cfg: PcJrConfig, snap: dict[str, Any], is_home: bool | None) -> list[Finding]:
    mode = cfg.get("general", "enforcement_mode", "report-only")
    findings: list[Finding] = []
    if not snap:
        return [Finding("policies-missing", "policies", "unknown", "medium", mode, "snapshot", "missing", "Run pcjr inventory")]

    actual_map = {item.get("id"): item for item in snap.get("policies", []) if isinstance(item, dict)}
    for rule in cfg.policies:
        pid = str(rule.get("id", ""))
        area = str(rule.get("area", "policies"))
        risk = str(rule.get("risk", "medium"))
        desired = str(rule.get("desired", ""))
        if is_home is True and not rule.get("home_supported", True):
            findings.append(
                Finding(
                    pid,
                    area,
                    "unsupported",
                    risk,
                    mode,
                    desired,
                    "n/a",
                    "Not supported on Windows Home; see notes.",
                )
            )
            continue
        actual_item = actual_map.get(pid)
        if actual_item is None:
            findings.append(Finding(pid, area, "unknown", risk, mode, desired, "unprobed", str(rule.get("notes", ""))))
            continue
        if actual_item.get("error"):
            findings.append(Finding(pid, area, "unknown", risk, mode, desired, "error", str(actual_item["error"])))
            continue
        actual_val = actual_item.get("value")
        actual_str = "<unset>" if actual_val is None else str(actual_val)
        status = "ok" if actual_str == desired else "drift"
        findings.append(Finding(pid, area, status, risk, mode, desired, actual_str, str(rule.get("notes", ""))))
    return findings


def _eval_services(cfg: PcJrConfig, snap: dict[str, Any]) -> list[Finding]:
    mode = cfg.get("general", "enforcement_mode", "report-only")
    if not snap:
        return [Finding("services-missing", "services", "unknown", "high", mode, "snapshot", "missing", "Run pcjr inventory")]
    if snap.get("status") != "ok":
        return [Finding("services-unavailable", "services", "unknown", "high", mode, "ok", str(snap.get("status")), str(snap.get("error", "")))]

    actual_map = {str(s.get("name", "")).lower(): s for s in snap.get("services", []) if isinstance(s, dict)}
    findings: list[Finding] = []
    for row in cfg.services:
        name = row.get("name", "")
        desired = row.get("desired_start_type", "")
        risk = row.get("risk", "medium")
        actual = actual_map.get(name.lower())
        if actual is None:
            findings.append(Finding(f"svc-{name}", "services", "ok", risk, mode, desired, "not-installed", "Service not present"))
            continue
        actual_start = str(actual.get("start_type", ""))
        status = "ok" if actual_start.lower() == desired.lower() else "drift"
        findings.append(Finding(f"svc-{name}", "services", status, risk, mode, desired, actual_start, row.get("notes", "")))
    return findings


def _eval_security(cfg: PcJrConfig, snap: dict[str, Any]) -> list[Finding]:
    mode = cfg.get("general", "enforcement_mode", "report-only")
    if not snap:
        return [Finding("security-missing", "security", "unknown", "high", mode, "snapshot", "missing", "Run pcjr inventory")]
    findings: list[Finding] = []

    defender = snap.get("defender") or {}
    if defender.get("status") == "ok":
        rt = bool(defender.get("realtime_enabled"))
        want_rt = cfg.get_bool("defender", "require_realtime", True)
        findings.append(
            Finding(
                "defender-realtime",
                "security",
                "ok" if (rt == want_rt) else "drift",
                "high",
                mode,
                str(want_rt).lower(),
                str(rt).lower(),
                "Required for download scanning" if want_rt else "",
            )
        )
        cpu_cap = defender.get("scan_avg_cpu_load_factor")
        want_cap = cfg.get_int("defender", "scan_avg_cpu_load_factor", 25)
        if cpu_cap is None:
            findings.append(Finding("defender-cpu-cap", "security", "unknown", "medium", mode, str(want_cap), "<unset>", "Tamper Protection or unset"))
        else:
            status = "ok" if int(cpu_cap) <= want_cap else "drift"
            note = "Tamper Protection active" if defender.get("tamper_protection") else ""
            findings.append(Finding("defender-cpu-cap", "security", status, "medium", mode, f"<={want_cap}", str(cpu_cap), note))
    else:
        findings.append(Finding("defender-status", "security", "unknown", "high", mode, "ok", str(defender.get("status", "unavailable")), str(defender.get("error", ""))))

    firewall = snap.get("firewall") or {}
    for prof in firewall.get("profiles", []):
        pname = str(prof.get("name", "unknown"))
        enabled = bool(prof.get("enabled"))
        findings.append(
            Finding(
                f"firewall-{pname.lower()}",
                "security",
                "ok" if enabled else "drift",
                "high",
                mode,
                "true",
                str(enabled).lower(),
                f"in={prof.get('default_inbound')} out={prof.get('default_outbound')}",
            )
        )
    return findings


def _eval_updates(cfg: PcJrConfig, snap: dict[str, Any], perf_snap: dict[str, Any]) -> list[Finding]:
    mode = cfg.get("general", "enforcement_mode", "report-only")
    if not snap:
        return [Finding("updates-missing", "updates", "unknown", "high", mode, "snapshot", "missing", "Run pcjr inventory")]
    findings: list[Finding] = []

    pending = bool(snap.get("pending_reboot"))
    reasons = ", ".join(snap.get("pending_reboot_reasons") or [])
    findings.append(
        Finding(
            "updates-pending-reboot",
            "updates",
            "warn" if pending else "ok",
            "high",
            mode,
            "false",
            str(pending).lower(),
            reasons or "No reboot flags detected",
        )
    )

    if pending and perf_snap:
        watch = {"tiworker", "trustedinstaller", "mousocoreworker", "wuauclt"}
        busy = [
            p.get("name", "")
            for p in (perf_snap.get("top_processes") or [])
            if isinstance(p, dict) and str(p.get("name", "")).lower().replace(".exe", "") in watch
        ]
        if busy:
            findings.append(
                Finding(
                    "updates-misbehavior-watch",
                    "updates",
                    "warn",
                    "medium",
                    mode,
                    "idle",
                    ",".join(busy),
                    "Update worker active in top processes while reboot is pending",
                )
            )
    return findings


def _eval_browsers(cfg: PcJrConfig, snap: dict[str, Any]) -> list[Finding]:
    mode = cfg.get("general", "enforcement_mode", "report-only")
    if not snap:
        return [Finding("browsers-missing", "browsers", "unknown", "low", mode, "snapshot", "missing", "Run pcjr inventory")]
    findings: list[Finding] = []
    if cfg.get_bool("browser_pdf", "disable_extensions", True):
        pdf_exts = snap.get("pdf_extensions") or []
        if pdf_exts:
            names = ", ".join(f"{e.get('browser')}:{e.get('name')}" for e in pdf_exts)
            findings.append(Finding("browser-pdf-extensions", "browsers", "drift", "low", mode, "none", str(len(pdf_exts)), names))
        else:
            findings.append(Finding("browser-pdf-extensions", "browsers", "ok", "low", mode, "none", "0", "No PDF extensions detected"))
    return findings


def _eval_sync(cfg: PcJrConfig, snap: dict[str, Any]) -> list[Finding]:
    mode = cfg.get("general", "enforcement_mode", "report-only")
    if not snap:
        return [Finding("sync-missing", "sync", "unknown", "medium", mode, "snapshot", "missing", "Run pcjr inventory")]
    actual_map = {str(c.get("id", "")).lower(): c for c in snap.get("clients", []) if isinstance(c, dict)}
    findings: list[Finding] = []
    for row in cfg.sync_apps:
        cid = row.get("id", "")
        actual = actual_map.get(cid.lower())
        if actual is None:
            continue
        state = "running" if actual.get("running") else ("installed" if actual.get("installed") else "not-installed")
        status = "ok"
        detail = row.get("notes", "")
        if row.get("disallow_known_folder_move", "").lower() == "true" and actual.get("known_folder_move"):
            status = "drift"
            detail = "OneDrive Known Folder Move appears active"
        findings.append(Finding(f"sync-{cid}", "sync", status, row.get("risk", "medium"), mode, row.get("desired", "track"), state, detail))
    return findings


def _eval_storage(cfg: PcJrConfig, snap: dict[str, Any]) -> list[Finding]:
    mode = cfg.get("general", "enforcement_mode", "report-only")
    if not snap:
        return [Finding("storage-missing", "storage", "unknown", "low", mode, "snapshot", "missing", "Run pcjr inventory")]
    findings: list[Finding] = []
    t1_warn = cfg.get_float("storage", "tier1_warn_gb", 5.0)
    t2_warn = cfg.get_float("storage", "tier2_warn_gb", 15.0)
    t3_warn = cfg.get_float("storage", "tier3_vss_warn_gb", 20.0)
    limits = {"tier1": t1_warn, "tier2": t2_warn, "tier3": t3_warn}

    for item in snap.get("categories", []):
        tier = str(item.get("tier", ""))
        size_gb = float(item.get("size_gb") or 0.0)
        cat_id = str(item.get("id", "unknown"))
        limit = limits.get(tier)
        if item.get("error"):
            findings.append(Finding(f"storage-{cat_id}", "storage", "unknown", "low", mode, "readable", "error", str(item["error"])))
        elif limit is not None and size_gb > limit:
            findings.append(Finding(f"storage-{cat_id}", "storage", "warn", "low", mode, f"<={limit:.1f} GB", f"{size_gb:.2f} GB", f"{tier} exceeded threshold"))
        else:
            expect = f"<={limit:.1f} GB" if limit is not None else "inspect-only"
            findings.append(Finding(f"storage-{cat_id}", "storage", "ok", "low", mode, expect, f"{size_gb:.2f} GB", tier))
    return findings


def evaluate_all(cfg: PcJrConfig, snapshots: dict[str, dict[str, Any]], area: str | None = None) -> list[Finding]:
    is_home = _is_windows_home(snapshots)
    perf_snap = snapshots.get("perf", {})
    evaluators = {
        "policies": lambda: _eval_policies(cfg, snapshots.get("policies", {}), is_home),
        "services": lambda: _eval_services(cfg, snapshots.get("services", {})),
        "security": lambda: _eval_security(cfg, snapshots.get("security", {})),
        "updates": lambda: _eval_updates(cfg, snapshots.get("updates", {}), perf_snap),
        "browsers": lambda: _eval_browsers(cfg, snapshots.get("browsers", {})),
        "sync": lambda: _eval_sync(cfg, snapshots.get("sync", {})),
        "storage": lambda: _eval_storage(cfg, snapshots.get("storage", {})),
    }
    if area:
        fn = evaluators.get(area)
        return fn() if fn else []
    out: list[Finding] = []
    for key in ("policies", "services", "security", "updates", "browsers", "sync", "storage"):
        out.extend(evaluators[key]())
    return out
