using System.Runtime.InteropServices;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace PcJr.Core.Config;

public static class ConfigLoader
{
    private static readonly JsonSerializerOptions JsonOpts = new()
    {
        PropertyNameCaseInsensitive = true
    };

    public static string DetectOsName()
    {
        if (RuntimeInformation.IsOSPlatform(OSPlatform.Windows)) return "windows";
        if (RuntimeInformation.IsOSPlatform(OSPlatform.OSX)) return "macos";
        return "linux";
    }

    public static string SharedServiceDataDir()
    {
        var common = Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData);
        return Path.Combine(common, "PcJr");
    }

    public static string DefaultDataDir()
    {
        var overrideDir = Environment.GetEnvironmentVariable("PCJR_DATA_DIR");
        if (!string.IsNullOrWhiteSpace(overrideDir)) return overrideDir;
        if (RuntimeInformation.IsOSPlatform(OSPlatform.Windows))
        {
            // When the Windows Service is active/initialized, both service and tray share %ProgramData%\PcJr.
            // Otherwise keep per-user data in %APPDATA%\PcJr (always separate from Velopack's %LOCALAPPDATA%\PcJr).
            var shared = SharedServiceDataDir();
            if (Directory.Exists(shared)) return shared;
            var roaming = Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData);
            return Path.Combine(roaming, "PcJr");
        }
        var xdg = Environment.GetEnvironmentVariable("XDG_DATA_HOME");
        return !string.IsNullOrWhiteSpace(xdg)
            ? Path.Combine(xdg, "pcjr")
            : Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), ".local", "share", "pcjr");
    }

    public static string DefaultSecretsPath()
    {
        var overridePath = Environment.GetEnvironmentVariable("PCJR_SECRETS_FILE");
        if (!string.IsNullOrWhiteSpace(overridePath)) return overridePath;
        if (RuntimeInformation.IsOSPlatform(OSPlatform.Windows))
            return Path.Combine(DefaultDataDir(), "secrets.ini");
        var xdg = Environment.GetEnvironmentVariable("XDG_CONFIG_HOME");
        return !string.IsNullOrWhiteSpace(xdg)
            ? Path.Combine(xdg, "pcjr", "secrets.ini")
            : Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), ".config", "pcjr", "secrets.ini");
    }

    public static string FindDefaultConfigDir()
    {
        var env = Environment.GetEnvironmentVariable("PCJR_CONFIG_DIR");
        if (!string.IsNullOrWhiteSpace(env) && Directory.Exists(env)) return env;

        // 1. Installed app layout: <appdir>\config
        var besideExe = Path.Combine(AppContext.BaseDirectory, "config");
        if (Directory.Exists(besideExe)) return besideExe;

        // 2. Repo dev layout: walk upward looking for PcJr/config or config/global.ini
        var cur = new DirectoryInfo(AppContext.BaseDirectory);
        while (cur != null)
        {
            var candidate = Path.Combine(cur.FullName, "config", "global.ini");
            if (File.Exists(candidate)) return Path.Combine(cur.FullName, "config");
            cur = cur.Parent;
        }
        return Path.Combine(DefaultDataDir(), "config");
    }

    public static Dictionary<string, Dictionary<string, string>> LoadIni(string path)
    {
        var result = new Dictionary<string, Dictionary<string, string>>(StringComparer.OrdinalIgnoreCase);
        if (!File.Exists(path)) return result;

        var section = "";
        foreach (var rawLine in File.ReadAllLines(path))
        {
            var line = rawLine.Trim();
            if (string.IsNullOrEmpty(line) || line.StartsWith('#') || line.StartsWith(';'))
                continue;
            if (line.StartsWith('[') && line.EndsWith(']'))
            {
                section = line[1..^1].Trim();
                if (!result.ContainsKey(section))
                    result[section] = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
                continue;
            }
            var eq = line.IndexOf('=');
            if (eq <= 0) continue;
            var key = line[..eq].Trim();
            var value = line[(eq + 1)..].Trim();
            if (!result.TryGetValue(section, out var dict))
            {
                dict = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
                result[section] = dict;
            }
            dict[key] = value;
        }
        return result;
    }

    private static void MergeIni(
        Dictionary<string, Dictionary<string, string>> target,
        Dictionary<string, Dictionary<string, string>> overlay)
    {
        foreach (var (sec, kv) in overlay)
        {
            if (!target.TryGetValue(sec, out var dst))
            {
                dst = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
                target[sec] = dst;
            }
            foreach (var (k, v) in kv)
                dst[k] = v;
        }
    }

    public static List<Dictionary<string, string>> LoadFwv(string path)
    {
        var rows = new List<Dictionary<string, string>>();
        if (!File.Exists(path)) return rows;

        var lines = File.ReadAllLines(path);
        int headerIdx = -1;
        for (int i = 0; i < lines.Length; i++)
        {
            var t = lines[i].Trim();
            if (t.Length > 0 && !t.StartsWith('#') && !t.StartsWith(';'))
            {
                headerIdx = i;
                break;
            }
        }
        if (headerIdx < 0) return rows;

        var header = lines[headerIdx];
        var matches = Regex.Matches(header, @"\S+");
        if (matches.Count == 0) return rows;

        var spans = new List<(string Name, int Start, int? End)>(matches.Count);
        for (int i = 0; i < matches.Count; i++)
        {
            var start = matches[i].Index;
            int? end = i + 1 < matches.Count ? matches[i + 1].Index : null;
            spans.Add((matches[i].Value, start, end));
        }

        for (int i = headerIdx + 1; i < lines.Length; i++)
        {
            var line = lines[i];
            var t = line.Trim();
            if (t.Length == 0 || t.StartsWith('#') || t.StartsWith(';')) continue;

            var row = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            foreach (var (name, start, end) in spans)
            {
                if (start >= line.Length)
                    row[name] = "";
                else if (end is null || end.Value > line.Length)
                    row[name] = line[start..].Trim();
                else
                    row[name] = line[start..end.Value].Trim();
            }
            rows.Add(row);
        }
        return rows;
    }

    public static List<Dictionary<string, string>> LoadTsv(string path)
    {
        var rows = new List<Dictionary<string, string>>();
        if (!File.Exists(path)) return rows;

        var lines = File.ReadAllLines(path);
        if (lines.Length == 0) return rows;
        var headers = lines[0].Split('\t').Select(h => h.Trim()).ToArray();
        for (int i = 1; i < lines.Length; i++)
        {
            if (string.IsNullOrWhiteSpace(lines[i])) continue;
            var cols = lines[i].Split('\t');
            var row = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            for (int c = 0; c < headers.Length; c++)
                row[headers[c]] = c < cols.Length ? cols[c].Trim() : "";
            rows.Add(row);
        }
        return rows;
    }

    public static List<Dictionary<string, string>> LoadSmartHomeDevices(string configDir)
    {
        // Prefer user-local override in %LOCALAPPDATA%\PcJr\devices.fwv so app upgrades never touch personal rows.
        var userFwv = Path.Combine(DefaultDataDir(), "devices.fwv");
        if (File.Exists(userFwv)) return LoadFwv(userFwv);

        var fwv = Path.Combine(configDir, "smarthome", "devices.fwv");
        if (File.Exists(fwv)) return LoadFwv(fwv);

        return LoadTsv(Path.Combine(configDir, "smarthome", "devices.tsv"));
    }

    public static Secrets LoadSecrets(string? path = null)
    {
        var ini = LoadIni(path ?? DefaultSecretsPath());
        ini.TryGetValue("ntfy", out var ntfy);
        string url = Environment.GetEnvironmentVariable("PCJR_NTFY_URL") ?? (ntfy?.GetValueOrDefault("url") ?? "");
        string topic = Environment.GetEnvironmentVariable("PCJR_NTFY_TOPIC") ?? (ntfy?.GetValueOrDefault("topic") ?? "");
        string token = Environment.GetEnvironmentVariable("PCJR_NTFY_TOKEN") ?? (ntfy?.GetValueOrDefault("token") ?? "");
        return new Secrets(url.Trim().TrimEnd('/'), topic.Trim(), token.Trim());
    }

    private static T? LoadJson<T>(string path) where T : class
    {
        if (!File.Exists(path)) return null;
        return JsonSerializer.Deserialize<T>(File.ReadAllText(path), JsonOpts);
    }

    public static PcJrConfig Load(string? configDir = null, string? osName = null, string? hostname = null, string? role = null)
    {
        var cfgDir = configDir ?? FindDefaultConfigDir();
        var os = (osName ?? DetectOsName()).ToLowerInvariant();
        var host = (hostname ?? Environment.MachineName).ToLowerInvariant();

        var loaded = new List<string>();
        var settings = new Dictionary<string, Dictionary<string, string>>(StringComparer.OrdinalIgnoreCase);

        void ApplyIni(string path)
        {
            if (File.Exists(path))
            {
                MergeIni(settings, LoadIni(path));
                loaded.Add(path);
            }
        }

        ApplyIni(Path.Combine(cfgDir, "global.ini"));
        ApplyIni(Path.Combine(cfgDir, "os", $"{os}.ini"));

        var devPath = Path.Combine(cfgDir, "devices", $"{host}.ini");
        var devIni = LoadIni(devPath);
        var resolvedRole = (role ?? (devIni.TryGetValue("device", out var d) ? d.GetValueOrDefault("role", "") : "")).Trim().ToLowerInvariant();
        if (!string.IsNullOrEmpty(resolvedRole))
            ApplyIni(Path.Combine(cfgDir, "roles", $"{resolvedRole}.ini"));
        ApplyIni(devPath);

        List<Dictionary<string, string>> LoadTable(string stem)
        {
            var fwv = Path.Combine(cfgDir, "os", $"{os}_{stem}.fwv");
            if (File.Exists(fwv)) { loaded.Add(fwv); return LoadFwv(fwv); }
            var tsv = Path.Combine(cfgDir, "os", $"{os}_{stem}.tsv");
            if (File.Exists(tsv)) { loaded.Add(tsv); return LoadTsv(tsv); }
            return new();
        }

        var polPath = Path.Combine(cfgDir, "os", $"{os}_policies.json");
        var policies = LoadJson<PolicyFile>(polPath)?.Policies ?? new();
        if (File.Exists(polPath)) loaded.Add(polPath);

        var shortcuts = new List<ShortcutRule>();
        foreach (var scPath in new[] { Path.Combine(cfgDir, "os", $"{os}_shortcuts.json"), Path.Combine(cfgDir, "devices", $"{host}_shortcuts.json") })
        {
            var scFile = LoadJson<ShortcutFile>(scPath);
            if (scFile?.Shortcuts is null) continue;
            loaded.Add(scPath);
            var map = shortcuts.ToDictionary(s => s.Id, StringComparer.OrdinalIgnoreCase);
            foreach (var item in scFile.Shortcuts) map[item.Id] = item;
            shortcuts = map.Values.ToList();
        }

        var winRules = new List<WindowRule>();
        foreach (var wrPath in new[] { Path.Combine(cfgDir, "os", $"{os}_window_rules.json"), Path.Combine(cfgDir, "devices", $"{host}_window_rules.json") })
        {
            var wrFile = LoadJson<WindowRuleFile>(wrPath);
            if (wrFile?.Rules is null) continue;
            loaded.Add(wrPath);
            var map = winRules.ToDictionary(r => r.Id, StringComparer.OrdinalIgnoreCase);
            foreach (var item in wrFile.Rules) map[item.Id] = item;
            winRules = map.Values.ToList();
        }

        return new PcJrConfig
        {
            ConfigDir = cfgDir,
            OsName = os,
            Hostname = host,
            Role = resolvedRole,
            Settings = settings,
            Policies = policies,
            Services = LoadTable("services"),
            Updaters = LoadTable("updaters"),
            SyncApps = LoadTable("sync"),
            Shortcuts = shortcuts,
            WindowRules = winRules,
            LoadedFiles = loaded
        };
    }
}
