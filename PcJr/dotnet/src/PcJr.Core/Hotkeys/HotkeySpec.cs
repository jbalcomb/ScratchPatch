using System.Security;
using System.Text.RegularExpressions;
using PcJr.Core.Config;

namespace PcJr.Core.Hotkeys;

public static class HotkeySpec
{
    public const uint MOD_ALT = 0x0001;
    public const uint MOD_CONTROL = 0x0002;
    public const uint MOD_SHIFT = 0x0004;
    public const uint MOD_WIN = 0x0008;
    public const uint MOD_NOREPEAT = 0x4000;

    private static readonly string[] ProtectedPrefixes =
    {
        @"c:\program files\",
        @"c:\program files (x86)\",
        @"c:\windows\system32\",
        @"c:\windows\syswow64\"
    };

    private static readonly Dictionary<string, uint> SpecialKeys = new(StringComparer.OrdinalIgnoreCase)
    {
        ["SPACE"] = 0x20, ["ENTER"] = 0x0D, ["TAB"] = 0x09, ["ESC"] = 0x1B, ["ESCAPE"] = 0x1B,
        ["BACKSPACE"] = 0x08, ["DELETE"] = 0x2E, ["INSERT"] = 0x2D,
        ["HOME"] = 0x24, ["END"] = 0x23, ["PGUP"] = 0x21, ["PGDN"] = 0x22
    };

    public static (uint Modifiers, uint VirtualKey) Parse(string hotkey)
    {
        if (string.IsNullOrWhiteSpace(hotkey)) throw new ArgumentException("Empty hotkey");
        var parts = hotkey.Split('+', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries)
            .Select(p => p.ToUpperInvariant()).ToArray();
        if (parts.Length < 2) throw new ArgumentException($"Hotkey must include modifier + key: {hotkey}");

        uint mods = 0;
        foreach (var token in parts[..^1])
        {
            mods |= token switch
            {
                "CTRL" or "CONTROL" => MOD_CONTROL,
                "ALT" => MOD_ALT,
                "SHIFT" => MOD_SHIFT,
                "WIN" or "SUPER" => MOD_WIN,
                _ => throw new ArgumentException($"Unknown modifier '{token}' in hotkey '{hotkey}'")
            };
        }

        var key = parts[^1];
        uint vk;
        if (key.Length == 1 && ((key[0] >= 'A' && key[0] <= 'Z') || (key[0] >= '0' && key[0] <= '9')))
            vk = key[0];
        else if (Regex.IsMatch(key, @"^F([1-9]|1[0-9]|2[0-4])$"))
            vk = 0x70u + uint.Parse(key[1..]) - 1;
        else if (SpecialKeys.TryGetValue(key, out var special))
            vk = special;
        else
            throw new ArgumentException($"Unsupported key '{key}' in hotkey '{hotkey}'");

        return (mods | MOD_NOREPEAT, vk);
    }

    public static (bool Safe, string Reason) ValidateElevationTarget(string targetPath)
    {
        if (string.IsNullOrWhiteSpace(targetPath)) return (false, "empty target path");
        var segments = targetPath.Replace('/', '\\').Split('\\', StringSplitOptions.RemoveEmptyEntries);
        if (segments.Any(s => s == "..")) return (false, "path traversal not allowed");

        var normalized = targetPath.Replace('/', '\\').ToLowerInvariant();
        if (!normalized.EndsWith(".exe", StringComparison.Ordinal))
            return (false, "elevated scheduled-task target must be an .exe binary");
        if (ProtectedPrefixes.Any(p => normalized.StartsWith(p, StringComparison.Ordinal)))
            return (true, "admin-protected directory");
        return (false, "target is not in an admin-protected directory (Program Files / System32)");
    }

    public static string BuildTaskXml(ShortcutRule sc)
    {
        var (safe, reason) = ValidateElevationTarget(sc.Target);
        if (!safe) throw new InvalidOperationException($"Refusing elevated task for '{sc.Target}': {reason}");

        var desc = SecurityElement.Escape(string.IsNullOrWhiteSpace(sc.Notes) ? sc.Name : sc.Notes);
        var cmd = SecurityElement.Escape(sc.Target);
        var argsXml = string.IsNullOrWhiteSpace(sc.Arguments) ? "" : $"\n      <Arguments>{SecurityElement.Escape(sc.Arguments)}</Arguments>";
        var dirXml = string.IsNullOrWhiteSpace(sc.WorkingDir) ? "" : $"\n      <WorkingDirectory>{SecurityElement.Escape(sc.WorkingDir)}</WorkingDirectory>";

        return $"""
            <?xml version="1.0" encoding="UTF-16"?>
            <Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
              <RegistrationInfo>
                <Description>{desc}</Description>
              </RegistrationInfo>
              <Triggers />
              <Principals>
                <Principal id="Author">
                  <LogonType>InteractiveToken</LogonType>
                  <RunLevel>HighestAvailable</RunLevel>
                </Principal>
              </Principals>
              <Settings>
                <MultipleInstancesPolicy>Parallel</MultipleInstancesPolicy>
                <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
                <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
                <AllowHardTerminate>true</AllowHardTerminate>
                <AllowStartOnDemand>true</AllowStartOnDemand>
                <Enabled>true</Enabled>
                <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
              </Settings>
              <Actions Context="Author">
                <Exec>
                  <Command>{cmd}</Command>{argsXml}{dirXml}
                </Exec>
              </Actions>
            </Task>
            """;
    }
}
