param(
    [Parameter(Mandatory)][int]$WindowProcessId,
    [Parameter(Mandatory)][ValidateSet('Click','ConfirmClear','WaitForClear','Close','Address','Status','Capture','Resize','Minimize','WaitRestored')][string]$Action,
    [string]$Value
)
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$window = Get-Process -Id $WindowProcessId
if ($window.ProcessName -ne 'WorkbenchWindow') { throw 'Missing workbench process.' }
if (-not ('WorkbenchControls' -as [type])) {
Add-Type @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;
public static class WorkbenchControls {
    public delegate bool WindowCallback(IntPtr hwnd, IntPtr data);
    [StructLayout(LayoutKind.Sequential)]
    public struct Bounds { public int Left, Top, Right, Bottom; }
    [DllImport("user32.dll")]
    public static extern bool GetWindowRect(IntPtr hwnd, out Bounds bounds);
    [DllImport("user32.dll")]
    public static extern bool PrintWindow(IntPtr hwnd, IntPtr dc, uint options);
    [DllImport("user32.dll")]
    public static extern bool SetWindowPos(IntPtr hwnd, IntPtr behind, int x, int y, int width, int height, uint flags);
    [DllImport("user32.dll")]
    public static extern bool EnumChildWindows(IntPtr hwnd, WindowCallback callback, IntPtr data);
    [DllImport("user32.dll")]
    public static extern bool EnumWindows(WindowCallback callback, IntPtr data);
    [DllImport("user32.dll")]
    public static extern uint GetWindowThreadProcessId(IntPtr hwnd, out int pid);
    [DllImport("user32.dll")]
    public static extern IntPtr GetDlgItem(IntPtr hwnd, int controlId);
    [DllImport("user32.dll")]
    public static extern IntPtr GetWindow(IntPtr hwnd, uint command);
    [DllImport("user32.dll")]
    public static extern bool IsWindowVisible(IntPtr hwnd);
    [DllImport("user32.dll")]
    public static extern bool IsWindowEnabled(IntPtr hwnd);
    [DllImport("user32.dll")]
    public static extern bool IsIconic(IntPtr hwnd);
    [DllImport("user32.dll")]
    public static extern bool ShowWindowAsync(IntPtr hwnd, int command);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)]
    public static extern int GetClassName(IntPtr hwnd, StringBuilder value, int limit);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)]
    public static extern IntPtr SendMessageTimeout(IntPtr hwnd, uint message, IntPtr count, StringBuilder value,
        uint flags, uint milliseconds, out IntPtr result);
    [DllImport("user32.dll", EntryPoint = "SendMessageTimeoutW")]
    public static extern IntPtr SendCommand(IntPtr hwnd, uint message, IntPtr wParam, IntPtr lParam,
        uint flags, uint milliseconds, out IntPtr result);
    [DllImport("user32.dll")]
    public static extern bool PostMessage(IntPtr hwnd, uint message, IntPtr wParam, IntPtr lParam);
    public static string Title(IntPtr hwnd) {
        var text = new StringBuilder(2048);
        IntPtr result;
        SendMessageTimeout(hwnd, 0x000D, new IntPtr(text.Capacity), text, 2, 400, out result);
        return text.ToString();
    }
    public static string Class(IntPtr hwnd) {
        var text = new StringBuilder(256);
        GetClassName(hwnd, text, text.Capacity);
        return text.ToString();
    }
    public static IntPtr[] VisibleControls(IntPtr root, int processId) {
        var controls = new List<IntPtr>();
        EnumChildWindows(root, (h, d) => {
            int pid;
            GetWindowThreadProcessId(h, out pid);
            if (pid == processId && IsWindowVisible(h)) controls.Add(h);
            return true;
        }, IntPtr.Zero);
        return controls.ToArray();
    }
    public static IntPtr MainWindow(int processId) {
        IntPtr main = IntPtr.Zero;
        EnumWindows((h, d) => {
            int pid;
            GetWindowThreadProcessId(h, out pid);
            if (pid != processId || !IsWindowVisible(h) || GetWindow(h, 4) != IntPtr.Zero ||
                !Class(h).StartsWith("WindowsForms10.Window") || !Title(h).StartsWith("开发信工作台 ")) return true;
            main = h;
            return false;
        }, IntPtr.Zero);
        return main;
    }
    public static IntPtr OwnedDialog(IntPtr owner, string title) {
        IntPtr dialog = IntPtr.Zero;
        EnumWindows((h, d) => {
            if (GetWindow(h, 4) != owner || Class(h) != "#32770" || !IsWindowVisible(h) ||
                (!String.IsNullOrEmpty(title) && Title(h) != title)) return true;
            dialog = h;
            return false;
        }, IntPtr.Zero);
        return dialog;
    }
}
'@
}
$handle=[WorkbenchControls]::MainWindow($WindowProcessId)
if ($handle -eq [IntPtr]::Zero) { if ($Action -eq 'Close') { return }; throw 'Missing workbench window.' }

function Wait-WindowState([scriptblock]$condition,[string]$failure) {
    for($attempt=0;$attempt -lt 40;$attempt++) {
        if (& $condition) { return }
        Start-Sleep -Milliseconds 100
    }
    throw $failure
}

function Click-Control([IntPtr]$control) {
    if ($control -eq [IntPtr]::Zero -or ![WorkbenchControls]::IsWindowEnabled($control) -or
        ![WorkbenchControls]::PostMessage($control,0x00F5,[IntPtr]::Zero,[IntPtr]::Zero)) {
        throw 'Native button not available.'
    }
}

switch ($Action) {
    'Minimize' {
        $null=[WorkbenchControls]::ShowWindowAsync($handle,6)
        Wait-WindowState { [WorkbenchControls]::IsIconic($handle) } 'Native window did not minimize.'
    }
    'WaitRestored' {
        Wait-WindowState { ![WorkbenchControls]::IsIconic($handle) } 'Duplicate launch did not restore the trial window.'
    }
    'Click' {
        $control = [WorkbenchControls]::VisibleControls($handle,$WindowProcessId) |
            Where-Object { [WorkbenchControls]::Class($_) -like '*BUTTON*' -and [WorkbenchControls]::Title($_) -eq $Value } |
            Select-Object -First 1
        if (!$control) { throw "Missing native button: $Value" }
        Click-Control $control
    }
    'WaitForClear' {
        Wait-WindowState {
            [WorkbenchControls]::OwnedDialog($handle,'清除浏览数据') -ne [IntPtr]::Zero -and
                ![WorkbenchControls]::IsWindowEnabled($handle)
        } 'Clear browsing confirmation did not open.'
    }
    'ConfirmClear' {
        $dialog=[IntPtr]::Zero
        for($attempt=0;$attempt -lt 40 -and $dialog -eq [IntPtr]::Zero;$attempt++) {
            $dialog=[WorkbenchControls]::OwnedDialog($handle,'清除浏览数据')
            if($dialog -eq [IntPtr]::Zero) { Start-Sleep -Milliseconds 100 }
        }
        if($dialog -eq [IntPtr]::Zero) { throw 'Clear browsing confirmation did not open.' }
        $ok=[WorkbenchControls]::GetDlgItem($dialog,1)
        $reply=[IntPtr]::Zero
        if ($ok -eq [IntPtr]::Zero -or ![WorkbenchControls]::IsWindowEnabled($ok) -or
            [WorkbenchControls]::SendCommand($dialog,0x0111,[IntPtr]1,$ok,2,3000,[ref]$reply) -eq [IntPtr]::Zero) {
            throw 'Clear browsing confirmation did not accept OK.'
        }
        Wait-WindowState {
            [WorkbenchControls]::OwnedDialog($handle,'清除浏览数据') -eq [IntPtr]::Zero -and
                [WorkbenchControls]::IsWindowEnabled($handle)
        } 'Clear browsing confirmation did not close.'
    }
    'Close' {
        $dialog=[WorkbenchControls]::OwnedDialog($handle,$null)
        if($dialog -ne [IntPtr]::Zero) {
            $cancel=[WorkbenchControls]::GetDlgItem($dialog,2)
            if($cancel -ne [IntPtr]::Zero) {
                $reply=[IntPtr]::Zero
                $null=[WorkbenchControls]::SendCommand($dialog,0x0111,[IntPtr]2,$cancel,2,3000,[ref]$reply)
            } else {
                $null=[WorkbenchControls]::PostMessage($dialog,0x0010,[IntPtr]::Zero,[IntPtr]::Zero)
            }
            Wait-WindowState {
                [WorkbenchControls]::OwnedDialog($handle,$null) -eq [IntPtr]::Zero -and
                    [WorkbenchControls]::IsWindowEnabled($handle)
            } 'Owned dialog did not close.'
        }
        if([WorkbenchControls]::IsWindowEnabled($handle)) {
            $null=[WorkbenchControls]::PostMessage($handle,0x0010,[IntPtr]::Zero,[IntPtr]::Zero)
        }
    }
    'Address' {
        $control = [WorkbenchControls]::VisibleControls($handle,$WindowProcessId) |
            Where-Object { [WorkbenchControls]::Class($_) -like 'WindowsForms*EDIT*' } | Select-Object -First 1
        if (!$control) { throw 'Missing current website address.' }
        [WorkbenchControls]::Title($control)
    }
    'Status' {
        [WorkbenchControls]::VisibleControls($handle,$WindowProcessId) |
            ForEach-Object { [WorkbenchControls]::Title($_) } | Where-Object { $_ -match '网页|页面|拦截' }
    }
    'Resize' {
        if ($Value -notmatch '^(\d{3,4})x(\d{3,4})$') { throw 'Expected a test window size such as 760x600.' }
        if (![WorkbenchControls]::SetWindowPos($handle,[IntPtr]::Zero,0,0,[int]$Matches[1],[int]$Matches[2],0x0016)) {
            throw 'Test window resize failed.'
        }
    }
    'Capture' {
        Add-Type -AssemblyName System.Drawing.Common
        $bounds = [WorkbenchControls+Bounds]::new()
        if (![WorkbenchControls]::GetWindowRect($handle,[ref]$bounds)) { throw 'Window bounds unavailable.' }
        $bitmap = [Drawing.Bitmap]::new(($bounds.Right - $bounds.Left), ($bounds.Bottom - $bounds.Top))
        try {
            $graphics = [Drawing.Graphics]::FromImage($bitmap)
            try {
                $dc = $graphics.GetHdc()
                try {
                    if (![WorkbenchControls]::PrintWindow($handle, $dc, 2)) { throw 'Window capture unavailable.' }
                } finally { $graphics.ReleaseHdc($dc) }
            } finally { $graphics.Dispose() }
            $bitmap.Save($Value,[Drawing.Imaging.ImageFormat]::Png)
        } finally { $bitmap.Dispose() }
    }
}
