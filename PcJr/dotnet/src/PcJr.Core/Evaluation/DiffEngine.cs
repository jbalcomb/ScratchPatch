using System.Text.Json;
using PcJr.Core.Config;

namespace PcJr.Core.Evaluation;

public sealed record Finding(string Id, string Area, string Status, string Risk, string Mode, string Expected, string Actual, string Detail = "")
{
    public Dictionary<string, object?> ToRow() => new()
    {
        ["id"] = Id, ["area"] = Area, ["status"] = Status, ["risk"] = Risk,
        ["mode"] = Mode, ["expected"] = Expected, ["actual"] = Actual, ["detail"] = Detail
    };
}

public static class DiffEngine
{
    private static bool? IsWindowsHome(Dictionary<string, JsonElement> snapshots)
    {
        foreach (var area in new[] { "policies", "updates" })
        {
            if (!snapshots.TryGetValue(area, out var snap)) continue;
            if (snap.TryGetProperty("os_edition", out var edEl))
            {
                var ed = (edEl.GetString() ?? "").ToLowerInvariant();
                if (ed.Contains("home")) return true;
                if (ed.Contains("pro") || ed.Contains("enterprise") || ed.Contains("education")) return false;
            }
        }
        return null;
    }

    public static List<Finding> EvaluateAll(PcJrConfig cfg, Dictionary<string, JsonElement> snapshots, string? areaFilter = null)
    {
        var mode = cfg.Get("general", "enforcement_mode", "report-only");
        var isHome = IsWindowsHome(snapshots);
        var findings = new List<Finding>();

        bool Want(string area) => string.IsNullOrEmpty(areaFilter) || areaFilter.Equals(area, StringComparison.OrdinalIgnoreCase);

        if (Want("policies"))
        {
            if (!snapshots.TryGetValue("policies", out var snap))
                findings.Add(new Finding("policies-missing", "policies", "unknown", "medium", mode, "snapshot", "missing", "Run pcjr inventory"));
            else
            {
                var actualMap = new Dictionary<string, JsonElement>(StringComparer.OrdinalIgnoreCase);
                if (snap.TryGetProperty("policies", out var list))
                    foreach (var item in list.EnumerateArray())
                        if (item.TryGetProperty("id", out var idEl))
                            actualMap[idEl.GetString() ?? ""] = item;

                foreach (var rule in cfg.Policies)
                {
                    var desired = rule.Desired?.ToString() ?? "";
                    if (isHome == true && !rule.HomeSupported)
                    {
                        findings.Add(new Finding(rule.Id, rule.Area, "unsupported", rule.Risk, mode, desired, "n/a", "Not supported on Windows Home; see notes."));
                        continue;
                    }
                    if (!actualMap.TryGetValue(rule.Id, out var actual))
                    {
                        findings.Add(new Finding(rule.Id, rule.Area, "unknown", rule.Risk, mode, desired, "unprobed", rule.Notes));
                        continue;
                    }
                    if (actual.TryGetProperty("error", out var errEl) && !string.IsNullOrEmpty(errEl.GetString()))
                    {
                        findings.Add(new Finding(rule.Id, rule.Area, "unknown", rule.Risk, mode, desired, "error", errEl.GetString() ?? ""));
                        continue;
                    }
                    var valStr = actual.TryGetProperty("value", out var vEl) && vEl.ValueKind != JsonValueKind.Null
                        ? vEl.ToString()
                        : "<unset>";
                    var ok = valStr.Equals(desired, StringComparison.OrdinalIgnoreCase);
                    findings.Add(new Finding(rule.Id, rule.Area, ok ? "ok" : "drift", rule.Risk, mode, desired, valStr, rule.Notes));
                }
            }
        }

        if (Want("services"))
        {
            if (!snapshots.TryGetValue("services", out var snap))
                findings.Add(new Finding("services-missing", "services", "unknown", "high", mode, "snapshot", "missing", "Run pcjr inventory"));
            else
            {
                var status = snap.TryGetProperty("status", out var stEl) ? stEl.GetString() : "unavailable";
                if (status != "ok")
                    findings.Add(new Finding("services-unavailable", "services", "unknown", "high", mode, "ok", status ?? "unavailable", snap.TryGetProperty("error", out var e) ? e.GetString() ?? "" : ""));
                else
                {
                    var map = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
                    if (snap.TryGetProperty("services", out var svcs))
                        foreach (var s in svcs.EnumerateArray())
                            if (s.TryGetProperty("name", out var n))
                                map[n.GetString() ?? ""] = s.TryGetProperty("start_type", out var st) ? st.GetString() ?? "" : "";

                    foreach (var row in cfg.Services)
                    {
                        var name = row.GetValueOrDefault("name", "");
                        var desired = row.GetValueOrDefault("desired_start_type", "");
                        var risk = row.GetValueOrDefault("risk", "medium");
                        var notes = row.GetValueOrDefault("notes", "");
                        if (!map.TryGetValue(name, out var actual))
                            findings.Add(new Finding($"svc-{name}", "services", "ok", risk, mode, desired, "not-installed", "Service not present"));
                        else
                            findings.Add(new Finding($"svc-{name}", "services", actual.Equals(desired, StringComparison.OrdinalIgnoreCase) ? "ok" : "drift", risk, mode, desired, actual, notes));
                    }
                }
            }
        }

        if (Want("updates"))
        {
            if (!snapshots.TryGetValue("updates", out var snap))
                findings.Add(new Finding("updates-missing", "updates", "unknown", "high", mode, "snapshot", "missing", "Run pcjr inventory"));
            else
            {
                bool pending = snap.TryGetProperty("pending_reboot", out var pEl) && pEl.ValueKind == JsonValueKind.True;
                var reasons = snap.TryGetProperty("pending_reboot_reasons", out var rEl)
                    ? string.Join(", ", rEl.EnumerateArray().Select(x => x.GetString()))
                    : "";
                findings.Add(new Finding("updates-pending-reboot", "updates", pending ? "warn" : "ok", "high", mode, "false", pending ? "true" : "false", string.IsNullOrEmpty(reasons) ? "No reboot flags detected" : reasons));

                if (pending && snapshots.TryGetValue("perf", out var perf) && perf.TryGetProperty("top_processes", out var procs))
                {
                    var watch = new HashSet<string>(StringComparer.OrdinalIgnoreCase) { "tiworker", "trustedinstaller", "mousocoreworker", "wuauclt" };
                    var busy = procs.EnumerateArray()
                        .Select(p => p.TryGetProperty("name", out var n) ? n.GetString() ?? "" : "")
                        .Where(n => watch.Contains(n.Replace(".exe", "", StringComparison.OrdinalIgnoreCase)))
                        .ToList();
                    if (busy.Count > 0)
                        findings.Add(new Finding("updates-misbehavior-watch", "updates", "warn", "medium", mode, "idle", string.Join(",", busy), "Update worker active while reboot is pending"));
                }
            }
        }

        if (Want("browsers"))
        {
            if (!snapshots.TryGetValue("browsers", out var snap))
                findings.Add(new Finding("browsers-missing", "browsers", "unknown", "low", mode, "snapshot", "missing", "Run pcjr inventory"));
            else if (cfg.GetBool("browser_pdf", "disable_extensions", true))
            {
                var exts = snap.TryGetProperty("pdf_extensions", out var eEl) ? eEl.EnumerateArray().ToList() : new();
                var detail = exts.Count == 0
                    ? "No PDF extensions detected"
                    : string.Join(", ", exts.Select(e => $"{(e.TryGetProperty("browser", out var b) ? b.GetString() : "")}:{(e.TryGetProperty("name", out var n) ? n.GetString() : "")}"));
                findings.Add(new Finding("browser-pdf-extensions", "browsers", exts.Count == 0 ? "ok" : "drift", "low", mode, "none", exts.Count.ToString(), detail));
            }
        }

        if (Want("sync"))
        {
            if (!snapshots.TryGetValue("sync", out var snap))
                findings.Add(new Finding("sync-missing", "sync", "unknown", "medium", mode, "snapshot", "missing", "Run pcjr inventory"));
            else if (snap.TryGetProperty("clients", out var clients))
            {
                var map = new Dictionary<string, JsonElement>(StringComparer.OrdinalIgnoreCase);
                foreach (var c in clients.EnumerateArray())
                    if (c.TryGetProperty("id", out var idEl)) map[idEl.GetString() ?? ""] = c;

                foreach (var row in cfg.SyncApps)
                {
                    var id = row.GetValueOrDefault("id", "");
                    if (!map.TryGetValue(id, out var actual)) continue;
                    bool running = actual.TryGetProperty("running", out var rEl) && rEl.ValueKind == JsonValueKind.True;
                    bool installed = actual.TryGetProperty("installed", out var iEl) && iEl.ValueKind == JsonValueKind.True;
                    bool kfm = actual.TryGetProperty("known_folder_move", out var kEl) && kEl.ValueKind == JsonValueKind.True;
                    bool disallowKfm = row.GetValueOrDefault("disallow_known_folder_move", "false").Equals("true", StringComparison.OrdinalIgnoreCase);
                    var state = running ? "running" : (installed ? "installed" : "not-installed");
                    var st = (disallowKfm && kfm) ? "drift" : "ok";
                    var detail = (disallowKfm && kfm) ? "OneDrive Known Folder Move appears active" : row.GetValueOrDefault("notes", "");
                    findings.Add(new Finding($"sync-{id}", "sync", st, row.GetValueOrDefault("risk", "medium"), mode, row.GetValueOrDefault("desired", "track"), state, detail));
                }
            }
        }

        if (Want("storage"))
        {
            if (!snapshots.TryGetValue("storage", out var snap))
                findings.Add(new Finding("storage-missing", "storage", "unknown", "low", mode, "snapshot", "missing", "Run pcjr inventory"));
            else if (snap.TryGetProperty("categories", out var cats))
            {
                var limits = new Dictionary<string, double>(StringComparer.OrdinalIgnoreCase)
                {
                    ["tier1"] = cfg.GetDouble("storage", "tier1_warn_gb", 5.0),
                    ["tier2"] = cfg.GetDouble("storage", "tier2_warn_gb", 15.0),
                    ["tier3"] = cfg.GetDouble("storage", "tier3_vss_warn_gb", 20.0)
                };
                foreach (var cat in cats.EnumerateArray())
                {
                    var id = cat.TryGetProperty("id", out var iEl) ? iEl.GetString() ?? "" : "";
                    var tier = cat.TryGetProperty("tier", out var tEl) ? tEl.GetString() ?? "" : "";
                    var size = cat.TryGetProperty("size_gb", out var sEl) ? sEl.GetDouble() : 0.0;
                    if (limits.TryGetValue(tier, out var limit) && size > limit)
                        findings.Add(new Finding($"storage-{id}", "storage", "warn", "low", mode, $"<={limit:F1} GB", $"{size:F2} GB", $"{tier} exceeded threshold"));
                    else
                        findings.Add(new Finding($"storage-{id}", "storage", "ok", "low", mode, limits.TryGetValue(tier, out var l) ? $"<={l:F1} GB" : "inspect-only", $"{size:F2} GB", tier));
                }
            }
        }

        return findings;
    }
}
