param(
    [Parameter(Mandatory)][string]$Playwright,
    [string]$FixturePython = 'python',
    [string]$Scratch = (Join-Path $env:TEMP ('Outreach011-Mail-' + [Guid]::NewGuid().ToString('N').Substring(0,8)))
)
$ErrorActionPreference='Stop'
$Scratch=[IO.Path]::GetFullPath($Scratch)
if(Test-Path -LiteralPath $Scratch){throw 'Choose a new scratch directory.'}
New-Item -ItemType Directory -Path $Scratch | Out-Null
$trial=Join-Path (Split-Path $PSScriptRoot) 'dist/OutreachWorkbench-Trial-0.1.12.exe'
$native=Join-Path $Scratch 'trial'
$fixture=Join-Path $Scratch 'fixtures'
$work=Join-Path $native 'data'
$session=Join-Path $work 'session.url'
$hostExe=Join-Path $native 'app/WorkbenchWindow.exe'
$fixtureScript=Join-Path $PSScriptRoot 'mail_fixture.py'
$variables='OUTREACH_PLAYWRIGHT','OUTREACH_WORKBENCH_CHECK_PORT','OUTREACH_MAIL_TEST_CA'
$prior=@{}
foreach($name in $variables){$prior[$name]=[Environment]::GetEnvironmentVariable($name)}

function Wait-Ready([scriptblock]$condition,[string]$label) {
    for($attempt=0;$attempt -lt 100;$attempt++){
        if(& $condition){return}
        Start-Sleep -Milliseconds 140
    }
    throw "Timed out: $label"
}
function Get-TestWindow {
    Get-CimInstance Win32_Process -Filter "Name='WorkbenchWindow.exe'" |
        Where-Object {$_.ExecutablePath -eq $hostExe}
}
function Get-TestBrowser {
    $profile=[regex]::Escape((Join-Path $work 'webview'))
    Get-CimInstance Win32_Process -Filter "Name='msedgewebview2.exe'" |
        Where-Object {$_.CommandLine -match ('(?i)--user-data-dir="?'+$profile+'(?="|\s|$)')}
}

try {
    $fixtureProcess=Start-Process -FilePath $FixturePython -ArgumentList ('-B "'+$fixtureScript+'" "'+$fixture+'" --full') -WindowStyle Hidden -PassThru
    Wait-Ready {
        if($fixtureProcess.HasExited){throw 'Fixture Python needs cryptography and must be able to start loopback servers.'}
        Test-Path -LiteralPath (Join-Path $fixture 'ready.json')
    } 'fake mail servers'
    $listen=[Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback,0)
    $listen.Start()
    $port=$listen.LocalEndpoint.Port
    $listen.Stop()
    $env:OUTREACH_PLAYWRIGHT=(Resolve-Path -LiteralPath $Playwright).Path
    $env:OUTREACH_WORKBENCH_CHECK_PORT=$port
    $env:OUTREACH_MAIL_TEST_CA=Join-Path $fixture 'ca.pem'
    $entry=Start-Process -FilePath $trial -ArgumentList ('--trial-for-test "'+$native+'"') -WindowStyle Hidden -PassThru
    Wait-Ready {
        if($entry.HasExited -and $entry.ExitCode -ne 0){throw 'Trial launcher failed.'}
        Test-Path -LiteralPath $session
    } 'trial session'
    Wait-Ready {
        try {
            $targets=Invoke-RestMethod -Uri "http://127.0.0.1:$port/json/list" -TimeoutSec 2
            @($targets | Where-Object { $_.title -eq '开发信工作台' -and $_.type -eq 'page' }).Count -eq 1
        } catch { $false }
    } 'WebView2 workbench page'
    $packagePython=Join-Path $native 'app/runtime/python.exe'
    & $packagePython -B (Join-Path $PSScriptRoot 'make_ui_fixtures.py') (Split-Path (Split-Path $PSScriptRoot)) (Join-Path $Scratch 'offers')
    if($LASTEXITCODE -ne 0){throw 'Offer fixture generation failed.'}
    node (Join-Path $PSScriptRoot 'ui_mail_check.cjs') "http://127.0.0.1:$port" $work $fixture (Join-Path $Scratch '试用邮箱检查.png') first (Join-Path $Scratch 'offers')
    if($LASTEXITCODE -ne 0){throw 'Embedded mail verification failed.'}
    foreach($window in @(Get-TestWindow)){
        & (Join-Path $PSScriptRoot 'native_controls.ps1') -WindowProcessId $window.ProcessId -Action Close
    }
    Wait-Ready {
        !(Test-Path -LiteralPath $session) -and @(Get-TestWindow).Count -eq 0 -and @(Get-TestBrowser).Count -eq 0
    } 'trial and WebView2 shutdown'
    $entry=Start-Process -FilePath $trial -ArgumentList ('--trial-for-test "'+$native+'"') -WindowStyle Hidden -PassThru
    Wait-Ready {
        try {
            (Test-Path -LiteralPath $session) -and
            @((Invoke-RestMethod -Uri "http://127.0.0.1:$port/json/list" -TimeoutSec 2) | Where-Object { $_.title -eq '开发信工作台' }).Count -eq 1
        } catch { $false }
    } 'reopened WebView2 workbench'
    node (Join-Path $PSScriptRoot 'ui_mail_check.cjs') "http://127.0.0.1:$port" $work $fixture (Join-Path $Scratch '试用邮箱检查.png') reopen (Join-Path $Scratch 'offers')
    if($LASTEXITCODE -ne 0){throw 'Reopen and resume verification failed.'}
    foreach($window in @(Get-TestWindow)){
        & (Join-Path $PSScriptRoot 'native_controls.ps1') -WindowProcessId $window.ProcessId -Action Close
    }
    Wait-Ready {
        !(Test-Path -LiteralPath $session) -and @(Get-TestWindow).Count -eq 0 -and @(Get-TestBrowser).Count -eq 0
    } 'reopened trial shutdown'
    $trialPython=Join-Path $native 'app/runtime/python.exe'
    & $trialPython -B -I (Join-Path $PSScriptRoot 'check_mail_artifacts.py') $work
    if($LASTEXITCODE -ne 0){throw 'Storage audit failed.'}
    Write-Output "Scratch: $Scratch"
} finally {
    foreach($window in @(Get-TestWindow)){
        try{& (Join-Path $PSScriptRoot 'native_controls.ps1') -WindowProcessId $window.ProcessId -Action Close}
        catch{Write-Warning 'Test window could not be closed gracefully.'}
    }
    if($fixtureProcess -and !$fixtureProcess.HasExited){Stop-Process -Id $fixtureProcess.Id}
    foreach($name in $variables){[Environment]::SetEnvironmentVariable($name,$prior[$name])}
}
