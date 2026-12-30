# PcJr — Multi-Device Setup & Configuration Manager (Requirements)

> **Status:** Requirements locked in (round 2). Ready to run Phase 0 spikes and build the Phase 1 read-only Windows tracker + `pcjr` CLI + `ntfy` alerting.

## 1. Goal

Build a declarative ("desired-state") program that tracks, maintains, and eventually enforces the setup of all personal computers and devices — starting with **Windows 10/11 (Home & Pro)** — so machines stay fast, predictable, and configured the way you want even after OS updates, app updates, restarts, and dock/undock changes.

### Core Operating Loop
1. **Observe / Inventory:** Capture current configuration and runtime state across all managed areas.
2. **Diff / Detect Drift:** Compare actual state against desired state (global baseline -> OS -> role -> device override).
3. **Alert / Track (Phase 1 default):** Report changes and noncompliance (local history + `ntfy` alerts on `imustai` / phone).
4. **Remediate / Maintain (opt-in by risk tier):** Apply proven fixes, run scheduled maintenance windows, and clean transient files within policy.
5. **History / Audit:** Record what changed, when, why, and how to roll it back.

---

## 2. Confirmed Decisions

| Topic | Decision |
| --- | --- |
| **Target scope & rollout** | **Phase 1:** Windows 10/11 **Home & Pro**. **Phase 2:** Linux, plus Google Home / smart plugs (separate inventory/health connector model, not an OS agent). **Future:** Android, macOS, iOS. |
| **Enforcement rollout** | **Track (`report-only`) first**, then graduate rules to **auto-remediate (`enforce`)** once proven, gated by **risk tier**. |
| **Updates & no auto-reboot** | Keep security improvements and updates, **without** performance degradation or lost work. Actively watch for **Windows/app misbehavior when updates are ready or pending reboot**. |
| **App updaters & quick-start** | Optimize for performance and productivity: favor **disabling always-on/background/quick-start helpers** and running updates on a **manual or scheduled maintenance window**. |
| **Browser PDFs** | **All disabled** — both third-party PDF extensions and built-in browser PDF viewers ("it's a web browser, not a PDF viewer"). |
| **File sync scope (v1)** | **OneDrive, Google Drive, Dropbox**. |
| **Malware / AV** | **Default Windows Defender only** (no secondary AV). Must scan **downloads**; manage/cap **resource hogging** during the rest of the time. |
| **Transient file cleanup** | Approved 4-tier safety model (see Section 5). |
| **Window placement** | Apply **when a window opens** (do not fight manual moves afterward). Lid-closed/undocked fallback options to be picked (see Section 7). |
| **Elevated hotkey (`Ctrl+Alt+D` Git Bash)** | Normal UAC is acceptable; **preferred** to use an elevated Scheduled Task / no-UAC launch trick if safe and reliable. |
| **Day-0 vs. steady state** | **Steady-state** now. Future nice-to-have: role-based assessment & checklist/todo list with clickable links and scripts. |
| **Lid-closed / display fallback** | **Option A:** If the internal laptop display is unavailable, fall back to the current **primary monitor**, still maximized. |
| **Stack** | **Hybrid — Python (not Go)** core + `pcjr` CLI (+ PowerShell probes on Windows, and lightweight Windows-native helper(s) for tray, hotkeys, and window-on-open rules). |
| **Config & data formats** | **INI / JSON** for configuration and rules; **TSV / FWV** (fixed-width values) for tabular inventories and reports. Stored in Git with secrets kept out. |
| **Maintenance cadence** | **Manual trigger only** (no automatic scheduled maintenance window). |
| **UI, CLI & alerts** | **System tray app** for desktop use + **`gh`-style CLI** (also suitable for AI agents later) + **`ntfy` alerts** (existing server on AI Workstation `imustai` + phone) for changes and noncompliance. |

---

## 3. Scope: Windows Functional Areas

### 3.1 Startup Items & "Quick Startup" Helpers
- Track and manage all autostart surfaces:
  - Registry `Run` / `RunOnce` (HKLM/HKCU, 32/64-bit)
  - Startup folders (User & All Users)
  - Task Scheduler logon/boot triggers
  - Microsoft Store / UWP startup tasks
  - Shell / tray helpers
- Manage app prelaunch, fast-start, and background-resident features:
  - Chrome Background Mode / Startup Boost, Edge Startup Boost, Adobe Reader/Acrobat prelaunch & sync helpers (`AdobeARM`, `AdobeCollabSync`), Office quick-launch, etc.
  - Default target posture: **disable background prelaunch/quick-start** where it doesn't hurt actual app responsiveness.

### 3.2 Windows Services
- Inventory installed services, startup types (`Automatic`, `Delayed`, `Manual`, `Disabled`), running state, and recovery actions.
- Detect newly added services and services reset by Windows Feature Updates or app installers.
- Enforce desired startup state only for explicitly managed services (leave unmanaged services untouched).

### 3.3 Local Group Policies & System Policies
- Manage Windows Local Group Policy / registry-backed policies (Windows Update, Defender, Edge/Chrome/Adobe enterprise policies).
- Explicitly handle **Windows Home vs. Pro** capability differences (Home lacks `gpedit.msc`; track which policy keys actually take effect on Home vs. Pro and report unsupported ones honestly rather than silently failing).

### 3.4 Security: Firewall & Windows Defender
- **Windows Defender Firewall:** Track/manage profiles (Domain, Private, Public), default inbound/outbound behavior, and custom allow/block rules; detect unexpected rules added by installers.
- **Microsoft Defender Antivirus (default only):**
  - Ensure **downloads** are scanned (real-time protection / attachment manager / Mark-of-the-Web checks).
  - Manage **resource hogging** outside active downloads: scan CPU cap (`ScanAvgCPULoadFactor`), low-priority scanning, scheduled scans only in idle/AC windows, tracking `MsMpEng.exe` CPU/disk spikes, and carefully audited exclusions where justified.
  - *(Respect **Tamper Protection** — report any setting blocked by it instead of trying to bypass security controls.)*

### 3.5 Updates, No Auto-Reboot & Pending-Update Misbehavior
- Prevent Microsoft/Windows (and managed updaters such as Office/Store) from automatically rebooting the machine.
- Track pending-update and pending-reboot flags across Windows Update, CBS/Component-Based Servicing, `UpdateOrchestrator`, Office Click-to-Run, and app installers.
- **Pending-update degradation watch:** Correlate pending-update / pending-reboot state with performance & stability signals (`TiWorker`, `TrustedInstaller`, `MoUsoCoreWorker`, updater daemons, RAM/CPU/disk spikes, app crashes/hangs) so we can verify whether a machine is misbehaving because an update is waiting.
- Alert clearly via tray + `ntfy` when updates or reboots are pending so maintenance runs on *your* schedule.
- *(Caveat: modern Windows 10/11 overrides simple settings via `UpdateOrchestrator` tasks and deferral ceilings; exact behavior must be tested on both Home and Pro.)*

### 3.6 App Updaters
- Track and manage updater services, scheduled tasks, and background daemons (Chrome/`GoogleUpdater`, Edge Update, Adobe ARM, Firefox Maintenance Service, etc.).
- Default target posture: **disable always-on background updaters** and run updates in a **manual or scheduled maintenance window** (e.g., via `winget` or an explicit updater runner) when convenient/idle.
- Guard against updaters re-enabling themselves or re-dropping desktop shortcuts and browser extensions.

### 3.7 Browser Extensions & PDF Lockdown
- Manage extensions and PDF behavior across installed browsers (and profiles).
- **PDF rule:** All PDF handling disabled inside browsers — block third-party PDF extensions (e.g., Adobe Acrobat) **and** disable built-in PDF viewers (`AlwaysOpenPdfExternally` / download PDFs instead of rendering inline).
- Prefer official enterprise browser policies (`ExtensionSettings`, blocklist/allowlist, `AlwaysOpenPdfExternally`, Firefox `policies.json`).
- *(Tradeoff: setting enterprise policies causes browsers to display "Managed by your organization.")*

### 3.8 File Sync Applications (v1: OneDrive, Google Drive, Dropbox)
- Track installed status, autostart behavior, running vs. paused state, auth errors, sync conflicts, stalled queues, and unwanted OS hijacking (e.g., OneDrive Known Folder Move grabbing Desktop/Documents).
- Per-device rules decide which of the three should be **required**, **allowed/manual**, or **disabled/kept off**.

### 3.9 Performance Monitoring, Capture & Maintenance
- Periodically sample key metrics (CPU, memory, disk I/O, GPU, network, power/thermals/battery, boot time, top resource consumers).
- Correlate spikes with **active Defender scans**, **app updaters**, **file sync indexing**, and **pending Windows updates/reboots**.
- Capture diagnostic snapshots when thresholds trip so regressions can be traced.
- Perform safe, approved maintenance (e.g., power plan checks, flagging runaway background processes, tuning background activity).

### 3.10 Temporary / Transient Files & Snapshots
- Monitor disk usage, age, and growth trends across transient storage categories:
  - User & system `%TEMP%` / `C:\Windows\Temp`
  - Crash dumps & WER reports
  - Browser & app/dev caches (Adobe, GPU shader caches, package manager caches, etc.)
  - Windows Update / Delivery Optimization caches (`SoftwareDistribution\Download`)
  - Component Store (`WinSxS` — tool-managed cleanup via `DISM` only)
  - Installer caches (`C:\Windows\Installer` — **never blindly delete**, breaks uninstall/repair)
  - Shadow Copies / VSS snapshots / System Restore points (space caps & retention monitoring)
  - Recycle Bin, `Windows.old`, `hiberfil.sys` / pagefile visibility

### 3.11 Launchers, App Settings, Desktop Icons & Hotkeys
- **Shortcuts & Launchers:** Manage Start Menu, Desktop, Taskbar pins, and launcher entries (target, args, working dir, icon, elevation, hotkey).
  - Example: **Git Bash** shortcut with **admin permissions** and **`Ctrl+Alt+D`**.
  - Elevation option: normal UAC prompt *or* an allowlisted elevated **Scheduled Task** launcher (`Run with highest privileges`) — security tradeoff: the target binary/script must be in an admin-protected path so non-admin code cannot tamper with it and escalate privileges.
- **Desktop Icons:** Control which icons are present (stop updaters from re-dropping unwanted icons) and optionally save/restore icon positions across monitor/DPI changes.
- **Window Placement & Default State:** Trigger **when a window opens** (do not fight manual moves afterward).
  - Example: **File Explorer** opens on the **internal laptop screen**, **maximized**.
  - Identify monitors stably (EDID / internal display flag, never `\\.\DISPLAY1`, which Windows renumbers on dock/undock).
- **App Settings:** Track and maintain configuration files/registry preferences (Explorer options, dark mode, taskbar layout, default file associations, etc.).

---

## 4. Architecture Direction

### 4.1 Multi-Device Layering
1. **Global Baseline** — rules that apply everywhere (e.g., PDF browser lockdown, report-only default, alert rules).
2. **OS Baseline** — Windows (10/11, with Home vs. Pro capability flags), later Linux, macOS, mobile.
3. **Role Profile** — e.g., `laptop`, `desktop-workstation`, `ai-workstation`, `server`.
4. **Device Override** — keyed by stable machine ID/hostname (e.g., internal display ID, sync apps, custom shortcuts).
5. **Non-OS Devices (Phase 2 — Google Home / smart plugs)** — separate inventory/health connector module (reachability, firmware/status notes, smart-plug state/automation audit), *not* forced into the desktop agent model.

### 4.2 Windows Split Privilege Model
- **Elevated runner (Admin / `SYSTEM` scheduled task or service):** services, `HKLM` policies, firewall, Defender settings/scans, `UpdateOrchestrator`/pending-reboot checks, VSS, system temp, updater tasks.
- **Per-user agent (System tray + window/hotkey watcher):** Explorer/window-on-open rules, desktop icons, hotkeys, `HKCU` prefs, user sync client status, user-facing alerts/snooze.
- Keep IPC between the two narrow and locked down (no unauthenticated local control port).

### 4.3 Interfaces
- **System tray app (Windows):** At-a-glance status (green/drift/pending reboot/perf warning), quick actions (run check, snooze alert, trigger approved maintenance window, open diff), pause/resume watchers.
- **`gh`-style CLI (`pcjr`):** Structured subcommands with human-readable, **TSV**, and **JSON** output modes (so AI agents can inspect and work through tasks cleanly later):
  - `pcjr status` — summary of compliance, pending reboots, perf flags, disk pressure
  - `pcjr inventory [--area <name>]` — snapshot current state
  - `pcjr diff [--area <name>] [--format table|tsv|json]` — show drift vs. desired state
  - `pcjr apply [--area <name>] [--rule <id>] --dry-run|--yes` — apply approved changes (respects risk tier)
  - `pcjr updates status|schedule|run` — pending updates/reboots + maintenance window
  - `pcjr perf report|capture` — metrics, spikes, correlation with pending updates / Defender / sync
  - `pcjr cleanup report|run --tier 1|2 --dry-run|--yes` — transient file report & tiered cleanup
  - `pcjr launch list|run|sync` — shortcuts, hotkeys, window rules
  - `pcjr alert test|status` — verify `ntfy` delivery
- **`ntfy` alerting (AI Workstation `imustai` + phone):**
  - Alert on **meaningful changes** and **noncompliance** (severity levels: info / warn / urgent).
  - Deduplicate & rate-limit repeated alerts (e.g., digest/cooldown for ongoing drift) so your phone isn't flooded.
  - Handle network failures cleanly: timeouts, retries, offline queue/backoff when away from Tailscale/`imustai` (never crash or hang a check).
  - Keep `ntfy` URL/topic/auth tokens out of the repository.

### 4.4 Risk-Tiered Enforcement Graduation

| Risk Tier | Examples | Initial Mode | Graduation Bar to Auto-Enforce |
| --- | --- | --- | --- |
| **Low** | Browser PDF policies, desktop icon cleanup, shortcuts, Tier 1 temp cleanup, Explorer window-on-open | Track -> quick opt-in | Verified dry-run + undo + zero side effects across reboot |
| **Medium** | Startup items, quick-start flags, app updaters, sync client settings, Defender CPU cap | Track | Tested on both Home & Pro + survived an app/Windows update |
| **High** | Windows services, Group Policy, Firewall rules, Windows Update / reboot tasks, Tier 2/3 cleanup | Track + prompt | Pre-change snapshot + automatic rollback + verified no network/Tailscale/RDP lockout |

---

## 5. Transient File Safety Tiers

| Tier | Category | Policy |
| --- | --- | --- |
| **Tier 1 — Safe auto-delete (age/size gated)** | User `%TEMP%`, `C:\Windows\Temp`, old crash dumps/WER reports, stale browser/app caches | Report first; later auto-prune items older than N days / over size cap (skip locked/in-use files). |
| **Tier 2 — Official tool cleanup only** | `WinSxS` (`DISM /StartComponentCleanup`), Delivery Optimization, Disk Cleanup handlers | Never delete files directly; invoke official Windows tools during maintenance window. |
| **Tier 3 — Cap & alert only** | VSS Shadow Copies / System Restore points, `Windows.old`, pagefile/hiberfil | Monitor size/retention; enforce caps via `vssadmin` only with explicit approval; alert before pruning. |
| **Tier 4 — Inspect / never auto-delete** | `C:\Windows\Installer` active MSI/MSP cache | Size/orphan inspection only. Blind deletion breaks app uninstall/repair. |

---

## 6. Future Nice-to-Have (Post-Steady-State)
- **Role-based assessment & guided checklist:** Generate a todo list for a machine role with clickable links and vetted scripts to assist setting up or auditing a new/rebuilt computer (bridge toward Day-0 without automating risky fresh-install surprises).

---

## 7. Next Steps & Phase 0 Spikes

All round-1 and round-2 design decisions are locked in above. See [PLAN.md](PLAN.md) for the proposed folder structure, INI/JSON + TSV/FWV formats, `pcjr` CLI layout, and phased build plan.

### Technical Spikes to Run on Real Hardware (Phase 0)
1. Compare **Windows Home vs. Pro** behavior for Windows Update no-reboot policies & `UpdateOrchestrator` tasks.
2. Test **Defender** settings accessible under Tamper Protection (`ScanAvgCPULoadFactor`, download scanning, scan scheduling) without disabling real-time protection.
3. Verify **Chrome / Edge / Firefox** policies disable both third-party PDF extensions *and* built-in PDF viewers cleanly.
4. Trace how **Chrome, Adobe, and Edge** re-enable updaters/quick-start/desktop icons after updates.
5. Test **`Ctrl+Alt+D` Git Bash** via an elevated Scheduled Task launcher (and verify task/target directory permissions are locked to Admins).
6. Test **stable internal laptop display detection** (EDID / internal display flag) across dock/undock & DPI changes.
7. Verify **`ntfy` connectivity** & offline queueing to `imustai`.

