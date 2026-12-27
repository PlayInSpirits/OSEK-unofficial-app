"""Offline Windows updater smoke. No credentials, real install, network, or GitHub writes.

Run from the *source* tree under 64-bit Windows 10/11, using 64-bit Python 3.11+:
    python tools/smoke_windows_install.py
For a built release in addition: pass --bundle PATH --sha256 OFFICIAL_SHA256 --version 1.66.
The default uses tiny locally compiled fixture EXEs with a real exclusively locked DLL;
it does not claim to launch the production app. The optional bundle check launches
only --packaging-check from a disposable extracted directory, not a logged-in app.
Static preflight can also run on Linux: python ... --preflight [--root SOURCE_ROOT].
"""
import argparse
import ast
import base64
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from zipfile import ZipFile

NAME = 'ОСЭК-Remastered'
LAUNCHER = r"""
using System; using System.Diagnostics; using System.IO;
class StubLauncher {
 [STAThread] static int Main() {
  string dir = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "_internal");
  var info = new ProcessStartInfo(Path.Combine(dir, "OSEK-App.exe"));
  info.WorkingDirectory = dir; info.UseShellExecute = false;
  using (var child=Process.Start(info)) { child.WaitForExit(); return child.ExitCode; }
 }
}
"""
WORKER = r"""
using System; using System.IO; using System.Threading;
class StubWorker {
 [STAThread] static int Main() {
  var root=Environment.GetEnvironmentVariable("OSEK_FIXTURE_ROOT");
  var ready=Environment.GetEnvironmentVariable("OSEK_UPDATE_READY");
  var mode=Environment.GetEnvironmentVariable("OSEK_FIXTURE_MODE");
  var internalDir=AppDomain.CurrentDomain.BaseDirectory;
  var version=File.ReadAllText(Path.Combine(internalDir, "web", "version.txt")).Trim();
  if (version=="1.65.0") {File.WriteAllText(Path.Combine(root,"old-started"), version);return 0;}
  if (String.IsNullOrEmpty(ready)) return 3;
  // Mimic a real dependent PE/DLL held by a descendant of the outer launcher.
  using (var held=new FileStream(Path.Combine(internalDir,"held.dll"),FileMode.Open,FileAccess.Read,FileShare.None)) {
   File.WriteAllText(Path.Combine(root, "new-started"), version);
   if (mode=="success") {
    string prev=File.ReadAllText(Path.Combine(Path.GetDirectoryName(ready),"previous-internal","web","version.txt"));
    File.WriteAllText(Path.Combine(root,"observed-old-version"), prev.Trim());
    File.WriteAllText(ready, "");
    for (int i=0;i<200 && !File.Exists(Path.Combine(root,"stop-fixture"));i++) Thread.Sleep(100);
    return 0;
   }
   for (int i=0;i<1000 && !File.Exists(Path.Combine(root,"stop-fixture"));i++) Thread.Sleep(100);
   return 4;
  }
 }
}
"""


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def preflight(root):
    # The import graph for the two newly introduced project modules must be statically
    # discoverable by py2exe, not just imported in a browser demo.
    for rel in ('sdo_reborn/release_catalog.py','sdo_reborn/update_journal.py',
                'sdo_reborn/platforms/windows_updates.py','sdo_reborn/app.py',
                'tools/build_py2exe.py','tools/py2exe_entry.py'):
        source=(root/rel).read_text(encoding="utf-8")
        ast.parse(source, filename=rel, feature_version=(3,11))
    app=(root/'sdo_reborn/app.py').read_text(encoding="utf-8")
    require("from . import release_catalog" in app and "from .update_journal import" in app,
            "Release dependencies not statically imported by packaged application")
    entry=(root/'tools/py2exe_entry.py').read_text(encoding="utf-8")
    require("from sdo_reborn.app import main" in entry and "--packaging-check" in entry,
            "Windows bootstrap no longer leads to the application or its self-test")
    for rel in ('web/index.html','web/app.js','web/version.txt','sdo_reborn/install_update.ps1',
                'tools/windows_launcher.cs','assets/icon.ico','assets/icon.png'):
        require((root/rel).is_file(), f"Missing required build input: {rel}")
    print("PASS static source and Windows packaging preflight (not an executable launch)", flush=True)


def controls(root):
    windows=Path(os.environ['SystemRoot'])
    csc=windows/'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
    host=windows/'System32/WindowsPowerShell/v1.0/powershell.exe'
    require(csc.is_file() and host.is_file(), "Requires standard Windows PowerShell and .NET Framework x64 csc")
    return csc,host


def write_exes(root, csc):
    for name,code in (('launcher',LAUNCHER),('worker',WORKER)):
        src=root/(name+'.cs')
        src.write_text(code, encoding="utf-8-sig")
        subprocess.run([str(csc),"/nologo","/target:winexe","/platform:x64",
                        "/out:"+str(root/(name+'.exe')),str(src)],check=True,timeout=45)


def write_app(binroot, dest, version):
    internal=dest/'_internal'; web=internal/'web'
    web.mkdir(parents=True)
    shutil.copyfile(binroot/'launcher.exe',dest/(NAME+'.exe'))
    shutil.copyfile(binroot/'worker.exe',internal/'OSEK-App.exe')
    (web/'version.txt').write_text(version, encoding='ascii')
    (internal/'held.dll').write_bytes(b"fixture of version "+version.encode())


def waitfile(path, timeout=10):
    until=time.monotonic()+timeout
    while not path.is_file() and time.monotonic()<until:
        time.sleep(.05)
    require(path.is_file(), f"Timed out waiting for {path.name}")


def run_swap(binroot, host, helper, mode):
    case=binroot/('Учебный профиль с пробелами '+mode)
    install=case/NAME; stage=install/'.osek-update-fixture'
    write_app(binroot,install,'1.65.0'); write_app(binroot,stage/NAME,'1.66.0')
    env=dict(os.environ, OSEK_FIXTURE_ROOT=str(case), OSEK_FIXTURE_MODE=mode,
             OSEK_UPDATE_EXE=str(install/(NAME+'.exe')), OSEK_UPDATE_STAGE=str(stage),
             OSEK_UPDATE_ERROR=str(case/'step-error.txt'))
    # Real previous PID signal, not a magic potentially unrelated process ID.
    old=subprocess.Popen([sys.executable,'-I','-c','import time;time.sleep(20)'])
    env['OSEK_UPDATE_PID']=str(old.pid)
    cmd=base64.b64encode(helper.read_text(encoding='utf-8-sig').encode('utf-16-le')).decode('ascii')
    proc=subprocess.Popen([str(host),'-NoLogo','-NoProfile','-NonInteractive','-EncodedCommand',cmd],
                          env=env,cwd=install,stdin=subprocess.DEVNULL)
    try:
        waitfile(stage/'installer-ready',15)
        old.terminate(); old.wait(timeout=10)
        require(proc.wait(timeout=120)==0, "Installer process returned an error")
        waitfile(case/'new-started')
        version=(install/'_internal/web/version.txt').read_text(encoding='ascii').strip()
        require(not stage.exists(), "Staging or backup remains after successful operation")
        if mode=='success':
            require(version=='1.66.0' and not (case/'step-error.txt').exists(),
                    'Successful update did not install 1.66 cleanly')
            require((case/'observed-old-version').read_text()=='1.65.0',
                    'Running fixture did not see the old release version before acknowledgement')
        else:
            waitfile(case/'old-started')
            require(version=='1.65.0' and (case/'step-error.txt').is_file(),
                    'Failed new startup did not restore and launch the old app')
            require((install/'_internal/held.dll').read_bytes().endswith(b'1.65.0'),
                    'Old library was not restored')
        print('PASS native Windows helper:',mode,flush=True)
    finally:
        if old.poll() is None: old.terminate(); old.wait(timeout=10)
        # Graceful safety net even for a broken helper leaving our fixture child alive.
        (case/'stop-fixture').touch()
        if proc.poll() is None: proc.kill(); proc.wait(timeout=10)
        time.sleep(.3)


def actual_package(root, scratch, archive, expected, version):
    require(re.fullmatch('[a-fA-F0-9]{64}',expected) is not None, 'Supply a trusted SHA-256 from the release owner')
    with archive.open('rb') as src: digest=hashlib.file_digest(src,'sha256').hexdigest()
    require(digest==expected.lower(),'SHA-256 mismatch; binary not executed')
    sys.path.insert(0,str(root))
    from sdo_reborn.platforms.windows_updates import unpack_bundle
    from sdo_reborn.release_catalog import normalized
    extracted=scratch/'Проверка готового ZIP'; extracted.mkdir()
    unpack_bundle(archive,extracted,normalized(version))
    app=extracted/NAME; internal=app/'_internal'
    for name in ('OSEK-App.exe','library.zip','sdo_reborn/install_update.ps1','web/index.html',
                 'web/app.js','web/version.txt','webview2/msedgewebview2.exe','osek-linux-core.exe'):
        require((internal/name).is_file(), 'Missing packaged asset: '+name)
    with ZipFile(internal/'library.zip') as lib:
        for module in ('sdo_reborn/release_catalog', 'sdo_reborn/update_journal'):
            require(any(n==module+ext for n in lib.namelist() for ext in ('.py','.pyc','.pyo')),
                    'Missing bundled update dependency: '+module)
    appdata=scratch/'Профиль проверки'; appdata.mkdir()
    env=dict(os.environ,APPDATA=str(appdata),LOCALAPPDATA=str(appdata))
    subprocess.run([str(app/(NAME+'.exe')),'--packaging-check'],cwd=app,env=env,
                   check=True,timeout=90,stdin=subprocess.DEVNULL)
    print('PASS exact release SHA-256 and packaged Windows self-test (no account access)',flush=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,default=Path(__file__).resolve().parents[1])
    parser.add_argument('--preflight',action='store_true')
    parser.add_argument('--bundle',type=Path); parser.add_argument('--sha256'); parser.add_argument('--version')
    args=parser.parse_args()
    require(not any([args.bundle,args.sha256,args.version]) or all([args.bundle,args.sha256,args.version]),
            '--bundle, --sha256 and --version are a single set')
    require(not (args.preflight and args.bundle),'--preflight cannot verify a ready binary')
    root=args.root.resolve()
    preflight(root)
    if args.preflight:return
    require(os.name=='nt' and sys.maxsize>2**32,'Native checks require 64-bit Windows and 64-bit Python')
    csc,host=controls(root)
    with tempfile.TemporaryDirectory(prefix='osek-windows-qa-') as tmp:
        scratch=Path(tmp).resolve()
        write_exes(scratch,csc)
        for mode in ('success','rollback'): run_swap(scratch,host,root/'sdo_reborn/install_update.ps1',mode)
        if args.bundle: actual_package(root,scratch,args.bundle.resolve(),args.sha256,args.version)


if __name__=='__main__':
    main()
