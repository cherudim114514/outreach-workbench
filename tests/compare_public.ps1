param(
    [Parameter(Mandatory)][string]$Playwright,
    [Parameter(Mandatory)][string]$Trial,
    [Parameter(Mandatory)][string]$Scratch
)
$ErrorActionPreference='Stop'
if(Test-Path -LiteralPath $Scratch){throw 'Choose a new comparison folder.'}
New-Item -ItemType Directory -Path $Scratch | Out-Null
$exe=(Resolve-Path -LiteralPath $Trial).Path
$env:OUTREACH_PLAYWRIGHT=(Resolve-Path -LiteralPath $Playwright).Path
$env:OUTREACH_BROWSER_FIXTURE_PORT=$null
function Available-Port {
    $tcp=[Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback,0)
    $tcp.Start()
    try{$tcp.LocalEndpoint.Port}finally{$tcp.Stop()}
}
$env:OUTREACH_WORKBENCH_CHECK_PORT=Available-Port
do {$env:OUTREACH_SITE_CHECK_PORT=Available-Port} while($env:OUTREACH_SITE_CHECK_PORT -eq $env:OUTREACH_WORKBENCH_CHECK_PORT)
$run=Join-Path $Scratch 'webview'
$localEndpoint="http://127.0.0.1:$env:OUTREACH_WORKBENCH_CHECK_PORT"
$siteEndpoint="http://127.0.0.1:$env:OUTREACH_SITE_CHECK_PORT"
$null=Start-Process -FilePath $exe -ArgumentList ('--trial-for-test "'+$run+'"') -WindowStyle Hidden -PassThru
try {
    @'
const {chromium}=require(process.env.OUTREACH_PLAYWRIGHT);
const pause=ms=>new Promise(r=>setTimeout(r,ms));
async function wait(endpoint,test){
  for(let i=0;i<120;i++){try{
    const targets=await (await fetch(endpoint+"/json/list")).json();
    if(targets.some(test))return;
  }catch{}await pause(170);}
  throw Error("Expected isolated target unavailable");
}
(async()=>{
  const [local,site]=process.argv.slice(2);
  await wait(local,t=>t.title==="开发信工作台");
  const b=await chromium.connectOverCDP(local);
  const p=b.contexts().flatMap(c=>c.pages()).find(t=>t.url().startsWith("http://127.0.0.1:"));
  await p.locator("body[data-ready=true]").waitFor();
  await p.getByRole("button",{name:"内置浏览器",exact:true}).click();
  await wait(site,t=>t.url==="https://brokerbin.com/"||t.url==="https://members.brokerbin.com/");
  process.exit(0);
})().catch(e=>{console.error(e.message);process.exit(1)});
'@ | node - $localEndpoint $siteEndpoint
    if($LASTEXITCODE -ne 0){throw 'Comparison window unavailable'}
    node (Join-Path $PSScriptRoot 'inspect_public.cjs') $siteEndpoint | Set-Content -LiteralPath (Join-Path $Scratch 'webview.jsonl') -Encoding utf8
    if($LASTEXITCODE -ne 0){throw 'WebView2 comparison failed'}
} finally {
    $windows=Get-CimInstance Win32_Process -Filter "Name='WorkbenchWindow.exe'" |
        Where-Object {$_.ExecutablePath -eq (Join-Path $run 'app/WorkbenchWindow.exe')}
    foreach($window in $windows){[void](Get-Process -Id $window.ProcessId).CloseMainWindow()}
}
