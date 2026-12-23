"""One measured transfer for both platforms. Installers still reverify before replacing files."""
import hashlib
import time
from urllib.parse import urljoin, urlsplit

import requests

from . import release_catalog


class TransferError(Exception):
    pass


def download_verified(release, path, platform, report):
    # Reconstruct the canonical GitHub asset URL from validated catalog fields,
    # never from release notes, an HTML page, or an arbitrary restored URL.
    if not release_catalog.valid_cached(release, "0.0.0", platform):
        raise TransferError("Некорректные данные выпуска.")
    size = release["size"]
    name = (f"OSEK-Linux-v{release['version']}-x86_64.tar.gz" if platform == "linux"
            else release["asset"].rsplit("/", 1)[-1])
    url = f"{release_catalog.BASE}/download/{release['tag']}/{name}"
    expected = release["digest" if platform == "linux" else "sha256"]
    deadline = time.monotonic() + 180
    report("download", 0, size)
    received = 0
    for _ in range(6):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TransferError("Истекло время скачивания.")
        # Use no student session and never follow a redirect to cleartext.
        with requests.get(url, stream=True, allow_redirects=False, timeout=(min(7, remaining), min(25, remaining))) as response:
            if response.is_redirect:
                url = urljoin(url, response.headers["Location"])
                parts = urlsplit(url)
                if parts.scheme != "https" or parts.username is not None or not (
                        parts.hostname == "github.com" or (parts.hostname or "").endswith(".githubusercontent.com")):
                    raise TransferError("Недопустимый адрес архива.")
                continue
            response.raise_for_status()
            if response.status_code != 200:
                raise TransferError("Архив не получен.")
            with path.open("xb") as output:
                for chunk in response.iter_content(128 * 1024):
                    if time.monotonic() > deadline:
                        raise TransferError("Истекло время скачивания.")
                    if not chunk:
                        continue
                    if received + len(chunk) > size:
                        raise TransferError("Размер архива не совпал.")
                    output.write(chunk)
                    received += len(chunk)
                    report("download", received, size)
            break
    else:
        raise TransferError("Слишком много перенаправлений.")
    if received != size:
        raise TransferError("Размер архива не совпал.")
    report("verify", received, size)
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
            raise TransferError("Контрольная сумма скачанного архива не совпала.")
