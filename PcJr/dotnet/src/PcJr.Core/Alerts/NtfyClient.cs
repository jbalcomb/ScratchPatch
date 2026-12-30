using System.Net;
using System.Security.Cryptography;
using System.Text;
using PcJr.Core.Config;
using PcJr.Core.Storage;

namespace PcJr.Core.Alerts;

public sealed record SendResult(bool Delivered, bool Queued = false, bool Skipped = false, int? StatusCode = null, int Attempts = 0, string Error = "");

public sealed class NtfyClient
{
    private static readonly Dictionary<string, int> SeverityRank = new(StringComparer.OrdinalIgnoreCase)
    {
        ["info"] = 1,
        ["warn"] = 2,
        ["urgent"] = 3
    };

    private static readonly Dictionary<string, string> NtfyPriority = new(StringComparer.OrdinalIgnoreCase)
    {
        ["info"] = "default",
        ["warn"] = "high",
        ["urgent"] = "urgent"
    };

    private static readonly Dictionary<string, string> NtfyTags = new(StringComparer.OrdinalIgnoreCase)
    {
        ["info"] = "information_source",
        ["warn"] = "warning",
        ["urgent"] = "rotating_light"
    };

    private readonly Secrets _secrets;
    private readonly PcJrStore _store;
    private readonly PcJrConfig _cfg;
    private readonly HttpClient _http;
    private readonly Action<TimeSpan> _sleep;

    public NtfyClient(Secrets secrets, PcJrStore store, PcJrConfig cfg, HttpMessageHandler? handler = null, Action<TimeSpan>? sleep = null)
    {
        _secrets = secrets;
        _store = store;
        _cfg = cfg;
        _sleep = sleep ?? Thread.Sleep;
        _http = handler is not null ? new HttpClient(handler) : new HttpClient();
        _http.Timeout = TimeSpan.FromSeconds(Math.Max(1.0, cfg.GetDouble("alerts", "timeout_seconds", 10.0)));
    }

    public static string MakeFingerprint(string severity, string title, string message)
    {
        var bytes = SHA256.HashData(Encoding.UTF8.GetBytes($"{severity}|{title}|{message}"));
        return Convert.ToHexString(bytes)[..16].ToLowerInvariant();
    }

    private async Task<(bool Ok, int? Code, bool Retryable, string Error)> PostOnceAsync(string severity, string title, string message, CancellationToken ct)
    {
        var url = $"{_secrets.NtfyUrl}/{_secrets.NtfyTopic}";
        using var req = new HttpRequestMessage(HttpMethod.Post, url)
        {
            Content = new StringContent(message, Encoding.UTF8, "text/plain")
        };
        req.Headers.TryAddWithoutValidation("Title", title);
        req.Headers.TryAddWithoutValidation("Priority", NtfyPriority.GetValueOrDefault(severity, "default"));
        req.Headers.TryAddWithoutValidation("Tags", NtfyTags.GetValueOrDefault(severity, "computer"));
        if (!string.IsNullOrWhiteSpace(_secrets.NtfyToken))
            req.Headers.TryAddWithoutValidation("Authorization", $"Bearer {_secrets.NtfyToken}");

        try
        {
            using var resp = await _http.SendAsync(req, ct).ConfigureAwait(false);
            // Read body to catch dropped connections / partial reads
            _ = await resp.Content.ReadAsByteArrayAsync(ct).ConfigureAwait(false);
            var code = (int)resp.StatusCode;
            if (code >= 200 && code < 300) return (true, code, false, "");
            return (false, code, code >= 500 || code == 429, $"HTTP {code}");
        }
        catch (TaskCanceledException ex)
        {
            return (false, null, true, $"Timeout: {ex.Message}");
        }
        catch (HttpRequestException ex)
        {
            return (false, ex.StatusCode.HasValue ? (int)ex.StatusCode.Value : null, true, $"{ex.GetType().Name}: {ex.Message}");
        }
        catch (IOException ex)
        {
            return (false, null, true, $"{ex.GetType().Name}: {ex.Message}");
        }
    }

    private async Task<SendResult> DeliverWithRetriesAsync(string severity, string title, string message, CancellationToken ct)
    {
        int maxRetries = Math.Max(0, _cfg.GetInt("alerts", "max_retries", 3));
        double backoff = Math.Max(0.0, _cfg.GetDouble("alerts", "backoff_seconds", 1.5));

        int attempts = 0;
        int? lastCode = null;
        string lastErr = "";
        for (int attempt = 0; attempt <= maxRetries; attempt++)
        {
            attempts = attempt + 1;
            var (ok, code, retryable, err) = await PostOnceAsync(severity, title, message, ct).ConfigureAwait(false);
            lastCode = code;
            lastErr = err;
            if (ok) return new SendResult(Delivered: true, StatusCode: code, Attempts: attempts);
            if (!retryable || attempt >= maxRetries) break;
            _sleep(TimeSpan.FromSeconds(backoff * Math.Pow(2, attempt)));
        }
        return new SendResult(Delivered: false, StatusCode: lastCode, Attempts: attempts, Error: lastErr);
    }

    public async Task<SendResult> SendAsync(string severity, string title, string message, bool force = false, CancellationToken ct = default)
    {
        var sev = severity.ToLowerInvariant();
        var minSev = _cfg.Get("alerts", "min_severity", "warn");
        if (!force)
        {
            if (!_cfg.GetBool("alerts", "enabled", true))
                return new SendResult(false, Skipped: true, Error: "alerts disabled");
            if (SeverityRank.GetValueOrDefault(sev, 1) < SeverityRank.GetValueOrDefault(minSev, 2))
                return new SendResult(false, Skipped: true, Error: "below min_severity");
        }
        if (!_secrets.IsConfigured)
            return new SendResult(false, Skipped: true, Error: "ntfy not configured");

        var fp = MakeFingerprint(sev, title, message);
        int cooldown = _cfg.GetInt("alerts", "cooldown_minutes", 360);
        if (!force && !_store.CanSendAlert(fp, cooldown))
            return new SendResult(false, Skipped: true, Error: "cooldown active");

        var res = await DeliverWithRetriesAsync(sev, title, message, ct).ConfigureAwait(false);
        if (res.Delivered)
        {
            _store.MarkAlertSent(fp, sev, title);
            return res;
        }
        _store.EnqueueAlert(fp, sev, title, message, res.Error);
        return res with { Queued = true };
    }

    public async Task<(int Sent, int Failed, long Remaining)> FlushQueueAsync(int limit = 20, CancellationToken ct = default)
    {
        if (!_secrets.IsConfigured) return (0, 0, _store.QueueCount());
        int sent = 0, failed = 0;
        foreach (var item in _store.GetQueuedAlerts(limit))
        {
            var res = await DeliverWithRetriesAsync(item.Severity, item.Title, item.Message, ct).ConfigureAwait(false);
            if (res.Delivered)
            {
                _store.RemoveQueuedAlert(item.Id);
                _store.MarkAlertSent(item.Fingerprint, item.Severity, item.Title);
                sent++;
            }
            else
            {
                _store.RecordQueuedAlertFailure(item.Id, res.Error);
                failed++;
            }
        }
        return (sent, failed, _store.QueueCount());
    }
}
