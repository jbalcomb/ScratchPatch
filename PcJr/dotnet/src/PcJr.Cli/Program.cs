using System.Reflection;
using System.Text.Json;
using PcJr.Core.Alerts;
using PcJr.Core.Config;
using PcJr.Core.Evaluation;
using PcJr.Core.Formatting;
using PcJr.Core.Hotkeys;
using PcJr.Core.Probes;
using PcJr.Core.Service;
using PcJr.Core.SmartHome;
using PcJr.Core.Storage;

namespace PcJr.Cli;

internal static class Program
{
    private static async Task<int> Main(string[] rawArgs)
    {
        var args = rawArgs.ToList();
        var fmt = PopOption(args, "--format") ?? "table";
        var configDir = PopOption(args, "--config-dir");
        var dataDir = PopOption(args, "--data-dir") ?? ConfigLoader.DefaultDataDir();
        var host = PopOption(args, "--host");

        if (args.Count == 0 || args[0] is "-h" or "--help")
        {
            PrintHelp();
            return 0;
        }
        if (args[0] is "-v" or "--version")
        {
            Console.WriteLine($"pcjr {Assembly.GetExecutingAssembly().GetName().Version?.ToString(3) ?? "0.2.0"}");
            return 0;
        }

        var cfg = ConfigLoader.Load(configDir, hostname: host);
        var store = new PcJrStore(Path.Combine(dataDir, "pcjr.sqlite3"));
        var cmd = args[0].ToLowerInvariant();
        var sub = args.Count > 1 ? args[1].ToLowerInvariant() : "";

        switch (cmd)
        {
            case "status":
            {
                var snaps = store.LatestSnapshots(cfg.Hostname);
                var findings = DiffEngine.EvaluateAll(cfg, snaps);
                var pending = snaps.TryGetValue("updates", out var u) && u.TryGetProperty("pending_reboot", out var p) && p.ValueKind == JsonValueKind.True;
                var secrets = ConfigLoader.LoadSecrets();
                var row = new Dictionary<string, object?>
                {
                    ["hostname"] = cfg.Hostname,
                    ["os"] = cfg.OsName,
                    ["mode"] = cfg.Get("general", "enforcement_mode", "report-only"),
                    ["snapshots"] = snaps.Count,
                    ["ok"] = findings.Count(f => f.Status == "ok"),
                    ["drift"] = findings.Count(f => f.Status == "drift"),
                    ["warn"] = findings.Count(f => f.Status == "warn"),
                    ["unknown"] = findings.Count(f => f.Status == "unknown"),
                    ["pending_reboot"] = pending,
                    ["ntfy_ready"] = secrets.IsConfigured,
                    ["alert_queue"] = store.QueueCount()
                };
                Console.WriteLine(OutputFormatter.FormatRows(new[] { row }, new[] { "hostname", "os", "mode", "snapshots", "ok", "drift", "warn", "unknown", "pending_reboot", "ntfy_ready", "alert_queue" }, fmt));
                return 0;
            }
            case "inventory":
            {
                var onlyArea = PopOption(args, "--area");
                var areas = cfg.OsName == "linux" || !OperatingSystem.IsWindows() ? LinuxProbes.Areas : NativeWindowsProbes.Areas;
                if (!string.IsNullOrEmpty(onlyArea)) areas = new[] { onlyArea };
                var rows = new List<Dictionary<string, object?>>();
                foreach (var area in areas)
                {
                    var payload = cfg.OsName == "linux" || !OperatingSystem.IsWindows()
                        ? LinuxProbes.Run(area, cfg)
                        : NativeWindowsProbes.Run(area, cfg);
                    using var doc = JsonDocument.Parse(JsonSerializer.Serialize(payload));
                    var status = doc.RootElement.TryGetProperty("status", out var st) ? st.GetString() ?? "unknown" : "unknown";
                    var err = doc.RootElement.TryGetProperty("error", out var e) ? e.GetString() ?? "" : "";
                    var ca = doc.RootElement.TryGetProperty("captured_at", out var c) ? c.GetString() ?? "" : "";
                    store.SaveSnapshot(area, cfg.Hostname, status, payload);
                    rows.Add(new() { ["area"] = area, ["status"] = status, ["captured_at"] = ca, ["error"] = err });
                }
                Console.WriteLine(OutputFormatter.FormatRows(rows, new[] { "area", "status", "captured_at", "error" }, fmt));
                return 0;
            }
            case "diff":
            {
                var area = PopOption(args, "--area");
                bool onlyIssues = args.Contains("--only-issues");
                var findings = DiffEngine.EvaluateAll(cfg, store.LatestSnapshots(cfg.Hostname), area);
                if (onlyIssues) findings = findings.Where(f => f.Status != "ok").ToList();
                Console.WriteLine(OutputFormatter.FormatRows(findings.Select(f => f.ToRow()).ToList(), new[] { "id", "area", "status", "risk", "expected", "actual", "detail" }, fmt));
                return 0;
            }
            case "apply":
            {
                var area = PopOption(args, "--area");
                var ruleId = PopOption(args, "--rule");
                var maxRisk = PopOption(args, "--max-risk") ?? "low";
                bool yes = args.Contains("--yes");
                var actions = ApplyEngine.Plan(cfg, store.LatestSnapshots(cfg.Hostname), area, ruleId, maxRisk);
                var (batchId, rows) = ApplyEngine.Execute(cfg, actions, store, maxRisk, dryRun: !yes);
                Console.WriteLine(OutputFormatter.FormatRows(rows, new[] { "rule_id", "area", "kind", "risk", "actual", "expected", "result", "error" }, fmt));
                if (batchId is not null && fmt is "table" or "fwv")
                    Console.WriteLine($"\nBatch ID: {batchId} (undo with: pcjr rollback --batch {batchId} --yes)");
                return (!yes || rows.All(r => (string?)r["result"] != "failed")) ? 0 : 1;
            }
            case "rollback":
            {
                var batchStr = PopOption(args, "--batch");
                bool yes = args.Contains("--yes");
                if (args.Contains("--list") || string.IsNullOrEmpty(batchStr))
                {
                    var batches = store.ListBatches(cfg.Hostname)
                        .Select(b => new Dictionary<string, object?> { ["id"] = b.Id, ["created_at"] = b.CreatedAt, ["max_risk"] = b.MaxRisk, ["changes"] = b.Changes, ["rolled_back_at"] = b.RolledBackAt ?? "", ["summary"] = b.Summary })
                        .ToList();
                    Console.WriteLine(OutputFormatter.FormatRows(batches, new[] { "id", "created_at", "max_risk", "changes", "rolled_back_at", "summary" }, fmt));
                    return 0;
                }
                var rows = ApplyEngine.Rollback(store, long.Parse(batchStr), dryRun: !yes);
                Console.WriteLine(OutputFormatter.FormatRows(rows, new[] { "rule_id", "kind", "restore_to", "result", "error" }, fmt));
                return (!yes || rows.All(r => (string?)r["result"] != "failed")) ? 0 : 1;
            }
            case "updates":
            {
                if (sub == "run")
                {
                    bool yes = args.Contains("--yes");
                    var res = Maintenance.RunTool("winget", "upgrade --all --accept-source-agreements --accept-package-agreements --disable-interactivity", dryRun: !yes);
                    Console.WriteLine(OutputFormatter.FormatRows(new[] { new Dictionary<string, object?> { ["mode"] = res.Mode, ["cmd"] = res.Cmd, ["exit_code"] = res.ExitCode, ["output"] = res.Output } }, new[] { "mode", "cmd", "exit_code", "output" }, fmt));
                    return res.ExitCode == 0 ? 0 : 1;
                }
                var snaps = store.LatestSnapshots(cfg.Hostname);
                if (!snaps.TryGetValue("updates", out var u))
                {
                    Console.WriteLine("No updates snapshot yet. Run: pcjr inventory --area updates");
                    return 0;
                }
                var row = new Dictionary<string, object?>
                {
                    ["os_edition"] = u.TryGetProperty("os_edition", out var e) ? e.GetString() : "",
                    ["pending_reboot"] = u.TryGetProperty("pending_reboot", out var p) && p.ValueKind == JsonValueKind.True,
                    ["reasons"] = u.TryGetProperty("pending_reboot_reasons", out var r) ? string.Join(", ", r.EnumerateArray().Select(x => x.GetString())) : ""
                };
                Console.WriteLine(OutputFormatter.FormatRows(new[] { row }, new[] { "os_edition", "pending_reboot", "reasons" }, fmt));
                return 0;
            }
            case "cleanup":
            {
                if (sub == "run")
                {
                    var tier = PopOption(args, "--tier") ?? "1";
                    bool yes = args.Contains("--yes");
                    if (tier == "2")
                    {
                        var r = Maintenance.RunTool("dism.exe", "/Online /Cleanup-Image /StartComponentCleanup", dryRun: !yes);
                        Console.WriteLine(OutputFormatter.FormatRows(new[] { new Dictionary<string, object?> { ["mode"] = r.Mode, ["cmd"] = r.Cmd, ["exit_code"] = r.ExitCode, ["output"] = r.Output } }, new[] { "mode", "cmd", "exit_code", "output" }, fmt));
                        return r.ExitCode == 0 ? 0 : 1;
                    }
                    var age = int.TryParse(PopOption(args, "--max-age-days"), out var a) ? a : cfg.GetInt("storage", "tier1_max_age_days", 14);
                    var sum = Maintenance.ExecuteTier1(Maintenance.PlanTier1(Maintenance.DefaultTier1Paths(), age), dryRun: !yes);
                    Console.WriteLine(OutputFormatter.FormatRows(new[] { new Dictionary<string, object?> { ["mode"] = sum.Mode, ["tier"] = sum.Tier, ["candidates"] = sum.Candidates, ["deleted"] = sum.Deleted, ["skipped_locked"] = sum.SkippedLocked, ["mb"] = sum.Mb } }, new[] { "mode", "tier", "candidates", "deleted", "skipped_locked", "mb" }, fmt));
                    return 0;
                }
                var snaps = store.LatestSnapshots(cfg.Hostname);
                var rows = new List<Dictionary<string, object?>>();
                if (snaps.TryGetValue("storage", out var st) && st.TryGetProperty("categories", out var cats))
                {
                    foreach (var c in cats.EnumerateArray())
                        rows.Add(new()
                        {
                            ["tier"] = c.TryGetProperty("tier", out var t) ? t.GetString() : "",
                            ["id"] = c.TryGetProperty("id", out var i) ? i.GetString() : "",
                            ["path"] = c.TryGetProperty("path", out var p) ? p.GetString() : "",
                            ["size_gb"] = c.TryGetProperty("size_gb", out var s) ? s.GetDouble() : 0.0,
                            ["file_count"] = c.TryGetProperty("file_count", out var fc) ? fc.GetInt32() : 0,
                            ["policy"] = c.TryGetProperty("policy", out var pol) ? pol.GetString() : ""
                        });
                }
                Console.WriteLine(OutputFormatter.FormatRows(rows, new[] { "tier", "id", "path", "size_gb", "file_count", "policy" }, fmt));
                return 0;
            }
            case "launch":
            {
                if (sub == "check")
                {
                    var rows = cfg.Shortcuts.Select(sc =>
                    {
                        var issues = new List<string>();
                        try { if (!string.IsNullOrWhiteSpace(sc.Hotkey)) HotkeySpec.Parse(sc.Hotkey); } catch (Exception ex) { issues.Add(ex.Message); }
                        if (sc.RunAsAdmin && sc.ElevationMode.Equals("scheduled-task", StringComparison.OrdinalIgnoreCase))
                        {
                            var (safe, reason) = HotkeySpec.ValidateElevationTarget(sc.Target);
                            if (!safe) issues.Add(reason);
                        }
                        return new Dictionary<string, object?> { ["id"] = sc.Id, ["hotkey"] = sc.Hotkey, ["mode"] = sc.RunAsAdmin ? sc.ElevationMode : "normal", ["target_exists"] = File.Exists(sc.Target), ["valid"] = issues.Count == 0, ["issues"] = string.Join("; ", issues) };
                    }).ToList();
                    Console.WriteLine(OutputFormatter.FormatRows(rows, new[] { "id", "hotkey", "mode", "target_exists", "valid", "issues" }, fmt));
                    return rows.All(r => (bool)r["valid"]!) ? 0 : 1;
                }
                var list = cfg.Shortcuts.Select(sc => new Dictionary<string, object?> { ["kind"] = "shortcut", ["id"] = sc.Id, ["trigger"] = sc.Hotkey, ["target"] = sc.Target, ["mode"] = sc.RunAsAdmin ? sc.ElevationMode : "normal" })
                    .Concat(cfg.WindowRules.Select(wr => new Dictionary<string, object?> { ["kind"] = "window-rule", ["id"] = wr.Id, ["trigger"] = wr.EnforceOn, ["target"] = $"{wr.Process}:{wr.WindowClass}", ["mode"] = $"{wr.TargetMonitor}->{wr.Fallback}" }))
                    .ToList();
                Console.WriteLine(OutputFormatter.FormatRows(list, new[] { "kind", "id", "trigger", "target", "mode" }, fmt));
                return 0;
            }
            case "smarthome":
            {
                var devices = ConfigLoader.LoadSmartHomeDevices(cfg.ConfigDir);
                if (sub == "check")
                {
                    var results = new List<SmartHomeResult>();
                    foreach (var d in devices)
                        results.Add(await SmartHomeChecker.ProbeDeviceAsync(d));
                    store.SaveSnapshot("smarthome", cfg.Hostname, "ok", new { area = "smarthome", captured_at = PcJrStore.UtcNowIso(), status = "ok", devices = results });
                    var rows = results.Select(r => new Dictionary<string, object?> { ["id"] = r.Id, ["name"] = r.Name, ["kind"] = r.Kind, ["room"] = r.Room, ["host_or_ip"] = r.HostOrIp, ["probe"] = r.Probe, ["status"] = r.Status, ["attempts"] = r.Attempts, ["detail"] = r.Detail }).ToList();
                    Console.WriteLine(OutputFormatter.FormatRows(rows, new[] { "id", "name", "kind", "room", "host_or_ip", "probe", "status", "attempts", "detail" }, fmt));
                    return results.Any(r => r.Status == "offline") ? 1 : 0;
                }
                var listRows = devices.Select(d => new Dictionary<string, object?> { ["id"] = d.GetValueOrDefault("id", ""), ["name"] = d.GetValueOrDefault("name", ""), ["kind"] = d.GetValueOrDefault("kind", ""), ["room"] = d.GetValueOrDefault("room", ""), ["host_or_ip"] = d.GetValueOrDefault("host_or_ip", ""), ["port"] = d.GetValueOrDefault("port", ""), ["probe"] = d.GetValueOrDefault("probe", "") }).ToList();
                Console.WriteLine(OutputFormatter.FormatRows(listRows, new[] { "id", "name", "kind", "room", "host_or_ip", "port", "probe" }, fmt));
                return 0;
            }
            case "power":
            {
                if (sub == "set")
                {
                    int? ParseOptInt(string flag) => int.TryParse(PopOption(args, flag), out var v) ? v : null;
                    bool? lockResume = PopOption(args, "--lock-on-resume") switch
                    {
                        "true" or "1" or "yes" => true,
                        "false" or "0" or "no" => false,
                        _ => null
                    };
                    var (ok, err) = PowerSettings.Apply(
                        monitorAcMin: ParseOptInt("--screen-ac"),
                        monitorDcMin: ParseOptInt("--screen-dc"),
                        sleepAcMin: ParseOptInt("--sleep-ac"),
                        sleepDcMin: ParseOptInt("--sleep-dc"),
                        lockTimeoutMin: ParseOptInt("--lock-min"),
                        lockOnResume: lockResume);
                    Console.WriteLine(OutputFormatter.FormatRows(new[] { new Dictionary<string, object?> { ["ok"] = ok, ["error"] = err } }, new[] { "ok", "error" }, fmt));
                    return ok ? 0 : 1;
                }
                var snap = PowerSettings.ReadCurrent();
                var row = new Dictionary<string, object?>
                {
                    ["screen_ac_min"] = snap.MonitorTimeoutAcMin,
                    ["screen_dc_min"] = snap.MonitorTimeoutDcMin,
                    ["sleep_ac_min"] = snap.SleepTimeoutAcMin,
                    ["sleep_dc_min"] = snap.SleepTimeoutDcMin,
                    ["lock_min"] = snap.LockTimeoutMin,
                    ["lock_on_resume"] = snap.LockOnResume,
                    ["error"] = snap.Error
                };
                Console.WriteLine(OutputFormatter.FormatRows(new[] { row }, new[] { "screen_ac_min", "screen_dc_min", "sleep_ac_min", "sleep_dc_min", "lock_min", "lock_on_resume", "error" }, fmt));
                return 0;
            }
            case "unlock":
            {
                var pidStr = PopOption(args, "--pid");
                int? onlyPid = int.TryParse(pidStr, out var pv) ? pv : null;
                bool wantKill = args.Contains("--kill");
                bool yes = args.Contains("--yes");
                var target = args.Count > 1 ? args[1] : "";
                if (string.IsNullOrWhiteSpace(target))
                {
                    Console.WriteLine("Usage: pcjr unlock <path> [--kill [--pid <id>] [--yes]] [--format table|fwv|tsv|json]");
                    return 1;
                }
                var holders = FileLockFinder.FindLockers(target);
                if (!wantKill)
                {
                    var listRows = holders.Select(h => new Dictionary<string, object?>
                    {
                        ["pid"] = h.Pid,
                        ["name"] = h.Name,
                        ["source"] = h.Source,
                        ["protected"] = h.Protected,
                        ["command_line"] = h.CommandLine
                    }).ToList();
                    Console.WriteLine(OutputFormatter.FormatRows(listRows, new[] { "pid", "name", "source", "protected", "command_line" }, fmt));
                    return 0;
                }
                var killRows = FileLockFinder.PlanOrKill(holders, onlyPid, execute: yes);
                Console.WriteLine(OutputFormatter.FormatRows(killRows, new[] { "pid", "name", "source", "protected", "action", "error" }, fmt));
                return killRows.Any(r => (string?)r["action"] == "failed") ? 1 : 0;
            }
            case "service":
            {
                if (!OperatingSystem.IsWindows())
                {
                    Console.WriteLine("PcJrService is Windows-only.");
                    return 1;
                }
                var svcExe = Path.Combine(AppContext.BaseDirectory, "PcJrService.exe");
                bool yes = args.Contains("--yes");
                if (sub == "ping")
                {
                    var resp = await ServiceProtocol.SendAsync("ping");
                    var row = new Dictionary<string, object?>
                    {
                        ["reachable"] = resp is not null,
                        ["ok"] = resp?.Ok ?? false,
                        ["message"] = resp?.Message ?? "service not reachable",
                        ["last_scan_at"] = resp?.LastScanAt ?? "",
                        ["drift"] = resp?.Drift ?? 0,
                        ["warn"] = resp?.Warn ?? 0,
                        ["pending_reboot"] = resp?.PendingReboot ?? false
                    };
                    Console.WriteLine(OutputFormatter.FormatRows(new[] { row }, new[] { "reachable", "ok", "message", "last_scan_at", "drift", "warn", "pending_reboot" }, fmt));
                    return resp is not null ? 0 : 1;
                }
                if (sub == "install")
                {
                    var (createArgs, recoveryArgs, descArgs) = ServiceProtocol.BuildInstallCommands(svcExe);
                    if (!yes)
                    {
                        Console.WriteLine(OutputFormatter.FormatRows(new[]
                        {
                            new Dictionary<string, object?> { ["mode"] = "dry-run", ["cmd"] = $"sc.exe {createArgs}" },
                            new Dictionary<string, object?> { ["mode"] = "dry-run", ["cmd"] = $"sc.exe {recoveryArgs}" },
                            new Dictionary<string, object?> { ["mode"] = "dry-run", ["cmd"] = $"sc.exe {descArgs}" }
                        }, new[] { "mode", "cmd" }, fmt));
                        return 0;
                    }
                    // Ensure shared %ProgramData%\PcJr exists and grant the installing user Modify
                    // so non-elevated Tray/CLI can update secrets.ini, devices.fwv, and tray.stopped.
                    var sharedDir = ConfigLoader.SharedServiceDataDir();
                    Directory.CreateDirectory(sharedDir);
                    var currentUser = $"{Environment.UserDomainName}\\{Environment.UserName}";
                    Maintenance.RunTool("icacls.exe", ServiceProtocol.BuildDataDirAclArgs(sharedDir, currentUser), dryRun: false);
                    var r1 = Maintenance.RunTool("sc.exe", createArgs, dryRun: false);
                    if (r1.ExitCode != 0) { Console.WriteLine(r1.Output); return 1; }
                    Maintenance.RunTool("sc.exe", recoveryArgs, dryRun: false);
                    Maintenance.RunTool("sc.exe", descArgs, dryRun: false);
                    var rStart = Maintenance.RunTool("sc.exe", $"start {ServiceProtocol.ServiceName}", dryRun: false);
                    Console.WriteLine(OutputFormatter.FormatRows(new[] { new Dictionary<string, object?> { ["mode"] = "installed", ["service"] = ServiceProtocol.ServiceName, ["data_dir"] = ConfigLoader.SharedServiceDataDir(), ["start_exit"] = rStart.ExitCode } }, new[] { "mode", "service", "data_dir", "start_exit" }, fmt));
                    return 0;
                }
                if (sub == "uninstall")
                {
                    if (!yes)
                    {
                        Console.WriteLine(OutputFormatter.FormatRows(new[] { new Dictionary<string, object?> { ["mode"] = "dry-run", ["cmd"] = $"sc.exe delete {ServiceProtocol.ServiceName}" } }, new[] { "mode", "cmd" }, fmt));
                        return 0;
                    }
                    Maintenance.RunTool("sc.exe", $"stop {ServiceProtocol.ServiceName}", dryRun: false);
                    var rDel = Maintenance.RunTool("sc.exe", $"delete {ServiceProtocol.ServiceName}", dryRun: false);
                    Console.WriteLine(OutputFormatter.FormatRows(new[] { new Dictionary<string, object?> { ["mode"] = "uninstalled", ["exit_code"] = rDel.ExitCode, ["output"] = rDel.Output } }, new[] { "mode", "exit_code", "output" }, fmt));
                    return rDel.ExitCode == 0 ? 0 : 1;
                }
                if (sub is "start" or "stop")
                {
                    var r = Maintenance.RunTool("sc.exe", $"{sub} {ServiceProtocol.ServiceName}", dryRun: !yes);
                    Console.WriteLine(OutputFormatter.FormatRows(new[] { new Dictionary<string, object?> { ["mode"] = r.Mode, ["cmd"] = r.Cmd, ["exit_code"] = r.ExitCode, ["output"] = r.Output } }, new[] { "mode", "cmd", "exit_code", "output" }, fmt));
                    return r.ExitCode == 0 ? 0 : 1;
                }
                // Default: status
                string svcState = "not-installed", startType = "";
                try
                {
                    using var sc = new System.ServiceProcess.ServiceController(ServiceProtocol.ServiceName);
                    svcState = sc.Status.ToString();
                    startType = sc.StartType.ToString();
                }
                catch { }
                Console.WriteLine(OutputFormatter.FormatRows(new[] { new Dictionary<string, object?> { ["service"] = ServiceProtocol.ServiceName, ["state"] = svcState, ["start_type"] = startType, ["data_dir"] = ConfigLoader.DefaultDataDir() } }, new[] { "service", "state", "start_type", "data_dir" }, fmt));
                return 0;
            }
            case "alert":
            {
                var secrets = ConfigLoader.LoadSecrets();
                var client = new NtfyClient(secrets, store, cfg);
                if (sub == "test")
                {
                    var title = PopOption(args, "--title") ?? "PcJr test alert";
                    var msg = PopOption(args, "--message") ?? "Test notification from PcJr (.NET).";
                    var res = await client.SendAsync("info", title, msg, force: true);
                    Console.WriteLine(OutputFormatter.FormatRows(new[] { new Dictionary<string, object?> { ["delivered"] = res.Delivered, ["queued"] = res.Queued, ["skipped"] = res.Skipped, ["status_code"] = res.StatusCode, ["attempts"] = res.Attempts, ["error"] = res.Error } }, new[] { "delivered", "queued", "skipped", "status_code", "attempts", "error" }, fmt));
                    return res.Delivered ? 0 : 1;
                }
                if (sub == "flush")
                {
                    var (sent, failed, remaining) = await client.FlushQueueAsync();
                    Console.WriteLine(OutputFormatter.FormatRows(new[] { new Dictionary<string, object?> { ["sent"] = sent, ["failed"] = failed, ["remaining"] = remaining } }, new[] { "sent", "failed", "remaining" }, fmt));
                    return 0;
                }
                Console.WriteLine(OutputFormatter.FormatRows(new[] { new Dictionary<string, object?> { ["ntfy_url_set"] = !string.IsNullOrEmpty(secrets.NtfyUrl), ["ntfy_topic_set"] = !string.IsNullOrEmpty(secrets.NtfyTopic), ["ntfy_token_set"] = !string.IsNullOrEmpty(secrets.NtfyToken), ["queued"] = store.QueueCount() } }, new[] { "ntfy_url_set", "ntfy_topic_set", "ntfy_token_set", "queued" }, fmt));
                return 0;
            }
            default:
                PrintHelp();
                return 1;
        }
    }

    private static string? PopOption(List<string> args, string flag)
    {
        var idx = args.IndexOf(flag);
        if (idx < 0 || idx + 1 >= args.Count) return null;
        var val = args[idx + 1];
        args.RemoveAt(idx + 1);
        args.RemoveAt(idx);
        return val;
    }

    private static void PrintHelp()
    {
        Console.WriteLine("""
            PcJr — native multi-device setup tracker and maintainer (.NET 8)

            Commands:
              status                         Show compliance and device summary
              inventory [--area <name>]      Run native read-only probes
              diff [--area <name>] [--only-issues]
              apply [--max-risk low|medium|high] [--rule <id>] [--yes]
              rollback [--list | --batch <id>] [--yes]
              updates status|run [--yes]     Pending reboot status or manual winget upgrade
              cleanup report|run --tier 1|2 [--yes]
              launch list|check              Shortcuts, hotkeys, and window-on-open rules
              power status|set               Screen blank, sleep, and lock timeouts
              unlock <path> [--kill [--yes]] Find (or terminate) processes holding a file/folder
              service status|ping|install|uninstall|start|stop [--yes]
              smarthome list|check           Google Home / smart plug reachability
              alert status|test|flush        ntfy notifications (imustai)

            Global options:
              --format table|fwv|tsv|json
              --config-dir <path>
              --data-dir <path>
              --host <name>
            """);
    }
}
