"""Private per-installation receipts. A verified download is not an installation."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

from .diagnostic_log import logger
from .release_catalog import normalized, version

EMPTY_NOTES = {"items": [], "more": 0, "partial": True}


def acknowledge_launch(executable, platform):
    """Match the current native installer's stage, before its backup is removed.

    1.65 and earlier already provide this handshake and both backup layouts.
    A first run, source checkout, manual file copy, download or rollback does not.
    """
    raw = os.environ.pop("OSEK_UPDATE_READY", "")
    if not raw:
        return False, None
    try:
        exe = Path(executable).resolve(strict=True)
        marker = Path(raw)
        stage = marker.parent
        expected_parent = exe.parent if platform == "windows" else exe.parent.parent
        if (not marker.is_absolute() or marker.name != ("ready" if platform == "windows" else "started")
                or not stage.name.startswith(".osek-update-") or stage.is_symlink()
                or stage.resolve(strict=True).parent != expected_parent or not stage.is_dir()):
            return False, None
        backup = (stage / "previous-internal" / "web" / "version.txt" if platform == "windows"
                  else stage / "OSEK-Linux" / "_internal" / "web" / "version.txt")
        old = None
        try:
            if backup.resolve(strict=True).is_relative_to(stage.resolve()) and backup.is_file():
                with backup.open("rb") as stream:
                    old = normalized(stream.read(64).decode("ascii").strip())
        except (OSError, ValueError, UnicodeError):
            pass
        marker.touch(mode=0o600, exist_ok=False)
        return True, old
    except (OSError, ValueError, RuntimeError):
        logger.warning("update_restart_ack_failed")
        return False, None


def _safe_notes(value):
    if not isinstance(value, dict):
        return dict(EMPTY_NOTES)
    items = value.get("items")
    return {"items": [s[:144] for s in items[:3] if isinstance(s, str)] if isinstance(items, list) else [],
            "more": max(0, min(100000, value["more"])) if type(value.get("more")) is int else 0,
            "partial": value.get("partial") is not False}


class UpdateJournal:
    def __init__(self, base: Path, executable: Path, platform: str):
        scope = os.path.normcase(str(executable.resolve())) + "\0" + platform
        key = hashlib.sha256(scope.encode("utf-8", "surrogatepass")).hexdigest()[:32]
        self.path = base / "update-receipts" / (key + ".sqlite3")

    @contextmanager
    def _db(self):
        self.path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=1.5)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS package (slot INTEGER PRIMARY KEY, source TEXT, data TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS notice (id TEXT PRIMARY KEY, source TEXT, target TEXT,"
                       " notes TEXT, needs_history INTEGER NOT NULL, shown INTEGER NOT NULL DEFAULT 0)")
            yield db

    def save_ready(self, old, release):
        # Do not store callbacks, remote markup, student details or sessions.
        data = {k: release[k] for k in ("version", "tag", "size", "url", "asset", "sha256", "digest") if k in release}
        data["notes"] = _safe_notes(release.get("notes"))
        try:
            with self._db() as db:
                db.execute("INSERT OR REPLACE INTO package VALUES (1,?,?)", (normalized(old), json.dumps(data)))
        except (OSError, sqlite3.Error, ValueError):
            logger.warning("update_receipt_save_failed")

    def ready(self, old):
        if not self.path.is_file():
            return None
        try:
            with self._db() as db:
                row = db.execute("SELECT data FROM package WHERE slot=1 AND source=?", (normalized(old),)).fetchone()
            data = json.loads(row[0]) if row else None
            return data if isinstance(data, dict) else None
        except (OSError, sqlite3.Error, ValueError):
            logger.warning("update_receipt_read_failed")
            return None

    def forget_ready(self, old):
        if not self.path.is_file():
            return
        try:
            with self._db() as db:
                db.execute("DELETE FROM package WHERE source=?", (normalized(old),))
        except (OSError, sqlite3.Error, ValueError):
            logger.warning("update_receipt_clear_failed")

    def confirm(self, old, target):
        try:
            target = normalized(target)
            old = normalized(old) if old else None
            if old and version(old) >= version(target):
                return
            with self._db() as db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("SELECT source, data FROM package WHERE slot=1").fetchone()
                try:
                    package = json.loads(row[1]) if row else None
                    matches = (isinstance(package, dict) and package.get("version") == target and
                               (not old or row[0] == old) and version(row[0]) < version(target))
                except (TypeError, ValueError):
                    package, matches = {}, False
                if matches:
                    old = row[0]
                    notes = _safe_notes(package.get("notes"))
                    db.execute("DELETE FROM package WHERE slot=1")
                else:
                    notes = dict(EMPTY_NOTES)
                db.execute("INSERT OR IGNORE INTO notice (id,source,target,notes,needs_history) VALUES (?,?,?,?,?)",
                           ("release:" + target, old, target, json.dumps(notes), int(not matches)))
        except (OSError, sqlite3.Error, ValueError, TypeError):
            logger.warning("update_launch_receipt_failed")

    def pending(self, target):
        if not self.path.is_file():
            return None
        try:
            with self._db() as db:
                row = db.execute("SELECT id,source,target,notes,needs_history FROM notice "
                                 "WHERE target=? AND shown=0", (normalized(target),)).fetchone()
            if row:
                return {"id": row[0], "fromVersion": row[1], "toVersion": row[2],
                        **_safe_notes(json.loads(row[3])), "_history": bool(row[4])}
        except (OSError, sqlite3.Error, ValueError):
            logger.warning("update_notice_read_failed")
        return None

    def add_history(self, target, notes):
        try:
            with self._db() as db:
                db.execute("UPDATE notice SET notes=?, needs_history=0 WHERE target=? AND shown=0",
                           (json.dumps(_safe_notes(notes)), normalized(target)))
        except (OSError, sqlite3.Error, ValueError):
            logger.warning("update_notice_history_failed")

    def acknowledge(self, target, notice_id):
        if not isinstance(notice_id, str) or not self.path.is_file():
            return False
        try:
            with self._db() as db:
                row = db.execute("UPDATE notice SET shown=1 WHERE target=? AND id=?",
                                 (normalized(target), notice_id))
                return row.rowcount == 1
        except (OSError, sqlite3.Error, ValueError):
            logger.warning("update_notice_ack_failed")
            return False
