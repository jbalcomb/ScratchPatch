using PcJr.Core.Config;
using PcJr.Core.Storage;
using Velopack;

namespace PcJr.Tray;

internal static class Program
{
    [STAThread]
    private static void Main(string[] args)
    {
        // Velopack install/update/uninstall lifecycle hooks (must run first).
        VelopackApp.Build().Run();

        if (args.Length >= 2 && args[0] == "--screenshot-settings")
        {
            ApplicationConfiguration.Initialize();
            CaptureSettingsScreenshots(args[1]);
            return;
        }

        using var mutex = new Mutex(true, @"Local\PcJrTraySingleInstance", out bool isNew);
        if (!isNew) return;

        ApplicationConfiguration.Initialize();
        Application.Run(new TrayContext());
    }

    private static void CaptureSettingsScreenshots(string outDir)
    {
        Directory.CreateDirectory(outDir);
        var cfg = ConfigLoader.Load(osName: "windows");
        var store = new PcJrStore(Path.Combine(ConfigLoader.DefaultDataDir(), "pcjr.sqlite3"));
        using var form = new SettingsForm(cfg, store, () => true, () => { });
        form.StartPosition = FormStartPosition.Manual;
        form.Location = new Point(80, 80);
        form.Show();
        Application.DoEvents();

        var tabs = form.Controls.OfType<TabControl>().First();
        for (int i = 0; i < tabs.TabPages.Count; i++)
        {
            tabs.SelectedIndex = i;
            Application.DoEvents();
            Thread.Sleep(100);
            Application.DoEvents();
            using var bmp = new Bitmap(form.Width, form.Height);
            form.DrawToBitmap(bmp, new Rectangle(0, 0, form.Width, form.Height));
            var safeName = tabs.TabPages[i].Text.ToLowerInvariant().Replace(" ", "_").Replace("(", "").Replace(")", "").Replace("&", "and");
            bmp.Save(Path.Combine(outDir, $"settings_tab{i}_{safeName}.png"), System.Drawing.Imaging.ImageFormat.Png);
        }
        form.Close();
    }
}
