# PcJr

Declarative multi-device setup tracker and maintainer — starting with **Windows 10/11 (Home & Pro)**.

- **Native C# / .NET 8 app (`dotnet/`):** Self-contained Windows tray + CLI + Velopack one-click installer (`PcJr-win-Setup.exe`) with built-in auto-update support. Zero Python, zero Git, zero .NET runtime required on target machines.
- **Shared configs (`config/`):** `INI` + `JSON` + `FWV` rule tables used across machines (personal `config/smarthome/devices.fwv` and `%LOCALAPPDATA%\PcJr\secrets.ini` stay out of git).
- [REQUIREMENTS.md](REQUIREMENTS.md) — locked-in requirements and decisions
- [PLAN.md](PLAN.md) — architecture, folder layout, and phased roadmap
- [LICENSE](LICENSE) — **Zero-Clause BSD (`0BSD`)**
- [CODE_SIGNING.md](CODE_SIGNING.md) — Code Signing Policy (prepared for [SignPath Foundation](https://signpath.org/) free OSS code signing)

## Native C# / .NET 8 Build & One-Click Installer (`dotnet/`)

```powershell
dotnet test dotnet\PcJr.sln
```

```powershell
dotnet publish dotnet\src\PcJr.Cli\PcJr.Cli.csproj -c Release -r win-x64 --self-contained true -o dotnet\publish\win-x64
```

```powershell
dotnet publish dotnet\src\PcJr.Tray\PcJr.Tray.csproj -c Release -r win-x64 --self-contained true -o dotnet\publish\win-x64
```

```powershell
vpk pack --packId PcJr --packVersion 0.2.1 --packDir dotnet\publish\win-x64 --mainExe PcJrTray.exe --outputDir dotnet\Releases --packTitle "PcJr" --packAuthors "PcJr"
```

Outputs a real one-click Windows installer in `dotnet\Releases\PcJr-win-Setup.exe` (with Start Menu shortcut, clean Apps & Features uninstall, and Velopack update lifecycle). User data (`secrets.ini`, `devices.fwv`, `pcjr.sqlite3`) stays in `%APPDATA%\PcJr` — completely separate from Velopack's `%LOCALAPPDATA%\PcJr` install folder — so installs, upgrades, and uninstalls never wipe it.

## Phase 1 Scope (Original Python Prototype — Kept for Reference)

Read-only Windows tracker + `gh`-style `pcjr` CLI + resilient `ntfy` alerting:

- Layered config: `INI` + `JSON` + `FWV` (`global` -> `os` -> `role` -> `device`; `.tsv` fallback still supported)
- 11 Windows PowerShell 5.1 read-only probes emitting JSON (`startup`, `services`, `policies`, `security`, `updates`, `updaters`, `browsers`, `sync`, `storage`, `perf`, `shortcuts`)
- SQLite state store (WAL mode + `busy_timeout`) for snapshots, performance samples, alert deduplication, and offline alert queue
- Output formats: `table`, `fwv` (fixed-width values), `tsv`, `json`
- Resilient `ntfy` client (timeouts, retries, exponential backoff, 5xx/connection/partial-read handling, offline queue)
- Zero external runtime dependencies (Python 3.11+ stdlib only)

## Running Locally (Windows)

```powershell
python -m pcjr status
```

```powershell
python -m pcjr inventory
```

```powershell
python -m pcjr diff --only-issues --format fwv
```

```powershell
python -m pcjr diff --format tsv
```

```powershell
python -m pcjr updates status
```

```powershell
python -m pcjr perf capture
```

```powershell
python -m pcjr perf report --limit 10
```

```powershell
python -m pcjr cleanup report
```

## Configuring `ntfy` Secrets (Outside Repo)

Never store `ntfy` URLs, topics, or tokens in the repository. Create `%LOCALAPPDATA%\PcJr\secrets.ini` or set environment variables:

```ini
[ntfy]
url = http://imustai:8080
topic = pcjr-alerts
token =
```

Or use `PCJR_NTFY_URL`, `PCJR_NTFY_TOPIC`, and `PCJR_NTFY_TOKEN`.

```powershell
python -m pcjr alert status
```

```powershell
python -m pcjr alert test
```

```powershell
python -m pcjr alert flush
```

## Phase 2 Helpers (Windows Interactive Session)

- **Window-on-open rules:** `helpers/windows/window_rules/watcher.py` — detects the built-in internal laptop display via `QueryDisplayConfig` (stable across `DISPLAYx` renumbering) and falls back to the current primary monitor (**Option A**) when the lid is closed. Applies once on window open (never fights manual moves).
- **Elevated hotkey launcher:** `helpers/windows/hotkeys/hotkey_daemon.py` — registers `Ctrl+Alt+D` for Git Bash using an allowlisted elevated Scheduled Task (`\PcJr\Launch-GitBash-Admin`). Validates that targets reside in admin-protected directories before generating task XML; `--install-tasks` defaults to dry-run unless `--yes` is passed.
- **System tray app:** `helpers/windows/tray/tray_app.py` — pure-stdlib Win32 tray icon showing drift/pending-reboot status with quick actions (Run Inventory, Show Diff, Pending Updates, Inspect Monitors, Start/Stop Window Watcher, Open Data Folder).

```powershell
python -m pcjr launch list --format fwv
```

```powershell
python -m pcjr launch check
```

```powershell
python -m helpers.windows.window_rules.watcher --list-monitors
```

```powershell
python -m helpers.windows.window_rules.watcher --once --dry-run
```

```powershell
python -m helpers.windows.hotkeys.hotkey_daemon --check
```

```powershell
python -m helpers.windows.hotkeys.hotkey_daemon --install-tasks
```

```powershell
python -m helpers.windows.tray.tray_app --check
```

```powershell
python -m helpers.windows.tray.tray_app
```

## Phase 3 Controlled Remediation (Dry-Run by Default)

- `pcjr apply` previews drift fixes gated by `--max-risk` (default `low`). Pass `--yes` to actually apply and record a rollback batch in SQLite.
- `pcjr rollback` lists recorded batches or undoes one (`--batch <id> --yes`) in reverse order.
- `pcjr cleanup run --tier 1` previews age-gated Tier 1 temp cleanup (never touches Tier 4 `C:\Windows\Installer` or locked files). `--tier 2` previews official `DISM /StartComponentCleanup`.
- `pcjr updates run` previews manual `winget upgrade --all` (never auto-reboots).

```powershell
python -m pcjr apply --max-risk low
```

```powershell
python -m pcjr apply --max-risk low --yes
```

```powershell
python -m pcjr rollback --list
```

```powershell
python -m pcjr rollback --batch 1 --yes
```

```powershell
python -m pcjr cleanup run --tier 1
```

```powershell
python -m pcjr updates run
```

## Phase 4 Linux & Smart-Home Connector

- **Linux probes:** `pcjr/probes/linux/probes.py` (Python stdlib, no bash dependency) + baselines in `config/os/linux.ini`, `linux_services.fwv`, `linux_policies.json`, and `linux_sync.fwv`. `pcjr inventory` automatically dispatches to Linux probes when running on Linux.
- **Smart-home connector:** `pcjr/smarthome.py` + `config/smarthome/devices.fwv` (fixed-width values for easy manual editing) tracks Google Home / smart plugs separately from OS agents via `tcp`, `http`, or `manual` inventory probes (with timeouts, retries, and 5xx/dropped-connection handling). See `config/smarthome/devices.example.fwv`.

```powershell
python -m pcjr smarthome list --format fwv
```

```powershell
python -m pcjr smarthome check --format fwv
```

## Running Tests

```powershell
python -m unittest discover -s tests -v
```
