using Velopack;

namespace PcJr.Tray;

internal static class Program
{
    [STAThread]
    private static void Main()
    {
        // Velopack install/update/uninstall lifecycle hooks (must run first).
        VelopackApp.Build().Run();

        using var mutex = new Mutex(true, @"Local\PcJrTraySingleInstance", out bool isNew);
        if (!isNew) return;

        ApplicationConfiguration.Initialize();
        Application.Run(new TrayContext());
    }
}
