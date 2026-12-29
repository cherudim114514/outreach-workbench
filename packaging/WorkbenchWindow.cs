using System;
using System.IO;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using System.Drawing;
using System.Runtime.InteropServices;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

internal class WorkbenchWindow : Form
{
    [DllImport("user32.dll")] private static extern bool SetProcessDPIAware();
    private readonly string folder;
    private readonly bool trial;
    private readonly bool testWindow;
    private readonly WebView2 view = new WebView2 { Dock=DockStyle.Fill };
    private readonly Label note = new Label { Text="正在打开本机工作台…", Dock=DockStyle.Fill, TextAlign=ContentAlignment.MiddleCenter };
    private WebsitePanel website;
    private WorkbenchWindow(string path, bool offline)
    {
        folder = path;
        trial = offline;
        testWindow = trial && Environment.GetEnvironmentVariable("OUTREACH_TEST_WINDOW") == "1";
        Text = "开发信工作台 0.1.12" + (trial ? "  ·  试用" : "");
        StartPosition = FormStartPosition.CenterScreen;
        var area = Screen.PrimaryScreen.WorkingArea;
        Size = new Size(Math.Min(1330,area.Width), Math.Min(875,area.Height));
        MinimumSize = new Size(760,520);
        BackColor = Color.FromArgb(244,247,246);
        Controls.Add(view);
        Controls.Add(note);
        note.BringToFront();
        Shown += ShowWorkbench;
    }
    private async void ShowWorkbench(object sender, EventArgs args)
    {
        try {
            var home = new Uri(File.ReadAllText(Path.Combine(folder, "session.url")));
            if (home.Scheme != "http" || home.Host != "127.0.0.1" || home.AbsolutePath != "/" ||
                home.Fragment.Length < 2 || home.UserInfo.Length != 0) throw new InvalidDataException();
            string origin = home.GetLeftPart(UriPartial.Authority) + "/";
            var env = await BrowserEnvironment.Create(Path.Combine(folder,"webview"), testWindow, "OUTREACH_WORKBENCH_CHECK_PORT");
            await view.EnsureCoreWebView2Async(env);
            var browser = view.CoreWebView2;
            browser.Profile.IsPasswordAutosaveEnabled = false;
            browser.Profile.IsGeneralAutofillEnabled = false;
            browser.Settings.AreHostObjectsAllowed = false;
            browser.Settings.IsWebMessageEnabled = true;
            browser.Settings.AreDevToolsEnabled = false;
            browser.WebMessageReceived += async (s,e) => {
                Uri source;
                if (!Uri.TryCreate(e.Source, UriKind.Absolute, out source) ||
                    source.GetLeftPart(UriPartial.Path) != origin || !view.Visible ||
                    e.WebMessageAsJson != "\"open-website\"") return;
                await ShowWebsite(home.Port);
            };
            browser.NewWindowRequested += (s,e)=> {e.Handled=true;};
            browser.NavigationStarting += (s,e)=> {
                if (!e.Uri.StartsWith(origin,StringComparison.Ordinal)) e.Cancel=true;
            };
            browser.AddWebResourceRequestedFilter("*", CoreWebView2WebResourceContext.All,
                CoreWebView2WebResourceRequestSourceKinds.All);
            browser.WebResourceRequested += (s,e)=> {
                if (!e.Request.Uri.StartsWith(origin, StringComparison.Ordinal) &&
                    !e.Request.Uri.StartsWith("about:", StringComparison.Ordinal))
                    e.Response = env.CreateWebResourceResponse(null, 403, "Local workbench only", "");
            };
            var loaded = new TaskCompletionSource<bool>();
            browser.NavigationCompleted += (s,e)=>loaded.TrySetResult(e.IsSuccess);
            browser.Navigate(home.AbsoluteUri);
            if (await Task.WhenAny(loaded.Task, Task.Delay(15000)) == loaded.Task && await loaded.Task)
            {
                for (int attempt = 0; attempt < 60 && !IsDisposed; attempt++)
                {
                    string ready = await browser.ExecuteScriptAsync("document.body?.dataset.ready === 'true'");
                    if (ready == "true") { note.Visible = false; return; }
                    await Task.Delay(150);
                }
            }
            if (!IsDisposed) note.Text = "工作台未能完成加载。请关闭窗口后重新打开程序。";
        } catch(Exception ex) {
            if(IsDisposed) return;
            note.Text = "无法打开内置窗口。请检查 Microsoft Edge WebView2 运行时，修复后再试。\n"+ex.GetType().Name;
        }
    }

    private async Task ShowWebsite(int workbenchPort)
    {
        if (IsDisposed) return;
        if (website == null)
        {
            website = new WebsitePanel(folder, trial, testWindow, workbenchPort, () => {
                website.Hide();
                view.Show();
                view.Focus();
            });
            Controls.Add(website);
        }
        website.Show();
        website.BringToFront();
        view.Hide();
        await website.OpenLogin();
    }

    [STAThread] private static void Main(string[] args)
    {
        if(args.Length!=2) return;
        Environment.SetEnvironmentVariable("WEBVIEW2_USER_DATA_FOLDER", null);
        Environment.SetEnvironmentVariable("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", null);
        string id;
        using (var sha = SHA256.Create())
            id = BitConverter.ToString(sha.ComputeHash(Encoding.UTF8.GetBytes(
                Path.GetFullPath(args[0]).ToUpperInvariant()))).Replace("-", "");
        using (var wake = new EventWaitHandle(false, EventResetMode.AutoReset, "Local\\OutreachWake-" + id))
        {
            bool primary;
            using (var mutex = new Mutex(true, "Local\\OutreachWindow-" + id, out primary))
            {
                if (!primary) { wake.Set(); return; }
                RunWindow(args, wake);
            }
        }
    }

    private static void RunWindow(string[] args, EventWaitHandle wake)
    {
        SetProcessDPIAware();
        Application.EnableVisualStyles();
        using (var window = new WorkbenchWindow(args[0], args[1] == "trial"))
        {
            var handle = window.Handle;
            var registration = ThreadPool.RegisterWaitForSingleObject(wake, (s, expired) => {
                try
                {
                    window.BeginInvoke((Action)(() => {
                        if (window.WindowState == FormWindowState.Minimized) window.WindowState = FormWindowState.Normal;
                        window.Activate();
                    }));
                }
                catch (InvalidOperationException) { }
            }, null, Timeout.Infinite, false);
            try
            {
                if (args[1] == "trial")
                {
                    string release = File.ReadAllText(Path.Combine(args[0], "session.release"));
                    File.WriteAllText(Path.Combine(args[0], "window.ready"), release);
                }
                Application.Run(window);
            }
            finally { registration.Unregister(null); }
        }
    }
}
