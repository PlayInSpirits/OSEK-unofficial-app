import sys
from pathlib import Path


def main():
    resources = Path(sys.executable).parent
    sys.path.insert(0, str(resources / "packages"))
    import keyring
    from keyring.backends.Windows import WinVaultKeyring

    keyring.set_keyring(WinVaultKeyring())
    from sdo_reborn.app import main as start
    from sdo_reborn.app import resource_path

    runtime = resources / "webview2"
    if (runtime / "msedgewebview2.exe").is_file():
        import webview

        webview.settings["WEBVIEW2_RUNTIME_PATH"] = str(runtime)
    if sys.argv[1:] == ["--packaging-check"]:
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
        return
    start()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        if sys.argv[1:] != ["--packaging-check"]:
            raise
        import traceback
        Path(sys.executable).with_name("packaging-check.log").write_text(traceback.format_exc(), encoding="utf-8")
        sys.exit(1)
