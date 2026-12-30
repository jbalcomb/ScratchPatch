"""gh-style CLI entry point for PcJr (`pcjr`)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from pcjr import __version__
from pcjr.alerts import NtfyClient
from pcjr.apply import execute_actions, execute_rollback, plan_actions
from pcjr.config import default_data_dir, load_config, load_secrets
from pcjr.diff import evaluate_all
from pcjr.formats import format_rows
from pcjr.maintenance import (
    build_tier2_dism_cmd,
    build_winget_upgrade_cmd,
    default_tier1_paths,
    execute_tier1_cleanup,
    plan_tier1_cleanup,
    run_tool_command,
)
from pcjr.runner import WINDOWS_AREAS, areas_for_os, run_probe
from pcjr.smarthome import check_all_devices, load_smarthome_devices
from pcjr.store import PcJrStore


def _make_store(args: argparse.Namespace) -> PcJrStore:
    data_dir = Path(args.data_dir) if args.data_dir else default_data_dir()
    return PcJrStore(data_dir / "pcjr.sqlite3")


def _load_cfg(args: argparse.Namespace):
    return load_config(
        config_dir=Path(args.config_dir) if args.config_dir else None,
        hostname=args.host or None,
    )


def _cmd_inventory(args: argparse.Namespace) -> int:
    cfg = _load_cfg(args)
    store = _make_store(args)
    fixture_dir = Path(args.fixtures) if args.fixtures else None
    areas = [args.area] if args.area else list(areas_for_os(cfg.os_name))
    summary = []
    for area in areas:
        payload = run_probe(
            area,
            fixture_dir=fixture_dir,
            timeout_seconds=args.timeout,
            os_name=cfg.os_name,
            policies_spec=cfg.policies,
        )
        status = str(payload.get("status", "unknown"))
        store.save_snapshot(area, cfg.hostname, status, payload)
        summary.append(
            {
                "area": area,
                "status": status,
                "captured_at": payload.get("captured_at", ""),
                "error": payload.get("error", ""),
            }
        )
    print(format_rows(summary, ["area", "status", "captured_at", "error"], args.format))
    return 0


def _cmd_diff(args: argparse.Namespace) -> int:
    cfg = _load_cfg(args)
    store = _make_store(args)
    snapshots = store.latest_snapshots(cfg.hostname)
    findings = evaluate_all(cfg, snapshots, area=args.area)
    rows = [f.to_dict() for f in findings]
    if args.only_issues:
        rows = [r for r in rows if r["status"] != "ok"]
    print(format_rows(rows, ["id", "area", "status", "risk", "expected", "actual", "detail"], args.format))
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    cfg = _load_cfg(args)
    store = _make_store(args)
    snapshots = store.latest_snapshots(cfg.hostname)
    findings = evaluate_all(cfg, snapshots)
    counts = {"ok": 0, "drift": 0, "warn": 0, "unknown": 0, "unsupported": 0}
    for f in findings:
        counts[f.status] = counts.get(f.status, 0) + 1
    pending = bool(snapshots.get("updates", {}).get("pending_reboot"))
    secrets = load_secrets()
    row = {
        "hostname": cfg.hostname,
        "os": cfg.os_name,
        "mode": cfg.get("general", "enforcement_mode", "report-only"),
        "snapshots": len(snapshots),
        "ok": counts["ok"],
        "drift": counts["drift"],
        "warn": counts["warn"],
        "unknown": counts["unknown"],
        "pending_reboot": pending,
        "ntfy_ready": bool(secrets.ntfy_url and secrets.ntfy_topic),
        "alert_queue": store.queue_count(),
    }
    print(
        format_rows(
            [row],
            ["hostname", "os", "mode", "snapshots", "ok", "drift", "warn", "unknown", "pending_reboot", "ntfy_ready", "alert_queue"],
            args.format,
        )
    )
    return 0


def _cmd_updates_status(args: argparse.Namespace) -> int:
    cfg = _load_cfg(args)
    store = _make_store(args)
    snapshots = store.latest_snapshots(cfg.hostname)
    upd = snapshots.get("updates", {})
    if args.format == "json":
        print(json.dumps(upd, indent=2, ensure_ascii=False))
        return 0
    row = {
        "status": upd.get("status", "missing"),
        "os_edition": upd.get("os_edition", ""),
        "pending_reboot": upd.get("pending_reboot", False),
        "reasons": ", ".join(upd.get("pending_reboot_reasons") or []),
        "uso_tasks": len(upd.get("update_orchestrator_tasks") or []),
        "captured_at": upd.get("captured_at", ""),
    }
    print(format_rows([row], ["status", "os_edition", "pending_reboot", "reasons", "uso_tasks", "captured_at"], args.format))
    return 0


def _cmd_perf_capture(args: argparse.Namespace) -> int:
    cfg = _load_cfg(args)
    store = _make_store(args)
    fixture_dir = Path(args.fixtures) if args.fixtures else None
    payload = run_probe("perf", fixture_dir=fixture_dir, timeout_seconds=args.timeout)
    pending = bool(store.latest_snapshots(cfg.hostname).get("updates", {}).get("pending_reboot"))
    store.save_snapshot("perf", cfg.hostname, str(payload.get("status", "unknown")), payload)
    store.save_perf_sample(cfg.hostname, payload, pending_reboot=pending)
    top_procs = payload.get("top_processes") or []
    top_name = top_procs[0].get("name", "") if top_procs and isinstance(top_procs[0], dict) else ""
    row = {
        "captured_at": payload.get("captured_at", ""),
        "status": payload.get("status", ""),
        "cpu_pct": payload.get("cpu_pct"),
        "mem_pct": payload.get("mem_pct"),
        "disk_free_gb": payload.get("disk_free_gb"),
        "defender_cpu_pct": payload.get("defender_cpu_pct"),
        "pending_reboot": pending,
        "top_process": top_name,
    }
    print(
        format_rows(
            [row],
            ["captured_at", "status", "cpu_pct", "mem_pct", "disk_free_gb", "defender_cpu_pct", "pending_reboot", "top_process"],
            args.format,
        )
    )
    return 0


def _cmd_perf_report(args: argparse.Namespace) -> int:
    cfg = _load_cfg(args)
    store = _make_store(args)
    rows = store.recent_perf_samples(cfg.hostname, limit=args.limit)
    print(
        format_rows(
            rows,
            ["captured_at", "cpu_pct", "mem_pct", "disk_free_gb", "pending_reboot", "defender_cpu_pct", "top_process"],
            args.format,
        )
    )
    return 0


def _cmd_cleanup_report(args: argparse.Namespace) -> int:
    cfg = _load_cfg(args)
    store = _make_store(args)
    snap = store.latest_snapshots(cfg.hostname).get("storage", {})
    rows = list(snap.get("categories") or [])
    if args.tier:
        rows = [r for r in rows if r.get("tier") == f"tier{args.tier}"]
    print(format_rows(rows, ["tier", "id", "path", "size_gb", "file_count", "policy", "error"], args.format))
    return 0


def _cmd_launch_list(args: argparse.Namespace) -> int:
    cfg = _load_cfg(args)
    rows: list[dict[str, object]] = []
    for sc in cfg.shortcuts:
        rows.append(
            {
                "kind": "shortcut",
                "id": sc.get("id", ""),
                "enabled": sc.get("enabled", True),
                "trigger": sc.get("hotkey", ""),
                "target": sc.get("target", ""),
                "mode": sc.get("elevation_mode", "normal") if sc.get("run_as_admin") else "normal",
                "detail": sc.get("task_name", ""),
            }
        )
    for wr in cfg.window_rules:
        rows.append(
            {
                "kind": "window-rule",
                "id": wr.get("id", ""),
                "enabled": wr.get("enabled", True),
                "trigger": wr.get("enforce_on", "window-open"),
                "target": f"{wr.get('process', '')}:{wr.get('window_class', '')}",
                "mode": f"{wr.get('target_monitor', 'internal')}->{wr.get('fallback', 'primary')}",
                "detail": wr.get("state", "maximized"),
            }
        )
    print(format_rows(rows, ["kind", "id", "enabled", "trigger", "target", "mode", "detail"], args.format))
    return 0


def _cmd_launch_check(args: argparse.Namespace) -> int:
    from helpers.windows.hotkeys.launcher import check_shortcut_entry

    cfg = _load_cfg(args)
    rows = [check_shortcut_entry(sc) for sc in cfg.shortcuts]
    print(
        format_rows(
            rows,
            ["id", "hotkey", "elevation_mode", "target_exists", "valid", "issues"],
            args.format,
        )
    )
    return 0 if all(r["valid"] for r in rows) else 1


def _cmd_apply(args: argparse.Namespace) -> int:
    cfg = _load_cfg(args)
    store = _make_store(args)
    snapshots = store.latest_snapshots(cfg.hostname)
    actions = plan_actions(
        cfg,
        snapshots,
        area=args.area,
        rule_id=args.rule,
        max_risk=args.max_risk,
    )
    dry_run = not args.yes
    batch_id, rows = execute_actions(cfg, actions, store, max_risk=args.max_risk, dry_run=dry_run)
    print(
        format_rows(
            rows,
            ["rule_id", "area", "kind", "risk", "actual", "expected", "result", "error"],
            args.format,
        )
    )
    if batch_id is not None and args.format in {"table", "fwv"}:
        print(f"\nBatch ID: {batch_id} (undo with: pcjr rollback --batch {batch_id} --yes)")
    if not dry_run and any(r["result"] == "failed" for r in rows):
        return 1
    return 0


def _cmd_rollback(args: argparse.Namespace) -> int:
    cfg = _load_cfg(args)
    store = _make_store(args)
    if args.list or args.batch is None:
        batches = store.list_change_batches(cfg.hostname, limit=args.limit)
        print(
            format_rows(
                batches,
                ["id", "created_at", "max_risk", "changes", "rolled_back_at", "summary"],
                args.format,
            )
        )
        return 0
    rows = execute_rollback(store, args.batch, dry_run=not args.yes)
    print(format_rows(rows, ["rule_id", "kind", "restore_to", "result", "error"], args.format))
    if args.yes and any(r["result"] == "failed" for r in rows):
        return 1
    return 0


def _cmd_updates_run(args: argparse.Namespace) -> int:
    res = run_tool_command(build_winget_upgrade_cmd(), dry_run=not args.yes)
    print(format_rows([res], ["mode", "cmd", "returncode", "output"], args.format))
    return 0 if res["returncode"] == 0 else 1


def _cmd_cleanup_run(args: argparse.Namespace) -> int:
    cfg = _load_cfg(args)
    if args.tier == "2":
        res = run_tool_command(build_tier2_dism_cmd(), dry_run=not args.yes)
        print(format_rows([res], ["mode", "cmd", "returncode", "output"], args.format))
        return 0 if res["returncode"] == 0 else 1
    max_age = args.max_age_days if args.max_age_days is not None else cfg.get_int("storage", "tier1_max_age_days", 14)
    candidates = plan_tier1_cleanup(default_tier1_paths(), max_age_days=max_age)
    summary = execute_tier1_cleanup(candidates, dry_run=not args.yes)
    print(format_rows([summary], ["mode", "tier", "candidates", "deleted", "skipped_locked", "mb"], args.format))
    return 0


def _cmd_smarthome_list(args: argparse.Namespace) -> int:
    cfg = _load_cfg(args)
    devices = load_smarthome_devices(cfg.config_dir)
    print(
        format_rows(
            devices,
            ["id", "name", "kind", "room", "host_or_ip", "port", "probe", "expected_state", "notes"],
            args.format,
        )
    )
    return 0


def _cmd_smarthome_check(args: argparse.Namespace) -> int:
    cfg = _load_cfg(args)
    store = _make_store(args)
    devices = load_smarthome_devices(cfg.config_dir)
    snapshot = check_all_devices(devices, timeout=args.timeout, retries=args.retries)
    store.save_snapshot("smarthome", cfg.hostname, "ok", snapshot)
    rows = snapshot["devices"]
    print(
        format_rows(
            rows,
            ["id", "name", "kind", "room", "host_or_ip", "probe", "status", "attempts", "detail"],
            args.format,
        )
    )
    return 1 if any(r["status"] == "offline" for r in rows) else 0


def _cmd_alert_status(args: argparse.Namespace) -> int:
    store = _make_store(args)
    secrets = load_secrets()
    row = {
        "ntfy_url_set": bool(secrets.ntfy_url),
        "ntfy_topic_set": bool(secrets.ntfy_topic),
        "ntfy_token_set": bool(secrets.ntfy_token),
        "queued": store.queue_count(),
    }
    print(format_rows([row], ["ntfy_url_set", "ntfy_topic_set", "ntfy_token_set", "queued"], args.format))
    return 0


def _cmd_alert_test(args: argparse.Namespace) -> int:
    cfg = _load_cfg(args)
    store = _make_store(args)
    client = NtfyClient(load_secrets(), store, cfg)
    res = client.send("info", args.title, args.message, force=True)
    row = {
        "delivered": res.delivered,
        "queued": res.queued,
        "skipped": res.skipped,
        "status_code": res.status_code,
        "attempts": res.attempts,
        "error": res.error,
    }
    print(format_rows([row], ["delivered", "queued", "skipped", "status_code", "attempts", "error"], args.format))
    return 0 if res.delivered else 1


def _cmd_alert_flush(args: argparse.Namespace) -> int:
    cfg = _load_cfg(args)
    store = _make_store(args)
    client = NtfyClient(load_secrets(), store, cfg)
    stats = client.flush_queue(limit=args.limit)
    print(format_rows([stats], ["sent", "failed", "remaining"], args.format))
    return 0


def build_parser() -> argparse.ArgumentParser:
    fmt_parent = argparse.ArgumentParser(add_help=False)
    fmt_parent.add_argument(
        "--format",
        choices=["table", "fwv", "tsv", "json"],
        default=argparse.SUPPRESS,
        help="Output format",
    )

    parser = argparse.ArgumentParser(prog="pcjr", description="PcJr — multi-device setup tracker and CLI")
    parser.add_argument("--version", action="version", version=f"pcjr {__version__}")
    parser.add_argument("--config-dir", help="Override config directory path")
    parser.add_argument("--data-dir", help="Override local SQLite data directory")
    parser.add_argument("--host", help="Override hostname for config/store lookups")
    parser.add_argument("--format", choices=["table", "fwv", "tsv", "json"], default="table", help="Output format")

    sub = parser.add_subparsers(dest="command", required=True)

    p_status = sub.add_parser("status", parents=[fmt_parent], help="Show compliance and device summary")
    p_status.set_defaults(func=_cmd_status)

    p_inv = sub.add_parser("inventory", parents=[fmt_parent], help="Run read-only probes and save snapshot")
    p_inv.add_argument("--area", choices=list(WINDOWS_AREAS), help="Probe a single area")
    p_inv.add_argument("--fixtures", help="Load probe JSON outputs from directory instead of running PowerShell")
    p_inv.add_argument("--timeout", type=int, default=30, help="Per-probe timeout in seconds")
    p_inv.set_defaults(func=_cmd_inventory)

    p_diff = sub.add_parser("diff", parents=[fmt_parent], help="Compare latest snapshot against desired state")
    p_diff.add_argument("--area", help="Filter to a single area")
    p_diff.add_argument("--only-issues", action="store_true", help="Hide rows with status=ok")
    p_diff.set_defaults(func=_cmd_diff)

    p_apply = sub.add_parser("apply", parents=[fmt_parent], help="Apply drift fixes within max-risk (dry-run by default)")
    p_apply.add_argument("--area", help="Filter to a single area")
    p_apply.add_argument("--rule", help="Apply a single rule ID")
    p_apply.add_argument("--max-risk", choices=["low", "medium", "high"], default="low", help="Maximum risk tier to apply")
    p_apply.add_argument("--dry-run", action="store_true", help="Preview changes without modifying the machine (default)")
    p_apply.add_argument("--yes", action="store_true", help="Actually apply changes and record a rollback batch")
    p_apply.set_defaults(func=_cmd_apply)

    p_rb = sub.add_parser("rollback", parents=[fmt_parent], help="List or undo remediation batches")
    p_rb.add_argument("--list", action="store_true", help="List recorded change batches")
    p_rb.add_argument("--batch", type=int, help="Batch ID to roll back")
    p_rb.add_argument("--limit", type=int, default=20, help="Max batches to list")
    p_rb.add_argument("--dry-run", action="store_true", help="Preview rollback (default)")
    p_rb.add_argument("--yes", action="store_true", help="Actually revert the batch")
    p_rb.set_defaults(func=_cmd_rollback)

    p_updates = sub.add_parser("updates", parents=[fmt_parent], help="Pending Windows updates and reboot tracking")
    upd_sub = p_updates.add_subparsers(dest="updates_cmd", required=True)
    p_upd_status = upd_sub.add_parser("status", parents=[fmt_parent], help="Show pending reboot status")
    p_upd_status.set_defaults(func=_cmd_updates_status)
    p_upd_run = upd_sub.add_parser("run", parents=[fmt_parent], help="Run manual winget upgrades (dry-run by default)")
    p_upd_run.add_argument("--dry-run", action="store_true", help="Preview upgrade command (default)")
    p_upd_run.add_argument("--yes", action="store_true", help="Run winget upgrade --all")
    p_upd_run.set_defaults(func=_cmd_updates_run)

    p_perf = sub.add_parser("perf", parents=[fmt_parent], help="Performance snapshots and history")
    perf_sub = p_perf.add_subparsers(dest="perf_cmd", required=True)
    p_perf_cap = perf_sub.add_parser("capture", parents=[fmt_parent], help="Capture a performance snapshot")
    p_perf_cap.add_argument("--fixtures", help="Load perf.json fixture from directory")
    p_perf_cap.add_argument("--timeout", type=int, default=30, help="Probe timeout in seconds")
    p_perf_cap.set_defaults(func=_cmd_perf_capture)
    p_perf_rep = perf_sub.add_parser("report", parents=[fmt_parent], help="Show recent performance samples")
    p_perf_rep.add_argument("--limit", type=int, default=20, help="Maximum rows")
    p_perf_rep.set_defaults(func=_cmd_perf_report)

    p_clean = sub.add_parser("cleanup", parents=[fmt_parent], help="Transient file safety-tier reports")
    clean_sub = p_clean.add_subparsers(dest="cleanup_cmd", required=True)
    p_clean_rep = clean_sub.add_parser("report", parents=[fmt_parent], help="Show Tier 1-4 storage report")
    p_clean_rep.add_argument("--tier", choices=["1", "2", "3", "4"], help="Filter to a single safety tier")
    p_clean_rep.set_defaults(func=_cmd_cleanup_report)
    p_clean_run = clean_sub.add_parser("run", parents=[fmt_parent], help="Run manual Tier 1 or Tier 2 cleanup (dry-run by default)")
    p_clean_run.add_argument("--tier", choices=["1", "2"], required=True, help="Cleanup tier (1=age-gated temp, 2=DISM)")
    p_clean_run.add_argument("--max-age-days", type=int, help="Override Tier 1 max file age in days")
    p_clean_run.add_argument("--dry-run", action="store_true", help="Preview cleanup (default)")
    p_clean_run.add_argument("--yes", action="store_true", help="Actually execute cleanup")
    p_clean_run.set_defaults(func=_cmd_cleanup_run)

    p_launch = sub.add_parser("launch", parents=[fmt_parent], help="Shortcuts, hotkeys, and window-on-open rules")
    launch_sub = p_launch.add_subparsers(dest="launch_cmd", required=True)
    p_launch_list = launch_sub.add_parser("list", parents=[fmt_parent], help="List configured shortcuts and window rules")
    p_launch_list.set_defaults(func=_cmd_launch_list)
    p_launch_check = launch_sub.add_parser("check", parents=[fmt_parent], help="Validate hotkey syntax and elevation safety")
    p_launch_check.set_defaults(func=_cmd_launch_check)

    p_sh = sub.add_parser("smarthome", parents=[fmt_parent], help="Google Home & smart plug inventory/health connector")
    sh_sub = p_sh.add_subparsers(dest="smarthome_cmd", required=True)
    p_sh_list = sh_sub.add_parser("list", parents=[fmt_parent], help="List configured smart-home devices")
    p_sh_list.set_defaults(func=_cmd_smarthome_list)
    p_sh_check = sh_sub.add_parser("check", parents=[fmt_parent], help="Probe smart-home device reachability")
    p_sh_check.add_argument("--timeout", type=float, default=3.0, help="Per-attempt timeout in seconds")
    p_sh_check.add_argument("--retries", type=int, default=2, help="Retries on timeout/dropped/5xx")
    p_sh_check.set_defaults(func=_cmd_smarthome_check)

    p_alert = sub.add_parser("alert", parents=[fmt_parent], help="ntfy alerting status, test, and queue flush")
    alert_sub = p_alert.add_subparsers(dest="alert_cmd", required=True)
    p_al_status = alert_sub.add_parser("status", parents=[fmt_parent], help="Show ntfy config and offline queue count")
    p_al_status.set_defaults(func=_cmd_alert_status)
    p_al_test = alert_sub.add_parser("test", parents=[fmt_parent], help="Send a test ntfy notification")
    p_al_test.add_argument("--title", default="PcJr test alert")
    p_al_test.add_argument("--message", default="Test notification from PcJr CLI.")
    p_al_test.set_defaults(func=_cmd_alert_test)
    p_al_flush = alert_sub.add_parser("flush", parents=[fmt_parent], help="Retry queued offline alerts")
    p_al_flush.add_argument("--limit", type=int, default=20)
    p_al_flush.set_defaults(func=_cmd_alert_flush)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
