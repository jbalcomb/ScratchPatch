using System.IO.Pipes;
using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;

namespace PcJr.Core.Service;

public sealed record ServiceRequest(
    [property: JsonPropertyName("cmd")] string Cmd);

public sealed record ServiceResponse(
    [property: JsonPropertyName("ok")] bool Ok,
    [property: JsonPropertyName("message")] string Message,
    [property: JsonPropertyName("last_scan_at")] string? LastScanAt = null,
    [property: JsonPropertyName("drift")] int Drift = 0,
    [property: JsonPropertyName("warn")] int Warn = 0,
    [property: JsonPropertyName("pending_reboot")] bool PendingReboot = false);

public static class ServiceProtocol
{
    public const string PipeName = "PcJrServiceControl";
    public const string ServiceName = "PcJrService";
    public const string ServiceDisplayName = "PcJr Setup & Health Service";

    public static string EncodeRequest(string cmd)
        => JsonSerializer.Serialize(new ServiceRequest(cmd.Trim().ToLowerInvariant()));

    public static ServiceRequest? DecodeRequest(string line)
    {
        if (string.IsNullOrWhiteSpace(line)) return null;
        try { return JsonSerializer.Deserialize<ServiceRequest>(line); }
        catch { return null; }
    }

    public static string EncodeResponse(ServiceResponse response)
        => JsonSerializer.Serialize(response);

    public static ServiceResponse? DecodeResponse(string line)
    {
        if (string.IsNullOrWhiteSpace(line)) return null;
        try { return JsonSerializer.Deserialize<ServiceResponse>(line); }
        catch { return null; }
    }

    public static bool ShouldLaunchTray(bool enabled, bool cleanExitFlagExists, bool trayRunning, bool hasActiveSession, bool onCooldown)
        => enabled && !cleanExitFlagExists && !trayRunning && hasActiveSession && !onCooldown;

    public static string BuildDataDirAclArgs(string dataDir, string userAccount)
    {
        // Well-known SIDs: SYSTEM (S-1-5-18) and Administrators (S-1-5-32-544).
        // Grant the installing user Modify so non-elevated UAC tokens (Tray / CLI) can
        // save secrets.ini, edit devices.fwv, and write tray.stopped without world-write access.
        return $"\"{dataDir}\" /grant \"*S-1-5-18:(OI)(CI)F\" \"*S-1-5-32-544:(OI)(CI)F\" \"{userAccount}:(OI)(CI)M\"";
    }

    public static (string CreateArgs, string RecoveryArgs, string DescriptionArgs) BuildInstallCommands(string serviceExePath)
    {
        var binPath = $"\\\"{serviceExePath}\\\"";
        return (
            $"create {ServiceName} binPath= {binPath} start= auto DisplayName= \"{ServiceDisplayName}\"",
            $"failure {ServiceName} reset= 86400 actions= restart/5000/restart/15000/restart/60000",
            $"description {ServiceName} \"Background inventory, pending-reboot watch, and ntfy alerting for PcJr.\""
        );
    }

    public static async Task<ServiceResponse?> SendAsync(string cmd, int timeoutMs = 5000, CancellationToken ct = default)
    {
        try
        {
            using var client = new NamedPipeClientStream(".", PipeName, PipeDirection.InOut, PipeOptions.Asynchronous);
            using var cts = CancellationTokenSource.CreateLinkedTokenSource(ct);
            cts.CancelAfter(timeoutMs);
            await client.ConnectAsync(cts.Token).ConfigureAwait(false);

            using var writer = new StreamWriter(client, new UTF8Encoding(false), leaveOpen: true) { AutoFlush = true };
            using var reader = new StreamReader(client, Encoding.UTF8, detectEncodingFromByteOrderMarks: false, leaveOpen: true);

            await writer.WriteLineAsync(EncodeRequest(cmd)).ConfigureAwait(false);
            var line = await reader.ReadLineAsync(cts.Token).ConfigureAwait(false);
            return line is null ? null : DecodeResponse(line);
        }
        catch
        {
            return null;
        }
    }
}
