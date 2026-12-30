"""Controlled remediation engine with risk gating, snapshots, and rollback."""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from typing import Any, Callable

from pcjr.config import PcJrConfig
from pcjr.diff import evaluate_all
from pcjr.store import PcJrStore

RISK_RANK = {"low": 1, "medium": 2, "high": 3}

ApplyResult = tuple[bool, dict[str, Any], str]  # (ok, captured_old_state, error)


@dataclass
class ChangeAction:
    rule_id: str
    area: str
    kind: str  # registry | service
    risk: str
    target: dict[str, Any]
    new_state: dict[str, Any]
    expected: str
    actual: str
    detail: str = ""

    def to_summary(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "area": self.area,
            "kind": self.kind,
            "risk": self.risk,
            "actual": self.actual,
            "expected": self.expected,
            "detail": self.detail,
        }


def _policy_map(cfg: PcJrConfig) -> dict[str, dict[str, Any]]:
    return {str(p.get("id", "")): p for p in cfg.policies if isinstance(p, dict)}


def _service_map(cfg: PcJrConfig) -> dict[str, dict[str, str]]:
    return {f"svc-{s.get('name', '')}": s for s in cfg.services if isinstance(s, dict)}


def plan_actions(
    cfg: PcJrConfig,
    snapshots: dict[str, dict[str, Any]],
    area: str | None = None,
    rule_id: str | None = None,
    max_risk: str = "low",
) -> list[ChangeAction]:
    """Build eligible remediation actions for drift findings within max_risk."""
    ceiling = RISK_RANK.get(max_risk.lower(), 1)
    policies = _policy_map(cfg)
    services = _service_map(cfg)
    findings = evaluate_all(cfg, snapshots, area=area)

    actions: list[ChangeAction] = []
    for f in findings:
        if f.status != "drift":
            continue
        if rule_id and f.id != rule_id:
            continue
        if RISK_RANK.get(f.risk.lower(), 3) > ceiling:
            continue

        if f.id in policies:
            pol = policies[f.id]
            actions.append(
                ChangeAction(
                    rule_id=f.id,
                    area=f.area,
                    kind="registry",
                    risk=f.risk,
                    target={
                        "hive": str(pol.get("hive", "HKLM")),
                        "path": str(pol.get("path", "")),
                        "name": str(pol.get("name", "")),
                        "value_type": str(pol.get("type", "DWORD")),
                    },
                    new_state={"exists": True, "value": pol.get("desired"), "type": str(pol.get("type", "DWORD"))},
                    expected=f.expected,
                    actual=f.actual,
                    detail=f.detail,
                )
            )
        elif f.id in services:
            svc = services[f.id]
            actions.append(
                ChangeAction(
                    rule_id=f.id,
                    area=f.area,
                    kind="service",
                    risk=f.risk,
                    target={"name": str(svc.get("name", ""))},
                    new_state={"start_type": str(svc.get("desired_start_type", ""))},
                    expected=f.expected,
                    actual=f.actual,
                    detail=f.detail,
                )
            )
    return actions


def _apply_registry_windows(target: dict[str, Any], new_state: dict[str, Any]) -> ApplyResult:
    import winreg  # type: ignore[import-not-found]

    hive_name = str(target.get("hive", "HKLM")).upper()
    hive = winreg.HKEY_CURRENT_USER if hive_name == "HKCU" else winreg.HKEY_LOCAL_MACHINE
    path = str(target.get("path", ""))
    name = str(target.get("name", ""))

    old_state: dict[str, Any] = {"exists": False, "value": None, "type": str(target.get("value_type", "DWORD"))}
    try:
        with winreg.OpenKey(hive, path, 0, winreg.KEY_READ) as rk:
            val, vtype = winreg.QueryValueEx(rk, name)
            old_state = {
                "exists": True,
                "value": val,
                "type": "SZ" if vtype == winreg.REG_SZ else "DWORD",
            }
    except FileNotFoundError:
        pass
    except PermissionError as exc:
        return False, old_state, f"Access denied reading registry: {exc}"

    try:
        if not new_state.get("exists", True):
            try:
                with winreg.OpenKey(hive, path, 0, winreg.KEY_SET_VALUE) as wk:
                    winreg.DeleteValue(wk, name)
            except FileNotFoundError:
                pass
            return True, old_state, ""

        vtype_str = str(new_state.get("type", "DWORD")).upper()
        reg_type = winreg.REG_SZ if vtype_str == "SZ" else winreg.REG_DWORD
        val = str(new_state["value"]) if reg_type == winreg.REG_SZ else int(new_state["value"])
        with winreg.CreateKeyEx(hive, path, 0, winreg.KEY_SET_VALUE) as wk:
            winreg.SetValueEx(wk, name, 0, reg_type, val)
        return True, old_state, ""
    except PermissionError as exc:
        return False, old_state, f"Access denied (run as Admin or blocked by Tamper Protection): {exc}"
    except OSError as exc:
        return False, old_state, f"Registry error: {exc}"


def _apply_service_windows(target: dict[str, Any], new_state: dict[str, Any]) -> ApplyResult:
    name = str(target.get("name", ""))
    desired = str(new_state.get("start_type", ""))
    sc_map = {"automatic": "auto", "manual": "demand", "disabled": "disabled"}
    sc_val = sc_map.get(desired.lower())
    if not sc_val:
        return False, {}, f"Unsupported service start_type: {desired!r}"

    # Capture current start type via PowerShell before mutating
    old_start = ""
    safe_name = name.replace("'", "''")
    q = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", f"(Get-Service -Name '{safe_name}' -ErrorAction Stop).StartType.ToString()"],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    if q.returncode != 0:
        return False, {}, (q.stderr or q.stdout).strip()[:300]
    old_start = q.stdout.strip()
    old_state = {"start_type": old_start}

    proc = subprocess.run(
        ["sc.exe", "config", name, f"start=", sc_val],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    if proc.returncode != 0:
        return False, old_state, (proc.stderr or proc.stdout).strip()[:300]
    return True, old_state, ""


def default_apply_fn(kind: str, target: dict[str, Any], new_state: dict[str, Any]) -> ApplyResult:
    if os.name != "nt":
        return False, {}, f"Real {kind} apply requires Windows"
    if kind == "registry":
        return _apply_registry_windows(target, new_state)
    if kind == "service":
        return _apply_service_windows(target, new_state)
    return False, {}, f"Unsupported action kind: {kind}"


def execute_actions(
    cfg: PcJrConfig,
    actions: list[ChangeAction],
    store: PcJrStore,
    max_risk: str = "low",
    dry_run: bool = True,
    apply_fn: Callable[[str, dict[str, Any], dict[str, Any]], ApplyResult] = default_apply_fn,
) -> tuple[int | None, list[dict[str, Any]]]:
    """Execute planned actions (or preview when dry_run=True), recording rollback state."""
    rows: list[dict[str, Any]] = []
    if not actions:
        return None, rows

    if dry_run:
        for a in actions:
            rows.append({**a.to_summary(), "result": "dry-run", "error": ""})
        return None, rows

    batch_id = store.create_change_batch(cfg.hostname, max_risk, f"{len(actions)} action(s)")
    for a in actions:
        ok, old_state, err = apply_fn(a.kind, a.target, a.new_state)
        status = "applied" if ok else "failed"
        store.record_change(
            batch_id=batch_id,
            rule_id=a.rule_id,
            area=a.area,
            kind=a.kind,
            target=a.target,
            old_state=old_state,
            new_state=a.new_state,
            status=status,
            error=err,
        )
        rows.append({**a.to_summary(), "result": status, "error": err})
    return batch_id, rows


def execute_rollback(
    store: PcJrStore,
    batch_id: int,
    dry_run: bool = True,
    apply_fn: Callable[[str, dict[str, Any], dict[str, Any]], ApplyResult] = default_apply_fn,
) -> list[dict[str, Any]]:
    """Roll back all previously 'applied' changes in a batch in reverse order."""
    changes = [c for c in store.get_batch_changes(batch_id) if c["status"] == "applied"]
    rows: list[dict[str, Any]] = []
    if not changes:
        return rows

    all_ok = True
    for c in changes:
        if dry_run:
            rows.append(
                {
                    "rule_id": c["rule_id"],
                    "kind": c["kind"],
                    "restore_to": c["old_state"],
                    "result": "dry-run",
                    "error": "",
                }
            )
            continue
        ok, _, err = apply_fn(c["kind"], c["target"], c["old_state"])
        if not ok:
            all_ok = False
        rows.append(
            {
                "rule_id": c["rule_id"],
                "kind": c["kind"],
                "restore_to": c["old_state"],
                "result": "reverted" if ok else "failed",
                "error": err,
            }
        )
    if not dry_run and all_ok:
        store.mark_batch_rolled_back(batch_id)
    return rows
