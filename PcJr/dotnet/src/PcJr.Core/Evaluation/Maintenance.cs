using System.Diagnostics;
using System.Runtime.InteropServices;

namespace PcJr.Core.Evaluation;

public sealed record CleanupCandidate(string Category, string Path, long SizeBytes, double AgeDays);
public sealed record CleanupSummary(string Mode, string Tier, int Candidates, int Deleted, int SkippedLocked, double Mb);

public static class Maintenance
{
    public static List<(string Id, string Path)> DefaultTier1Paths()
    {
        var list = new List<(string, string)>();
        if (RuntimeInformation.IsOSPlatform(OSPlatform.Windows))
        {
            var temp = Path.GetTempPath();
            if (!string.IsNullOrEmpty(temp)) list.Add(("user-temp", temp));
            list.Add(("win-temp", @"C:\Windows\Temp"));
            var local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            if (!string.IsNullOrEmpty(local)) list.Add(("crash-dumps", Path.Combine(local, "CrashDumps")));
        }
        return list;
    }

    public static List<CleanupCandidate> PlanTier1(IEnumerable<(string Id, string Path)> roots, int maxAgeDays = 14, DateTimeOffset? now = null)
    {
        var current = now ?? DateTimeOffset.UtcNow;
        var cutoff = current.AddDays(-maxAgeDays);
        var result = new List<CleanupCandidate>();

        foreach (var (id, root) in roots)
        {
            if (string.IsNullOrWhiteSpace(root) || !Directory.Exists(root)) continue;
            var lower = root.Replace('/', '\\').ToLowerInvariant();
            if (lower.Contains(@"windows\installer")) continue; // Tier 4 safety guard

            IEnumerable<string> files;
            try
            {
                files = Directory.EnumerateFiles(root, "*", new EnumerationOptions { RecurseSubdirectories = true, IgnoreInaccessible = true });
            }
            catch { continue; }

            foreach (var file in files)
            {
                try
                {
                    var fi = new FileInfo(file);
                    if (fi.LastWriteTimeUtc <= cutoff.UtcDateTime)
                        result.Add(new CleanupCandidate(id, file, fi.Length, Math.Round((current.UtcDateTime - fi.LastWriteTimeUtc).TotalDays, 1)));
                }
                catch { }
            }
        }
        return result;
    }

    public static CleanupSummary ExecuteTier1(IReadOnlyList<CleanupCandidate> candidates, bool dryRun = true)
    {
        int deleted = 0, skipped = 0;
        long bytes = 0;
        foreach (var c in candidates)
        {
            if (dryRun) { bytes += c.SizeBytes; continue; }
            try
            {
                File.Delete(c.Path);
                deleted++;
                bytes += c.SizeBytes;
            }
            catch { skipped++; }
        }
        return new CleanupSummary(dryRun ? "dry-run" : "applied", "tier1", candidates.Count, deleted, skipped, Math.Round(bytes / (1024.0 * 1024.0), 2));
    }

    public static (string Mode, string Cmd, int ExitCode, string Output) RunTool(string fileName, string arguments, bool dryRun = true)
    {
        var display = $"{fileName} {arguments}";
        if (dryRun) return ("dry-run", display, 0, "");
        try
        {
            using var proc = Process.Start(new ProcessStartInfo(fileName, arguments)
            {
                RedirectStandardOutput = true,
                RedirectStandardError = true,
                UseShellExecute = false,
                CreateNoWindow = true
            });
            if (proc is null) return ("error", display, 1, "Failed to start process");
            proc.WaitForExit(600_000);
            var text = (proc.StandardOutput.ReadToEnd() + "\n" + proc.StandardError.ReadToEnd()).Trim();
            return ("applied", display, proc.ExitCode, text.Length > 1000 ? text[..1000] : text);
        }
        catch (Exception ex)
        {
            return ("error", display, 1, ex.Message);
        }
    }
}
