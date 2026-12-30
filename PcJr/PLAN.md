# PcJr — Implementation Plan

> **Stack:** Hybrid — **Python** core + `pcjr` CLI, **PowerShell** probes on Windows (PS 5.1 compatible, since Windows 11 ships 5.1), and lightweight Windows-native helper(s) for system tray, hotkeys, and window-on-open rules.
>
> **Formats:** **INI / JSON** for config & rules; **TSV / FWV** (fixed-width values) for tabular inventories & reports. Local history in **SQLite** (WAL mode + busy timeout). Secrets stay outside the repo (e.g., `%LOCALAPPDATA%\PcJr\secrets.ini` or environment variables).

## 1. Proposed Folder Layout

```text
PcJr/
  README.md                  # Setup, usage, CLI examples, local requirements
  REQUIREMENTS.md            # Locked-in requirements & decisions
  PLAN.md                    # This plan
  pyproject.toml             # Python package, `pcjr` entry point, pytest config
  config/
    global.ini               # Cross-OS defaults (enforcement mode, alert cooldown, PDF rule)
    os/
      windows.ini            # Windows baseline (Defender CPU cap, temp tiers, update rules)
      windows_policies.json  # Policy definitions + Home/Pro support flags
      windows_services.tsv   # Managed service expectations (unlisted = untouched)
      windows_updaters.tsv   # App updater & quick-start rules (Chrome, Edge, Adobe, etc.)
      windows_sync.tsv       # File sync client rules (OneDrive, Google Drive, Dropbox)
    roles/
      laptop.ini
      desktop-workstation.ini
      ai-workstation.ini
    devices/
      <hostname>.ini         # Per-machine overrides (display rule, shortcuts, sync apps)
      <hostname>_shortcuts.json
  pcjr/
    __init__.py
    cli.py                   # `gh`-style CLI (`status`, `inventory`, `diff`, `apply`, ...)
    config.py                # Layered INI/JSON loader (global -> os -> role -> device)
    formats.py               # TSV, FWV, table, and JSON formatters
    store.py                 # SQLite state snapshots, drift history, alert dedup, perf log
    alerts.py                # ntfy client (timeout, retries, backoff, offline queue)
    diff.py                  # Desired vs. actual comparator + risk-tier gating
    probes/
      windows/               # PowerShell 5.1 read-only probes emitting JSON
        startup.ps1
        services.ps1
        policies.ps1
        security.ps1         # Firewall + Defender + Tamper Protection status
        updates.ps1          # Pending update / reboot flags + UpdateOrchestrator
        updaters.ps1         # Chrome / Edge / Adobe updater & quick-start state
        browsers.ps1         # Installed extensions + PDF viewer policies
        sync.ps1             # OneDrive / Google Drive / Dropbox status & health
        storage.ps1          # Tier 1-4 transient file sizes & ages + VSS usage
        perf.ps1             # CPU / RAM / disk / top processes + update/Defender correlation
        shortcuts.ps1        # Desktop / Start Menu shortcuts, icons, hotkeys
  helpers/
    windows/                 # Phase 2+ interactive user-session helpers
      tray/                  # System tray app (status, quick actions, snooze)
      window_rules/          # On-open monitor/maximize watcher (internal display -> Option A primary fallback)
      hotkeys/               # Hotkey + allowlisted elevated scheduled-task launcher
  tests/
    fixtures/                # Recorded probe JSON outputs for offline unit/CI tests
    test_config.py
    test_diff.py
    test_formats.py
    test_store.py
    test_alerts.py           # Simulated 5xx, timeout, dropped connection, offline queue
```

## 2. Config & Data Format Conventions

- **INI** (`*.ini`): human-editable layered settings (defaults, alert cooldowns, paths, enforcement modes, maintenance flags). Easy to edit on a phone or in any editor.
- **JSON** (`*.json`): structured nested definitions (browser `ExtensionSettings`, shortcut specs, monitor/window rules, probe stdout payloads, CLI `--format json`).
- **TSV** (`*.tsv`): flat rule tables and machine-friendly exports (`windows_services.tsv`, `windows_updaters.tsv`, `windows_sync.tsv`, `pcjr diff --format tsv`).
- **FWV** (`--format fwv`): fixed-width formatted reports for crisp human scanning in terminals and logs.

## 3. CLI Surface (`pcjr`)

`gh`-style subcommands, supporting `--format table|fwv|tsv|json` where tabular:

- `pcjr status` — quick compliance, pending reboot, Defender/perf flags, disk pressure
- `pcjr inventory [--area <name>]` — run read-only probes, save snapshot to SQLite
- `pcjr diff [--area <name>] [--format table|fwv|tsv|json]` — compare actual vs. desired state
- `pcjr apply [--area <name>] [--rule <id>] --dry-run|--yes` — manual remediation gated by risk tier *(Phase 3+)*
- `pcjr updates status|run` — pending updates/reboots + misbehavior correlation *(manual only)*
- `pcjr perf capture|report` — sample metrics, correlate with pending updates / Defender / sync
- `pcjr cleanup report|run --tier 1|2 --dry-run|--yes` — Tier 1–4 report; manual cleanup only for Tier 1–2
- `pcjr launch list|sync` — shortcuts, hotkeys, window-on-open rules *(Phase 2+)*
- `pcjr alert status|test|flush` — test `ntfy` delivery to `imustai` and flush offline queue

## 4. Phased Build Plan

### Phase 0 — Environment & Hardware Spikes
- Confirm Python 3.11+ is installed on this Windows machine (currently only the Microsoft Store `python.exe` alias is in `PATH`).
- Run quick read-only checks on real Windows Home & Pro machines for:
  - Edition/build detection & policy support differences
  - Defender settings readable/writable under Tamper Protection
  - Chrome / Edge / Firefox PDF policy behavior
  - `ntfy` endpoint reachability and auth setup for `imustai` (outside repo)

### Phase 1 — Read-Only Windows Tracker + CLI + `ntfy` Alerts (MVP)
- Layered INI/JSON + TSV config loader with unit tests.
- PowerShell 5.1 read-only probes for: startup, services, policies, security (Firewall/Defender), updates/pending-reboot, updaters, browsers (PDF), sync (OneDrive/Google Drive/Dropbox), storage (Tier 1–4), perf snapshot, and shortcuts/icons.
- SQLite snapshot & drift store + `TSV`/`FWV`/`JSON`/`table` formatters.
- `pcjr status`, `pcjr inventory`, `pcjr diff`, `pcjr updates status`, `pcjr perf capture|report`, `pcjr cleanup report`, `pcjr alert test|flush`.
- Resilient `ntfy` alerting (timeouts, retries, 5xx handling, dedup/cooldown, offline queue).
- GitHub Actions workflow in `.github/workflows/pcjr.yml` (cross-platform unit tests using probe fixtures).

### Phase 2 — Interactive Windows Helpers
- **Window-on-open helper:** Detect internal laptop display stably via EDID/internal-display flag; apply **Option A** fallback (current primary monitor, maximized) when lid is closed or internal display is absent. Only fires on window open.
- **Elevated hotkey launcher:** Allowlisted elevated Scheduled Task for `Ctrl+Alt+D` Git Bash (admin-protected path, locked permissions).
- **System tray app:** Status icon, pending-reboot warning, manual run/snooze/maintenance triggers.

### Phase 3 — Controlled Remediation (Manual First -> Opt-In Auto by Risk Tier)
- `pcjr apply --dry-run` / `--yes` with pre-change snapshots and rollback.
- Start with **Low-risk** rules (browser PDF policies, desktop icons, Tier 1 cleanup, shortcuts), then **Medium** (quick-start, updaters, Defender CPU cap, sync prefs), then **High** (services, policies, firewall, update/reboot tasks).
- Manual maintenance runner (`pcjr updates run`, `pcjr cleanup run --tier 1|2`).

### Phase 4 — Linux, Smart Home & Future OSes
- Linux probes & CLI parity (`systemd`, cron/autostart, firewall, browser policies, temp/perf).
- Separate **smart-home connector** for Google Home / smart plugs (inventory, reachability, status/audit).
- Future: Android, macOS, iOS.
