using System.Text.Json.Serialization;

namespace PcJr.Core.Config;

public sealed record PolicyRule(
    [property: JsonPropertyName("id")] string Id,
    [property: JsonPropertyName("area")] string Area,
    [property: JsonPropertyName("risk")] string Risk,
    [property: JsonPropertyName("hive")] string Hive = "HKLM",
    [property: JsonPropertyName("path")] string Path = "",
    [property: JsonPropertyName("name")] string Name = "",
    [property: JsonPropertyName("type")] string Type = "DWORD",
    [property: JsonPropertyName("desired")] object? Desired = null,
    [property: JsonPropertyName("key")] string Key = "",
    [property: JsonPropertyName("pro_supported")] bool ProSupported = true,
    [property: JsonPropertyName("home_supported")] bool HomeSupported = true,
    [property: JsonPropertyName("notes")] string Notes = ""
);

public sealed record PolicyFile([property: JsonPropertyName("policies")] List<PolicyRule>? Policies);

public sealed record ShortcutRule(
    [property: JsonPropertyName("id")] string Id,
    [property: JsonPropertyName("enabled")] bool Enabled = true,
    [property: JsonPropertyName("name")] string Name = "",
    [property: JsonPropertyName("target")] string Target = "",
    [property: JsonPropertyName("arguments")] string Arguments = "",
    [property: JsonPropertyName("working_dir")] string WorkingDir = "",
    [property: JsonPropertyName("hotkey")] string Hotkey = "",
    [property: JsonPropertyName("run_as_admin")] bool RunAsAdmin = false,
    [property: JsonPropertyName("elevation_mode")] string ElevationMode = "uac",
    [property: JsonPropertyName("task_name")] string TaskName = "",
    [property: JsonPropertyName("notes")] string Notes = ""
);

public sealed record ShortcutFile([property: JsonPropertyName("shortcuts")] List<ShortcutRule>? Shortcuts);

public sealed record WindowRule(
    [property: JsonPropertyName("id")] string Id,
    [property: JsonPropertyName("enabled")] bool Enabled = true,
    [property: JsonPropertyName("process")] string Process = "",
    [property: JsonPropertyName("window_class")] string WindowClass = "",
    [property: JsonPropertyName("title_contains")] string TitleContains = "",
    [property: JsonPropertyName("target_monitor")] string TargetMonitor = "internal",
    [property: JsonPropertyName("fallback")] string Fallback = "primary",
    [property: JsonPropertyName("state")] string State = "maximized",
    [property: JsonPropertyName("enforce_on")] string EnforceOn = "window-open",
    [property: JsonPropertyName("notes")] string Notes = ""
);

public sealed record WindowRuleFile([property: JsonPropertyName("rules")] List<WindowRule>? Rules);

public sealed record Secrets(string NtfyUrl = "", string NtfyTopic = "", string NtfyToken = "")
{
    public bool IsConfigured => !string.IsNullOrWhiteSpace(NtfyUrl) && !string.IsNullOrWhiteSpace(NtfyTopic);
}

public sealed class PcJrConfig
{
    public required string ConfigDir { get; init; }
    public required string OsName { get; init; }
    public required string Hostname { get; init; }
    public string Role { get; init; } = "";
    public Dictionary<string, Dictionary<string, string>> Settings { get; init; } = new(StringComparer.OrdinalIgnoreCase);
    public List<PolicyRule> Policies { get; init; } = new();
    public List<Dictionary<string, string>> Services { get; init; } = new();
    public List<Dictionary<string, string>> Updaters { get; init; } = new();
    public List<Dictionary<string, string>> SyncApps { get; init; } = new();
    public List<ShortcutRule> Shortcuts { get; init; } = new();
    public List<WindowRule> WindowRules { get; init; } = new();
    public List<string> LoadedFiles { get; init; } = new();

    public string Get(string section, string key, string defaultValue = "")
    {
        if (Settings.TryGetValue(section, out var sec) && sec.TryGetValue(key, out var val))
            return val;
        return defaultValue;
    }

    public int GetInt(string section, string key, int defaultValue = 0)
        => int.TryParse(Get(section, key), out var v) ? v : defaultValue;

    public double GetDouble(string section, string key, double defaultValue = 0.0)
        => double.TryParse(Get(section, key), System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out var v) ? v : defaultValue;

    public bool GetBool(string section, string key, bool defaultValue = false)
    {
        var raw = Get(section, key).Trim().ToLowerInvariant();
        return raw switch
        {
            "1" or "true" or "yes" or "on" => true,
            "0" or "false" or "no" or "off" => false,
            _ => defaultValue
        };
    }
}
