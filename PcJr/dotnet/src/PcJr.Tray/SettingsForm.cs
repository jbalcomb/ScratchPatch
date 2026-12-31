using Microsoft.Win32;
using PcJr.Core.Alerts;
using PcJr.Core.Config;
using PcJr.Core.Evaluation;
using PcJr.Core.Storage;

namespace PcJr.Tray;

internal sealed class SettingsForm : Form
{
    private const string RunKeyPath = @"Software\Microsoft\Windows\CurrentVersion\Run";
    private const string RunValueName = "PcJrTray";

    private readonly PcJrConfig _cfg;
    private readonly PcJrStore _store;
    private readonly Func<bool> _isWatcherRunning;
    private readonly Action _toggleWatcher;

    private readonly NumericUpDown _monAc = MakeMinSpinner();
    private readonly NumericUpDown _monDc = MakeMinSpinner();
    private readonly NumericUpDown _sleepAc = MakeMinSpinner();
    private readonly NumericUpDown _sleepDc = MakeMinSpinner();
    private readonly NumericUpDown _lockMin = MakeMinSpinner();
    private readonly CheckBox _lockSecure = new() { Text = "Require password / lock on resume", AutoSize = true };
    private readonly Label _powerStatus = new() { AutoSize = true, ForeColor = Color.DimGray };

    private readonly TextBox _ntfyUrl = new() { Width = 480 };
    private readonly TextBox _ntfyTopic = new() { Width = 480 };
    private readonly TextBox _ntfyToken = new() { Width = 480, UseSystemPasswordChar = true };
    private readonly Label _alertStatus = new() { AutoSize = true, ForeColor = Color.DimGray };

    private readonly CheckBox _startupCheck = new() { Text = "Start PcJr Tray automatically when I sign in", AutoSize = true };
    private readonly CheckBox _watcherCheck = new() { Text = "Enable window-on-open watcher (File Explorer -> laptop screen, maximized)", AutoSize = true };

    public SettingsForm(PcJrConfig cfg, PcJrStore store, Func<bool> isWatcherRunning, Action toggleWatcher)
    {
        _cfg = cfg;
        _store = store;
        _isWatcherRunning = isWatcherRunning;
        _toggleWatcher = toggleWatcher;

        Text = "PcJr Settings";
        Size = new Size(590, 500);
        MinimumSize = new Size(540, 470);
        StartPosition = FormStartPosition.CenterScreen;
        FormBorderStyle = FormBorderStyle.Sizable;
        MaximizeBox = false;

        var tabs = new TabControl { Dock = DockStyle.Fill, Padding = new Point(10, 6) };
        tabs.TabPages.Add(BuildPowerTab());
        tabs.TabPages.Add(BuildAlertsTab());
        tabs.TabPages.Add(BuildBehaviorTab());

        var closeBtn = new Button { Text = "Close", DialogResult = DialogResult.Cancel, Anchor = AnchorStyles.Right | AnchorStyles.Bottom, Width = 90 };
        closeBtn.Click += (_, _) => Close();
        var footer = new Panel { Dock = DockStyle.Bottom, Height = 44, Padding = new Padding(12, 8, 12, 8) };
        closeBtn.Location = new Point(footer.Width - closeBtn.Width - 12, 8);
        footer.Controls.Add(closeBtn);
        footer.Resize += (_, _) => closeBtn.Location = new Point(footer.Width - closeBtn.Width - 12, 8);

        Controls.Add(tabs);
        Controls.Add(footer);
        CancelButton = closeBtn;

        LoadCurrentValues();
    }

    private static NumericUpDown MakeMinSpinner() => new()
    {
        Minimum = 0,
        Maximum = 1440,
        Width = 90,
        Increment = 5
    };

    private TabPage BuildPowerTab()
    {
        var page = new TabPage("Power & Screen") { Padding = new Padding(14) };
        var grid = new TableLayoutPanel { Dock = DockStyle.Top, AutoSize = true, ColumnCount = 2 };
        grid.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 62));
        grid.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 38));

        void AddRow(string label, Control ctl)
        {
            var row = grid.RowCount++;
            grid.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            grid.Controls.Add(new Label { Text = label, AutoSize = true, Anchor = AnchorStyles.Left, Margin = new Padding(0, 8, 8, 4) }, 0, row);
            ctl.Margin = new Padding(0, 4, 0, 4);
            grid.Controls.Add(ctl, 1, row);
        }

        AddRow("Screen blank timeout — Plugged in (min, 0 = never):", _monAc);
        AddRow("Screen blank timeout — On battery (min, 0 = never):", _monDc);
        AddRow("Sleep timeout — Plugged in (min, 0 = never):", _sleepAc);
        AddRow("Sleep timeout — On battery (min, 0 = never):", _sleepDc);
        AddRow("Screen lock / screensaver timeout (min, 0 = off):", _lockMin);
        grid.Controls.Add(_lockSecure, 0, grid.RowCount);
        grid.SetColumnSpan(_lockSecure, 2);
        grid.RowCount++;

        var applyBtn = new Button { Text = "Apply Power Settings", Width = 170, Height = 30, Margin = new Padding(0, 12, 0, 6) };
        applyBtn.Click += (_, _) => ApplyPower();

        var reloadBtn = new Button { Text = "Reload", Width = 90, Height = 30, Margin = new Padding(8, 12, 0, 6) };
        reloadBtn.Click += (_, _) => LoadPowerValues();

        var btnRow = new FlowLayoutPanel { AutoSize = true, FlowDirection = FlowDirection.LeftToRight };
        btnRow.Controls.Add(applyBtn);
        btnRow.Controls.Add(reloadBtn);

        var note = new Label
        {
            Text = "Applies to the active Windows power plan immediately (no admin required).",
            AutoSize = true,
            ForeColor = Color.DimGray,
            Margin = new Padding(0, 6, 0, 4)
        };

        var stack = new FlowLayoutPanel { Dock = DockStyle.Fill, FlowDirection = FlowDirection.TopDown, WrapContents = false, AutoScroll = true };
        stack.Controls.Add(grid);
        stack.Controls.Add(btnRow);
        stack.Controls.Add(note);
        _powerStatus.Margin = new Padding(0, 4, 0, 8);
        stack.Controls.Add(_powerStatus);
        page.Controls.Add(stack);
        return page;
    }

    private TabPage BuildAlertsTab()
    {
        var page = new TabPage("Alerts (ntfy)") { Padding = new Padding(14) };
        var stack = new FlowLayoutPanel { Dock = DockStyle.Fill, FlowDirection = FlowDirection.TopDown, WrapContents = false };

        stack.Controls.Add(new Label { Text = "ntfy Server URL (e.g. http://imustai:8080):", AutoSize = true, Margin = new Padding(0, 4, 0, 2) });
        stack.Controls.Add(_ntfyUrl);
        stack.Controls.Add(new Label { Text = "Topic:", AutoSize = true, Margin = new Padding(0, 8, 0, 2) });
        stack.Controls.Add(_ntfyTopic);
        stack.Controls.Add(new Label { Text = "Bearer Token (optional):", AutoSize = true, Margin = new Padding(0, 8, 0, 2) });
        stack.Controls.Add(_ntfyToken);

        var saveBtn = new Button { Text = "Save secrets.ini", Width = 140, Height = 30, Margin = new Padding(0, 12, 0, 6) };
        saveBtn.Click += (_, _) => SaveAlerts();
        var testBtn = new Button { Text = "Send Test Alert", Width = 130, Height = 30, Margin = new Padding(8, 12, 0, 6) };
        testBtn.Click += async (_, _) => await TestAlertAsync();

        var btns = new FlowLayoutPanel { AutoSize = true };
        btns.Controls.Add(saveBtn);
        btns.Controls.Add(testBtn);
        stack.Controls.Add(btns);

        stack.Controls.Add(new Label
        {
            Text = $"Stored at: {ConfigLoader.DefaultSecretsPath()}",
            AutoSize = true,
            ForeColor = Color.DimGray,
            Margin = new Padding(0, 6, 0, 4)
        });
        _alertStatus.MaximumSize = new Size(490, 0);
        stack.Controls.Add(_alertStatus);
        page.Controls.Add(stack);
        return page;
    }

    private TabPage BuildBehaviorTab()
    {
        var page = new TabPage("Behavior") { Padding = new Padding(14) };
        var stack = new FlowLayoutPanel { Dock = DockStyle.Fill, FlowDirection = FlowDirection.TopDown, WrapContents = false };

        _startupCheck.Margin = new Padding(0, 6, 0, 8);
        _startupCheck.CheckedChanged += (_, _) => SetRunAtStartup(_startupCheck.Checked);
        _watcherCheck.Margin = new Padding(0, 4, 0, 8);
        _watcherCheck.CheckedChanged += (_, _) =>
        {
            if (_watcherCheck.Checked != _isWatcherRunning())
                _toggleWatcher();
        };

        var svcStatus = "not-installed";
        try
        {
            using var sc = new System.ServiceProcess.ServiceController(PcJr.Core.Service.ServiceProtocol.ServiceName);
            svcStatus = $"{sc.Status} ({sc.StartType})";
        }
        catch { }
        var svcLabel = new Label
        {
            Text = $"Background service (PcJrService): {svcStatus}",
            AutoSize = true,
            ForeColor = Color.DimGray,
            Margin = new Padding(0, 2, 0, 10)
        };

        stack.Controls.Add(_startupCheck);
        stack.Controls.Add(_watcherCheck);
        stack.Controls.Add(svcLabel);

        var rulesHeader = new Label { Text = "Active Window & Hotkey Rules:", UseMnemonic = false, AutoSize = true, Font = new Font(Font, FontStyle.Bold), Margin = new Padding(0, 8, 0, 4) };
        stack.Controls.Add(rulesHeader);

        var box = new TextBox
        {
            Multiline = true,
            ReadOnly = true,
            ScrollBars = ScrollBars.Vertical,
            Width = 510,
            Height = 165
        };
        var lines = new List<string>();
        foreach (var wr in _cfg.WindowRules)
            lines.Add($"[Window] {wr.Id}: {wr.Process} -> {wr.TargetMonitor} (fallback: {wr.Fallback}), {wr.State}");
        foreach (var sc in _cfg.Shortcuts)
            lines.Add($"[Hotkey] {sc.Id}: {sc.Hotkey} -> {sc.Target} ({(sc.RunAsAdmin ? sc.ElevationMode : "normal")})");
        box.Text = lines.Count > 0 ? string.Join(Environment.NewLine, lines) : "(no rules loaded)";
        stack.Controls.Add(box);

        page.Controls.Add(stack);
        return page;
    }

    private void LoadCurrentValues()
    {
        LoadPowerValues();
        var secrets = ConfigLoader.LoadSecrets();
        _ntfyUrl.Text = secrets.NtfyUrl;
        _ntfyTopic.Text = secrets.NtfyTopic;
        _ntfyToken.Text = secrets.NtfyToken;
        _startupCheck.Checked = IsRunAtStartupEnabled();
        _watcherCheck.Checked = _isWatcherRunning();
    }

    private void LoadPowerValues()
    {
        var snap = PowerSettings.ReadCurrent();
        _monAc.Value = Clamp(snap.MonitorTimeoutAcMin ?? 0);
        _monDc.Value = Clamp(snap.MonitorTimeoutDcMin ?? 0);
        _sleepAc.Value = Clamp(snap.SleepTimeoutAcMin ?? 0);
        _sleepDc.Value = Clamp(snap.SleepTimeoutDcMin ?? 0);
        _lockMin.Value = Clamp(snap.LockTimeoutMin ?? 0);
        _lockSecure.Checked = snap.LockOnResume;
        _powerStatus.Text = string.IsNullOrEmpty(snap.Error) ? "Loaded current Windows power settings." : snap.Error;
    }

    private static decimal Clamp(int v) => Math.Min(1440, Math.Max(0, v));

    private void ApplyPower()
    {
        var (ok, err) = PowerSettings.Apply(
            monitorAcMin: (int)_monAc.Value,
            monitorDcMin: (int)_monDc.Value,
            sleepAcMin: (int)_sleepAc.Value,
            sleepDcMin: (int)_sleepDc.Value,
            lockTimeoutMin: (int)_lockMin.Value,
            lockOnResume: _lockSecure.Checked);
        _powerStatus.ForeColor = ok ? Color.DarkGreen : Color.Firebrick;
        _powerStatus.Text = ok ? "Saved and applied to Windows power settings." : $"Error: {err}";
    }

    private void SaveAlerts()
    {
        try
        {
            var path = ConfigLoader.DefaultSecretsPath();
            var dir = Path.GetDirectoryName(path);
            if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);
            var content = $"""
                [ntfy]
                url = {_ntfyUrl.Text.Trim()}
                topic = {_ntfyTopic.Text.Trim()}
                token = {_ntfyToken.Text.Trim()}
                """;
            File.WriteAllText(path, content + Environment.NewLine);
            _alertStatus.ForeColor = Color.DarkGreen;
            _alertStatus.Text = "Saved secrets.ini.";
        }
        catch (UnauthorizedAccessException)
        {
            _alertStatus.ForeColor = Color.Firebrick;
            _alertStatus.Text = $"Access denied writing {ConfigLoader.DefaultSecretsPath()} — run pcjr service install --yes (or grant Modify on that folder).";
        }
        catch (Exception ex)
        {
            _alertStatus.ForeColor = Color.Firebrick;
            _alertStatus.Text = $"Save failed: {ex.Message}";
        }
    }

    private async Task TestAlertAsync()
    {
        _alertStatus.ForeColor = Color.DimGray;
        _alertStatus.Text = "Sending test alert...";
        var secrets = new Secrets(_ntfyUrl.Text.Trim().TrimEnd('/'), _ntfyTopic.Text.Trim(), _ntfyToken.Text.Trim());
        var client = new NtfyClient(secrets, _store, _cfg);
        var res = await client.SendAsync("info", "PcJr test alert", "Test notification from PcJr Settings.", force: true);
        _alertStatus.ForeColor = res.Delivered ? Color.DarkGreen : Color.Firebrick;
        _alertStatus.Text = res.Delivered
            ? $"Delivered (HTTP {res.StatusCode}, {res.Attempts} attempt(s))."
            : $"Not delivered: {res.Error}";
    }

    private static bool IsRunAtStartupEnabled()
    {
        try
        {
            using var k = Registry.CurrentUser.OpenSubKey(RunKeyPath);
            return k?.GetValue(RunValueName) is not null;
        }
        catch { return false; }
    }

    private static void SetRunAtStartup(bool enable)
    {
        try
        {
            using var k = Registry.CurrentUser.CreateSubKey(RunKeyPath, writable: true);
            if (enable)
                k.SetValue(RunValueName, $"\"{Application.ExecutablePath}\"", RegistryValueKind.String);
            else
                k.DeleteValue(RunValueName, throwOnMissingValue: false);
        }
        catch { }
    }
}
