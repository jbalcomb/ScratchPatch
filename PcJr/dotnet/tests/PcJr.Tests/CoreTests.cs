using System.Net;
using System.Text.Json;
using PcJr.Core.Alerts;
using PcJr.Core.Config;
using PcJr.Core.Evaluation;
using PcJr.Core.Formatting;
using PcJr.Core.Hotkeys;
using PcJr.Core.Service;
using PcJr.Core.SmartHome;
using PcJr.Core.Storage;
using PcJr.Core.WindowRules;
using Xunit;

namespace PcJr.Tests;

internal sealed class FakeHandler : HttpMessageHandler
{
    private readonly Func<HttpRequestMessage, HttpResponseMessage> _fn;
    public FakeHandler(Func<HttpRequestMessage, HttpResponseMessage> fn) => _fn = fn;
    protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage req, CancellationToken ct) => Task.FromResult(_fn(req));
}

public sealed class CoreTests
{
    [Fact]
    public void FwvLoaderPreservesSpacesAndSkipsComments()
    {
        var tmp = Path.GetTempFileName();
        try
        {
            File.WriteAllText(tmp, """
                # comment line
                id          name               kind         room         host_or_ip    port  probe   expected_state  notes
                gh-lab      Laboratory Control google-home  Lab          10.0.0.3      8009  tcp     online          Cast check
                plug-lamp   Lamp Plug          smart-plug   Living Room                      manual  on              Cloud plug
                """);
            var rows = ConfigLoader.LoadFwv(tmp);
            Assert.Equal(2, rows.Count);
            Assert.Equal("Laboratory Control", rows[0]["name"]);
            Assert.Equal("8009", rows[0]["port"]);
            Assert.Equal("Living Room", rows[1]["room"]);
            Assert.Equal("", rows[1]["host_or_ip"]);
            Assert.Equal("manual", rows[1]["probe"]);
        }
        finally { File.Delete(tmp); }
    }

    [Fact]
    public void MonitorSelectorPrefersInternalAndFallsBackToPrimary()
    {
        var ext = new MonitorInfo(@"\\.\DISPLAY2", 0, 0, 2560, 1440, true, false, "external");
        var laptop = new MonitorInfo(@"\\.\DISPLAY1", -1920, 0, 0, 1080, false, true, "Internal");

        Assert.Equal(@"\\.\DISPLAY1", MonitorSelector.Choose(new[] { ext, laptop }, "internal", "primary")!.DeviceName);
        Assert.Equal(@"\\.\DISPLAY2", MonitorSelector.Choose(new[] { ext }, "internal", "primary")!.DeviceName);
    }

    [Fact]
    public void HotkeyValidationProtectsAgainstUserWritableElevation()
    {
        var (mods, vk) = HotkeySpec.Parse("Ctrl+Alt+D");
        Assert.Equal(HotkeySpec.MOD_CONTROL | HotkeySpec.MOD_ALT | HotkeySpec.MOD_NOREPEAT, mods);
        Assert.Equal((uint)'D', vk);

        Assert.True(HotkeySpec.ValidateElevationTarget(@"C:\Program Files\Git\git-bash.exe").Safe);
        Assert.False(HotkeySpec.ValidateElevationTarget(@"C:\Users\me\Downloads\bad.exe").Safe);
        Assert.False(HotkeySpec.ValidateElevationTarget(@"C:\Program Files\..\Temp\bad.exe").Safe);
    }

    [Fact]
    public async Task NtfyRetries5xxAndQueuesOnFailure()
    {
        var tmpDir = Directory.CreateTempSubdirectory();
        try
        {
            var store = new PcJrStore(Path.Combine(tmpDir.FullName, "pcjr.sqlite3"));
            var cfg = new PcJrConfig { ConfigDir = tmpDir.FullName, OsName = "windows", Hostname = "test" };
            var secrets = new Secrets("http://imustai:8080", "pcjr-test");

            int calls = 0;
            var recoverClient = new NtfyClient(secrets, store, cfg, new FakeHandler(_ =>
            {
                calls++;
                return new HttpResponseMessage(calls < 3 ? HttpStatusCode.ServiceUnavailable : HttpStatusCode.OK);
            }), _ => { });

            var ok = await recoverClient.SendAsync("warn", "Test", "Body");
            Assert.True(ok.Delivered);
            Assert.Equal(3, ok.Attempts);

            var failClient = new NtfyClient(secrets, store, cfg, new FakeHandler(_ => new HttpResponseMessage(HttpStatusCode.BadGateway)), _ => { });
            var queued = await failClient.SendAsync("urgent", "Down", "Msg");
            Assert.False(queued.Delivered);
            Assert.True(queued.Queued);
            Assert.Equal(1, store.QueueCount());
        }
        finally { tmpDir.Delete(true); }
    }

    [Fact]
    public async Task SmartHomeRetriesTcpAndHandlesHttp5xx()
    {
        int tcpCalls = 0;
        var res = await SmartHomeChecker.ProbeDeviceAsync(
            new() { ["id"] = "gh", ["host_or_ip"] = "10.0.0.3", ["port"] = "8009", ["probe"] = "tcp" },
            retries: 2,
            tcpProbe: (_, _, _, _) =>
            {
                tcpCalls++;
                return Task.FromResult(tcpCalls < 2 ? (false, "Timeout") : (true, "tcp reachable"));
            },
            sleep: _ => { });
        Assert.Equal("online", res.Status);
        Assert.Equal(2, res.Attempts);

        var httpFail = await SmartHomeChecker.ProbeDeviceAsync(
            new() { ["id"] = "plug", ["host_or_ip"] = "10.0.0.4", ["port"] = "80", ["probe"] = "http" },
            retries: 1,
            httpHandler: new FakeHandler(_ => new HttpResponseMessage(HttpStatusCode.ServiceUnavailable)),
            sleep: _ => { });
        Assert.Equal("offline", httpFail.Status);
        Assert.Equal(2, httpFail.Attempts);
    }

    [Fact]
    public void Tier1CleanupProtectsWindowsInstallerAndFormatsFwv()
    {
        var tmpDir = Directory.CreateTempSubdirectory();
        try
        {
            var temp = Directory.CreateDirectory(Path.Combine(tmpDir.FullName, "temp")).FullName;
            var installer = Directory.CreateDirectory(Path.Combine(tmpDir.FullName, "Windows", "Installer")).FullName;
            var oldFile = Path.Combine(temp, "old.tmp");
            var msiFile = Path.Combine(installer, "keep.msi");
            File.WriteAllBytes(oldFile, new byte[2048]);
            File.WriteAllBytes(msiFile, new byte[4096]);
            var oldUtc = DateTime.UtcNow.AddDays(-30);
            File.SetLastWriteTimeUtc(oldFile, oldUtc);
            File.SetLastWriteTimeUtc(msiFile, oldUtc);

            var candidates = Maintenance.PlanTier1(new[] { ("temp", temp), ("win-installer", installer) }, maxAgeDays: 14);
            Assert.Single(candidates);
            Assert.Equal(oldFile, candidates[0].Path);

            var dry = Maintenance.ExecuteTier1(candidates, dryRun: true);
            Assert.Equal(0, dry.Deleted);
            Assert.True(File.Exists(oldFile));

            var done = Maintenance.ExecuteTier1(candidates, dryRun: false);
            Assert.Equal(1, done.Deleted);
            Assert.False(File.Exists(oldFile));
            Assert.True(File.Exists(msiFile));

            var fwv = OutputFormatter.FormatRows(new[] { new Dictionary<string, object?> { ["id"] = "a", ["ok"] = true } }, new[] { "id", "ok" }, "fwv");
            Assert.Contains("id", fwv);
            Assert.Contains("true", fwv);
        }
        finally { tmpDir.Delete(true); }
    }

    [Fact]
    public void DiffEngineMarksUnsupportedHomePolicyAndRollbackWorks()
    {
        var tmpDir = Directory.CreateTempSubdirectory();
        try
        {
            var store = new PcJrStore(Path.Combine(tmpDir.FullName, "pcjr.sqlite3"));
            var cfg = new PcJrConfig
            {
                ConfigDir = tmpDir.FullName,
                OsName = "windows",
                Hostname = "laptop",
                Policies = new()
                {
                    new PolicyRule("wu-no-reboot", "updates", "high", "HKLM", "X", "Y", "DWORD", 1, HomeSupported: false),
                    new PolicyRule("chrome-pdf", "browsers", "low", "HKLM", "X", "Z", "DWORD", 1, HomeSupported: true)
                }
            };
            using var polDoc = JsonDocument.Parse("""{"os_edition":"Windows 11 Home (Core)","policies":[{"id":"wu-no-reboot","value":null},{"id":"chrome-pdf","value":null}]}""");
            var snaps = new Dictionary<string, JsonElement> { ["policies"] = polDoc.RootElement.Clone() };

            var findings = DiffEngine.EvaluateAll(cfg, snaps, "policies").ToDictionary(f => f.Id);
            Assert.Equal("unsupported", findings["wu-no-reboot"].Status);
            Assert.Equal("drift", findings["chrome-pdf"].Status);

            var actions = ApplyEngine.Plan(cfg, snaps, maxRisk: "low");
            Assert.Single(actions);
            var (batchId, rows) = ApplyEngine.Execute(cfg, actions, store, "low", dryRun: false, applyFn: (_, _, _) => (true, new() { ["exists"] = false }, ""));
            Assert.NotNull(batchId);
            Assert.Equal("applied", rows[0]["result"]);

            var rb = ApplyEngine.Rollback(store, batchId!.Value, dryRun: false, applyFn: (_, _, _) => (true, new(), ""));
            Assert.Equal("reverted", rb[0]["result"]);
        }
        finally { tmpDir.Delete(true); }
    }

    [Fact]
    public void WindowsDataDirIsSeparateFromVelopackInstallDir()
    {
        if (!OperatingSystem.IsWindows()) return;
        var prev = Environment.GetEnvironmentVariable("PCJR_DATA_DIR");
        try
        {
            Environment.SetEnvironmentVariable("PCJR_DATA_DIR", null);
            var dataDir = ConfigLoader.DefaultDataDir();
            var localInstall = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "PcJr");
            Assert.NotEqual(localInstall, dataDir, StringComparer.OrdinalIgnoreCase);
            Assert.False(dataDir.StartsWith(localInstall + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase));
        }
        finally { Environment.SetEnvironmentVariable("PCJR_DATA_DIR", prev); }
    }

    [Fact]
    public void PowerCfgParserAndChangeArgsWork()
    {
        var sample = """
              Power Setting GUID: 3c0bc021-c8a8-4e07-a973-6b14cbcb2b7e  (Turn off display after)
                Current AC Power Setting Index: 0x00000384
                Current DC Power Setting Index: 0x0000012c
            """;
        var (ac, dc) = PowerSettings.ParsePowerCfgSeconds(sample);
        Assert.Equal(15, ac);
        Assert.Equal(5, dc);
        Assert.Equal("/change monitor-timeout-ac 0", PowerSettings.BuildPowerCfgChangeArgs("screen", 0, false));
        Assert.Equal("/change standby-timeout-dc 30", PowerSettings.BuildPowerCfgChangeArgs("sleep", 30, true));
        Assert.Throws<ArgumentOutOfRangeException>(() => PowerSettings.BuildPowerCfgChangeArgs("screen", -1, false));
    }

    [Fact]
    public void FileLockFinderProtectsSystemProcessesAndSupportsDryRun()
    {
        Assert.True(FileLockFinder.IsProtectedProcess("csrss.exe", 500, 9999));
        Assert.True(FileLockFinder.IsProtectedProcess("powershell.exe", 9999, 9999));
        Assert.False(FileLockFinder.IsProtectedProcess("powershell.exe", 16208, 9999));

        Assert.True(FileLockFinder.CommandLineReferencesPath(
            "\"C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe\" -Command \"& 'C:\\Users\\tpric\\AppData\\Local\\PcJr\\current\\pcjr.exe'\"",
            @"C:\Users\tpric\AppData\Local\PcJr\current"));

        var parsed = FileLockFinder.ParseHandleOutput("powershell.exe     pid: 16208  type: File           123: C:\\Users\\tpric\\AppData\\Local\\PcJr\\current\n", 9999);
        Assert.Single(parsed);
        Assert.Equal(16208, parsed[0].Pid);

        var holders = new[]
        {
            new LockHolder(4, "System", "RestartManager", true, ""),
            new LockHolder(16208, "powershell.exe", "CommandLine", false, "pcjr.exe")
        };

        int killedCount = 0;
        var dry = FileLockFinder.PlanOrKill(holders, execute: false, killFn: _ => { killedCount++; return (true, ""); });
        Assert.Equal(0, killedCount);
        Assert.Equal("skipped-protected", dry[0]["action"]);
        Assert.Equal("dry-run", dry[1]["action"]);

        var done = FileLockFinder.PlanOrKill(holders, onlyPid: 16208, execute: true, killFn: pid => { killedCount++; return (true, ""); });
        Assert.Single(done);
        Assert.Equal(1, killedCount);
        Assert.Equal("killed", done[0]["action"]);
    }

    [Fact]
    public void ServiceProtocolRoundTripsAndBuildsRecoveryCommands()
    {
        var req = ServiceProtocol.DecodeRequest(ServiceProtocol.EncodeRequest("  PING "));
        Assert.NotNull(req);
        Assert.Equal("ping", req!.Cmd);

        var resp = ServiceProtocol.DecodeResponse(ServiceProtocol.EncodeResponse(
            new ServiceResponse(true, "pong", "2026-12-30T00:00:00Z", 3, 1, true)));
        Assert.NotNull(resp);
        Assert.True(resp!.Ok);
        Assert.Equal("pong", resp.Message);
        Assert.Equal(3, resp.Drift);
        Assert.True(resp.PendingReboot);

        var (createArgs, recoveryArgs, descArgs) = ServiceProtocol.BuildInstallCommands(@"C:\Program Files\PcJr\PcJrService.exe");
        Assert.Contains("start= auto", createArgs);
        Assert.Contains("restart/5000", recoveryArgs);
        Assert.Contains("PcJrService", descArgs);

        Assert.True(ServiceProtocol.ShouldLaunchTray(enabled: true, cleanExitFlagExists: false, trayRunning: false, hasActiveSession: true, onCooldown: false));
        Assert.False(ServiceProtocol.ShouldLaunchTray(enabled: false, cleanExitFlagExists: false, trayRunning: false, hasActiveSession: true, onCooldown: false));
        Assert.False(ServiceProtocol.ShouldLaunchTray(enabled: true, cleanExitFlagExists: true, trayRunning: false, hasActiveSession: true, onCooldown: false));
        Assert.False(ServiceProtocol.ShouldLaunchTray(enabled: true, cleanExitFlagExists: false, trayRunning: true, hasActiveSession: true, onCooldown: false));
        Assert.False(ServiceProtocol.ShouldLaunchTray(enabled: true, cleanExitFlagExists: false, trayRunning: false, hasActiveSession: false, onCooldown: false));
        Assert.False(ServiceProtocol.ShouldLaunchTray(enabled: true, cleanExitFlagExists: false, trayRunning: false, hasActiveSession: true, onCooldown: true));

        var acl = ServiceProtocol.BuildDataDirAclArgs(@"C:\ProgramData\PcJr", @"HOST\alice");
        Assert.Contains("S-1-5-18:(OI)(CI)F", acl);
        Assert.Contains("S-1-5-32-544:(OI)(CI)F", acl);
        Assert.Contains(@"HOST\alice:(OI)(CI)M", acl);
    }
}
