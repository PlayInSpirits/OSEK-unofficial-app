"""Read the Linux release channel through the native core."""

import json
import os
import hashlib
import selectors
import subprocess
import sys
from pathlib import Path

from .. import release_catalog
from ..diagnostic_log import logger
from ..update_journal import acknowledge_launch
from . import native


def check_release(installed):
    return release_catalog.check_release(installed, "linux")


def _cache_dir():
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "osek-linux" / "updates"


def verified_cached(release):
    path = _cache_dir() / f"OSEK-Linux-v{release['version']}-x86_64.tar.gz"
    try:
        if path.stat().st_size != release["size"]:
            return False
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest() == release["digest"]
    except OSError:
        return False


def download_release(release):
    try:
        native.run("download-release", _cache_dir(), data=json.dumps(release).encode(), timeout=190)
        return {"ok": True, **release, "ready": True}
    except (OSError, subprocess.SubprocessError) as error:
        logger.warning("release_download_failed type=%s", type(error).__name__)
        return {**release, "ok": False, "error": "Не удалось скачать или проверить архив. Повторите попытку."}


def update_error():
    try:
        return (_cache_dir() / "install-error.txt").read_text(encoding="utf-8")[:1500]
    except OSError:
        return ""


def confirm_update_started():
    return acknowledge_launch(native.application_executable(), "linux")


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
