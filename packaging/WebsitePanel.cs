using System;
using System.Drawing;
using System.IO;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

internal sealed class WebsitePanel : UserControl
{
    private readonly string profileFolder;
    private readonly Uri fixtureOrigin;
    private readonly string home;
    private readonly string login;
    private readonly bool testWindow;
    private readonly bool publicReadOnly;
    private readonly Panel content = new Panel { Dock = DockStyle.Fill };
    private readonly TextBox address = new TextBox { Dock = DockStyle.Fill, ReadOnly = true, AccessibleName = "当前网页地址" };
    private readonly Label status = new Label { AutoSize = true, AccessibleName = "网页状态", ForeColor = Color.FromArgb(49, 74, 65) };
    private readonly Button back = ControlButton("后退");
    private readonly Button forward = ControlButton("前进");
    private readonly Button refresh = ControlButton("刷新 / 重试");
    private readonly Button clear = ControlButton("清除浏览数据");
    private readonly Button homeButton = ControlButton("官网首页");
    private readonly Button loginButton = ControlButton("BrokerBin 登录");
    private readonly Button toggle = ControlButton("展开导航");
    private readonly FlowLayoutPanel extra;
    private readonly TableLayoutPanel layout;
    private readonly Timer loadingTimer = new Timer { Interval = 4000 };
    private bool expanded;
    private WebView2 view;
    private CoreWebView2Environment environment;
    private string retryAddress;
    private ulong navigationId;
    private bool busy;
    private bool failed;
    private bool resetting;

    public WebsitePanel(string folder, bool trial, bool testWindow, int workbenchPort, Action returnToWorkbench)
    {
        Dock = DockStyle.Fill;
        BackColor = Color.FromArgb(244, 249, 246);
        this.testWindow = testWindow;
        publicReadOnly = testWindow && Environment.GetEnvironmentVariable("OUTREACH_PUBLIC_GET_ONLY") == "1";
        profileFolder = Path.Combine(folder, "website-webview");
        ushort fixturePort;
        if (testWindow && UInt16.TryParse(Environment.GetEnvironmentVariable("OUTREACH_BROWSER_FIXTURE_PORT"), out fixturePort)
            && fixturePort != 0 && fixturePort != workbenchPort)
            fixtureOrigin = new Uri("http://127.0.0.1:" + fixturePort);
        home = fixtureOrigin == null ? "https://brokerbin.com/" : new Uri(fixtureOrigin, "/index.html").AbsoluteUri;
        login = fixtureOrigin == null ? "https://members.brokerbin.com/" : new Uri(fixtureOrigin, "/login.html").AbsoluteUri;
        var bar = new FlowLayoutPanel { Dock = DockStyle.Fill, AutoSize = true, WrapContents = false, Margin = new Padding(0), Padding = new Padding(4, 2, 0, 1) };
        var returnButton = ControlButton("返回工作台", (s, e) => returnToWorkbench());
        var tips = new ToolTip();
        tips.SetToolTip(returnButton, "要配置企业邮箱：返回工作台 → 业务邮箱");
        Disposed += (s,e) => tips.Dispose();
        bar.Controls.Add(returnButton);
        bar.Controls.AddRange(new Control[] {loginButton, homeButton, toggle});
        var location = new TableLayoutPanel { Dock = DockStyle.Fill, AutoSize = true, ColumnCount = 3, Margin = new Padding(0) };
        location.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        location.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        location.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        location.Controls.Add(bar, 0, 0);
        location.Controls.Add(new Label { Text = "地址", AutoSize = true, Anchor = AnchorStyles.Left, Margin = new Padding(8, 0, 2, 0) }, 1, 0);
        address.Dock = DockStyle.None;
        address.Anchor = AnchorStyles.Left | AnchorStyles.Right;
        address.Margin = new Padding(3, 1, 8, 1);
        location.Controls.Add(address, 2, 0);
        extra = new FlowLayoutPanel { Dock = DockStyle.Fill, AutoSize = true, WrapContents = false, Margin = new Padding(0), Padding = new Padding(4, 0, 4, 1) };
        extra.Controls.AddRange(new Control[] {back, forward, refresh, clear});
        status.Margin = new Padding(9, 1, 4, 3);
        layout = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 1, RowCount = 4 };
        layout.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        layout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        layout.RowStyles.Add(new RowStyle(SizeType.Absolute, 0));
        layout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        layout.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
        layout.Controls.Add(location, 0, 0);
        layout.Controls.Add(extra, 0, 1);
        layout.Controls.Add(status, 0, 2);
        layout.Controls.Add(content, 0, 3);
        Controls.Add(layout);
        toggle.Click += (s,e) => SetExpanded(!expanded);
        loadingTimer.Tick += (s,e) => {
            loadingTimer.Stop();
            SetStatus(retryAddress == login ?
                "登录页资源加载较慢。可稍等，或展开导航刷新重试。" :
                "网站资源加载较慢。已有会员请直接点「BrokerBin 登录」。");
        };
        Disposed += (s,e) => loadingTimer.Dispose();
        SetExpanded(false);
        browserMode = "网页联网。 ";
        SetStatus("正在准备浏览器…");
        back.Click += (s, e) => { if (view.CoreWebView2.CanGoBack) view.CoreWebView2.GoBack(); };
        forward.Click += (s, e) => { if (view.CoreWebView2.CanGoForward) view.CoreWebView2.GoForward(); };
        refresh.Click += async (s, e) => {
            if (await Ready())
            {
                if (failed) Navigate(retryAddress ?? login);
                else view.CoreWebView2.Reload();
            }
        };
        homeButton.Click += async (s, e) => { if (await Ready()) Navigate(home); };
        loginButton.Click += async (s, e) => { if (await Ready()) Navigate(login); };
        clear.Click += ClearBrowsingData;
        UpdateButtons();
    }

    private readonly string browserMode;

    private void SetExpanded(bool value)
    {
        expanded = value;
        extra.Visible = value;
        layout.RowStyles[1].SizeType = value ? SizeType.AutoSize : SizeType.Absolute;
        layout.RowStyles[1].Height = 0;
        toggle.Text = toggle.AccessibleName = value ? "收起导航" : "展开导航";
        layout.PerformLayout();
    }

    private static Button ControlButton(string text, EventHandler click = null)
    {
        var button = new Button { Text = text, AccessibleName = text, AutoSize = true, Padding = new Padding(5, 1, 5, 1), Height = 27 };
        if (click != null) button.Click += click;
        return button;
    }

    public async Task OpenLogin()
    {
        if (await Ready() && retryAddress == null) Navigate(login);
    }

    private async Task<bool> Ready()
    {
        if (busy || IsDisposed) return false;
        if (view != null && view.CoreWebView2 != null) return true;
        busy = true;
        UpdateButtons();
        SetStatus("正在准备浏览器…");
        try
        {
            if (environment == null)
                environment = await BrowserEnvironment.Create(profileFolder, testWindow, "OUTREACH_SITE_CHECK_PORT");
            if (IsDisposed) return false;
            view = new WebView2 { Dock = DockStyle.Fill, AllowExternalDrop = false };
            content.Controls.Add(view);
            await view.EnsureCoreWebView2Async(environment);
            if (IsDisposed) return false;
            Configure(view.CoreWebView2);
            return true;
        }
        catch (Exception)
        {
            if (!IsDisposed)
            {
                CloseView();
                environment = null;
                failed = true;
                SetStatus("浏览器未能打开。检查 WebView2 后可点「BrokerBin 登录」，或展开导航重试。");
            }
            return false;
        }
        finally
        {
            busy = false;
            if (!IsDisposed) UpdateButtons();
        }
    }

    private bool IsWebsite(string value)
    {
        Uri uri;
        if (!Uri.TryCreate(value, UriKind.Absolute, out uri) || uri.UserInfo.Length != 0)
            return false;
        if (fixtureOrigin != null && fixtureOrigin.GetLeftPart(UriPartial.Authority) == uri.GetLeftPart(UriPartial.Authority))
            return true;
        if (uri.Scheme != Uri.UriSchemeHttps || uri.HostNameType != UriHostNameType.Dns || uri.IsLoopback)
            return false;
        string host = uri.IdnHost.TrimEnd('.').ToLowerInvariant();
        return host.IndexOf('.') > 0 && !host.EndsWith(".localhost") && !host.EndsWith(".local") &&
               !host.EndsWith(".internal") && !host.EndsWith(".test") && !host.EndsWith(".home.arpa") &&
               !host.EndsWith(".onion");
    }

    private void Configure(CoreWebView2 browser)
    {
        browser.Settings.AreHostObjectsAllowed = false;
        browser.Settings.IsWebMessageEnabled = false;
        browser.Settings.AreDevToolsEnabled = false;
        browser.Settings.AreDefaultContextMenusEnabled = false;
        browser.Profile.IsPasswordAutosaveEnabled = false;
        browser.Profile.IsGeneralAutofillEnabled = false;

        browser.NavigationStarting += (s, e) => {
            if (resetting && e.Uri == "about:blank") return;
            if (!IsWebsite(e.Uri) || (publicReadOnly && e.Uri != home && e.Uri != login &&
                                     e.Uri != "https://brokerbin.com/sign-up"))
            {
                e.Cancel = true;
                SetStatus("已拦截非公开 HTTPS 地址。可点「BrokerBin 登录」或「官网首页」。");
                return;
            }
            navigationId = e.NavigationId;
            retryAddress = e.Uri;
            failed = false;
            SetStatus(WebsiteStatus("正在加载网页…"));
            loadingTimer.Stop();
            loadingTimer.Start();
        };
        browser.SourceChanged += (s, e) => {
            address.Text = IsWebsite(browser.Source) ? browser.Source : "";
            address.SelectionStart = 0;
        };
        browser.DOMContentLoaded += (s, e) => {
            if (!resetting && e.NavigationId == navigationId && IsWebsite(browser.Source))
                SetStatus(WebsiteStatus("页面已打开，其他内容仍在加载。"));
        };
        browser.NavigationCompleted += (s, e) => {
            if (resetting || e.NavigationId != navigationId) return;
            loadingTimer.Stop();
            if (e.WebErrorStatus == CoreWebView2WebErrorStatus.OperationCanceled) return;
            failed = !e.IsSuccess || e.HttpStatusCode >= 400;
            address.Text = IsWebsite(browser.Source) ? browser.Source : "";
            address.SelectionStart = 0;
            string detail = e.HttpStatusCode >= 400 ? "HTTP " + e.HttpStatusCode : ErrorText(e.WebErrorStatus);
            SetStatus(failed ? "网页加载失败（" + detail + "）。可点「BrokerBin 登录」，或展开导航重试。" :
                WebsiteStatus("网页已加载。企业邮箱在「返回工作台 → 业务邮箱」。"));
            UpdateButtons();
        };
        browser.HistoryChanged += (s, e) => UpdateButtons();
        browser.FrameNavigationStarting += (s, e) => {
            if (!IsWebsite(e.Uri) && e.Uri != "about:blank" && e.Uri != "about:srcdoc") e.Cancel = true;
        };
        browser.NewWindowRequested += (s, e) => {
            e.Handled = true;
            string target = e.Uri;
            if (e.IsUserInitiated && IsWebsite(target))
                BeginInvoke((Action)(() => { if (!IsDisposed && !resetting && view != null) Navigate(target); }));
        };
        browser.LaunchingExternalUriScheme += (s, e) => e.Cancel = true;
        browser.PermissionRequested += (s, e) => e.State = CoreWebView2PermissionState.Deny;
        browser.DownloadStarting += (s, e) => { e.Cancel = true; e.Handled = true; SetStatus("内置浏览器已阻止下载。"); };
        browser.AddWebResourceRequestedFilter("*", CoreWebView2WebResourceContext.All,
            CoreWebView2WebResourceRequestSourceKinds.All);
        browser.WebResourceRequested += (s, e) => {
            string target = e.Request.Uri;
            if ((publicReadOnly && e.Request.Method != "GET") ||
                (!IsWebsite(target) && !target.StartsWith("data:", StringComparison.Ordinal) &&
                 !target.StartsWith("blob:", StringComparison.Ordinal) && !target.StartsWith("about:", StringComparison.Ordinal)))
                e.Response = environment.CreateWebResourceResponse(null, 403, "External site access only", "");
        };
        browser.ProcessFailed += (s, e) => {
            if (e.ProcessFailedKind == CoreWebView2ProcessFailedKind.BrowserProcessExited ||
                e.ProcessFailedKind == CoreWebView2ProcessFailedKind.RenderProcessExited)
                BeginInvoke((Action)(() => {
                    if (IsDisposed || view == null || view.CoreWebView2 != browser) return;
                    CloseView();
                    environment = null;
                    failed = true;
                    SetStatus("网页进程已中断。请点「刷新 / 重试」。");
                    UpdateButtons();
                }));
        };
    }

    private static string ErrorText(CoreWebView2WebErrorStatus error)
    {
        switch (error)
        {
            case CoreWebView2WebErrorStatus.HostNameNotResolved: return "找不到网站";
            case CoreWebView2WebErrorStatus.Timeout: return "连接超时";
            case CoreWebView2WebErrorStatus.Disconnected: return "网络未连接";
            case CoreWebView2WebErrorStatus.CertificateIsInvalid:
            case CoreWebView2WebErrorStatus.CertificateCommonNameIsIncorrect:
            case CoreWebView2WebErrorStatus.CertificateExpired: return "网站证书无效";
            default: return "连接未完成";
        }
    }

    private void Navigate(string target)
    {
        view.CoreWebView2.Navigate(target);
    }

    private void SetStatus(string message)
    {
        status.Text = browserMode + message;
    }

    private string WebsiteStatus(string message)
    {
        Uri target;
        if (Uri.TryCreate(retryAddress, UriKind.Absolute, out target) && target.Host == "brokerbin.com" &&
            target.AbsolutePath.TrimEnd('/') == "/sign-up")
            return message + " Join 是申请入会。已有会员请点「BrokerBin 登录」。";
        return message;
    }

    private void UpdateButtons()
    {
        var browser = busy || view == null ? null : view.CoreWebView2;
        back.Enabled = browser != null && browser.CanGoBack;
        forward.Enabled = browser != null && browser.CanGoForward;
        clear.Enabled = browser != null;
        homeButton.Enabled = loginButton.Enabled = refresh.Enabled = !busy;
    }

    private void CloseView()
    {
        loadingTimer.Stop();
        var old = view;
        view = null;
        if (old != null) old.Dispose();
    }

    private async void ClearBrowsingData(object sender, EventArgs args)
    {
        if (MessageBox.Show(this, "清除当前工作区的网页会话、缓存和网页历史？清除后可用其他账号重新登录。报价、联系人和邮件记录会保留。",
            "清除浏览数据", MessageBoxButtons.OKCancel, MessageBoxIcon.Question) != DialogResult.OK) return;
        busy = resetting = true;
        loadingTimer.Stop();
        UpdateButtons();
        SetStatus("正在清除浏览数据…");
        bool cleared = false;
        try
        {
            var browser = view.CoreWebView2;
            var blank = new TaskCompletionSource<bool>();
            EventHandler<CoreWebView2NavigationCompletedEventArgs> complete = (s, e) =>
                { if (browser.Source == "about:blank") blank.TrySetResult(e.IsSuccess); };
            browser.NavigationCompleted += complete;
            try
            {
                browser.Stop();
                browser.Navigate("about:blank");
                if (await Task.WhenAny(blank.Task, Task.Delay(4000)) != blank.Task || !await blank.Task)
                    throw new InvalidOperationException();
                if (IsDisposed) return;
                await browser.Profile.ClearBrowsingDataAsync(CoreWebView2BrowsingDataKinds.AllProfile);
            }
            finally { if (!IsDisposed) browser.NavigationCompleted -= complete; }
            if (IsDisposed) return;
            CloseView();
            retryAddress = null;
            cleared = true;
        }
        catch (Exception)
        {
            if (!IsDisposed) SetStatus("未能确认已清除浏览数据。请重试，或在网站内先退出账号。");
        }
        finally
        {
            busy = resetting = false;
            if (!IsDisposed) UpdateButtons();
        }
        if (cleared) await OpenLogin();
    }
}

internal static class BrowserEnvironment
{
    public static async Task<CoreWebView2Environment> Create(string folder, bool test, string portVariable)
    {
        string options = "--disable-background-networking --disable-sync";
        ushort port;
        if (test && UInt16.TryParse(Environment.GetEnvironmentVariable(portVariable), out port) && port != 0)
            options += " --remote-debugging-port=" + port + " --remote-debugging-address=127.0.0.1";
        var settings = new CoreWebView2EnvironmentOptions(options) { ExclusiveUserDataFolderAccess = true };
        var environment = await CoreWebView2Environment.CreateAsync(null, folder, settings);
        if (!String.Equals(Path.GetFullPath(environment.UserDataFolder), Path.GetFullPath(folder), StringComparison.OrdinalIgnoreCase))
            throw new InvalidOperationException("Unexpected browser data directory");
        return environment;
    }
}
