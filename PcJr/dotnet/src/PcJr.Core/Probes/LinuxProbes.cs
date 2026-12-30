using System.Diagnostics;
using PcJr.Core.Config;
using PcJr.Core.Storage;

namespace PcJr.Core.Probes;

public static class LinuxProbes
{
    public static readonly string[] Areas = { "startup", "services", "policies", "updates", "storage", "perf" };

    public static object Run(string area, PcJrConfig cfg) => area.ToLowerInvariant() switch
    {
        "startup" => ProbeStartup(),
        "services" => ProbeServices(),
        "policies" => ProbePolicies(cfg.Policies),
        "updates" => ProbeUpdates(),
        "storage" => ProbeStorage(),
        "perf" => ProbePerf(),
        _ => new { area, captured_at = PcJrStore.UtcNowIso(), status = "unavailable", error = $"No Linux probe for {area}" }
    };

    private static object ProbeStartup()
    {
        var items = new List<object>();
        var dir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), ".config", "autostart");
        if (Directory.Exists(dir))
            foreach (var f in Directory.EnumerateFiles(dir, "*.desktop").OrderBy(x => x))
                items.Add(new { source = "xdg-autostart", name = Path.GetFileName(f), value = f });
        return new { area = "startup", captured_at = PcJrStore.UtcNowIso(), status = "ok", items };
    }

    private static object ProbeServices()
    {
        try
        {
            using var proc = Process.Start(new ProcessStartInfo("systemctl", "list-unit-files --type=service --no-pager --no-legend")
            {
                RedirectStandardOutput = true, RedirectStandardError = true, UseShellExecute = false
            });
            if (proc is null) return new { area = "services", captured_at = PcJrStore.UtcNowIso(), status = "unavailable", services = Array.Empty<object>() };
            var output = proc.StandardOutput.ReadToEnd();
            proc.WaitForExit(10000);
            var services = new List<object>();
            foreach (var line in output.Split('\n', StringSplitOptions.RemoveEmptyEntries))
            {
                var parts = line.Split(' ', StringSplitOptions.RemoveEmptyEntries);
                if (parts.Length >= 2)
                    services.Add(new { name = parts[0].Replace(".service", ""), start_type = parts[1], status = "" });
            }
            return new { area = "services", captured_at = PcJrStore.UtcNowIso(), status = "ok", services };
        }
        catch (Exception ex)
        {
            return new { area = "services", captured_at = PcJrStore.UtcNowIso(), status = "unavailable", error = ex.Message, services = Array.Empty<object>() };
        }
    }

    private static object ProbePolicies(List<PolicyRule> rules)
    {
        var list = new List<object>();
        foreach (var r in rules)
        {
            object? val = null;
            string err = "";
            if (File.Exists(r.Path))
            {
                try
                {
                    using var doc = System.Text.Json.JsonDocument.Parse(File.ReadAllText(r.Path));
                    if (doc.RootElement.TryGetProperty(r.Key, out var el)) val = el.ToString();
                }
                catch (Exception ex) { err = ex.Message; }
            }
            list.Add(new { id = r.Id, path = r.Path, name = r.Key, value = val, error = err });
        }
        return new { area = "policies", captured_at = PcJrStore.UtcNowIso(), status = "ok", os_edition = "linux", policies = list };
    }

    private static object ProbeUpdates()
    {
        var pending = File.Exists("/var/run/reboot-required");
        return new
        {
            area = "updates", captured_at = PcJrStore.UtcNowIso(), status = "ok", os_edition = "linux",
            pending_reboot = pending, pending_reboot_reasons = pending ? new[] { "reboot-required" } : Array.Empty<string>()
        };
    }

    private static object ProbeStorage()
    {
        var tmp = "/tmp";
        long bytes = 0; int count = 0;
        if (Directory.Exists(tmp))
            foreach (var f in Directory.EnumerateFiles(tmp, "*", new EnumerationOptions { RecurseSubdirectories = true, IgnoreInaccessible = true }))
                try { bytes += new FileInfo(f).Length; count++; } catch { }
        return new
        {
            area = "storage", captured_at = PcJrStore.UtcNowIso(), status = "ok",
            categories = new[] { new { tier = "tier1", id = "tmp", path = tmp, size_gb = Math.Round(bytes / (1024.0 * 1024.0 * 1024.0), 3), file_count = count, policy = "auto-prune-by-age", error = "" } }
        };
    }

    private static object ProbePerf()
    {
        double? diskFreeGb = null;
        try { var root = new DriveInfo("/"); if (root.IsReady) diskFreeGb = Math.Round(root.AvailableFreeSpace / (1024.0 * 1024.0 * 1024.0), 2); } catch { }
        double? memPct = null;
        if (File.Exists("/proc/meminfo"))
        {
            var dict = new Dictionary<string, long>();
            foreach (var line in File.ReadAllLines("/proc/meminfo"))
            {
                var p = line.Split(' ', StringSplitOptions.RemoveEmptyEntries);
                if (p.Length >= 2 && long.TryParse(p[1], out var v)) dict[p[0].TrimEnd(':')] = v;
            }
            if (dict.TryGetValue("MemTotal", out var total) && total > 0)
            {
                var avail = dict.TryGetValue("MemAvailable", out var a) ? a : dict.GetValueOrDefault("MemFree");
                memPct = Math.Round((total - avail) * 100.0 / total, 1);
            }
        }
        return new { area = "perf", captured_at = PcJrStore.UtcNowIso(), status = "ok", cpu_pct = (double?)null, mem_pct = memPct, disk_free_gb = diskFreeGb, top_processes = Array.Empty<object>() };
    }
}
