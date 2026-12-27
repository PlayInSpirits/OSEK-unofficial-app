import re
import subprocess
import sys
from importlib.util import find_spec
from pathlib import Path
from shutil import copy2, copytree, ignore_patterns
from zipfile import ZipFile

from py2exe import freeze


def main():
    if len(sys.argv) not in (3, 4):
        raise SystemExit("Usage: build_py2exe.py BUNDLE WEBVIEW2_FIXED_X64_DIRECTORY [VERSION]")
    version = sys.argv[3] if len(sys.argv) == 4 else None
    if version is not None and not re.fullmatch(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)", version):
        raise SystemExit("Expected a release version like 1.51")
    sys.path.insert(0, str(Path.cwd()))
    from tools.py2exe_entry import RUNTIME_FILES

    bundle = Path(sys.argv[1]).resolve()
    bundle.mkdir(parents=True, exist_ok=True)
    internal = bundle / "_internal"
    runtime = Path(sys.argv[2]).resolve()
    if not (runtime / "msedgewebview2.exe").is_file():
        raise FileNotFoundError("Pass the unpacked Microsoft WebView2 Fixed Version x64 runtime")
    freeze(
        windows=[{"script": "tools/py2exe_entry.py", "dest_base": "OSEK-App",
                  "icon_resources": [(1, str(Path("assets/icon.ico").resolve()))]}],
        options={"py2exe": {
            "dist_dir": str(internal),
            "packages": ["webview", "pythonnet", "clr_loader", "pypdfium2", "pypdfium2_raw", "keyring", "win32ctypes", "reportlab"],
            "includes": ["pystray._win32", "keyring.backends.Windows", "win32cred", "pywintypes"],
            "excludes": ["tkinter", "PyInstaller", "unittest", "test", "pydoc", "pdb", "doctest", "distutils"],
            "optimize": 2,
        }},
    )
    copytree(runtime, internal / "webview2", dirs_exist_ok=True)
    python_runtime = Path(sys.base_prefix)
    copy2(python_runtime / "vcruntime140.dll", internal)
    runtime_extension = python_runtime / "vcruntime140_1.dll"
    if runtime_extension.is_file():
        copy2(runtime_extension, internal)
    packages = internal / "packages"
    with ZipFile(internal / "library.zip") as archive:
        names = ("webview/", "pythonnet/", "pypdfium2/", "pypdfium2_raw/", "clr_loader/")
        for member in archive.namelist():
            if member.startswith(names):
                archive.extract(member, packages)
    for package, folder in (("webview", "lib"), ("webview", "js"), ("pythonnet", "runtime"), ("clr_loader", "ffi/dlls")):
        source = Path(find_spec(package).origin).parent / folder
        copytree(source, packages / package / folder, dirs_exist_ok=True)
    # WinForms resolves the native loader by basename. Do not rely on PATH
    # (pywebview adds runtime folders for several CPU architectures).
    copy2(packages / "webview/lib/runtimes/win-x64/native/WebView2Loader.dll", internal)
    # Ship the Python.NET and WebView2 bridge as part of the application.
    # The bootstrap installs the matching set locally on first use.
    with ZipFile(internal / "library.zip", "a") as archive:
        for relative in RUNTIME_FILES:
            archive.write(internal / relative, "osek-runtime/" + relative)
    for relative in RUNTIME_FILES:
        (internal / relative).unlink()
    pdfium = Path(find_spec("pypdfium2_raw").origin).parent
    for filename in ("pdfium.dll", "version.json"):
        copy2(pdfium / filename, packages / "pypdfium2_raw" / filename)
    copy2(Path(find_spec("pypdfium2").origin).with_name("version.json"), packages / "pypdfium2" / "version.json")
    copy2(find_spec("clr").origin, packages / "clr.py")
    copytree("web", internal / "web", dirs_exist_ok=True,
             ignore=ignore_patterns("__pycache__", "*.pyc", "*.pyo", "*.map", "*.tmp", "*.bak", "*~", ".DS_Store"))
    if version:
        (internal / "web/version.txt").write_text(version + ".0\n", encoding="ascii")
    native = Path("rust/target/release/osek-linux-core.exe")
    if not native.is_file():
        native = Path("rust/target/x86_64-pc-windows-gnu/release/osek-linux-core.exe")
    if not native.is_file():
        raise FileNotFoundError("Build the Windows Rust core before packaging")
    copy2(native, internal / "osek-linux-core.exe")
    for relative in ("assets/icon.png", "sdo_reborn/install_update.ps1"):
        target = internal / relative
        target.parent.mkdir(exist_ok=True)
        copy2(relative, target)

    import os
    csc = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    subprocess.run([str(csc), "/nologo", "/target:winexe", "/platform:x64", "/codepage:65001",
                    f"/out:{bundle / 'ОСЭК-Remastered.exe'}", f"/win32icon:{Path('assets/icon.ico').resolve()}",
                    str(Path("tools/windows_launcher.cs").resolve())], check=True)


if __name__ == "__main__":
    main()
