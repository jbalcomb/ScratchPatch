using System.Text.Json;
using Microsoft.Data.Sqlite;

namespace PcJr.Core.Storage;

public sealed record QueuedAlert(long Id, string Fingerprint, string Severity, string Title, string Message, int Attempts, string LastError);
public sealed record ChangeBatch(long Id, string Hostname, string CreatedAt, string MaxRisk, string Summary, string? RolledBackAt, long Changes);
public sealed record ChangeEntry(long Id, long BatchId, string RuleId, string Area, string Kind, JsonElement Target, JsonElement OldState, JsonElement NewState, string Status, string Error);

public sealed class PcJrStore
{
    private readonly string _connStr;
    public string DbPath { get; }

    public PcJrStore(string dbPath, int busyTimeoutMs = 10000)
    {
        DbPath = dbPath;
        var dir = Path.GetDirectoryName(dbPath);
        if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);
        _connStr = new SqliteConnectionStringBuilder
        {
            DataSource = dbPath,
            Mode = SqliteOpenMode.ReadWriteCreate,
            DefaultTimeout = Math.Max(1, busyTimeoutMs / 1000),
            Pooling = false
        }.ToString();
        InitSchema();
    }

    private SqliteConnection Open()
    {
        var conn = new SqliteConnection(_connStr);
        conn.Open();
        using var cmd = conn.CreateCommand();
        cmd.CommandText = "PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL; PRAGMA busy_timeout=10000;";
        cmd.ExecuteNonQuery();
        return conn;
    }

    private void InitSchema()
    {
        using var conn = Open();
        using var cmd = conn.CreateCommand();
        cmd.CommandText = """
            CREATE TABLE IF NOT EXISTS snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                area TEXT NOT NULL,
                hostname TEXT NOT NULL,
                captured_at TEXT NOT NULL,
                status TEXT NOT NULL,
                payload_json TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_snapshots_area_time ON snapshots(hostname, area, id DESC);

            CREATE TABLE IF NOT EXISTS perf_samples (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                hostname TEXT NOT NULL,
                captured_at TEXT NOT NULL,
                cpu_pct REAL,
                mem_pct REAL,
                disk_free_gb REAL,
                pending_reboot INTEGER NOT NULL DEFAULT 0,
                top_process TEXT,
                payload_json TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS alert_history (
                fingerprint TEXT PRIMARY KEY,
                severity TEXT NOT NULL,
                title TEXT NOT NULL,
                last_sent_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS alert_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fingerprint TEXT NOT NULL,
                severity TEXT NOT NULL,
                title TEXT NOT NULL,
                message TEXT NOT NULL,
                created_at TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                last_error TEXT NOT NULL DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS rollback_batches (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                hostname TEXT NOT NULL,
                created_at TEXT NOT NULL,
                max_risk TEXT NOT NULL,
                summary TEXT NOT NULL DEFAULT '',
                rolled_back_at TEXT
            );

            CREATE TABLE IF NOT EXISTS change_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                batch_id INTEGER NOT NULL,
                rule_id TEXT NOT NULL,
                area TEXT NOT NULL,
                kind TEXT NOT NULL,
                target_json TEXT NOT NULL,
                old_state_json TEXT NOT NULL,
                new_state_json TEXT NOT NULL,
                status TEXT NOT NULL,
                error TEXT NOT NULL DEFAULT '',
                FOREIGN KEY(batch_id) REFERENCES rollback_batches(id)
            );
            """;
        cmd.ExecuteNonQuery();
    }

    public static string UtcNowIso() => DateTimeOffset.UtcNow.ToString("O");

    public long SaveSnapshot(string area, string hostname, string status, object payload)
    {
        var json = JsonSerializer.Serialize(payload);
        using var conn = Open();
        using var tx = conn.BeginTransaction();
        using var cmd = conn.CreateCommand();
        cmd.Transaction = tx;
        cmd.CommandText = "INSERT INTO snapshots (area, hostname, captured_at, status, payload_json) VALUES ($a, $h, $t, $s, $p); SELECT last_insert_rowid();";
        cmd.Parameters.AddWithValue("$a", area);
        cmd.Parameters.AddWithValue("$h", hostname.ToLowerInvariant());
        cmd.Parameters.AddWithValue("$t", UtcNowIso());
        cmd.Parameters.AddWithValue("$s", status);
        cmd.Parameters.AddWithValue("$p", json);
        var id = Convert.ToInt64(cmd.ExecuteScalar());
        tx.Commit();
        return id;
    }

    public Dictionary<string, JsonElement> LatestSnapshots(string hostname)
    {
        var result = new Dictionary<string, JsonElement>(StringComparer.OrdinalIgnoreCase);
        using var conn = Open();
        using var cmd = conn.CreateCommand();
        cmd.CommandText = """
            SELECT s.area, s.payload_json
            FROM snapshots s
            JOIN (
                SELECT area, MAX(id) AS max_id
                FROM snapshots
                WHERE hostname = $h
                GROUP BY area
            ) l ON s.id = l.max_id
            ORDER BY s.area;
            """;
        cmd.Parameters.AddWithValue("$h", hostname.ToLowerInvariant());
        using var reader = cmd.ExecuteReader();
        while (reader.Read())
        {
            using var doc = JsonDocument.Parse(reader.GetString(1));
            result[reader.GetString(0)] = doc.RootElement.Clone();
        }
        return result;
    }

    public void SavePerfSample(string hostname, double? cpuPct, double? memPct, double? diskFreeGb, bool pendingReboot, string topProcess, object payload)
    {
        using var conn = Open();
        using var tx = conn.BeginTransaction();
        using var cmd = conn.CreateCommand();
        cmd.Transaction = tx;
        cmd.CommandText = """
            INSERT INTO perf_samples (hostname, captured_at, cpu_pct, mem_pct, disk_free_gb, pending_reboot, top_process, payload_json)
            VALUES ($h, $t, $c, $m, $d, $p, $top, $json);
            """;
        cmd.Parameters.AddWithValue("$h", hostname.ToLowerInvariant());
        cmd.Parameters.AddWithValue("$t", UtcNowIso());
        cmd.Parameters.AddWithValue("$c", (object?)cpuPct ?? DBNull.Value);
        cmd.Parameters.AddWithValue("$m", (object?)memPct ?? DBNull.Value);
        cmd.Parameters.AddWithValue("$d", (object?)diskFreeGb ?? DBNull.Value);
        cmd.Parameters.AddWithValue("$p", pendingReboot ? 1 : 0);
        cmd.Parameters.AddWithValue("$top", topProcess);
        cmd.Parameters.AddWithValue("$json", JsonSerializer.Serialize(payload));
        cmd.ExecuteNonQuery();
        tx.Commit();
    }

    public List<Dictionary<string, object?>> RecentPerfSamples(string hostname, int limit = 20)
    {
        var list = new List<Dictionary<string, object?>>();
        using var conn = Open();
        using var cmd = conn.CreateCommand();
        cmd.CommandText = """
            SELECT captured_at, cpu_pct, mem_pct, disk_free_gb, pending_reboot, top_process
            FROM perf_samples WHERE hostname = $h ORDER BY id DESC LIMIT $lim;
            """;
        cmd.Parameters.AddWithValue("$h", hostname.ToLowerInvariant());
        cmd.Parameters.AddWithValue("$lim", limit);
        using var r = cmd.ExecuteReader();
        while (r.Read())
        {
            list.Add(new Dictionary<string, object?>
            {
                ["captured_at"] = r.GetString(0),
                ["cpu_pct"] = r.IsDBNull(1) ? null : r.GetDouble(1),
                ["mem_pct"] = r.IsDBNull(2) ? null : r.GetDouble(2),
                ["disk_free_gb"] = r.IsDBNull(3) ? null : r.GetDouble(3),
                ["pending_reboot"] = r.GetInt64(4) != 0,
                ["top_process"] = r.IsDBNull(5) ? "" : r.GetString(5)
            });
        }
        return list;
    }

    public bool CanSendAlert(string fingerprint, int cooldownMinutes, long? nowUnix = null)
    {
        long now = nowUnix ?? DateTimeOffset.UtcNow.ToUnixTimeSeconds();
        using var conn = Open();
        using var cmd = conn.CreateCommand();
        cmd.CommandText = "SELECT last_sent_at FROM alert_history WHERE fingerprint = $fp;";
        cmd.Parameters.AddWithValue("$fp", fingerprint);
        var val = cmd.ExecuteScalar();
        if (val is null || val is DBNull) return true;
        return (now - Convert.ToInt64(val)) >= cooldownMinutes * 60L;
    }

    public void MarkAlertSent(string fingerprint, string severity, string title, long? nowUnix = null)
    {
        long now = nowUnix ?? DateTimeOffset.UtcNow.ToUnixTimeSeconds();
        using var conn = Open();
        using var tx = conn.BeginTransaction();
        using var cmd = conn.CreateCommand();
        cmd.Transaction = tx;
        cmd.CommandText = """
            INSERT INTO alert_history (fingerprint, severity, title, last_sent_at)
            VALUES ($fp, $s, $t, $now)
            ON CONFLICT(fingerprint) DO UPDATE SET severity=excluded.severity, title=excluded.title, last_sent_at=excluded.last_sent_at;
            """;
        cmd.Parameters.AddWithValue("$fp", fingerprint);
        cmd.Parameters.AddWithValue("$s", severity);
        cmd.Parameters.AddWithValue("$t", title);
        cmd.Parameters.AddWithValue("$now", now);
        cmd.ExecuteNonQuery();
        tx.Commit();
    }

    public void EnqueueAlert(string fingerprint, string severity, string title, string message, string error)
    {
        using var conn = Open();
        using var tx = conn.BeginTransaction();
        using var cmd = conn.CreateCommand();
        cmd.Transaction = tx;
        cmd.CommandText = "INSERT INTO alert_queue (fingerprint, severity, title, message, created_at, attempts, last_error) VALUES ($fp, $s, $t, $m, $ca, 1, $e);";
        cmd.Parameters.AddWithValue("$fp", fingerprint);
        cmd.Parameters.AddWithValue("$s", severity);
        cmd.Parameters.AddWithValue("$t", title);
        cmd.Parameters.AddWithValue("$m", message);
        cmd.Parameters.AddWithValue("$ca", UtcNowIso());
        cmd.Parameters.AddWithValue("$e", error);
        cmd.ExecuteNonQuery();
        tx.Commit();
    }

    public List<QueuedAlert> GetQueuedAlerts(int limit = 20)
    {
        var list = new List<QueuedAlert>();
        using var conn = Open();
        using var cmd = conn.CreateCommand();
        cmd.CommandText = "SELECT id, fingerprint, severity, title, message, attempts, last_error FROM alert_queue ORDER BY id ASC LIMIT $lim;";
        cmd.Parameters.AddWithValue("$lim", limit);
        using var r = cmd.ExecuteReader();
        while (r.Read())
            list.Add(new QueuedAlert(r.GetInt64(0), r.GetString(1), r.GetString(2), r.GetString(3), r.GetString(4), r.GetInt32(5), r.GetString(6)));
        return list;
    }

    public void RemoveQueuedAlert(long id)
    {
        using var conn = Open();
        using var cmd = conn.CreateCommand();
        cmd.CommandText = "DELETE FROM alert_queue WHERE id = $id;";
        cmd.Parameters.AddWithValue("$id", id);
        cmd.ExecuteNonQuery();
    }

    public void RecordQueuedAlertFailure(long id, string error)
    {
        using var conn = Open();
        using var cmd = conn.CreateCommand();
        cmd.CommandText = "UPDATE alert_queue SET attempts = attempts + 1, last_error = $e WHERE id = $id;";
        cmd.Parameters.AddWithValue("$e", error);
        cmd.Parameters.AddWithValue("$id", id);
        cmd.ExecuteNonQuery();
    }

    public long QueueCount()
    {
        using var conn = Open();
        using var cmd = conn.CreateCommand();
        cmd.CommandText = "SELECT COUNT(*) FROM alert_queue;";
        return Convert.ToInt64(cmd.ExecuteScalar());
    }

    public long CreateBatch(string hostname, string maxRisk, string summary)
    {
        using var conn = Open();
        using var cmd = conn.CreateCommand();
        cmd.CommandText = "INSERT INTO rollback_batches (hostname, created_at, max_risk, summary) VALUES ($h, $t, $r, $s); SELECT last_insert_rowid();";
        cmd.Parameters.AddWithValue("$h", hostname.ToLowerInvariant());
        cmd.Parameters.AddWithValue("$t", UtcNowIso());
        cmd.Parameters.AddWithValue("$r", maxRisk);
        cmd.Parameters.AddWithValue("$s", summary);
        return Convert.ToInt64(cmd.ExecuteScalar());
    }

    public void RecordChange(long batchId, string ruleId, string area, string kind, object target, object oldState, object newState, string status, string error = "")
    {
        using var conn = Open();
        using var cmd = conn.CreateCommand();
        cmd.CommandText = """
            INSERT INTO change_log (batch_id, rule_id, area, kind, target_json, old_state_json, new_state_json, status, error)
            VALUES ($b, $rid, $a, $k, $tj, $oj, $nj, $s, $e);
            """;
        cmd.Parameters.AddWithValue("$b", batchId);
        cmd.Parameters.AddWithValue("$rid", ruleId);
        cmd.Parameters.AddWithValue("$a", area);
        cmd.Parameters.AddWithValue("$k", kind);
        cmd.Parameters.AddWithValue("$tj", JsonSerializer.Serialize(target));
        cmd.Parameters.AddWithValue("$oj", JsonSerializer.Serialize(oldState));
        cmd.Parameters.AddWithValue("$nj", JsonSerializer.Serialize(newState));
        cmd.Parameters.AddWithValue("$s", status);
        cmd.Parameters.AddWithValue("$e", error);
        cmd.ExecuteNonQuery();
    }

    public List<ChangeBatch> ListBatches(string hostname, int limit = 20)
    {
        var list = new List<ChangeBatch>();
        using var conn = Open();
        using var cmd = conn.CreateCommand();
        cmd.CommandText = """
            SELECT b.id, b.hostname, b.created_at, b.max_risk, b.summary, b.rolled_back_at, COUNT(c.id)
            FROM rollback_batches b
            LEFT JOIN change_log c ON c.batch_id = b.id
            WHERE b.hostname = $h
            GROUP BY b.id
            ORDER BY b.id DESC LIMIT $lim;
            """;
        cmd.Parameters.AddWithValue("$h", hostname.ToLowerInvariant());
        cmd.Parameters.AddWithValue("$lim", limit);
        using var r = cmd.ExecuteReader();
        while (r.Read())
            list.Add(new ChangeBatch(r.GetInt64(0), r.GetString(1), r.GetString(2), r.GetString(3), r.GetString(4), r.IsDBNull(5) ? null : r.GetString(5), r.GetInt64(6)));
        return list;
    }

    public List<ChangeEntry> GetBatchChanges(long batchId)
    {
        var list = new List<ChangeEntry>();
        using var conn = Open();
        using var cmd = conn.CreateCommand();
        cmd.CommandText = "SELECT id, batch_id, rule_id, area, kind, target_json, old_state_json, new_state_json, status, error FROM change_log WHERE batch_id = $b ORDER BY id DESC;";
        cmd.Parameters.AddWithValue("$b", batchId);
        using var r = cmd.ExecuteReader();
        while (r.Read())
        {
            using var td = JsonDocument.Parse(r.GetString(5));
            using var od = JsonDocument.Parse(r.GetString(6));
            using var nd = JsonDocument.Parse(r.GetString(7));
            list.Add(new ChangeEntry(r.GetInt64(0), r.GetInt64(1), r.GetString(2), r.GetString(3), r.GetString(4), td.RootElement.Clone(), od.RootElement.Clone(), nd.RootElement.Clone(), r.GetString(8), r.GetString(9)));
        }
        return list;
    }

    public void MarkBatchRolledBack(long batchId)
    {
        using var conn = Open();
        using var cmd = conn.CreateCommand();
        cmd.CommandText = "UPDATE rollback_batches SET rolled_back_at = $t WHERE id = $b;";
        cmd.Parameters.AddWithValue("$t", UtcNowIso());
        cmd.Parameters.AddWithValue("$b", batchId);
        cmd.ExecuteNonQuery();
    }
}
