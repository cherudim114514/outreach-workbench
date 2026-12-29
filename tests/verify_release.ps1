param(
    [Parameter(Mandatory)][string]$Playwright,
    [string]$Scratch = (Join-Path $env:TEMP ('Outreach018-Acceptance-' + [Guid]::NewGuid().ToString('N').Substring(0,8)))
)
$ErrorActionPreference = 'Stop'
$versionRoot = Split-Path $PSScriptRoot
$archive = Split-Path $versionRoot
$Scratch = [IO.Path]::GetFullPath($Scratch)
if (Test-Path -LiteralPath $Scratch) { throw 'Choose a new scratch directory.' }
New-Item -ItemType Directory -Path $Scratch | Out-Null
Write-Output "Scratch: $Scratch"
$setup = Join-Path $versionRoot 'dist/OutreachWorkbench-Setup-0.1.12.exe'
$trial = Join-Path $versionRoot 'dist/OutreachWorkbench-Trial-0.1.12.exe'

function Expand-Workbench($exe,$target) {
    $extract = Start-Process -FilePath $exe -ArgumentList ('--extract-for-test "'+$target+'"') -WindowStyle Hidden -Wait -PassThru
    if ($extract.ExitCode -ne 0) { throw "Package extraction failed: $($extract.ExitCode)" }
}
function Assert-Exit($label) {
    if ($LASTEXITCODE -ne 0) { throw "$label failed: $LASTEXITCODE" }
}
function Wait-Condition($label,[scriptblock]$test) {
    for ($attempt=0; $attempt -lt 100; $attempt++) {
        if (& $test) { return }
        Start-Sleep -Milliseconds 150
    }
    throw "Timed out: $label"
}
function Get-TrialWindow {
    Get-CimInstance Win32_Process -Filter "Name='WorkbenchWindow.exe'" |
        Where-Object { $_.ExecutablePath -eq (Join-Path $native 'app/WorkbenchWindow.exe') }
}

$oldPlaywright = $env:OUTREACH_PLAYWRIGHT
$oldCheckPort = $env:OUTREACH_WORKBENCH_CHECK_PORT
$oldMock = $env:OUTREACH_TEST_MOCK
$oldMailTestCA = $env:OUTREACH_MAIL_TEST_CA
$oldMailboxCapture = $env:OUTREACH_MAILBOX_CAPTURE
$env:OUTREACH_PLAYWRIGHT = (Resolve-Path -LiteralPath $Playwright).Path
$env:OUTREACH_MAIL_TEST_CA = $null
$native = Join-Path $Scratch 'native'
$nativeData = Join-Path $native 'data'
Push-Location $versionRoot
try {
    $setupApp = Join-Path $Scratch 'setup'
    $trialApp = Join-Path $Scratch 'trial'
    Expand-Workbench $setup $setupApp
    Expand-Workbench $trial $trialApp
    $python = Join-Path $setupApp 'runtime/python.exe'
    $trialPython = Join-Path $trialApp 'runtime/python.exe'
    & $python -B -I tests/check_package.py $setup $trial $archive
    Assert-Exit 'Package contents'
    & $python -B -X utf8 -m unittest discover -s tests -v
    Assert-Exit 'Python regression'
    & $python -B -X utf8 -m tests.replay_seagate $archive (Join-Path $archive '业务资料/报价表/Seagate-HDD-Bluelite.xlsx') (Join-Path $archive '业务资料/开发信跳过名单.md')
    Assert-Exit 'Seagate archived replay'
    $fixtures = Join-Path $Scratch 'fixtures'
    & $python -B tests/make_ui_fixtures.py $archive $fixtures
    Assert-Exit 'Synthetic UI material'
    $env:OUTREACH_MAILBOX_CAPTURE = Join-Path $Scratch '业务邮箱_正式版离线验收.png'
    node tests/ui_smoke.cjs (Join-Path $Scratch 'ui-clean') (Join-Path $fixtures 'ui-input.json') $setupApp
    Assert-Exit 'Edge UI smoke'
    node tests/ui_import_guard.cjs (Join-Path $fixtures 'legacy') $setupApp (Join-Path $fixtures 'regression-offers-017.xlsx')
    Assert-Exit 'Edge import and approval guards'

    $legacyDb = Join-Path $fixtures 'legacy/workbench.sqlite3'
    $legacyHash = (Get-FileHash -LiteralPath $legacyDb).Hash
    $blocked = Start-Process -FilePath $trialPython -ArgumentList ('-I -B "'+(Join-Path $trialApp 'start.py')+'" --no-open --data "'+(Split-Path $legacyDb)+'"') -WindowStyle Hidden -Wait -PassThru
    if ($blocked.ExitCode -eq 0 -or (Get-FileHash -LiteralPath $legacyDb).Hash -ne $legacyHash) { throw 'Trial crossed into normal data.' }
    $legacyTrial = Join-Path $Scratch 'legacy-trial'
    New-Item -ItemType Directory -Path $legacyTrial | Out-Null
    New-Item -ItemType File -Path (Join-Path $legacyTrial '.offline-trial') | Out-Null
    Copy-Item -LiteralPath $legacyDb -Destination (Join-Path $legacyTrial 'workbench.sqlite3')
    $blocked = Start-Process -FilePath $trialPython -ArgumentList ('-I -B "'+(Join-Path $trialApp 'start.py')+'" --no-open --data "'+$legacyTrial+'"') -WindowStyle Hidden -Wait -PassThru
    if ($blocked.ExitCode -eq 0 -or (Get-FileHash -LiteralPath (Join-Path $legacyTrial 'workbench.sqlite3')).Hash -ne $legacyHash) { throw 'New trial crossed into the old trial workspace.' }

    $listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, 0)
    $listener.Start()
    $port = $listener.LocalEndpoint.Port
    $listener.Stop()
    $endpoint = "http://127.0.0.1:$port"
    $env:OUTREACH_WORKBENCH_CHECK_PORT = $port
    $env:OUTREACH_TEST_MOCK = '1'
    $nativeArgs = '--trial-for-test "'+$native+'"'
    $null = Start-Process -FilePath $trial -ArgumentList $nativeArgs -WindowStyle Hidden -PassThru
    Wait-Condition 'WebView2 target' {
        try { @(Invoke-RestMethod -Uri "$endpoint/json/list" -TimeoutSec 2 | Where-Object { $_.title -eq '开发信工作台' }).Count -eq 1 }
        catch { $false }
    }
    $first = @(Get-TrialWindow)
    if ($first.Count -ne 1) { throw 'Expected one embedded window after first launch.' }
    $session = Join-Path $nativeData 'session.url'
    $sessionHash = (Get-FileHash -LiteralPath $session).Hash
    & ./tests/native_controls.ps1 -WindowProcessId $first[0].ProcessId -Action Minimize
    $reopen = Start-Process -FilePath $trial -ArgumentList $nativeArgs -WindowStyle Hidden -PassThru
    Wait-Condition 'repeat trial launcher exit' { $reopen.HasExited }
    if ($reopen.ExitCode -ne 0) { throw 'Repeat trial launch failed.' }
    Start-Sleep -Milliseconds 650
    $second = @(Get-TrialWindow)
    if ($second.Count -ne 1 -or $second[0].ProcessId -ne $first[0].ProcessId -or
        (Get-FileHash -LiteralPath $session).Hash -ne $sessionHash) { throw 'Repeat launch opened another trial window or server.' }
    & ./tests/native_controls.ps1 -WindowProcessId $first[0].ProcessId -Action WaitRestored
    node tests/ui_trial.cjs $endpoint $nativeData $fixtures
    Assert-Exit 'Embedded WebView2 workflow'
    if (@(Get-TrialWindow).Count -ne 1) { throw 'The second launcher left an extra window.' }
    if (!(Get-Process -Id $first[0].ProcessId).CloseMainWindow()) { throw 'Native window did not accept a close request.' }
    Wait-Condition 'trial session shutdown' { !(Test-Path -LiteralPath $session) }
    if (!(Test-Path -LiteralPath (Join-Path $nativeData 'workbench.sqlite3'))) { throw 'Trial work was not retained locally.' }
    Write-Output 'Trial process: duplicate launch reused one window and server; close ended the session; trial database retained.'
    Get-FileHash -LiteralPath $setup,$trial -Algorithm SHA256 | Format-List Hash,Path
} finally {
    foreach ($window in @(Get-TrialWindow)) {
        [void](Get-Process -Id $window.ProcessId -ErrorAction SilentlyContinue).CloseMainWindow()
    }
    Pop-Location
    $env:OUTREACH_PLAYWRIGHT = $oldPlaywright
    $env:OUTREACH_WORKBENCH_CHECK_PORT = $oldCheckPort
    $env:OUTREACH_TEST_MOCK = $oldMock
    $env:OUTREACH_MAIL_TEST_CA = $oldMailTestCA
    $env:OUTREACH_MAILBOX_CAPTURE = $oldMailboxCapture
}
