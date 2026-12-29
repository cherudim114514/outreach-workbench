"""Build a normal installer and a separate trial with the verified 0.1.7 runtime."""
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZIP_DEFLATED
import hashlib, os, shutil, subprocess, sys, urllib.request

ROOT=Path(__file__).resolve().parents[1]
DIST=ROOT/'dist'
CSC=Path(os.environ['WINDIR'])/'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
BASE=ROOT.parent/'开发信群发独立程序/dist/OutreachWorkbench-Setup-0.1.7.exe'
SDK_URL='https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/1.0.3537.50/microsoft.web.webview2.1.0.3537.50.nupkg'

def checked(path, expected):
    if hashlib.sha256(path.read_bytes()).hexdigest()!=expected:
        raise ValueError('组件校验失败 '+path.name)
    return ZipFile(path)

def compile_exe(name,output,refs=(),options=(),sources=()):
    subprocess.run([str(CSC),'/nologo','/platform:x64','/optimize+','/target:winexe','/out:'+str(output),
                    '/reference:System.Windows.Forms.dll',*['/reference:'+str(r) for r in refs],*options,
                    *[str(ROOT/'packaging'/source) for source in (name, *sources)]],cwd=CSC.parent,check=True)

def build():
    DIST.mkdir(exist_ok=True)
    with TemporaryDirectory(prefix='Outreach-build-') as scratch:
        stage=Path(scratch)/'package'
        stage.mkdir()
        sdk=Path(sys.argv[1]).resolve() if len(sys.argv)>1 else Path(scratch)/'support.nupkg'
        if len(sys.argv)==1:
            urllib.request.urlretrieve(SDK_URL,sdk)
        with checked(BASE,'1209b44f19ac6c2068cd4230fdf4e494fd00038fe3749ad88f3f6cc212ae974d') as original:
            for item in original.namelist():
                if item.startswith('runtime/') or item=='Component-licenses.txt':original.extract(item,stage)
        libs=['Microsoft.Web.WebView2.Core.dll','Microsoft.Web.WebView2.WinForms.dll']
        with checked(sdk,'5ea526bbd728adda0da4d31219267e96460494a427e4894c4e09d9f320f4b9aa') as z:
            for f in libs:(stage/f).write_bytes(z.read('lib/net462/'+f))
            (stage/'WebView2Loader.dll').write_bytes(z.read('runtimes/win-x64/native/WebView2Loader.dll'))
            for f in ('LICENSE.txt','NOTICE.txt'):(stage/('WebView2-'+f)).write_bytes(z.read(f))
        with (stage/'Component-licenses.txt').open('a',encoding='utf-8') as f:
            f.write('\nMicrosoft.Web.WebView2 1.0.3537.50 (WebView2-LICENSE.txt, WebView2-NOTICE.txt)\n')
        (stage/'outreach/web').mkdir(parents=True)
        for name in ['__init__.py','app.py','mail.py','mail_check.py','planning.py','quotes.py','legacy.py','assist.py','store.py',
                     'web/index.html','web/ui.js','web/guide.js','web/account.js','web/style.css','web/contact-example.csv']:
            shutil.copyfile(ROOT/'outreach'/name,stage/'outreach'/name)
        shutil.copyfile(ROOT/'packaging/start.py',stage/'start.py')
        compile_exe('WorkbenchWindow.cs',stage/'WorkbenchWindow.exe',['System.Drawing.dll',*(stage/f for f in libs)],
                    sources=('WebsitePanel.cs',))
        payload=Path(scratch)/'outreach.zip'
        for mode in ['Setup','Trial']:
            trial = mode == 'Trial'
            defines = ['/define:TRIAL'] if trial else []
            compile_exe('Launcher.cs', stage/'OutreachWorkbench.exe', options=defines)
            with ZipFile(payload,'w',compression=ZIP_DEFLATED,compresslevel=7) as z:
                for item in sorted(stage.rglob('*')):
                    if item.is_file():z.write(item,item.relative_to(stage).as_posix())
                if trial:
                    z.writestr('outreach/_full_trial', '0.1.12\n')
            options=['/resource:'+str(payload)+',outreach.zip']
            output=DIST/f'OutreachWorkbench-{mode}-0.1.12.exe'
            compile_exe('Installer.cs',output,('System.IO.Compression.dll','System.IO.Compression.FileSystem.dll','Microsoft.CSharp.dll'),options+defines)
            print(output.name,hashlib.sha256(output.read_bytes()).hexdigest())
if __name__=='__main__':build()
