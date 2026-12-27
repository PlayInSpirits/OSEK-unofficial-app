import os
import re
import sys
import tempfile
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from sdo_reborn.diagnostic_log import log_path, logger, setup_logging

# Loaded before the first managed import. Only these application-owned
# components can be installed from the bundled library.
RUNTIME_FILES = (
    "packages/clr_loader/ffi/dlls/amd64/ClrLoader.dll",
    "packages/pythonnet/runtime/Python.Runtime.dll",
    "packages/webview/lib/Microsoft.Web.WebView2.Core.dll",
    "packages/webview/lib/Microsoft.Web.WebView2.WinForms.dll",
    "WebView2Loader.dll",
)


def prepare_runtime(resources):
    with ZipFile(resources / "library.zip") as archive:
        for relative in RUNTIME_FILES:
            name = Path(relative).name
            logger.info("runtime_check dll=%s", name)
            member = archive.getinfo("osek-runtime/" + relative)
            if not 0 < member.file_size <= 8 * 1024 * 1024:
                raise BadZipFile(relative)
            expected = archive.read(member)  # ZipFile also verifies CRC before use.
            target = resources / relative
            if not target.resolve().is_relative_to(resources.resolve()):
                raise OSError("Runtime path outside application directory")
            existing = target.is_file()
            if existing and target.stat().st_size == len(expected) and target.read_bytes() == expected:
                logger.info("runtime_dll dll=%s state=verified", name)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as output:
                temp = Path(output.name)
                try:
                    output.write(expected)
                except OSError:
                    output.close()
                    temp.unlink(missing_ok=True)
                    raise
            try:
                temp.replace(target)
                logger.info("runtime_dll dll=%s state=%s", name, "repaired" if existing else "installed")
            finally:
                temp.unlink(missing_ok=True)


def log_environment(resources):
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\NET Framework Setup\NDP\v4\Full") as key:
            framework = winreg.QueryValueEx(key, "Release")[0]
    except OSError:
        framework = None
    try:
        version = (resources / "web/version.txt").read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        version = ""
    logger.info("windows_boot version=%s windows_build=%d netfx_release=%s unicode_path=%d path_length=%d "
                "working_dir_matches=%d external_pythonnet_config=%d",
                version if re.fullmatch(r"\d{1,5}\.\d{1,5}\.\d{1,5}", version) else "unknown",
                sys.getwindowsversion().build, framework if type(framework) is int else "unknown",
                not str(resources).isascii(), len(str(resources)), Path.cwd() == resources,
                bool(os.environ.get("PYTHONNET_RUNTIME")))


def report_startup_failure(resources, stage):
    import ctypes

    logger.exception("startup_failed stage=%s", stage)
    for relative in RUNTIME_FILES:
        path = resources / relative
        try:
            size = path.stat().st_size
            # Only read the presence of the Windows origin marker, never its contents.
            marked = Path(str(path) + ":Zone.Identifier").exists()
            logger.info("runtime_status dll=%s file=%d bytes=%d zone_marker=%d",
                        path.name, path.is_file(), size, marked)
        except OSError as error:
            logger.warning("runtime_status dll=%s error=%s winerror=%s",
                           path.name, type(error).__name__, getattr(error, "winerror", None))
    messages = {
        "prepare": "Не удалось восстановить библиотеки ОСЭК. Распакуйте весь архив в новую папку с доступом на запись.",
        "pythonnet": "Не удалось запустить .NET Framework. Проверьте, что Windows обновлена и доступен .NET Framework 4.8.",
        "webview2": "Не удалось открыть встроенный WebView2. Распакуйте весь архив в новую локальную папку.",
    }
    message = messages.get(stage, "ОСЭК не удалось запустить. Проверьте, что архив полностью распакован.")
    if log_path():
        message += f"\n\nЕсли ошибка повторится, приложите журнал\n{log_path()}"
    ctypes.windll.user32.MessageBoxW(None, message, "ОСЭК", 0x10)


def load_windows_runtime(resources):
    import pythonnet
    from clr_loader.netfx import NetFx

    relative = Path("packages/pythonnet/runtime/Python.Runtime.dll")
    expected = resources / relative

    class BundledNetFx(NetFx):
        def _get_callable(self, assembly_path, typename, function):
            resolve = super()._get_callable
            try:
                return resolve(assembly_path, typename, function)
            except RuntimeError:
                # The launcher starts in _internal. Never resolve a DLL from a
                # different working directory, including during CLR shutdown.
                if (Path(assembly_path) != expected or str(expected).isascii()
                        or Path.cwd() != resources or not expected.is_file()):
                    raise
                logger.warning("pythonnet_resolve_retry mode=relative")
                result = resolve(relative, typename, function)
                logger.info("pythonnet_resolve_ok mode=relative")
                return result

    if not os.environ.get("PYTHONNET_RUNTIME"):
        pythonnet.load(BundledNetFx())


def check_webview_runtime(resources):
    import ctypes

    loader = ctypes.WinDLL(str(resources / "WebView2Loader.dll"))
    query = loader.GetAvailableCoreWebView2BrowserVersionString
    query.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_wchar_p)]
    query.restype = ctypes.c_long
    version = ctypes.c_wchar_p()
    status = query(str(resources / "webview2"), ctypes.byref(version))
    try:
        found = version.value or ""
        logger.info("webview2_probe hresult=0x%08X version=%s", status & 0xffffffff,
                    found if re.fullmatch(r"[0-9.]{1,40}", found) else "unknown")
        if status or not found:
            raise RuntimeError(f"WebView2 runtime check failed (HRESULT 0x{status & 0xffffffff:08x})")
    finally:
        if version:
            ctypes.windll.ole32.CoTaskMemFree(version)


def main():
    resources = Path(sys.executable).parent
    stage = "prepare"
    try:
        logger.info("runtime_prepare_start")
        prepare_runtime(resources)
        sys.path.insert(0, str(resources / "packages"))
        stage = "pythonnet"
        logger.info("pythonnet_start")
        load_windows_runtime(resources)
        logger.info("pythonnet_ready")
        stage = "webview2"
        logger.info("webview2_probe_start")
        check_webview_runtime(resources)
    except Exception:
        if sys.argv[1:] == ["--packaging-check"]:
            raise
        report_startup_failure(resources, stage)
        sys.exit(10)

    logger.info("credential_store_start")
    import keyring
    from keyring.backends.Windows import WinVaultKeyring

    keyring.set_keyring(WinVaultKeyring())
    logger.info("app_import_start")
    from sdo_reborn.app import main as start
    from sdo_reborn.app import resource_path

    runtime = resources / "webview2"
    if (runtime / "msedgewebview2.exe").is_file():
        import webview

        webview.settings["WEBVIEW2_RUNTIME_PATH"] = str(runtime)
    if sys.argv[1:] == ["--packaging-check"]:
        logger.info("packaging_check_start")
        import clr
        import pypdfium2
        import requests
        from webview.platforms import edgechromium, winforms
        from webview.util import get_js_dir, interop_dll_path

        from sdo_reborn.activity_forms import ActivityForms
        from sdo_reborn.activity_forms.quiz_pages import read_other_pages
        from sdo_reborn.platforms import native
        if not callable(ActivityForms) or not callable(read_other_pages):
            raise RuntimeError("Activity forms are missing")
        from sdo_reborn.summary_pdf import summary_pdf

        if not (native.run("parse-courses", data=b"<main></main>").strip() == b"[]"):
            raise RuntimeError("Windows packaging check failed: native.run(\"parse-courses\", data=b\"<main></main>\").strip() == b\"[]\"")
        if not (callable(clr.AddReference)):
            raise RuntimeError("Windows packaging check failed: callable(clr.AddReference)")
        if not (callable(winforms.BrowserView)):
            raise RuntimeError("Windows packaging check failed: callable(winforms.BrowserView)")
        if winforms.renderer != "edgechromium":
            raise RuntimeError("Microsoft Edge WebView2 Runtime is required")
        if not (callable(edgechromium.EdgeChrome)):
            raise RuntimeError("Windows packaging check failed: callable(edgechromium.EdgeChrome)")
        if not (resource_path("web/index.html").is_file()):
            raise RuntimeError("Windows packaging check failed: resource_path(\"web/index.html\").is_file()")
        for sound in ("confirm", "finish", "message", "navigation", "notification", "ready", "start"):
            if not resource_path(f"web/sounds/{sound}.wav").read_bytes().startswith(b"RIFF"):
                raise RuntimeError(f"Bad sound: {sound}")
        if not (resource_path("assets/icon.png").is_file()):
            raise RuntimeError("Windows packaging check failed: resource_path(\"assets/icon.png\").is_file()")
        if not (resource_path("sdo_reborn/install_update.ps1").is_file()):
            raise RuntimeError("Windows packaging check failed: resource_path(\"sdo_reborn/install_update.ps1\").is_file()")
        if not (Path(interop_dll_path("Microsoft.Web.WebView2.Core.dll")).is_file()):
            raise RuntimeError("Windows packaging check failed: Path(interop_dll_path(\"Microsoft.Web.WebView2.Core.dll\")).is_file()")
        if not all((Path(get_js_dir()) / filename).is_file() for filename in ("api.js", "finish.js")):
            raise RuntimeError("Windows packaging check failed: WebView JavaScript bridge files are missing")
        if not (WinVaultKeyring.priority > 0):
            raise RuntimeError("Windows packaging check failed: WinVaultKeyring.priority > 0")
        if not (Path(requests.certs.where()).is_file()):
            raise RuntimeError("Windows packaging check failed: Path(requests.certs.where()).is_file()")
        with pypdfium2.PdfDocument(summary_pdf("Проверка", "Кириллица")) as document:
            if not (len(document) == 1):
                raise RuntimeError("Windows packaging check failed: len(document) == 1")
        logger.info("packaging_check_ok")
        return
    logger.info("app_import_ok")
    start()
    logger.info("app_exit")


if __name__ == "__main__":
    setup_logging()
    try:
        log_environment(Path(sys.executable).parent)
        main()
    except Exception:  # noqa: BLE001 - final boundary before py2exe would print the raw traceback
        if sys.argv[1:] == ["--packaging-check"]:
            logger.exception("packaging_check_failed")
            sys.exit(1)
        report_startup_failure(Path(sys.executable).parent, "app")
        sys.exit(10)
