using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;

internal static class Launcher
{
    [STAThread]
    private static void Main(string[] args)
    {
        try
        {
            string home = AppDomain.CurrentDomain.BaseDirectory;
#if TRIAL
            string options = " --trial";
#else
            string options = "";
#endif
            for (int i = 0; i < args.Length; i++)
            {
                switch (args[i])
                {
                    case "--trial":
                    case "--verify-only":
                    case "--background":
                    case "--no-open":
                        options += " " + args[i];
                        break;
                    case "--data":
                        if (++i >= args.Length || args[i].Contains("\""))
                            throw new ArgumentException("Data directory is missing.");
                        options += " --data \"" + Path.GetFullPath(args[i]).TrimEnd('\\') + "\"";
                        break;
                    default:
                        throw new ArgumentException("Unsupported option.");
                }
            }
            var start = new ProcessStartInfo {
                FileName = Path.Combine(home, "runtime", "pythonw.exe"),
                WorkingDirectory = home,
                Arguments = "-I -B \"" + Path.Combine(home, "start.py") + "\"" + options,
                UseShellExecute = false,
                CreateNoWindow = true
            };
            Process.Start(start);
        }
        catch (Exception error)
        {
            MessageBox.Show(error.Message, "Outreach Workbench", MessageBoxButtons.OK, MessageBoxIcon.Error);
        }
    }
}

