using System.IO.Pipes;
using System.Security.AccessControl;
using System.Security.Principal;
using System.Text;
using System.Text.Json;
using PcJr.Core.Alerts;
using PcJr.Core.Config;
using PcJr.Core.Evaluation;
using PcJr.Core.Probes;
using PcJr.Core.Service;
using PcJr.Core.Storage;

namespace PcJr.Service;

internal sealed class PcJrWorker : BackgroundService
{
    private readonly ILogger<PcJrWorker> _logger;
    private readonly SemaphoreSlim _scanLock = new(1, 1);
    private DateTimeOffset _lastTrayLaunch = DateTimeOffset.MinValue;
    private string? _lastScanAt;
    private int _lastDrift;
    private int _lastWarn;
    private bool _lastPendingReboot;

    public PcJrWorker(ILogger<PcJrWorker> logger)
    {
        _logger = logger;
    }

    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        var pipeTask = RunPipeServerAsync(stoppingToken);
        var watchdogTask = RunTrayWatchdogAsync(stoppingToken);
        _logger.LogInformation("PcJrService started (data dir: {DataDir})", ConfigLoader.DefaultDataDir());

        // Initial scan shortly after boot so logon tray gets fresh state quickly.
        await Task.Delay(TimeSpan.FromSeconds(5), stoppingToken).ConfigureAwait(false);

        while (!stoppingToken.IsCancellationRequested)
        {
            var cfg = ConfigLoader.Load(osName: "windows");
            var intervalMin = Math.Max(5, cfg.GetInt("service", "interval_minutes", 60));
            try
            {
                await RunScanAndAlertAsync(stoppingToken).ConfigureAwait(false);
            }
            catch (OperationCanceledException) when (stoppingToken.IsCancellationRequested)
            {
                break;
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "Scheduled PcJrService scan failed");
            }

            try { await Task.Delay(TimeSpan.FromMinutes(intervalMin), stoppingToken).ConfigureAwait(false); }
            catch (OperationCanceledException) { break; }
        }

        await Task.WhenAll(pipeTask, watchdogTask).ConfigureAwait(false);
    }

    private async Task RunTrayWatchdogAsync(CancellationToken ct)
    {
        var trayExe = Path.Combine(AppContext.BaseDirectory, "PcJrTray.exe");
        var cooldown = TimeSpan.FromSeconds(30);
        while (!ct.IsCancellationRequested)
        {
            try
            {
                var cfg = ConfigLoader.Load(osName: "windows");
                var keepRunning = cfg.GetBool("service", "keep_tray_running", true);
                var elapsed = DateTimeOffset.UtcNow - _lastTrayLaunch;
                var (launched, reason) = TrayWatchdog.TryEnsureRunning(trayExe, keepRunning, elapsed, cooldown);
                if (launched)
                {
                    _lastTrayLaunch = DateTimeOffset.UtcNow;
                    _logger.LogInformation("Tray watchdog: {Reason}", reason);
                }
            }
            catch (Exception ex)
            {
                _logger.LogWarning(ex, "Tray watchdog check failed");
            }

            try { await Task.Delay(TimeSpan.FromSeconds(15), ct).ConfigureAwait(false); }
            catch (OperationCanceledException) { break; }
        }
    }

    private async Task<ServiceResponse> RunScanAndAlertAsync(CancellationToken ct)
    {
        await _scanLock.WaitAsync(ct).ConfigureAwait(false);
        try
        {
            var cfg = ConfigLoader.Load(osName: "windows");
            var dataDir = ConfigLoader.DefaultDataDir();
            var store = new PcJrStore(Path.Combine(dataDir, "pcjr.sqlite3"));

            foreach (var area in NativeWindowsProbes.Areas)
            {
                ct.ThrowIfCancellationRequested();
                var payload = NativeWindowsProbes.Run(area, cfg);
                using var doc = JsonDocument.Parse(JsonSerializer.Serialize(payload));
                var st = doc.RootElement.TryGetProperty("status", out var s) ? s.GetString() ?? "unknown" : "unknown";
                store.SaveSnapshot(area, cfg.Hostname, st, payload);
            }

            var snaps = store.LatestSnapshots(cfg.Hostname);
            var findings = DiffEngine.EvaluateAll(cfg, snaps);
            _lastDrift = findings.Count(f => f.Status == "drift");
            _lastWarn = findings.Count(f => f.Status == "warn");
            _lastPendingReboot = snaps.TryGetValue("updates", out var u) && u.TryGetProperty("pending_reboot", out var p) && p.ValueKind == JsonValueKind.True;
            _lastScanAt = PcJrStore.UtcNowIso();

            // Flush queued alerts + send deduplicated alert if warn/reboot/high-risk drift exists.
            var secrets = ConfigLoader.LoadSecrets();
            if (secrets.IsConfigured)
            {
                var client = new NtfyClient(secrets, store, cfg);
                await client.FlushQueueAsync(ct: ct).ConfigureAwait(false);

                var highIssues = findings.Where(f => (f.Status is "drift" or "warn") && f.Risk.Equals("high", StringComparison.OrdinalIgnoreCase)).ToList();
                if (_lastPendingReboot || highIssues.Count > 0)
                {
                    var sev = _lastPendingReboot ? "warn" : "warn";
                    var title = _lastPendingReboot
                        ? $"PcJr ({cfg.Hostname}): reboot pending"
                        : $"PcJr ({cfg.Hostname}): {highIssues.Count} high-risk drift item(s)";
                    var lines = highIssues.Select(i => $"- {i.Id}: {i.Actual} (expected {i.Expected})");
                    await client.SendAsync(sev, title, string.Join("\n", lines), ct: ct).ConfigureAwait(false);
                }
            }

            return new ServiceResponse(true, $"Scan complete: {_lastDrift} drift, {_lastWarn} warn", _lastScanAt, _lastDrift, _lastWarn, _lastPendingReboot);
        }
        finally
        {
            _scanLock.Release();
        }
    }

    private async Task RunPipeServerAsync(CancellationToken ct)
    {
        var pipeSecurity = new PipeSecurity();
        pipeSecurity.AddAccessRule(new PipeAccessRule(new SecurityIdentifier(WellKnownSidType.LocalSystemSid, null), PipeAccessRights.FullControl, AccessControlType.Allow));
        pipeSecurity.AddAccessRule(new PipeAccessRule(new SecurityIdentifier(WellKnownSidType.BuiltinAdministratorsSid, null), PipeAccessRights.FullControl, AccessControlType.Allow));
        pipeSecurity.AddAccessRule(new PipeAccessRule(new SecurityIdentifier(WellKnownSidType.InteractiveSid, null), PipeAccessRights.ReadWrite, AccessControlType.Allow));

        while (!ct.IsCancellationRequested)
        {
            try
            {
                using var server = NamedPipeServerStreamAcl.Create(
                    ServiceProtocol.PipeName,
                    PipeDirection.InOut,
                    maxNumberOfServerInstances: 2,
                    PipeTransmissionMode.Byte,
                    PipeOptions.Asynchronous,
                    inBufferSize: 4096,
                    outBufferSize: 4096,
                    pipeSecurity);

                await server.WaitForConnectionAsync(ct).ConfigureAwait(false);
                using var reader = new StreamReader(server, Encoding.UTF8, detectEncodingFromByteOrderMarks: false, leaveOpen: true);
                using var writer = new StreamWriter(server, new UTF8Encoding(false), leaveOpen: true) { AutoFlush = true };

                var line = await reader.ReadLineAsync(ct).ConfigureAwait(false);
                var req = line is null ? null : ServiceProtocol.DecodeRequest(line);
                var resp = (req?.Cmd ?? "") switch
                {
                    "ping" => new ServiceResponse(true, "pong", _lastScanAt, _lastDrift, _lastWarn, _lastPendingReboot),
                    "status" => new ServiceResponse(true, _lastScanAt is null ? "no scan yet" : "ready", _lastScanAt, _lastDrift, _lastWarn, _lastPendingReboot),
                    "run-inventory" => await RunScanAndAlertAsync(ct).ConfigureAwait(false),
                    _ => new ServiceResponse(false, $"unknown command: {req?.Cmd}")
                };
                await writer.WriteLineAsync(ServiceProtocol.EncodeResponse(resp)).ConfigureAwait(false);
            }
            catch (OperationCanceledException) when (ct.IsCancellationRequested)
            {
                break;
            }
            catch (Exception ex)
            {
                _logger.LogWarning(ex, "Named pipe client error");
                await Task.Delay(500, ct).ConfigureAwait(false);
            }
        }
    }
}
