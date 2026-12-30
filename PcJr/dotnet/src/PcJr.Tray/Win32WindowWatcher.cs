using System.Runtime.InteropServices;
using PcJr.Core.Config;
using PcJr.Core.WindowRules;

namespace PcJr.Tray;

internal sealed class Win32WindowWatcher : IDisposable
{
    private const uint QDC_ONLY_ACTIVE_PATHS = 0x00000002;
    private const uint DISPLAYCONFIG_DEVICE_INFO_GET_SOURCE_NAME = 1;
    private const uint MONITORINFOF_PRIMARY = 1;
    private const uint EVENT_OBJECT_SHOW = 0x8002;
    private const uint EVENT_SYSTEM_FOREGROUND = 0x0003;
    private const uint WINEVENT_OUTOFCONTEXT = 0x0000;
    private const uint WINEVENT_SKIPOWNPROCESS = 0x0002;
    private const int SW_RESTORE = 9;
    private const int SW_MAXIMIZE = 3;
    private const uint SWP_NOZORDER = 0x0004;
    private const uint SWP_NOACTIVATE = 0x0010;
    private const uint PROCESS_QUERY_LIMITED_INFORMATION = 0x1000;

    private readonly IReadOnlyList<WindowRule> _rules;
    private readonly WindowTracker _tracker = new();
    private WinEventDelegate? _hookProc;
    private nint _hookShow;
    private nint _hookFg;

    public bool IsRunning => _hookShow != 0 || _hookFg != 0;

    public Win32WindowWatcher(IReadOnlyList<WindowRule> rules)
    {
        _rules = rules;
    }

    public void Start()
    {
        if (IsRunning) return;
        // Seed existing windows so rules only apply to newly opened windows.
        EnumWindows((hwnd, _) =>
        {
            if (IsWindowVisible(hwnd))
            {
                var (proc, cls, title) = GetWindowInfo(hwnd);
                if (_rules.Any(r => MonitorSelector.MatchesRule(r, proc, cls, title)))
                    _tracker.ShouldApply(hwnd);
            }
            return true;
        }, 0);

        _hookProc = OnWinEvent;
        var flags = WINEVENT_OUTOFCONTEXT | WINEVENT_SKIPOWNPROCESS;
        _hookShow = SetWinEventHook(EVENT_OBJECT_SHOW, EVENT_OBJECT_SHOW, 0, _hookProc, 0, 0, flags);
        _hookFg = SetWinEventHook(EVENT_SYSTEM_FOREGROUND, EVENT_SYSTEM_FOREGROUND, 0, _hookProc, 0, 0, flags);
    }

    public void Stop()
    {
        if (_hookShow != 0) { UnhookWinEvent(_hookShow); _hookShow = 0; }
        if (_hookFg != 0) { UnhookWinEvent(_hookFg); _hookFg = 0; }
        _hookProc = null;
    }

    public void Dispose() => Stop();

    private void OnWinEvent(nint hHook, uint evType, nint hwnd, int idObject, int idChild, uint idEventThread, uint dwmsTime)
    {
        if (idObject != 0 || hwnd == 0 || !IsWindowVisible(hwnd)) return;
        var (proc, cls, title) = GetWindowInfo(hwnd);
        foreach (var rule in _rules)
        {
            if (!MonitorSelector.MatchesRule(rule, proc, cls, title)) continue;
            if (!_tracker.ShouldApply(hwnd)) return;

            var monitors = EnumerateMonitors();
            var target = MonitorSelector.Choose(monitors, rule.TargetMonitor, rule.Fallback);
            if (target is null) return;

            if (IsZoomed(hwnd)) ShowWindow(hwnd, SW_RESTORE);
            int w = Math.Min(1000, Math.Max(400, target.Width - 80));
            int h = Math.Min(700, Math.Max(300, target.Height - 80));
            SetWindowPos(hwnd, 0, target.Left + 20, target.Top + 20, w, h, SWP_NOZORDER | SWP_NOACTIVATE);
            if (rule.State.Equals("maximized", StringComparison.OrdinalIgnoreCase))
                ShowWindow(hwnd, SW_MAXIMIZE);
            return;
        }
    }

    public static List<MonitorInfo> EnumerateMonitors()
    {
        var internalMap = DetectInternalDisplayNames();
        var list = new List<MonitorInfo>();
        EnumDisplayMonitors(0, 0, (hMon, _, _, _) =>
        {
            var info = new MONITORINFOEXW { cbSize = (uint)Marshal.SizeOf<MONITORINFOEXW>() };
            if (GetMonitorInfoW(hMon, ref info))
            {
                var dev = info.szDevice;
                var tech = internalMap.TryGetValue(dev, out var t) ? t : "external";
                list.Add(new MonitorInfo(dev, info.rcWork.left, info.rcWork.top, info.rcWork.right, info.rcWork.bottom, (info.dwFlags & MONITORINFOF_PRIMARY) != 0, internalMap.ContainsKey(dev), tech));
            }
            return true;
        }, 0);
        return list;
    }

    private static Dictionary<string, string> DetectInternalDisplayNames()
    {
        var map = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        if (GetDisplayConfigBufferSizes(QDC_ONLY_ACTIVE_PATHS, out uint pathCount, out uint modeCount) != 0 || pathCount == 0)
            return map;

        var paths = new DISPLAYCONFIG_PATH_INFO[pathCount];
        var modes = new byte[64 * Math.Max(1, (int)modeCount)];
        if (QueryDisplayConfig(QDC_ONLY_ACTIVE_PATHS, ref pathCount, paths, ref modeCount, modes, 0) != 0)
            return map;

        for (int i = 0; i < pathCount; i++)
        {
            uint tech = paths[i].targetInfo.outputTechnology;
            string? techName = tech switch
            {
                0x00000006 => "LVDS",
                0x0000000B => "DisplayPortEmbedded",
                0x0000000D => "UDIEmbedded",
                0x80000000 => "Internal",
                _ => null
            };
            if (techName is null) continue;

            var src = new DISPLAYCONFIG_SOURCE_DEVICE_NAME
            {
                header = new DISPLAYCONFIG_DEVICE_INFO_HEADER
                {
                    type = DISPLAYCONFIG_DEVICE_INFO_GET_SOURCE_NAME,
                    size = (uint)Marshal.SizeOf<DISPLAYCONFIG_SOURCE_DEVICE_NAME>(),
                    adapterId = paths[i].sourceInfo.adapterId,
                    id = paths[i].sourceInfo.id
                }
            };
            if (DisplayConfigGetDeviceInfo(ref src) == 0)
                map[src.viewGdiDeviceName] = techName;
        }
        return map;
    }

    private static (string ProcName, string ClassName, string Title) GetWindowInfo(nint hwnd)
    {
        var clsBuf = new char[256];
        int clsLen = GetClassNameW(hwnd, clsBuf, clsBuf.Length);
        var cls = clsLen > 0 ? new string(clsBuf, 0, clsLen) : "";

        var titleBuf = new char[512];
        int titleLen = GetWindowTextW(hwnd, titleBuf, titleBuf.Length);
        var title = titleLen > 0 ? new string(titleBuf, 0, titleLen) : "";

        GetWindowThreadProcessId(hwnd, out uint pid);
        var proc = "";
        if (pid != 0)
        {
            var h = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid);
            if (h != 0)
            {
                try
                {
                    var pathBuf = new char[1024];
                    uint len = (uint)pathBuf.Length;
                    if (QueryFullProcessImageNameW(h, 0, pathBuf, ref len))
                        proc = Path.GetFileName(new string(pathBuf, 0, (int)len));
                }
                finally { CloseHandle(h); }
            }
        }
        return (proc, cls, title);
    }

    private delegate void WinEventDelegate(nint hHook, uint evType, nint hwnd, int idObject, int idChild, uint idEventThread, uint dwmsTime);
    private delegate bool EnumWindowsProc(nint hwnd, nint lParam);
    private delegate bool MonitorEnumProc(nint hMonitor, nint hdc, nint lprcMonitor, nint dwData);

    [StructLayout(LayoutKind.Sequential)] private struct LUID { public uint LowPart; public int HighPart; }
    [StructLayout(LayoutKind.Sequential)] private struct RATIONAL { public uint Numerator; public uint Denominator; }
    [StructLayout(LayoutKind.Sequential)] private struct PATH_SOURCE_INFO { public LUID adapterId; public uint id; public uint modeInfoIdx; public uint statusFlags; }
    [StructLayout(LayoutKind.Sequential)] private struct PATH_TARGET_INFO { public LUID adapterId; public uint id; public uint modeInfoIdx; public uint outputTechnology; public uint rotation; public uint scaling; public RATIONAL refreshRate; public uint scanLineOrdering; [MarshalAs(UnmanagedType.Bool)] public bool targetAvailable; public uint statusFlags; }
    [StructLayout(LayoutKind.Sequential)] private struct DISPLAYCONFIG_PATH_INFO { public PATH_SOURCE_INFO sourceInfo; public PATH_TARGET_INFO targetInfo; public uint flags; }
    [StructLayout(LayoutKind.Sequential)] private struct DISPLAYCONFIG_DEVICE_INFO_HEADER { public uint type; public uint size; public LUID adapterId; public uint id; }
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)] private struct DISPLAYCONFIG_SOURCE_DEVICE_NAME { public DISPLAYCONFIG_DEVICE_INFO_HEADER header; [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 32)] public string viewGdiDeviceName; }
    [StructLayout(LayoutKind.Sequential)] private struct RECT { public int left, top, right, bottom; }
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)] private struct MONITORINFOEXW { public uint cbSize; public RECT rcMonitor; public RECT rcWork; public uint dwFlags; [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 32)] public string szDevice; }

    [DllImport("user32.dll")] private static extern int GetDisplayConfigBufferSizes(uint flags, out uint pathCount, out uint modeCount);
    [DllImport("user32.dll")] private static extern int QueryDisplayConfig(uint flags, ref uint pathCount, [Out] DISPLAYCONFIG_PATH_INFO[] paths, ref uint modeCount, [Out] byte[] modes, nint topologyId);
    [DllImport("user32.dll")] private static extern int DisplayConfigGetDeviceInfo(ref DISPLAYCONFIG_SOURCE_DEVICE_NAME requestPacket);
    [DllImport("user32.dll")] private static extern bool EnumDisplayMonitors(nint hdc, nint clip, MonitorEnumProc proc, nint data);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern bool GetMonitorInfoW(nint hMonitor, ref MONITORINFOEXW info);
    [DllImport("user32.dll")] private static extern bool EnumWindows(EnumWindowsProc proc, nint lParam);
    [DllImport("user32.dll")] private static extern bool IsWindowVisible(nint hwnd);
    [DllImport("user32.dll")] private static extern bool IsZoomed(nint hwnd);
    [DllImport("user32.dll")] private static extern bool ShowWindow(nint hwnd, int nCmdShow);
    [DllImport("user32.dll")] private static extern bool SetWindowPos(nint hwnd, nint insertAfter, int x, int y, int cx, int cy, uint flags);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern int GetClassNameW(nint hwnd, [Out] char[] buf, int max);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern int GetWindowTextW(nint hwnd, [Out] char[] buf, int max);
    [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(nint hwnd, out uint pid);
    [DllImport("user32.dll")] private static extern nint SetWinEventHook(uint evMin, uint evMax, nint hMod, WinEventDelegate proc, uint idProc, uint idThread, uint flags);
    [DllImport("user32.dll")] private static extern bool UnhookWinEvent(nint hHook);
    [DllImport("kernel32.dll")] private static extern nint OpenProcess(uint access, bool inherit, uint pid);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] private static extern bool QueryFullProcessImageNameW(nint proc, uint flags, [Out] char[] buf, ref uint size);
    [DllImport("kernel32.dll")] private static extern bool CloseHandle(nint handle);
}
