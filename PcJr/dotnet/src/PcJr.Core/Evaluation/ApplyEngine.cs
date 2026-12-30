using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Runtime.Versioning;
using System.Text.Json;
using Microsoft.Win32;
using PcJr.Core.Config;
using PcJr.Core.Storage;

namespace PcJr.Core.Evaluation;

public sealed record ChangeAction(
    string RuleId, string Area, string Kind, string Risk,
    Dictionary<string, object?> Target, Dictionary<string, object?> NewState,
    string Expected, string Actual, string Detail);

public sealed class ApplyEngine
{
    private static readonly Dictionary<string, int> RiskRank = new(StringComparer.OrdinalIgnoreCase)
    {
        ["low"] = 1, ["medium"] = 2, ["high"] = 3
    };

    public static List<ChangeAction> Plan(PcJrConfig cfg, Dictionary<string, JsonElement> snapshots, string? area = null, string? ruleId = null, string maxRisk = "low")
    {
        int ceiling = RiskRank.GetValueOrDefault(maxRisk, 1);
        var polMap = cfg.Policies.ToDictionary(p => p.Id, StringComparer.OrdinalIgnoreCase);
        var svcMap = cfg.Services.ToDictionary(s => $"svc-{s.GetValueOrDefault("name", "")}", StringComparer.OrdinalIgnoreCase);

        var actions = new List<ChangeAction>();
        foreach (var f in DiffEngine.EvaluateAll(cfg, snapshots, area))
        {
            if (f.Status != "drift") continue;
            if (!string.IsNullOrEmpty(ruleId) && !f.Id.Equals(ruleId, StringComparison.OrdinalIgnoreCase)) continue;
            if (RiskRank.GetValueOrDefault(f.Risk, 3) > ceiling) continue;

            if (polMap.TryGetValue(f.Id, out var pol))
            {
                actions.Add(new ChangeAction(
                    f.Id, f.Area, "registry", f.Risk,
                    new() { ["hive"] = pol.Hive, ["path"] = pol.Path, ["name"] = pol.Name, ["value_type"] = pol.Type },
                    new() { ["exists"] = true, ["value"] = pol.Desired is JsonElement je ? je.ToString() : pol.Desired?.ToString(), ["type"] = pol.Type },
                    f.Expected, f.Actual, f.Detail));
            }
            else if (svcMap.TryGetValue(f.Id, out var svc))
            {
                actions.Add(new ChangeAction(
                    f.Id, f.Area, "service", f.Risk,
                    new() { ["name"] = svc.GetValueOrDefault("name", "") },
                    new() { ["start_type"] = svc.GetValueOrDefault("desired_start_type", "") },
                    f.Expected, f.Actual, f.Detail));
            }
        }
        return actions;
    }

    public static (bool Ok, Dictionary<string, object?> OldState, string Error) DefaultApply(string kind, JsonElement target, JsonElement newState)
    {
        if (!RuntimeInformation.IsOSPlatform(OSPlatform.Windows))
            return (false, new(), $"Real {kind} apply requires Windows");

        if (kind == "registry")
            return ApplyRegistryWindows(target, newState);

        if (kind == "service")
            return ApplyServiceWindows(target, newState);

        return (false, new(), $"Unsupported kind: {kind}");
    }

    [SupportedOSPlatform("windows")]
    private static (bool Ok, Dictionary<string, object?> OldState, string Error) ApplyRegistryWindows(JsonElement target, JsonElement newState)
    {
        var hiveName = target.TryGetProperty("hive", out var h) ? h.GetString() ?? "HKLM" : "HKLM";
        var path = target.GetProperty("path").GetString() ?? "";
        var name = target.GetProperty("name").GetString() ?? "";
        var baseKey = hiveName.Equals("HKCU", StringComparison.OrdinalIgnoreCase) ? Registry.CurrentUser : Registry.LocalMachine;

        var old = new Dictionary<string, object?> { ["exists"] = false, ["value"] = null, ["type"] = "DWORD" };
        try
        {
            using (var rk = baseKey.OpenSubKey(path, writable: false))
            {
                var existing = rk?.GetValue(name);
                if (existing is not null)
                {
                    var kindVal = rk!.GetValueKind(name);
                    old = new Dictionary<string, object?> { ["exists"] = true, ["value"] = existing.ToString(), ["type"] = kindVal == RegistryValueKind.String ? "SZ" : "DWORD" };
                }
            }

            bool exists = !newState.TryGetProperty("exists", out var exEl) || exEl.ValueKind != JsonValueKind.False;
            using var wk = baseKey.CreateSubKey(path, writable: true);
            if (!exists)
            {
                wk.DeleteValue(name, throwOnMissingValue: false);
                return (true, old, "");
            }

            var t = newState.TryGetProperty("type", out var tEl) ? tEl.GetString() ?? "DWORD" : "DWORD";
            var vStr = newState.GetProperty("value").ToString();
            if (t.Equals("SZ", StringComparison.OrdinalIgnoreCase))
                wk.SetValue(name, vStr, RegistryValueKind.String);
            else
                wk.SetValue(name, int.Parse(vStr), RegistryValueKind.DWord);
            return (true, old, "");
        }
        catch (UnauthorizedAccessException ex)
        {
            return (false, old, $"Access denied (run as Admin or blocked by Tamper Protection): {ex.Message}");
        }
        catch (Exception ex)
        {
            return (false, old, ex.Message);
        }
    }

    [SupportedOSPlatform("windows")]
    private static (bool Ok, Dictionary<string, object?> OldState, string Error) ApplyServiceWindows(JsonElement target, JsonElement newState)
    {
        var svcName = target.GetProperty("name").GetString() ?? "";
        var desired = newState.GetProperty("start_type").GetString() ?? "";
        var scVal = desired.ToLowerInvariant() switch { "automatic" => "auto", "manual" => "demand", "disabled" => "disabled", _ => "" };
        if (scVal.Length == 0) return (false, new(), $"Unsupported start_type: {desired}");

        var oldStart = "";
        try
        {
            using var sc = new System.ServiceProcess.ServiceController(svcName);
            oldStart = sc.StartType.ToString();
            using var proc = Process.Start(new ProcessStartInfo("sc.exe", $"config \"{svcName}\" start= {scVal}")
            {
                RedirectStandardOutput = true, RedirectStandardError = true, UseShellExecute = false, CreateNoWindow = true
            });
            proc?.WaitForExit(15000);
            if (proc is null || proc.ExitCode != 0)
                return (false, new() { ["start_type"] = oldStart }, (proc?.StandardError.ReadToEnd() + proc?.StandardOutput.ReadToEnd()).Trim());
            return (true, new() { ["start_type"] = oldStart }, "");
        }
        catch (Exception ex)
        {
            return (false, new() { ["start_type"] = oldStart }, ex.Message);
        }
    }

    public static (long? BatchId, List<Dictionary<string, object?>> Rows) Execute(
        PcJrConfig cfg,
        IReadOnlyList<ChangeAction> actions,
        PcJrStore store,
        string maxRisk = "low",
        bool dryRun = true,
        Func<string, JsonElement, JsonElement, (bool Ok, Dictionary<string, object?> OldState, string Error)>? applyFn = null)
    {
        var rows = new List<Dictionary<string, object?>>();
        if (actions.Count == 0) return (null, rows);

        if (dryRun)
        {
            foreach (var a in actions)
                rows.Add(new() { ["rule_id"] = a.RuleId, ["area"] = a.Area, ["kind"] = a.Kind, ["risk"] = a.Risk, ["actual"] = a.Actual, ["expected"] = a.Expected, ["result"] = "dry-run", ["error"] = "" });
            return (null, rows);
        }

        var fn = applyFn ?? DefaultApply;
        var batchId = store.CreateBatch(cfg.Hostname, maxRisk, $"{actions.Count} action(s)");
        foreach (var a in actions)
        {
            using var tDoc = JsonDocument.Parse(JsonSerializer.Serialize(a.Target));
            using var nDoc = JsonDocument.Parse(JsonSerializer.Serialize(a.NewState));
            var (ok, oldState, err) = fn(a.Kind, tDoc.RootElement, nDoc.RootElement);
            var status = ok ? "applied" : "failed";
            store.RecordChange(batchId, a.RuleId, a.Area, a.Kind, a.Target, oldState, a.NewState, status, err);
            rows.Add(new() { ["rule_id"] = a.RuleId, ["area"] = a.Area, ["kind"] = a.Kind, ["risk"] = a.Risk, ["actual"] = a.Actual, ["expected"] = a.Expected, ["result"] = status, ["error"] = err });
        }
        return (batchId, rows);
    }

    public static List<Dictionary<string, object?>> Rollback(
        PcJrStore store,
        long batchId,
        bool dryRun = true,
        Func<string, JsonElement, JsonElement, (bool Ok, Dictionary<string, object?> OldState, string Error)>? applyFn = null)
    {
        var changes = store.GetBatchChanges(batchId).Where(c => c.Status == "applied").ToList();
        var rows = new List<Dictionary<string, object?>>();
        var fn = applyFn ?? DefaultApply;
        bool allOk = true;
        foreach (var c in changes)
        {
            if (dryRun)
            {
                rows.Add(new() { ["rule_id"] = c.RuleId, ["kind"] = c.Kind, ["restore_to"] = c.OldState.GetRawText(), ["result"] = "dry-run", ["error"] = "" });
                continue;
            }
            var (ok, _, err) = fn(c.Kind, c.Target, c.OldState);
            if (!ok) allOk = false;
            rows.Add(new() { ["rule_id"] = c.RuleId, ["kind"] = c.Kind, ["restore_to"] = c.OldState.GetRawText(), ["result"] = ok ? "reverted" : "failed", ["error"] = err });
        }
        if (!dryRun && allOk && changes.Count > 0)
            store.MarkBatchRolledBack(batchId);
        return rows;
    }
}
