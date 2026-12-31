using System.Diagnostics;
using System.Runtime.InteropServices;
using PcJr.Core.Config;
using PcJr.Core.Service;

namespace PcJr.Service;

internal static class TrayWatchdog
{
    private const uint INVALID_SESSION_ID = 0xFFFFFFFF;
    private const uint CREATE_UNICODE_ENVIRONMENT = 0x00000400;

    public static string CleanExitFlagPath() => Path.Combine(ConfigLoader.DefaultDataDir(), "tray.stopped");

    public static bool IsTrayRunningInSession(uint sessionId)
    {
        foreach (var proc in Process.GetProcessesByName("PcJrTray"))
        {
            using (proc)
            {
                try
                {
                    if ((uint)proc.SessionId == sessionId) return true;
                }
                catch { }
            }
        }
        return false;
    }

    public static (bool Launched, string Reason) TryEnsureRunning(string trayExePath, bool enabled, TimeSpan sinceLastLaunch, TimeSpan cooldown)
    {
        if (!File.Exists(trayExePath))
            return (false, "PcJrTray.exe not found");

        uint sessionId = WTSGetActiveConsoleSessionId();
        bool hasSession = sessionId != INVALID_SESSION_ID;
        bool cleanExit = File.Exists(CleanExitFlagPath());
        bool running = hasSession && IsTrayRunningInSession(sessionId);
        bool onCooldown = sinceLastLaunch < cooldown;

        if (!ServiceProtocol.ShouldLaunchTray(enabled, cleanExit, running, hasSession, onCooldown))
            return (false, "skipped");

        if (!WTSQueryUserToken(sessionId, out nint userToken))
            return (false, $"WTSQueryUserToken failed (err={Marshal.GetLastWin32Error()})");

        nint envBlock = 0;
        try
        {
            CreateEnvironmentBlock(out envBlock, userToken, false);
            var si = new STARTUPINFOW
            {
                cb = Marshal.SizeOf<STARTUPINFOW>(),
                lpDesktop = @"winsta0\default"
            };
            var workDir = Path.GetDirectoryName(trayExePath) ?? "";
            var ok = CreateProcessAsUserW(
                userToken,
                trayExePath,
                $"\"{trayExePath}\"",
                0,
                0,
                false,
                CREATE_UNICODE_ENVIRONMENT,
                envBlock,
                workDir,
                ref si,
                out var pi);
            if (!ok)
                return (false, $"CreateProcessAsUserW failed (err={Marshal.GetLastWin32Error()})");
            CloseHandle(pi.hThread);
            CloseHandle(pi.hProcess);
            return (true, $"launched in session {sessionId} (pid={pi.dwProcessId})");
        }
        finally
        {
            if (envBlock != 0) DestroyEnvironmentBlock(envBlock);
            CloseHandle(userToken);
        }
    }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    private struct STARTUPINFOW
    {
        public int cb;
        public string? lpReserved;
        public string? lpDesktop;
        public string? lpTitle;
        public int dwX, dwY, dwXSize, dwYSize, dwXCountChars, dwYCountChars, dwFillAttribute, dwFlags;
        public short wShowWindow, cbReserved2;
        public nint lpReserved2, hStdInput, hStdOutput, hStdError;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct PROCESS_INFORMATION
    {
        public nint hProcess, hThread;
        public int dwProcessId, dwThreadId;
    }

    [DllImport("kernel32.dll")] private static extern uint WTSGetActiveConsoleSessionId();
    [DllImport("wtsapi32.dll", SetLastError = true)] private static extern bool WTSQueryUserToken(uint sessionId, out nint phToken);
    [DllImport("userenv.dll", SetLastError = true)] private static extern bool CreateEnvironmentBlock(out nint lpEnvironment, nint hToken, bool bInherit);
    [DllImport("userenv.dll")] private static extern bool DestroyEnvironmentBlock(nint lpEnvironment);
    [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern bool CreateProcessAsUserW(nint hToken, string? lpApplicationName, string? lpCommandLine, nint lpProcessAttributes, nint lpThreadAttributes, bool bInheritHandles, uint dwCreationFlags, nint lpEnvironment, string? lpCurrentDirectory, ref STARTUPINFOW lpStartupInfo, out PROCESS_INFORMATION lpProcessInformation);
    [DllImport("kernel32.dll")] private static extern bool CloseHandle(nint hObject);
}
