using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Runtime.Versioning;
using System.Text.RegularExpressions;

namespace PcJr.Core.Evaluation;

public sealed record LockHolder(
    int Pid,
    string Name,
    string Source,
    bool Protected,
    string CommandLine);

public static class FileLockFinder
{
    private static readonly HashSet<string> ProtectedNames = new(StringComparer.OrdinalIgnoreCase)
    {
        "system", "idle", "smss", "csrss", "wininit", "services",
        "lsass", "winlogon", "svchost", "dwm", "fontdrvhost", "registry"
    };

    public static bool IsProtectedProcess(string name, int pid, int currentPid)
    {
        if (pid <= 4 || pid == currentPid) return true;
        var clean = name.EndsWith(".exe", StringComparison.OrdinalIgnoreCase) ? name[..^4] : name;
        return ProtectedNames.Contains(clean);
    }

    public static bool CommandLineReferencesPath(string? commandLine, string targetPath)
    {
        if (string.IsNullOrWhiteSpace(commandLine) || string.IsNullOrWhiteSpace(targetPath))
            return false;
        var normCmd = commandLine.Replace('/', '\\').ToLowerInvariant();
        var normTarget = Path.GetFullPath(targetPath).TrimEnd('\\').Replace('/', '\\').ToLowerInvariant();
        return normCmd.Contains(normTarget, StringComparison.Ordinal);
    }

    public static List<LockHolder> ParseHandleOutput(string output, int currentPid)
    {
        // Format: "powershell.exe     pid: 16208  type: File           123: C:\Users\..."
        var list = new List<LockHolder>();
        var rx = new Regex(@"^(?<name>\S+)\s+pid:\s+(?<pid>\d+)\s+type:", RegexOptions.Compiled | RegexOptions.IgnoreCase);
        foreach (var line in output.Split('\n', StringSplitOptions.RemoveEmptyEntries))
        {
            var m = rx.Match(line.Trim());
            if (!m.Success) continue;
            var name = m.Groups["name"].Value;
            if (!int.TryParse(m.Groups["pid"].Value, out var pid)) continue;
            list.Add(new LockHolder(pid, name, "handle.exe", IsProtectedProcess(name, pid, currentPid), ""));
        }
        return list;
    }

    public static List<LockHolder> FindLockers(string path)
    {
        if (!RuntimeInformation.IsOSPlatform(OSPlatform.Windows))
            return new();

        var fullPath = Path.GetFullPath(path);
        var selfPid = Environment.ProcessId;
        var byPid = new Dictionary<int, LockHolder>();

        void Merge(LockHolder h)
        {
            if (byPid.TryGetValue(h.Pid, out var existing))
            {
                var cmd = string.IsNullOrEmpty(existing.CommandLine) ? h.CommandLine : existing.CommandLine;
                var src = existing.Source.Contains(h.Source, StringComparison.Ordinal) ? existing.Source : $"{existing.Source}+{h.Source}";
                byPid[h.Pid] = existing with { Source = src, CommandLine = cmd };
            }
            else
            {
                byPid[h.Pid] = h;
            }
        }

        // 1. Restart Manager API (exact file locks, built into Windows)
        if (File.Exists(fullPath))
        {
            foreach (var pid in QueryRestartManager(fullPath))
            {
                var name = TryGetProcessName(pid);
                Merge(new LockHolder(pid, name, "RestartManager", IsProtectedProcess(name, pid, selfPid), TryGetCommandLine(pid)));
            }
        }

        // 2. Sysinternals handle64.exe / handle.exe if installed (works on directories too)
        foreach (var handleExe in new[] { "handle64.exe", "handle.exe" })
        {
            var outText = TryRunHandle(handleExe, fullPath);
            if (!string.IsNullOrEmpty(outText))
            {
                foreach (var h in ParseHandleOutput(outText, selfPid))
                    Merge(h with { CommandLine = TryGetCommandLine(h.Pid) });
                break;
            }
        }

        // 3. Process command lines referencing this file or directory (catches -NoExit shells holding a ref)
        var procRows = QueryProcessCommandLines();
        var parentPid = procRows.FirstOrDefault(r => r.Pid == selfPid).ParentPid;
        foreach (var (pid, ppid, name, cmdLine) in procRows)
        {
            if (pid == selfPid || pid == parentPid) continue;
            if (!CommandLineReferencesPath(cmdLine, fullPath)) continue;
            Merge(new LockHolder(pid, name, "CommandLine", IsProtectedProcess(name, pid, selfPid), cmdLine));
        }

        return byPid.Values.OrderBy(h => h.Protected).ThenBy(h => h.Name).ThenBy(h => h.Pid).ToList();
    }

    public static List<Dictionary<string, object?>> PlanOrKill(
        IReadOnlyList<LockHolder> holders,
        int? onlyPid = null,
        bool execute = false,
        Func<int, (bool Ok, string Error)>? killFn = null)
    {
        var killer = killFn ?? DefaultKill;
        var rows = new List<Dictionary<string, object?>>();

        foreach (var h in holders)
        {
            if (onlyPid.HasValue && h.Pid != onlyPid.Value) continue;
            string action;
            string err = "";
            if (h.Protected)
            {
                action = "skipped-protected";
                err = "Protected system or self process";
            }
            else if (!execute)
            {
                action = "dry-run";
            }
            else
            {
                var (ok, kErr) = killer(h.Pid);
                action = ok ? "killed" : "failed";
                err = kErr;
            }
            rows.Add(new Dictionary<string, object?>
            {
                ["pid"] = h.Pid,
                ["name"] = h.Name,
                ["source"] = h.Source,
                ["protected"] = h.Protected,
                ["action"] = action,
                ["error"] = err,
                ["command_line"] = h.CommandLine
            });
        }
        return rows;
    }

    private static (bool Ok, string Error) DefaultKill(int pid)
    {
        try
        {
            using var p = Process.GetProcessById(pid);
            p.Kill(entireProcessTree: false);
            p.WaitForExit(5000);
            return (true, "");
        }
        catch (Exception ex) { return (false, ex.Message); }
    }

    private static string TryGetProcessName(int pid)
    {
        try { using var p = Process.GetProcessById(pid); return p.ProcessName; }
        catch { return "<exited>"; }
    }

    private static string TryRunHandle(string exe, string path)
    {
        try
        {
            using var proc = Process.Start(new ProcessStartInfo(exe, $"-nobanner -accepteula \"{path}\"")
            {
                RedirectStandardOutput = true,
                RedirectStandardError = true,
                UseShellExecute = false,
                CreateNoWindow = true
            });
            if (proc is null) return "";
            var txt = proc.StandardOutput.ReadToEnd();
            proc.WaitForExit(8000);
            return proc.ExitCode == 0 ? txt : "";
        }
        catch { return ""; }
    }

    [SupportedOSPlatform("windows")]
    private static List<(int Pid, int ParentPid, string Name, string CmdLine)> QueryProcessCommandLines()
    {
        var list = new List<(int, int, string, string)>();
        try
        {
            // PowerShell CIM query outputs clean TSV-safe JSON without needing System.Management NuGet package.
            using var proc = Process.Start(new ProcessStartInfo("powershell.exe",
                "-NoProfile -NonInteractive -Command \"Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,Name,CommandLine | ConvertTo-Json -Compress\"")
            {
                RedirectStandardOutput = true,
                RedirectStandardError = true,
                UseShellExecute = false,
                CreateNoWindow = true
            });
            if (proc is null) return list;
            var json = proc.StandardOutput.ReadToEnd();
            proc.WaitForExit(10000);
            if (proc.ExitCode != 0 || string.IsNullOrWhiteSpace(json)) return list;

            using var doc = System.Text.Json.JsonDocument.Parse(json);
            var items = doc.RootElement.ValueKind == System.Text.Json.JsonValueKind.Array
                ? doc.RootElement.EnumerateArray()
                : Enumerable.Repeat(doc.RootElement, 1);

            foreach (var item in items)
            {
                if (!item.TryGetProperty("ProcessId", out var pidEl)) continue;
                var pid = pidEl.GetInt32();
                var ppid = item.TryGetProperty("ParentProcessId", out var ppEl) && ppEl.ValueKind == System.Text.Json.JsonValueKind.Number
                    ? ppEl.GetInt32()
                    : -1;
                var name = item.TryGetProperty("Name", out var nEl) ? nEl.GetString() ?? "" : "";
                var cmd = item.TryGetProperty("CommandLine", out var cEl) && cEl.ValueKind == System.Text.Json.JsonValueKind.String
                    ? cEl.GetString() ?? ""
                    : "";
                list.Add((pid, ppid, name, cmd));
            }
        }
        catch { }
        return list;
    }

    private static string TryGetCommandLine(int pid)
    {
        if (!RuntimeInformation.IsOSPlatform(OSPlatform.Windows)) return "";
        try
        {
            using var proc = Process.Start(new ProcessStartInfo("powershell.exe",
                $"-NoProfile -NonInteractive -Command \"(Get-CimInstance Win32_Process -Filter 'ProcessId={pid}').CommandLine\"")
            {
                RedirectStandardOutput = true,
                RedirectStandardError = true,
                UseShellExecute = false,
                CreateNoWindow = true
            });
            if (proc is null) return "";
            var txt = proc.StandardOutput.ReadToEnd().Trim();
            proc.WaitForExit(5000);
            return txt;
        }
        catch { return ""; }
    }

    // ---- Windows Restart Manager P/Invoke ----
    private const int RmRebootReasonNone = 0;
    private const int ERROR_MORE_DATA = 234;

    [StructLayout(LayoutKind.Sequential)]
    private struct RM_UNIQUE_PROCESS
    {
        public int dwProcessId;
        public System.Runtime.InteropServices.ComTypes.FILETIME ProcessStartTime;
    }

    private enum RM_APP_TYPE
    {
        RmUnknownApp = 0, RmMainWindow = 1, RmOtherWindow = 2,
        RmService = 3, RmExplorer = 4, RmConsole = 5, RmCritical = 1000
    }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    private struct RM_PROCESS_INFO
    {
        public RM_UNIQUE_PROCESS Process;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 256)] public string strAppName;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 64)] public string strServiceShortName;
        public RM_APP_TYPE ApplicationType;
        public uint AppStatus;
        public uint TSSessionId;
        [MarshalAs(UnmanagedType.Bool)] public bool bRestartable;
    }

    [DllImport("rstrtmgr.dll", CharSet = CharSet.Unicode)]
    private static extern int RmStartSession(out uint pSessionHandle, int dwSessionFlags, string strSessionKey);

    [DllImport("rstrtmgr.dll")]
    private static extern int RmEndSession(uint pSessionHandle);

    [DllImport("rstrtmgr.dll", CharSet = CharSet.Unicode)]
    private static extern int RmRegisterResources(uint pSessionHandle, uint nFiles, string[] rgsFilenames, uint nApplications, nint rgApplications, uint nServices, nint rgsServiceNames);

    [DllImport("rstrtmgr.dll")]
    private static extern int RmGetList(uint dwSessionHandle, out uint pnProcInfoNeeded, ref uint pnProcInfo, [In, Out] RM_PROCESS_INFO[]? rgAffectedApps, ref uint lpdwRebootReasons);

    private static List<int> QueryRestartManager(string filePath)
    {
        var pids = new List<int>();
        if (RmStartSession(out uint handle, 0, Guid.NewGuid().ToString("N")) != 0)
            return pids;
        try
        {
            if (RmRegisterResources(handle, 1, new[] { filePath }, 0, 0, 0, 0) != 0)
                return pids;

            uint needed = 0, count = 0, reason = RmRebootReasonNone;
            int rc = RmGetList(handle, out needed, ref count, null, ref reason);
            if (rc == ERROR_MORE_DATA && needed > 0)
            {
                var infos = new RM_PROCESS_INFO[needed];
                count = needed;
                rc = RmGetList(handle, out needed, ref count, infos, ref reason);
                if (rc == 0)
                    for (int i = 0; i < count; i++)
                        pids.Add(infos[i].Process.dwProcessId);
            }
        }
        finally { RmEndSession(handle); }
        return pids;
    }
}
