# PcJr

Declarative multi-device setup tracker and maintainer — starting with **Windows 10/11 (Home & Pro)**.

- [REQUIREMENTS.md](REQUIREMENTS.md) — locked-in requirements and decisions
- [PLAN.md](PLAN.md) — architecture, folder layout, and phased roadmap

## Phase 1 Scope (Implemented)

Read-only Windows tracker + `gh`-style `pcjr` CLI + resilient `ntfy` alerting:

- Layered config: `INI` + `JSON` + `TSV` (`global` -> `os` -> `role` -> `device`)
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

## Running Tests

```powershell
python -m unittest discover -s tests -v
```
