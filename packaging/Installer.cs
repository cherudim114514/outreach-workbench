using System;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Security.Cryptography;
using System.Windows.Forms;

internal static class Installer
{
    private static string InstallPath(string payloadId)
    {
        return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
#if TRIAL
            "BlueliteX", "OutreachTrial-App", payloadId);
#else
            "Programs", "OutreachWorkbench", "0.1.12-" + payloadId);
#endif
    }

    [STAThread]
    private static int Main(string[] args)
    {
        bool verify = args.Length == 2 && args[0] == "--extract-for-test";
        bool launchTest = false;
#if TRIAL
        launchTest = args.Length == 2 && args[0] == "--trial-for-test";
#endif
        try
        {
            if (args.Length > 0 && !verify && !launchTest)
                throw new ArgumentException("Unsupported setup option.");
            #if !TRIAL
            if (!verify && MessageBox.Show("为当前用户安装开发信工作台 0.1.12？请先处理旧版队列并退出旧版后台。",
                "Outreach Workbench Setup", MessageBoxButtons.OKCancel, MessageBoxIcon.Question) != DialogResult.OK)
                return 0;
            #endif
            string payloadId;
            using (Stream stream = Assembly.GetExecutingAssembly().GetManifestResourceStream("outreach.zip"))
            using (var sha = SHA256.Create())
                payloadId = BitConverter.ToString(sha.ComputeHash(stream), 0, 8).Replace("-", "");
            string testRoot = launchTest ? Path.GetFullPath(args[1]) : null;
            string target = verify ? Path.GetFullPath(args[1]) :
                launchTest ? Path.Combine(testRoot, "app") : InstallPath(payloadId);
            if (verify && Directory.Exists(target))
                throw new IOException("请选择尚未创建的测试解包目录。");
            if (!Directory.Exists(target))
            {
                Directory.CreateDirectory(Path.GetDirectoryName(target));
                string stage = target + ".tmp-" + Guid.NewGuid().ToString("N");
                try
                {
                    using (Stream stream = Assembly.GetExecutingAssembly().GetManifestResourceStream("outreach.zip"))
                    using (var archive = new ZipArchive(stream, ZipArchiveMode.Read))
                        archive.ExtractToDirectory(stage);
                    try { Directory.Move(stage, target); }
                    catch (IOException) { if (!Directory.Exists(target)) throw; }
                }
                finally { if (Directory.Exists(stage)) Directory.Delete(stage, true); }
            }
            string exe = Path.Combine(target, "OutreachWorkbench.exe");
            if (!File.Exists(exe))
                throw new FileNotFoundException("The application launcher was not installed.");
            if (!verify)
            {
                #if TRIAL
                string options = launchTest ? "--data \"" + Path.Combine(testRoot, "data") + "\"" : "";
                var start = new ProcessStartInfo(exe, options) { WorkingDirectory = target, UseShellExecute=false };
                start.EnvironmentVariables.Remove("OUTREACH_TEST_WINDOW");
                if (launchTest)
                {
                    start.EnvironmentVariables["OUTREACH_TEST_WINDOW"] = "1";
                    if (String.IsNullOrEmpty(Environment.GetEnvironmentVariable("OUTREACH_MAIL_TEST_CA")))
                        start.Arguments += " --verify-only";
                }
                Process.Start(start);
                #else
                string shortcut = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs),
                    "Outreach Workbench.lnk");
                dynamic shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell"));
                dynamic link = shell.CreateShortcut(shortcut);
                link.TargetPath = exe;
                link.WorkingDirectory = target;
                link.Description = "Outreach Workbench";
                link.Save();
                if (MessageBox.Show("已安装开发信工作台，立即打开吗？", "Outreach Workbench Setup",
                    MessageBoxButtons.YesNo, MessageBoxIcon.Information) == DialogResult.Yes)
                    Process.Start(exe);
                #endif
            }
            return 0;
        }
        catch (Exception error)
        {
            if (!verify && !launchTest)
                MessageBox.Show(error.Message, "Outreach Workbench Setup", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}

