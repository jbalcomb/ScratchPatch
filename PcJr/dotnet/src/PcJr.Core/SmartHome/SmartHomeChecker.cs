using System.Net.Sockets;
using PcJr.Core.Storage;

namespace PcJr.Core.SmartHome;

public sealed record SmartHomeResult(
    string Id, string Name, string Kind, string Room,
    string HostOrIp, string Probe, string Status, int Attempts, string Detail, string CheckedAt);

public static class SmartHomeChecker
{
    public static async Task<(bool Ok, string Detail)> DefaultTcpProbeAsync(string host, int port, TimeSpan timeout, CancellationToken ct)
    {
        try
        {
            using var client = new TcpClient();
            using var cts = CancellationTokenSource.CreateLinkedTokenSource(ct);
            cts.CancelAfter(timeout);
            await client.ConnectAsync(host, port, cts.Token).ConfigureAwait(false);
            return (true, "tcp reachable");
        }
        catch (OperationCanceledException)
        {
            return (false, "Timeout");
        }
        catch (Exception ex)
        {
            return (false, $"{ex.GetType().Name}: {ex.Message}");
        }
    }

    public static async Task<(bool Ok, bool Retryable, string Detail)> DefaultHttpProbeAsync(HttpClient http, string host, int port, CancellationToken ct)
    {
        var scheme = port == 443 ? "https" : "http";
        try
        {
            using var resp = await http.GetAsync($"{scheme}://{host}:{port}/", ct).ConfigureAwait(false);
            _ = await resp.Content.ReadAsByteArrayAsync(ct).ConfigureAwait(false);
            int code = (int)resp.StatusCode;
            if (code >= 200 && code < 400) return (true, false, $"HTTP {code}");
            return (false, code >= 500, $"HTTP {code}");
        }
        catch (TaskCanceledException)
        {
            return (false, true, "Timeout");
        }
        catch (Exception ex)
        {
            return (false, true, $"{ex.GetType().Name}: {ex.Message}");
        }
    }

    public static async Task<SmartHomeResult> ProbeDeviceAsync(
        Dictionary<string, string> device,
        double timeoutSeconds = 3.0,
        int retries = 2,
        double backoffSeconds = 0.4,
        Func<string, int, TimeSpan, CancellationToken, Task<(bool Ok, string Detail)>>? tcpProbe = null,
        HttpMessageHandler? httpHandler = null,
        Action<TimeSpan>? sleep = null,
        CancellationToken ct = default)
    {
        var id = device.GetValueOrDefault("id", "");
        var name = device.GetValueOrDefault("name", "");
        var kind = device.GetValueOrDefault("kind", "");
        var room = device.GetValueOrDefault("room", "");
        var host = device.GetValueOrDefault("host_or_ip", "").Trim();
        var mode = device.GetValueOrDefault("probe", "manual").Trim().ToLowerInvariant();
        var rawPort = device.GetValueOrDefault("port", "").Trim();
        var now = PcJrStore.UtcNowIso();

        if (mode == "manual" || string.IsNullOrEmpty(host))
            return new SmartHomeResult(id, name, kind, room, host, mode, "manual", 0, device.GetValueOrDefault("notes", "inventory only"), now);

        int defaultPort = mode == "http" ? 80 : 8009;
        int port = defaultPort;
        if (!string.IsNullOrEmpty(rawPort) && !int.TryParse(rawPort, out port))
            return new SmartHomeResult(id, name, kind, room, host, mode, "error", 0, $"invalid port: {rawPort}", now);

        var timeout = TimeSpan.FromSeconds(Math.Max(0.5, timeoutSeconds));
        var sleeper = sleep ?? Thread.Sleep;
        var tcp = tcpProbe ?? DefaultTcpProbeAsync;
        using var http = httpHandler is not null ? new HttpClient(httpHandler) : new HttpClient();
        http.Timeout = timeout;

        int attempts = 0;
        string lastDetail = "";
        for (int attempt = 0; attempt <= Math.Max(0, retries); attempt++)
        {
            attempts = attempt + 1;
            bool ok;
            bool retryable;
            if (mode == "tcp")
            {
                (ok, lastDetail) = await tcp(host, port, timeout, ct).ConfigureAwait(false);
                retryable = !ok;
            }
            else if (mode == "http")
            {
                (ok, retryable, lastDetail) = await DefaultHttpProbeAsync(http, host, port, ct).ConfigureAwait(false);
            }
            else
            {
                return new SmartHomeResult(id, name, kind, room, host, mode, "error", 0, $"unsupported probe mode: {mode}", now);
            }

            if (ok)
                return new SmartHomeResult(id, name, kind, room, $"{host}:{port}", mode, "online", attempts, lastDetail, now);
            if (!retryable || attempt >= retries)
                break;
            sleeper(TimeSpan.FromSeconds(backoffSeconds * Math.Pow(2, attempt)));
        }

        return new SmartHomeResult(id, name, kind, room, $"{host}:{port}", mode, "offline", attempts, lastDetail, now);
    }
}
