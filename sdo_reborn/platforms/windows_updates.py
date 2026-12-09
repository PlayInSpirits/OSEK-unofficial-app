"""Discover and stage verified Windows updates from the project's GitHub releases."""

from __future__ import annotations

import base64
import hashlib
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path, PurePosixPath
from zipfile import ZipFile

import requests

from ..diagnostic_log import LOG_DIR, logger
from .native import application_executable

REPO = "PlayInSpirits/OSEK-unofficial-app"
RELEASE_TAG = re.compile(r"OSEK-v((?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*))?)")
DIGEST = re.compile(r"sha256:([a-f0-9]{64})")
BUNDLE_NAME = "ОСЭК-Remastered"
MAX_ARCHIVE = 512 * 1024 * 1024
MAX_BUNDLE = 1280 * 1024 * 1024
UPDATE_FAILURE = LOG_DIR / "update-error.txt"


class UpdateError(Exception):
    """A failure suitable for the update interface."""


def _version(value):
    parts = str(value).split('.')
    if not 2 <= len(parts) <= 3 or any(not part.isdecimal() for part in parts):
        raise ValueError('Invalid app version')
    return tuple(int(part) for part in parts) + (0,) * (3 - len(parts))


def check_release(installed):
    try:
        with requests.get(f"https://api.github.com/repos/{REPO}/releases", params={"per_page": 100},
                          headers={"Accept": "application/vnd.github+json"}, timeout=(4, 8)) as response:
            response.raise_for_status()
            releases = response.json()
        available = _version(installed)
    except (requests.RequestException, ValueError) as error:
        logger.warning("release_check_failed type=%s", type(error).__name__)
        return {"ok": False, "error": "Не удалось проверить обновления. Повторите попытку."}
    if not isinstance(releases, list):
        return {"ok": False}
    result = {"ok": True}
    for release in releases:
        if not isinstance(release, dict) or release.get('draft') or release.get('prerelease'):
            continue
        match = RELEASE_TAG.fullmatch(release.get('tag_name') or '')
        if not match or _version(match[1]) <= available:
            continue
        raw = match[1]
        assets = release.get('assets')
        if not isinstance(assets, list):
            continue
        archive = next((asset for asset in assets if isinstance(asset, dict)
                        and asset.get('name') == f'OSEK-Windows-v{raw}.zip'
                        and asset.get('state') == 'uploaded'), None)
        if archive is None:
            continue
        digest = DIGEST.fullmatch(archive.get('digest') or '')
        size = archive.get('size')
        if digest is None or type(size) is not int or not 0 < size <= MAX_ARCHIVE:
            continue
        available = _version(raw)
        tag = match[0]
        result = {'ok': True, 'version': '.'.join(map(str, available)), 'tag': tag,
                  'name': release.get('name') or tag,
                  'url': f'https://github.com/{REPO}/releases/tag/{tag}',
                  'asset': f'https://github.com/{REPO}/releases/download/{tag}/{archive["name"]}',
                  'sha256': digest[1], 'size': size}
    return result


def download_bundle(release, archive: Path, on_progress):
    size = release["size"]
    if not release["sha256"] or not 0 < size <= MAX_ARCHIVE:
        raise UpdateError("GitHub не предоставил корректную контрольную сумму или размер архива.")
    digest = hashlib.sha256()
    received = 0
    with requests.get(release["asset"], stream=True, timeout=(7, 25)) as response:
        response.raise_for_status()
        with archive.open("xb") as output:
            for chunk in response.iter_content(128 * 1024):
                received += len(chunk)
                if received > size:
                    raise UpdateError("Размер архива отличается от указанного GitHub.")
                output.write(chunk)
                digest.update(chunk)
                on_progress(received, size)
    if received != size or digest.hexdigest() != release["sha256"]:
        raise UpdateError("Контрольная сумма скачанного архива не совпала.")


def unpack_bundle(archive: Path, stage: Path, version: str):
    with ZipFile(archive) as package:
        members = package.infolist()
        if len(members) > 10_000 or sum(entry.file_size for entry in members) > MAX_BUNDLE:
            raise UpdateError("Архив обновления слишком большой.")
        seen = set()
        for entry in members:
            name = entry.orig_filename
            parts = name.rstrip("/").split("/")
            if (not parts or parts[0] != BUNDLE_NAME
                or any(not part or part in {".", ".."} or part.endswith((".", " "))
                       or any(char in part for char in '\\:*?"<>|\x00') for part in parts)
                or stat.S_ISLNK(entry.external_attr >> 16)):
                raise UpdateError("Архив содержит недопустимый путь.")
            relative = PurePosixPath(*parts)
            normalized = str(relative).casefold()
            if normalized in seen:
                raise UpdateError("В архиве повторяется имя файла.")
            seen.add(normalized)
            target = stage.joinpath(*relative.parts)
            if entry.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with package.open(entry) as source, target.open("xb") as output:
                    shutil.copyfileobj(source, output)
    bundle = stage / BUNDLE_NAME
    executable = bundle / f"{BUNDLE_NAME}.exe"
    version_file = bundle / "_internal" / "web" / "version.txt"
    if (not executable.is_file() or not version_file.is_file()
        or version_file.read_text(encoding="ascii").strip() != version
        or not (version_file.parent / "index.html").is_file()):
        raise UpdateError("Архив не содержит полноценную сборку заявленной версии.")
    with executable.open("rb") as file:
        if file.read(2) != b"MZ":
            raise UpdateError("В архиве отсутствует исполняемый файл Windows.")


def start_installer(executable: Path, script: Path, stage: Path):
    program = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    if not program.is_file():
        raise UpdateError("Windows PowerShell для установки обновления не найден.")
    UPDATE_FAILURE.unlink(missing_ok=True)
    env = os.environ.copy()
    env.update({
        "OSEK_UPDATE_PID": os.environ.get("OSEK_LAUNCHER_PID") or str(os.getpid()), "OSEK_UPDATE_EXE": str(executable),
        "OSEK_UPDATE_STAGE": str(stage), "OSEK_UPDATE_ERROR": str(UPDATE_FAILURE),
        "PYINSTALLER_RESET_ENVIRONMENT": "1",
    })
    command = base64.b64encode(script.read_text(encoding="utf-8").encode("utf-16-le")).decode("ascii")
    helper = subprocess.Popen(
        [str(program), "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", command],
        env=env, cwd=str(executable.parent), creationflags=subprocess.CREATE_NO_WINDOW,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    # Only close the current app after the helper has validated its inputs.
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        if helper.poll() is not None:
            break
        if (stage / "installer-ready").is_file():
            return
        time.sleep(0.1)
    if helper.poll() is None:
        helper.kill()
        helper.wait(timeout=5)
    raise UpdateError("Не удалось запустить установщик. Приложение осталось открытым.")


def acknowledge_restart(executable: Path):
    ready = os.environ.pop("OSEK_UPDATE_READY", "")
    if not ready:
        return
    marker = Path(ready).resolve()
    if (marker.name == "ready" and marker.parent.name.startswith(".osek-update-")
        and marker.parent.parent == executable.resolve().parent and marker.parent.is_dir()):
        try:
            marker.touch()
        except OSError:
            logger.warning("update_restart_ack_failed")


def _cached_archive(release):
    return LOG_DIR / 'updates' / f"{release['tag']}.zip"


def _verified_archive(release, path):
    return (path.is_file() and path.stat().st_size == release['size']
            and hashlib.sha256(path.read_bytes()).hexdigest() == release['sha256'])


def download_release(release):
    archive = _cached_archive(release)
    temporary = None
    try:
        archive.parent.mkdir(parents=True, exist_ok=True)
        if not _verified_archive(release, archive):
            handle, filename = tempfile.mkstemp(dir=archive.parent, suffix='.part')
            os.close(handle)
            temporary = Path(filename)
            temporary.unlink()
            download_bundle(release, temporary, lambda received, total: None)
            temporary.replace(archive)
        return {**release, 'ok': True, 'ready': True}
    except (OSError, requests.RequestException, UpdateError) as error:
        logger.warning('release_download_failed type=%s', type(error).__name__)
        return {**release, 'ok': False, 'error': 'Не удалось скачать или проверить архив. Повторите попытку.'}
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def install_release(release):
    if not getattr(sys, 'frozen', False):
        return {'ok': False, 'error': 'Обновление доступно из распакованной Windows-сборки.'}
    stage = None
    try:
        archive = _cached_archive(release)
        if not _verified_archive(release, archive):
            raise UpdateError('Скачанный архив не прошёл проверку. Скачайте его повторно.')
        executable = application_executable().resolve(strict=True)
        stage = Path(tempfile.mkdtemp(prefix='.osek-update-', dir=executable.parent))
        unpack_bundle(archive, stage, release['version'])
        script = Path(sys.executable).parent / 'sdo_reborn/install_update.ps1'
        start_installer(executable, script, stage)
        return {'ok': True}
    except (OSError, ValueError, UpdateError, subprocess.SubprocessError) as error:
        if stage is not None:
            shutil.rmtree(stage, ignore_errors=True)
        logger.warning('release_install_failed type=%s', type(error).__name__)
        return {'ok': False, 'error': 'Не удалось подготовить обновление. Прежняя версия сохранена.'}


def update_error():
    try:
        return UPDATE_FAILURE.read_text(encoding='utf-8')[:1500]
    except OSError:
        return ''


def confirm_update_started():
    acknowledge_restart(application_executable())
