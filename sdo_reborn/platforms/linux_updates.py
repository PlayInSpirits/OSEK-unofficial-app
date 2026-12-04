"""Read the Linux release channel through the native core."""

import json
import os
import selectors
import subprocess
import sys
from pathlib import Path

from ..diagnostic_log import logger
from . import native


def check_release(installed):
    try:
        release = json.loads(native.run("check-release", installed))
        return {"ok": True, **(release or {})}
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        logger.warning("release_check_failed type=%s", type(error).__name__)
        return {"ok": False, "error": "Не удалось проверить обновления. Повторите попытку."}


def _cache_dir():
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "osek-linux" / "updates"


def download_release(release):
    try:
        native.run("download-release", _cache_dir(), data=json.dumps(release).encode(), timeout=190)
        return {"ok": True, **release, "ready": True}
    except (OSError, subprocess.SubprocessError) as error:
        logger.warning("release_download_failed type=%s", type(error).__name__)
        return {"ok": False, "error": "Не удалось скачать или проверить архив. Повторите попытку."}


def update_error():
    try:
        return (_cache_dir() / "install-error.txt").read_text(encoding="utf-8")[:1500]
    except OSError:
        return ""


def confirm_update_started():
    marker = os.environ.pop("OSEK_UPDATE_READY", "")
    if marker:
        path = Path(marker)
        if path.name == "started" and path.parent.name.startswith(".osek-update-"):
            try:
                path.touch(exist_ok=False)
            except OSError:
                logger.warning("update_start_confirmation_failed")


def install_release(release):
    if not getattr(sys, "frozen", False):
        return {"ok": False, "error": "Обновление доступно из распакованной сборки OSEK Linux."}
    cache = _cache_dir()
    env = os.environ.copy()
    original_library_path = env.pop("LD_LIBRARY_PATH_ORIG", "")
    env.pop("LD_LIBRARY_PATH", None)
    if original_library_path:
        env["LD_LIBRARY_PATH"] = original_library_path
    process = None
    try:
        process = subprocess.Popen(
            [str(native.executable_path()), "install-release", str(cache), sys.executable,
             str(os.getpid()), str(cache / "install-error.txt")],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            start_new_session=True, env=env,
        )
        with process.stdin as request:
            request.write(json.dumps(release).encode())
        with process.stdout as response, selectors.DefaultSelector() as selector:
            selector.register(response, selectors.EVENT_READ)
            if selector.select(120) and response.readline(128) == b"ready\n":
                return {"ok": True}
        raise OSError("update worker did not acknowledge preparation")
    except (OSError, subprocess.SubprocessError) as error:
        if process is not None:
            process.kill()
            process.wait()
        logger.warning("release_install_failed type=%s", type(error).__name__)
        return {"ok": False, "error": "Не удалось подготовить обновление в папке приложения. Повторите попытку."}
