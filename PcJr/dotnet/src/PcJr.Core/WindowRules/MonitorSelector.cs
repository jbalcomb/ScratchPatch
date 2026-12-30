using PcJr.Core.Config;

namespace PcJr.Core.WindowRules;

public sealed record MonitorInfo(
    string DeviceName, int Left, int Top, int Right, int Bottom,
    bool IsPrimary, bool IsInternal, string OutputTech)
{
    public int Width => Math.Max(0, Right - Left);
    public int Height => Math.Max(0, Bottom - Top);
}

public static class MonitorSelector
{
    public static MonitorInfo? Choose(IReadOnlyList<MonitorInfo> monitors, string targetMonitor = "internal", string fallback = "primary")
    {
        if (monitors.Count == 0) return null;
        var target = targetMonitor.Trim().ToLowerInvariant();
        if (target == "internal")
        {
            var internalMon = monitors.FirstOrDefault(m => m.IsInternal);
            if (internalMon is not null) return internalMon;
        }
        else if (target == "primary")
        {
            var prim = monitors.FirstOrDefault(m => m.IsPrimary);
            if (prim is not null) return prim;
        }
        else
        {
            var named = monitors.FirstOrDefault(m => m.DeviceName.Equals(target, StringComparison.OrdinalIgnoreCase));
            if (named is not null) return named;
        }

        if (fallback.Trim().Equals("primary", StringComparison.OrdinalIgnoreCase))
            return monitors.FirstOrDefault(m => m.IsPrimary) ?? monitors[0];
        return monitors[0];
    }

    public static bool MatchesRule(WindowRule rule, string processName, string windowClass, string title = "")
    {
        if (!rule.Enabled) return false;
        var wp = rule.Process.Trim();
        var wc = rule.WindowClass.Trim();
        var wt = rule.TitleContains.Trim();
        if (wp.Length == 0 && wc.Length == 0 && wt.Length == 0) return false;

        if (wp.Length > 0)
        {
            var got = processName.Trim();
            var wpNoExt = wp.EndsWith(".exe", StringComparison.OrdinalIgnoreCase) ? wp[..^4] : wp;
            if (!got.Equals(wp, StringComparison.OrdinalIgnoreCase) && !got.Equals(wpNoExt, StringComparison.OrdinalIgnoreCase))
                return false;
        }
        if (wc.Length > 0 && !windowClass.Trim().Equals(wc, StringComparison.OrdinalIgnoreCase))
            return false;
        if (wt.Length > 0 && !title.Contains(wt, StringComparison.OrdinalIgnoreCase))
            return false;
        return true;
    }
}

public sealed class WindowTracker
{
    private readonly HashSet<nint> _seen = new();
    private readonly object _lock = new();

    public bool ShouldApply(nint hwnd)
    {
        lock (_lock) return _seen.Add(hwnd);
    }

    public void Prune(ISet<nint> alive)
    {
        lock (_lock) _seen.IntersectWith(alive);
    }
}
