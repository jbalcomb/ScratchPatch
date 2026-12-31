using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Runtime.Versioning;
using System.Text.RegularExpressions;
using Microsoft.Win32;

namespace PcJr.Core.Evaluation;

public sealed record PowerSnapshot(
    int? MonitorTimeoutAcMin,
    int? MonitorTimeoutDcMin,
    int? SleepTimeoutAcMin,
    int? SleepTimeoutDcMin,
    int? LockTimeoutMin,
    bool LockOnResume,
    string Error = "");

public static class PowerSettings
{
    private static readonly Regex HexSettingRegex = new(
        @"Current (AC|DC) Power Setting Index:\s*0x([0-9a-fA-F]+)",
        RegexOptions.Compiled | RegexOptions.IgnoreCase);

    public static (int? AcMin, int? DcMin) ParsePowerCfgSeconds(string output)
    {
        int? ac = null, dc = null;
        foreach (Match m in HexSettingRegex.Matches(output))
        {
            if (int.TryParse(m.Groups[2].Value, System.Globalization.NumberStyles.HexNumber, null, out var seconds))
            {
                int mins = seconds / 60;
                if (m.Groups[1].Value.Equals("AC", StringComparison.OrdinalIgnoreCase)) ac = mins;
                else dc = mins;
            }
        }
        return (ac, dc);
    }

    public static string BuildPowerCfgChangeArgs(string setting, int minutes, bool onBattery)
    {
        var key = setting.ToLowerInvariant() switch
        {
            "monitor" or "screen" or "blank" => onBattery ? "monitor-timeout-dc" : "monitor-timeout-ac",
            "sleep" or "standby" => onBattery ? "standby-timeout-dc" : "standby-timeout-ac",
            _ => throw new ArgumentException($"Unsupported power setting: {setting}")
        };
        if (minutes < 0) throw new ArgumentOutOfRangeException(nameof(minutes), "Minutes must be >= 0 (0 = never)");
        return $"/change {key} {minutes}";
    }

    public static PowerSnapshot ReadCurrent()
    {
        if (!RuntimeInformation.IsOSPlatform(OSPlatform.Windows))
            return new PowerSnapshot(null, null, null, null, null, false, "Power settings are Windows-only");

        var (monAc, monDc) = QueryPowerCfg("SUB_VIDEO", "VIDEOIDLE");
        var (slpAc, slpDc) = QueryPowerCfg("SUB_SLEEP", "STANDBYIDLE");
        var (lockMin, lockSecure) = ReadScreenLockWindows();
        return new PowerSnapshot(monAc, monDc, slpAc, slpDc, lockMin, lockSecure);
    }

    public static (bool Ok, string Error) Apply(
        int? monitorAcMin = null,
        int? monitorDcMin = null,
        int? sleepAcMin = null,
        int? sleepDcMin = null,
        int? lockTimeoutMin = null,
        bool? lockOnResume = null)
    {
        if (!RuntimeInformation.IsOSPlatform(OSPlatform.Windows))
            return (false, "Power settings are Windows-only");

        var errors = new List<string>();
        void Change(string setting, int minutes, bool dc)
        {
            var (ok, err) = RunPowerCfg(BuildPowerCfgChangeArgs(setting, minutes, dc));
            if (!ok) errors.Add(err);
        }

        if (monitorAcMin.HasValue) Change("monitor", monitorAcMin.Value, false);
        if (monitorDcMin.HasValue) Change("monitor", monitorDcMin.Value, true);
        if (sleepAcMin.HasValue) Change("sleep", sleepAcMin.Value, false);
        if (sleepDcMin.HasValue) Change("sleep", sleepDcMin.Value, true);

        if (lockTimeoutMin.HasValue || lockOnResume.HasValue)
        {
            var (ok, err) = WriteScreenLockWindows(lockTimeoutMin, lockOnResume);
            if (!ok) errors.Add(err);
        }

        return (errors.Count == 0, string.Join("; ", errors));
    }

    private static (int? AcMin, int? DcMin) QueryPowerCfg(string subgroup, string setting)
    {
        try
        {
            using var proc = Process.Start(new ProcessStartInfo("powercfg.exe", $"/query SCHEME_CURRENT {subgroup} {setting}")
            {
                RedirectStandardOutput = true,
                RedirectStandardError = true,
                UseShellExecute = false,
                CreateNoWindow = true
            });
            if (proc is null) return (null, null);
            var stdout = proc.StandardOutput.ReadToEnd();
            proc.WaitForExit(5000);
            return proc.ExitCode == 0 ? ParsePowerCfgSeconds(stdout) : (null, null);
        }
        catch { return (null, null); }
    }

    private static (bool Ok, string Error) RunPowerCfg(string args)
    {
        try
        {
            using var proc = Process.Start(new ProcessStartInfo("powercfg.exe", args)
            {
                RedirectStandardOutput = true,
                RedirectStandardError = true,
                UseShellExecute = false,
                CreateNoWindow = true
            });
            if (proc is null) return (false, "Failed to start powercfg.exe");
            var output = proc.StandardOutput.ReadToEnd() + proc.StandardError.ReadToEnd();
            proc.WaitForExit(5000);
            return proc.ExitCode == 0 ? (true, "") : (false, output.Trim());
        }
        catch (Exception ex) { return (false, ex.Message); }
    }

    [SupportedOSPlatform("windows")]
    private static (int? LockMin, bool LockSecure) ReadScreenLockWindows()
    {
        try
        {
            using var k = Registry.CurrentUser.OpenSubKey(@"Control Panel\Desktop");
            if (k is null) return (null, false);
            int? mins = null;
            if (int.TryParse(k.GetValue("ScreenSaveTimeOut")?.ToString(), out var secs) && secs >= 0)
                mins = secs / 60;
            bool secure = k.GetValue("ScreenSaverIsSecure")?.ToString() == "1";
            return (mins, secure);
        }
        catch { return (null, false); }
    }

    [SupportedOSPlatform("windows")]
    private static (bool Ok, string Error) WriteScreenLockWindows(int? lockTimeoutMin, bool? lockOnResume)
    {
        try
        {
            using var k = Registry.CurrentUser.CreateSubKey(@"Control Panel\Desktop", writable: true);
            if (lockTimeoutMin.HasValue)
            {
                int secs = Math.Max(0, lockTimeoutMin.Value) * 60;
                k.SetValue("ScreenSaveTimeOut", secs.ToString(), RegistryValueKind.String);
                k.SetValue("ScreenSaveActive", secs > 0 ? "1" : "0", RegistryValueKind.String);
            }
            if (lockOnResume.HasValue)
                k.SetValue("ScreenSaverIsSecure", lockOnResume.Value ? "1" : "0", RegistryValueKind.String);
            return (true, "");
        }
        catch (Exception ex) { return (false, ex.Message); }
    }
}
