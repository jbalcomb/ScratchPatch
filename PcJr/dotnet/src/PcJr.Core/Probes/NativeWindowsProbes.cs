using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Runtime.Versioning;
using System.ServiceProcess;
using System.Text.Json;
using Microsoft.Win32;
using PcJr.Core.Config;
using PcJr.Core.Storage;

namespace PcJr.Core.Probes;

[SupportedOSPlatform("windows")]
public static class NativeWindowsProbes
{
    public static readonly string[] Areas =
    {
        "startup", "services", "policies", "security", "updates",
        "browsers", "sync", "storage", "perf", "shortcuts"
    };

    [UnsupportedOSPlatformGuard("windows")]
    public static object Run(string area, PcJrConfig cfg)
    {
        if (!RuntimeInformation.IsOSPlatform(OSPlatform.Windows))
            return new { area, captured_at = PcJrStore.UtcNowIso(), status = "unavailable", error = "Windows probe requested on non-Windows OS" };

        return area.ToLowerInvariant() switch
        {
            "startup" => ProbeStartup(),
            "services" => ProbeServices(),
            "policies" => ProbePolicies(cfg.Policies),
            "security" => ProbeSecurity(),
            "updates" => ProbeUpdates(),
            "browsers" => ProbeBrowsers(),
            "sync" => ProbeSync(),
            "storage" => ProbeStorage(),
            "perf" => ProbePerf(),
            "shortcuts" => ProbeShortcuts(),
            _ => new { area, captured_at = PcJrStore.UtcNowIso(), status = "error", error = $"Unknown area: {area}" }
        };
    }

    private static string GetOsEdition()
    {
        try
        {
            using var k = Registry.LocalMachine.OpenSubKey(@"SOFTWARE\Microsoft\Windows NT\CurrentVersion");
            if (k is null) return "unknown";
            var prod = k.GetValue("ProductName")?.ToString() ?? "";
            var ed = k.GetValue("EditionID")?.ToString() ?? "";
            var buildStr = k.GetValue("CurrentBuild")?.ToString() ?? "";
            // Microsoft leaves ProductName as "Windows 10 ..." on Windows 11 (build >= 22000).
            if (int.TryParse(buildStr, out var build) && build >= 22000 && prod.StartsWith("Windows 10", StringComparison.OrdinalIgnoreCase))
                prod = "Windows 11" + prod["Windows 10".Length..];
            return string.IsNullOrEmpty(ed) ? prod : $"{prod} ({ed})";
        }
        catch { return "unknown"; }
    }

    private static object ProbeStartup()
    {
        var items = new List<object>();
        var runKeys = new (string Scope, RegistryKey Root, string SubPath)[]
        {
            ("HKCU", Registry.CurrentUser, @"Software\Microsoft\Windows\CurrentVersion\Run"),
            ("HKCU", Registry.CurrentUser, @"Software\Microsoft\Windows\CurrentVersion\RunOnce"),
            ("HKLM", Registry.LocalMachine, @"SOFTWARE\Microsoft\Windows\CurrentVersion\Run"),
            ("HKLM", Registry.LocalMachine, @"SOFTWARE\Microsoft\Windows\CurrentVersion\RunOnce"),
            ("HKLM32", Registry.LocalMachine, @"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Run")
        };
        foreach (var (scope, root, path) in runKeys)
        {
            try
            {
                using var k = root.OpenSubKey(path);
                if (k is null) continue;
                foreach (var name in k.GetValueNames())
                    items.Add(new { source = scope, name, value = k.GetValue(name)?.ToString() ?? "" });
            }
            catch { }
        }
        return new { area = "startup", captured_at = PcJrStore.UtcNowIso(), status = "ok", items };
    }

    private static object ProbeServices()
    {
        try
        {
            var services = ServiceController.GetServices()
                .OrderBy(s => s.ServiceName, StringComparer.OrdinalIgnoreCase)
                .Select(s =>
                {
                    using (s)
                    {
                        return new
                        {
                            name = s.ServiceName,
                            display_name = s.DisplayName,
                            status = s.Status.ToString(),
                            start_type = s.StartType.ToString()
                        };
                    }
                })
                .ToList();
            return new { area = "services", captured_at = PcJrStore.UtcNowIso(), status = "ok", services };
        }
        catch (Exception ex)
        {
            return new { area = "services", captured_at = PcJrStore.UtcNowIso(), status = "unavailable", error = ex.Message, services = Array.Empty<object>() };
        }
    }

    private static object ProbePolicies(List<PolicyRule> rules)
    {
        var results = new List<object>();
        foreach (var rule in rules)
        {
            object? val = null;
            string err = "";
            try
            {
                var root = rule.Hive.Equals("HKCU", StringComparison.OrdinalIgnoreCase) ? Registry.CurrentUser : Registry.LocalMachine;
                using var k = root.OpenSubKey(rule.Path);
                val = k?.GetValue(rule.Name);
            }
            catch (Exception ex) { err = ex.Message; }
            results.Add(new { id = rule.Id, hive = rule.Hive, path = rule.Path, name = rule.Name, value = val, error = err });
        }
        return new { area = "policies", captured_at = PcJrStore.UtcNowIso(), status = "ok", os_edition = GetOsEdition(), policies = results };
    }

    private static object ProbeSecurity()
    {
        // Fast native Registry/Service check for Defender & Firewall profiles
        bool? rtEnabled = null;
        int? cpuCap = null;
        string defStatus = "ok";
        try
        {
            using var scanKey = Registry.LocalMachine.OpenSubKey(@"SOFTWARE\Policies\Microsoft\Windows Defender\Scan");
            if (scanKey?.GetValue("AvgCPULoadFactor") is int i) cpuCap = i;
            using var rtKey = Registry.LocalMachine.OpenSubKey(@"SOFTWARE\Microsoft\Windows Defender\Real-Time Protection");
            if (rtKey?.GetValue("DisableRealtimeMonitoring") is int d) rtEnabled = (d == 0);
            else rtEnabled = true;
        }
        catch { defStatus = "unavailable"; }

        var profiles = new List<object>();
        foreach (var (name, sub) in new[]
        {
            ("Domain", @"SYSTEM\CurrentControlSet\Services\SharedAccess\Parameters\FirewallPolicy\DomainProfile"),
            ("Private", @"SYSTEM\CurrentControlSet\Services\SharedAccess\Parameters\FirewallPolicy\StandardProfile"),
            ("Public", @"SYSTEM\CurrentControlSet\Services\SharedAccess\Parameters\FirewallPolicy\PublicProfile")
        })
        {
            try
            {
                using var k = Registry.LocalMachine.OpenSubKey(sub);
                var en = k?.GetValue("EnableFirewall");
                profiles.Add(new { name, enabled = en is int iv ? iv != 0 : true, default_inbound = "", default_outbound = "" });
            }
            catch { }
        }

        return new
        {
            area = "security",
            captured_at = PcJrStore.UtcNowIso(),
            status = "ok",
            defender = new { status = defStatus, realtime_enabled = rtEnabled, scan_avg_cpu_load_factor = cpuCap },
            firewall = new { status = profiles.Count > 0 ? "ok" : "unavailable", profiles }
        };
    }

    private static object ProbeUpdates()
    {
        var reasons = new List<string>();
        try
        {
            using var cbs = Registry.LocalMachine.OpenSubKey(@"SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending");
            if (cbs is not null) reasons.Add("CBS RebootPending");
        }
        catch { }
        try
        {
            using var wu = Registry.LocalMachine.OpenSubKey(@"SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired");
            if (wu is not null) reasons.Add("WindowsUpdate RebootRequired");
        }
        catch { }
        try
        {
            using var sm = Registry.LocalMachine.OpenSubKey(@"SYSTEM\CurrentControlSet\Control\Session Manager");
            if (sm?.GetValue("PendingFileRenameOperations") is string[] arr && arr.Length > 0)
                reasons.Add("PendingFileRenameOperations");
        }
        catch { }

        return new
        {
            area = "updates",
            captured_at = PcJrStore.UtcNowIso(),
            status = "ok",
            os_edition = GetOsEdition(),
            pending_reboot = reasons.Count > 0,
            pending_reboot_reasons = reasons
        };
    }

    private static object ProbeBrowsers()
    {
        var pdfExts = new List<object>();
        var local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        var roots = new[]
        {
            ("chrome", Path.Combine(local, @"Google\Chrome\User Data")),
            ("edge", Path.Combine(local, @"Microsoft\Edge\User Data"))
        };
        foreach (var (browser, root) in roots)
        {
            if (!Directory.Exists(root)) continue;
            IEnumerable<string> profiles;
            try { profiles = Directory.EnumerateDirectories(root).Where(p => { var n = Path.GetFileName(p); return n == "Default" || n.StartsWith("Profile "); }); }
            catch { continue; }

            foreach (var prof in profiles)
            {
                var extRoot = Path.Combine(prof, "Extensions");
                if (!Directory.Exists(extRoot)) continue;
                foreach (var extDir in Directory.EnumerateDirectories(extRoot))
                {
                    var extId = Path.GetFileName(extDir);
                    var latest = Directory.EnumerateDirectories(extDir).OrderByDescending(Path.GetFileName).FirstOrDefault();
                    if (latest is null) continue;
                    var manifest = Path.Combine(latest, "manifest.json");
                    if (!File.Exists(manifest)) continue;
                    try
                    {
                        using var doc = JsonDocument.Parse(File.ReadAllText(manifest));
                        var name = doc.RootElement.TryGetProperty("name", out var nEl) ? nEl.GetString() ?? "" : "";
                        var desc = doc.RootElement.TryGetProperty("description", out var dEl) ? dEl.GetString() ?? "" : "";
                        var ver = doc.RootElement.TryGetProperty("version", out var vEl) ? vEl.GetString() ?? "" : "";
                        if (extId == "efaidnbmnnnibpcajpcglclefindmkaj" ||
                            name.Contains("pdf", StringComparison.OrdinalIgnoreCase) ||
                            name.Contains("acrobat", StringComparison.OrdinalIgnoreCase) ||
                            desc.Contains(" pdf ", StringComparison.OrdinalIgnoreCase))
                        {
                            pdfExts.Add(new { browser, profile = Path.GetFileName(prof), id = extId, name, version = ver });
                        }
                    }
                    catch { }
                }
            }
        }
        return new { area = "browsers", captured_at = PcJrStore.UtcNowIso(), status = "ok", pdf_extensions = pdfExts };
    }

    private static object ProbeSync()
    {
        bool kfm = false;
        try
        {
            using var usf = Registry.CurrentUser.OpenSubKey(@"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders");
            if (usf is not null)
            {
                foreach (var key in new[] { "Desktop", "Personal" })
                {
                    var val = usf.GetValue(key)?.ToString() ?? "";
                    if (val.Contains("OneDrive", StringComparison.OrdinalIgnoreCase)) kfm = true;
                }
            }
        }
        catch { }

        var local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        var pf = Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles);
        var pfx86 = Environment.GetFolderPath(Environment.SpecialFolder.ProgramFilesX86);

        bool ProcRunning(string name) => Process.GetProcessesByName(name).Length > 0;
        bool FileSafe(string p) { try { return File.Exists(p) || Directory.Exists(p); } catch { return false; } }

        var clients = new object[]
        {
            new { id = "onedrive", name = "OneDrive", installed = FileSafe(Path.Combine(local, @"Microsoft\OneDrive\OneDrive.exe")), running = ProcRunning("OneDrive"), known_folder_move = kfm },
            new { id = "google-drive", name = "Google Drive", installed = FileSafe(Path.Combine(pf, @"Google\Drive File Stream")) || FileSafe(Path.Combine(local, @"Google\Drive")), running = ProcRunning("GoogleDriveFS"), known_folder_move = false },
            new { id = "dropbox", name = "Dropbox", installed = FileSafe(Path.Combine(pfx86, @"Dropbox\Client\Dropbox.exe")) || FileSafe(Path.Combine(pf, @"Dropbox\Client\Dropbox.exe")), running = ProcRunning("Dropbox"), known_folder_move = false }
        };
        return new { area = "sync", captured_at = PcJrStore.UtcNowIso(), status = "ok", clients };
    }

    private static object MeasureFolder(string tier, string id, string path, string policy)
    {
        if (!Directory.Exists(path))
            return new { tier, id, path, size_gb = 0.0, file_count = 0, policy, error = "" };
        long bytes = 0;
        int count = 0;
        try
        {
            foreach (var f in Directory.EnumerateFiles(path, "*", new EnumerationOptions { RecurseSubdirectories = true, IgnoreInaccessible = true }))
            {
                try { bytes += new FileInfo(f).Length; count++; } catch { }
            }
            return new { tier, id, path, size_gb = Math.Round(bytes / (1024.0 * 1024.0 * 1024.0), 3), file_count = count, policy, error = "" };
        }
        catch (Exception ex)
        {
            return new { tier, id, path, size_gb = 0.0, file_count = 0, policy, error = ex.Message };
        }
    }

    private static object ProbeStorage()
    {
        var local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        var categories = new[]
        {
            MeasureFolder("tier1", "user-temp", Path.GetTempPath(), "auto-prune-by-age"),
            MeasureFolder("tier1", "win-temp", @"C:\Windows\Temp", "auto-prune-by-age"),
            MeasureFolder("tier1", "crash-dumps", Path.Combine(local, "CrashDumps"), "auto-prune-by-age"),
            MeasureFolder("tier2", "wu-download", @"C:\Windows\SoftwareDistribution\Download", "tool-cleanup-only"),
            MeasureFolder("tier4", "win-installer", @"C:\Windows\Installer", "inspect-never-delete")
        };
        return new { area = "storage", captured_at = PcJrStore.UtcNowIso(), status = "ok", categories };
    }

    private static object ProbePerf()
    {
        double? diskFreeGb = null;
        try
        {
            var c = new DriveInfo("C");
            if (c.IsReady) diskFreeGb = Math.Round(c.AvailableFreeSpace / (1024.0 * 1024.0 * 1024.0), 2);
        }
        catch { }

        var top = new List<object>();
        try
        {
            foreach (var p in Process.GetProcesses()
                .OrderByDescending(x => { try { return x.WorkingSet64; } catch { return 0L; } })
                .Take(8))
            {
                try
                {
                    top.Add(new
                    {
                        name = p.ProcessName,
                        id = p.Id,
                        mem_mb = Math.Round(p.WorkingSet64 / (1024.0 * 1024.0), 1)
                    });
                }
                catch { }
                finally { p.Dispose(); }
            }
        }
        catch { }

        return new
        {
            area = "perf",
            captured_at = PcJrStore.UtcNowIso(),
            status = "ok",
            cpu_pct = (double?)null,
            mem_pct = (double?)null,
            disk_free_gb = diskFreeGb,
            top_processes = top
        };
    }

    private static object ProbeShortcuts()
    {
        var list = new List<object>();
        var locs = new[]
        {
            ("DesktopUser", Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory)),
            ("DesktopCommon", Environment.GetFolderPath(Environment.SpecialFolder.CommonDesktopDirectory)),
            ("StartMenuUser", Environment.GetFolderPath(Environment.SpecialFolder.Programs))
        };
        foreach (var (scope, dir) in locs)
        {
            if (string.IsNullOrEmpty(dir) || !Directory.Exists(dir)) continue;
            IEnumerable<string> files;
            try { files = Directory.EnumerateFiles(dir, "*.lnk", new EnumerationOptions { RecurseSubdirectories = true, IgnoreInaccessible = true }); }
            catch { continue; }
            foreach (var f in files)
            {
                bool runAdmin = false;
                try
                {
                    var header = new byte[22];
                    using var fs = File.OpenRead(f);
                    if (fs.Read(header, 0, header.Length) == header.Length)
                        runAdmin = (header[21] & 0x20) != 0;
                }
                catch { }
                list.Add(new { scope, name = Path.GetFileNameWithoutExtension(f), path = f, run_as_admin = runAdmin });
            }
        }
        return new { area = "shortcuts", captured_at = PcJrStore.UtcNowIso(), status = "ok", shortcuts = list };
    }
}
