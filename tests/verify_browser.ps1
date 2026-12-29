param(
    [Parameter(Mandatory)][string]$Playwright,
    [string]$Scratch = (Join-Path $env:TEMP ('Outreach010-Browser-' + [Guid]::NewGuid().ToString('N').Substring(0,8))),
    [switch]$Public,
    [switch]$PublicOnly
)
$ErrorActionPreference = 'Stop'
$versionRoot = Split-Path $PSScriptRoot
$Scratch = [IO.Path]::GetFullPath($Scratch)
if (Test-Path -LiteralPath $Scratch) { throw 'Choose a new scratch directory.' }
New-Item -ItemType Directory -Path $Scratch | Out-Null
Write-Output "Scratch: $Scratch"
$trial = Join-Path $versionRoot 'dist/OutreachWorkbench-Trial-0.1.12.exe'
$fixture = Join-Path $Scratch 'fixture'
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'browser_fixture') -Destination $fixture -Recurse
$variables = 'OUTREACH_PLAYWRIGHT','OUTREACH_WORKBENCH_CHECK_PORT','OUTREACH_SITE_CHECK_PORT','OUTREACH_BROWSER_FIXTURE_PORT','OUTREACH_TEST_MOCK','OUTREACH_PUBLIC_GET_ONLY','OUTREACH_MAIL_TEST_CA'
$prior = @{}
foreach($name in $variables) { $prior[$name]=[Environment]::GetEnvironmentVariable($name) }
$env:OUTREACH_PLAYWRIGHT=(Resolve-Path -LiteralPath $Playwright).Path
$env:OUTREACH_TEST_MOCK=$null
$env:OUTREACH_MAIL_TEST_CA=$null
$pwsh=(Get-Process -Id $PID).Path

function Get-AvailablePort {
    $listen = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, 0)
    $listen.Start()
    try { return $listen.LocalEndpoint.Port } finally { $listen.Stop() }
}

function Wait-Condition($label,[scriptblock]$test) {
    for($attempt=0;$attempt -lt 100;$attempt++){
        if(& $test) { return }
        Start-Sleep -Milliseconds 150
    }
    throw "Timed out: $label"
}

function Get-Window([string]$app) {
    Get-CimInstance Win32_Process -Filter "Name='WorkbenchWindow.exe'" |
        Where-Object { $_.ExecutablePath -eq (Join-Path $app 'app/WorkbenchWindow.exe') }
}

function Get-TestProcesses([string]$app) {
    $launcher = Join-Path $app 'app/OutreachWorkbench.exe'
    $hostWindow = Join-Path $app 'app/WorkbenchWindow.exe'
    $python = Join-Path $app 'app/runtime/pythonw.exe'
    Get-CimInstance Win32_Process -Filter "Name='OutreachWorkbench.exe' OR Name='WorkbenchWindow.exe' OR Name='pythonw.exe' OR Name='msedgewebview2.exe'" |
        Where-Object {
            $_.ExecutablePath -in @($launcher,$hostWindow,$python) -or
            ($_.Name -eq 'msedgewebview2.exe' -and
             $_.CommandLine -match ('(?i)--user-data-dir="?'+[regex]::Escape((Join-Path $app 'data'))+'\\(?:website-webview|webview)(?="|\s|$)'))
        }
}

function Stop-TestWindow([string]$app,[string]$session) {
    foreach($window in @(Get-Window $app)) {
        try { & "$PSScriptRoot/native_controls.ps1" -WindowProcessId $window.ProcessId -Action Close }
        catch { Write-Warning 'Graceful close could not finish. Checking the isolated test processes.' }
    }
    try {
        Wait-Condition 'isolated trial processes and session closed' {
            !(Test-Path -LiteralPath $session) -and @(Get-TestProcesses $app).Count -eq 0
        }
    } catch {
        $remaining = @(Get-TestProcesses $app)
        if ($remaining.Count) {
            Write-Warning "Stopping $($remaining.Count) remaining isolated test processes."
            foreach ($testProcess in $remaining) {
                Stop-Process -Id $testProcess.ProcessId -ErrorAction SilentlyContinue
            }
        }
        Wait-Condition 'isolated processes stopped after cleanup' { @(Get-TestProcesses $app).Count -eq 0 }
        if (Test-Path -LiteralPath $session) { Remove-Item -LiteralPath $session }
        throw 'The isolated trial required fallback cleanup.'
    }
}

function Test-NativeSite([string]$scenario,[string]$app) {
    do {$workbenchPort=Get-AvailablePort} while ($workbenchPort -eq $fixturePort)
    do {$sitePort=Get-AvailablePort} while ($sitePort -in @($workbenchPort,$fixturePort))
    $env:OUTREACH_WORKBENCH_CHECK_PORT=$workbenchPort
    $env:OUTREACH_SITE_CHECK_PORT=$sitePort
    $env:OUTREACH_BROWSER_FIXTURE_PORT=if ($scenario -eq 'public') { $null } else { $fixturePort }
    $env:OUTREACH_PUBLIC_GET_ONLY=if ($scenario -eq 'public') { '1' } else { $null }
    $data=Join-Path $app 'data'
    $session=Join-Path $data 'session.url'
    $bootstrap=Start-Process -FilePath $trial -ArgumentList ('--trial-for-test "'+$app+'"') -WindowStyle Hidden -PassThru
    $failure=$null
    try {
        Wait-Condition 'trial session and native window' { (Test-Path -LiteralPath $session) -and @(Get-Window $app).Count -eq 1 }
        if ($bootstrap.HasExited -and $bootstrap.ExitCode -ne 0) { throw 'Trial bootstrap failed.' }
        $id=(Get-Window $app).ProcessId
        node (Join-Path $PSScriptRoot 'ui_browser.cjs') $scenario $workbenchPort $sitePort $id $data $fixture $Scratch $pwsh $fixturePort
        if($LASTEXITCODE -ne 0) { throw "Browser test failed: $scenario" }
    } catch {
        $failure=$_
    } finally {
        try {
            Stop-TestWindow $app $session
        } catch {
            if (!$failure) { throw }
            Write-Warning ("Cleanup after the failed test: " + $_.Exception.Message)
        }
    }
    if ($failure) { throw $failure }
}

try {
    $fixturePort=Get-AvailablePort
    if(!$PublicOnly) {
        Test-NativeSite 'fixture' (Join-Path $Scratch 'workspace-a')
        Test-NativeSite 'isolated' (Join-Path $Scratch 'workspace-b')
        Test-NativeSite 'reopen' (Join-Path $Scratch 'workspace-a')
    }
    if($Public -or $PublicOnly) { Test-NativeSite 'public' (Join-Path $Scratch 'workspace-public') }
    Write-Output 'Native browser checks passed.'
} finally {
    foreach($name in $variables) { [Environment]::SetEnvironmentVariable($name,$prior[$name]) }
}
