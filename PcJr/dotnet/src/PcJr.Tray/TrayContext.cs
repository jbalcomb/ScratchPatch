using System.Diagnostics;
using System.Text.Json;
using PcJr.Core.Config;
using PcJr.Core.Evaluation;
using PcJr.Core.Probes;
using PcJr.Core.Service;
using PcJr.Core.Storage;
using Velopack;

namespace PcJr.Tray;

internal sealed class TrayContext : ApplicationContext
{
    private readonly NotifyIcon _icon;
    private readonly ToolStripMenuItem _statusItem;
    private readonly ToolStripMenuItem _watcherItem;
    private readonly Win32WindowWatcher _watcher;
    private readonly Win32HotkeyHost _hotkeys;
    private readonly PcJrConfig _cfg;
    private readonly PcJrStore _store;
    private readonly string _cliPath;
    private SettingsForm? _settingsForm;

    public TrayContext()
    {
        _cfg = ConfigLoader.Load(osName: "windows");
        _store = new PcJrStore(Path.Combine(ConfigLoader.DefaultDataDir(), "pcjr.sqlite3"));
        ClearCleanExitFlag();
        _cliPath = Path.Combine(AppContext.BaseDirectory, "pcjr.exe");
        _watcher = new Win32WindowWatcher(_cfg.WindowRules);
        _hotkeys = new Win32HotkeyHost(_cfg.Shortcuts);

        _statusItem = new ToolStripMenuItem("PcJr: loading...") { Enabled = false };
        _watcherItem = new ToolStripMenuItem("Start Window Watcher", null, (_, _) => ToggleWatcher());

        var menu = new ContextMenuStrip();
        menu.Items.Add(_statusItem);
        menu.Items.Add(new ToolStripSeparator());
        menu.Items.Add("Settings...", null, (_, _) => OpenSettings());
        menu.Items.Add("Run Inventory", null, (_, _) => _ = RunInventoryAsync());
        menu.Items.Add("Show Diff (Issues)", null, (_, _) => OpenCli("diff --only-issues --format fwv"));
        menu.Items.Add("Pending Updates Status", null, (_, _) => OpenCli("updates status"));
        menu.Items.Add("Check Smart-Home Devices", null, (_, _) => OpenCli("smarthome check --format fwv"));
        menu.Items.Add(_watcherItem);
        menu.Items.Add("Open Data Folder", null, (_, _) => OpenDataDir());
        menu.Items.Add(new ToolStripSeparator());
        menu.Items.Add("Check for App Updates", null, (_, _) => _ = CheckForAppUpdateAsync());
        menu.Items.Add("Exit", null, (_, _) => { WriteCleanExitFlag(); ExitThread(); });

        _icon = new NotifyIcon
        {
            Icon = SystemIcons.Information,
            Text = "PcJr",
            ContextMenuStrip = menu,
            Visible = true
        };
        _icon.DoubleClick += (_, _) => OpenSettings();

        // Auto-start window-on-open rules (File Explorer -> internal display, maximized)
        _watcher.Start();
        _watcherItem.Text = "Stop Window Watcher";

        RefreshSummary();
    }

    private void RefreshSummary()
    {
        var snaps = _store.LatestSnapshots(_cfg.Hostname);
        var findings = DiffEngine.EvaluateAll(_cfg, snaps);
        int ok = findings.Count(f => f.Status == "ok");
        int drift = findings.Count(f => f.Status == "drift");
        int warn = findings.Count(f => f.Status == "warn");
        bool pending = snaps.TryGetValue("updates", out var u) && u.TryGetProperty("pending_reboot", out var p) && p.ValueKind == JsonValueKind.True;

        var tip = $"PcJr: {ok} ok, {drift} drift, {warn} warn{(pending ? " [REBOOT]" : "")}";
        if (tip.Length > 63) tip = tip[..63];
        _icon.Text = tip;
        _statusItem.Text = tip;
        _icon.Icon = (pending || drift > 0 || warn > 0) ? SystemIcons.Warning : SystemIcons.Information;
    }

    private async Task RunInventoryAsync()
    {
        _statusItem.Text = "PcJr: scanning...";
        // Prefer the elevated background service over the locked-down Named Pipe when running.
        var svcResp = await ServiceProtocol.SendAsync("run-inventory", timeoutMs: 30_000);
        if (svcResp is not { Ok: true })
        {
            await Task.Run(() =>
            {
                foreach (var area in NativeWindowsProbes.Areas)
                {
                    var payload = NativeWindowsProbes.Run(area, _cfg);
                    using var doc = JsonDocument.Parse(JsonSerializer.Serialize(payload));
                    var st = doc.RootElement.TryGetProperty("status", out var s) ? s.GetString() ?? "unknown" : "unknown";
                    _store.SaveSnapshot(area, _cfg.Hostname, st, payload);
                }
            });
        }
        RefreshSummary();
        _icon.ShowBalloonTip(3000, "PcJr", _statusItem.Text, ToolTipIcon.Info);
    }

    private void OpenSettings()
    {
        if (_settingsForm is { IsDisposed: false })
        {
            _settingsForm.BringToFront();
            _settingsForm.Activate();
            return;
        }
        _settingsForm = new SettingsForm(_cfg, _store, () => _watcher.IsRunning, ToggleWatcher);
        _settingsForm.Show();
    }

    private void ToggleWatcher()
    {
        if (_watcher.IsRunning)
        {
            _watcher.Stop();
            _watcherItem.Text = "Start Window Watcher";
        }
        else
        {
            _watcher.Start();
            _watcherItem.Text = "Stop Window Watcher";
        }
    }

    private void OpenCli(string args)
    {
        var exe = File.Exists(_cliPath) ? _cliPath : "pcjr.exe";
        Process.Start(new ProcessStartInfo("powershell.exe", $"-NoExit -NoProfile -Command \"& '{exe}' {args}\"")
        {
            UseShellExecute = true
        });
    }

    private static void OpenDataDir()
    {
        var dir = ConfigLoader.DefaultDataDir();
        Directory.CreateDirectory(dir);
        Process.Start(new ProcessStartInfo(dir) { UseShellExecute = true });
    }

    private async Task CheckForAppUpdateAsync()
    {
        var feed = _cfg.Get("updates", "velopack_feed_url", "");
        if (string.IsNullOrWhiteSpace(feed))
        {
            _icon.ShowBalloonTip(4000, "PcJr Updates", "No Velopack feed URL configured in windows.ini yet.", ToolTipIcon.Info);
            return;
        }
        try
        {
            var mgr = new UpdateManager(feed);
            var info = await mgr.CheckForUpdatesAsync();
            if (info is null)
            {
                _icon.ShowBalloonTip(3000, "PcJr Updates", "You are on the latest version.", ToolTipIcon.Info);
                return;
            }
            _icon.ShowBalloonTip(4000, "PcJr Updates", $"Downloading v{info.TargetFullRelease.Version}...", ToolTipIcon.Info);
            await mgr.DownloadUpdatesAsync(info);
            mgr.ApplyUpdatesAndRestart(info);
        }
        catch (Exception ex)
        {
            _icon.ShowBalloonTip(5000, "PcJr Update Error", ex.Message, ToolTipIcon.Warning);
        }
    }

    private static string CleanExitFlagPath() => Path.Combine(ConfigLoader.DefaultDataDir(), "tray.stopped");

    private static void ClearCleanExitFlag()
    {
        try { File.Delete(CleanExitFlagPath()); } catch { }
    }

    private static void WriteCleanExitFlag()
    {
        try
        {
            var path = CleanExitFlagPath();
            var dir = Path.GetDirectoryName(path);
            if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);
            File.WriteAllText(path, PcJrStore.UtcNowIso());
        }
        catch { }
    }

    protected override void ExitThreadCore()
    {
        _watcher.Dispose();
        _hotkeys.Dispose();
        _icon.Visible = false;
        _icon.Dispose();
        base.ExitThreadCore();
    }
}
