using System.Diagnostics;
using System.Runtime.InteropServices;
using PcJr.Core.Config;
using PcJr.Core.Hotkeys;

namespace PcJr.Tray;

internal sealed class Win32HotkeyHost : NativeWindow, IDisposable
{
    private const int WM_HOTKEY = 0x0312;
    private readonly Dictionary<int, ShortcutRule> _bindings = new();

    public Win32HotkeyHost(IReadOnlyList<ShortcutRule> shortcuts)
    {
        CreateHandle(new CreateParams());
        int id = 1;
        foreach (var sc in shortcuts)
        {
            if (!sc.Enabled || string.IsNullOrWhiteSpace(sc.Hotkey)) continue;
            try
            {
                var (mods, vk) = HotkeySpec.Parse(sc.Hotkey);
                if (RegisterHotKey(Handle, id, mods, vk))
                {
                    _bindings[id] = sc;
                    id++;
                }
            }
            catch { }
        }
    }

    protected override void WndProc(ref Message m)
    {
        if (m.Msg == WM_HOTKEY && _bindings.TryGetValue(m.WParam.ToInt32(), out var sc))
        {
            Launch(sc);
            return;
        }
        base.WndProc(ref m);
    }

    private static void Launch(ShortcutRule sc)
    {
        if (sc.RunAsAdmin && sc.ElevationMode.Equals("scheduled-task", StringComparison.OrdinalIgnoreCase) && !string.IsNullOrWhiteSpace(sc.TaskName))
        {
            var (safe, _) = HotkeySpec.ValidateElevationTarget(sc.Target);
            if (safe)
            {
                try
                {
                    using var q = Process.Start(new ProcessStartInfo("schtasks.exe", $"/run /tn \"{sc.TaskName}\"") { CreateNoWindow = true, UseShellExecute = false });
                    q?.WaitForExit(5000);
                    if (q is not null && q.ExitCode == 0) return;
                }
                catch { }
            }
        }

        try
        {
            Process.Start(new ProcessStartInfo(sc.Target, sc.Arguments)
            {
                WorkingDirectory = string.IsNullOrWhiteSpace(sc.WorkingDir) ? "" : sc.WorkingDir,
                UseShellExecute = true,
                Verb = sc.RunAsAdmin ? "runas" : ""
            });
        }
        catch { }
    }

    public void Dispose()
    {
        foreach (var id in _bindings.Keys)
            UnregisterHotKey(Handle, id);
        _bindings.Clear();
        DestroyHandle();
    }

    [DllImport("user32.dll")] private static extern bool RegisterHotKey(nint hWnd, int id, uint fsModifiers, uint vk);
    [DllImport("user32.dll")] private static extern bool UnregisterHotKey(nint hWnd, int id);
}
