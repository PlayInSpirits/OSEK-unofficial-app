"""Private per-account storage for reusable course content."""

import hashlib
import tempfile
from pathlib import Path

from ..diagnostic_log import LOG_DIR


def entry(account, kind, url):
    owner = hashlib.sha256(account.encode()).hexdigest()
    key = hashlib.sha256(url.encode()).hexdigest()
    return LOG_DIR / "content-cache" / owner / kind / key


def read(path, limit):
    try:
        if path.stat().st_size <= limit:
            return path.read_bytes()
    except OSError:
        pass
    return b""


def store(path, content):
    temp = None
    try:
        path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
            temp = Path(handle.name)
            handle.write(content)
        temp.replace(path)
    except OSError:
        pass
    finally:
        if temp:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
