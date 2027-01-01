"""Desktop shell for the local student interface."""

from __future__ import annotations

import hashlib
import inspect
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from functools import wraps
from pathlib import Path
from urllib.parse import urlsplit

import webview
from keyring.errors import PasswordDeleteError
from PIL import Image

from . import display_plan_cache, release_catalog
from .update_journal import UpdateJournal
from .inbox_sync import InboxSync
from .session_priority import IDLE_REFRESH, BACKGROUND, STANDARD, NAVIGATION, ACTIVE_WORK, SessionLock, DeferredRead, deferred_result
from .progress_batch import measure_batch
from .appearance import read_theme, write_theme
from .client import CourseAccessRevoked, SDOClient, SDOError
from .diagnostic_log import LOG_DIR, log_path, setup_logging
from .document_check import DocumentError, read_document
from .document_web import GROUPS, check_online, open_check_link
from .documents import StudentFiles
from .platforms import content_cache
from .platforms.media import configure_media
from .platforms.native import application_executable
from .sections import StudentSections
from .study_ai import StudyAI
from .updates import (
    check_release,
    confirm_update_started,
    download_release,
    install_release,
    update_error,
    verified_cached,
)

logger = logging.getLogger("osek")
UI_EVENTS = {
    "startup": {"bridge_ready", "settings_ready", "interface_ready", "bootstrap_ready", "frame_ready"},
    "ui_error": {"release_status_failed", "login_failed", "promise_rejected"},
    "message_send": {"success", "failed"},
    "tab": {"home", "curriculum", "schedule", "grades", "courses", "document-check", "library", "news",
            "official", "documents", "contacts", "messages", "notifications", "profile", "settings",
            "material", "teacher", "webinars", "calendar_day", "recording", "event"},
    "button": {"window-minimize", "window-maximize", "window-close", "month-prev", "month-next", "course-back",
               "reader-back", "reader-quiz-results", "course-reference-back", "back-to-conversations",
               "document-pick", "document-run", "ai-clear", "ai-clear-all", "check-for-update",
               "install-update", "logout", "return-to-quiz", "update-continue"},
}
SERVICE = "SDO-Reborn"
if os.name == "nt":
    from keyring.backends.Windows import WinVaultKeyring as CredentialKeyring
else:
    from keyring.backends.SecretService import Keyring as CredentialKeyring
credential_store = CredentialKeyring()
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
ENABLED_SOUNDS = LOG_DIR / "sounds-enabled"
APPEARANCE_FILE = LOG_DIR / "appearance.txt"


def resource_path(name: str) -> Path:
    if getattr(sys, "frozen", None) == "windows_exe":
        return Path(sys.executable).parent / name
    root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return root / name


def icon_image() -> Image.Image:
    return Image.open(resource_path("assets/icon.png")).convert("RGBA")


def _safe_overall_snapshot(value, programs):
    """Only numeric display metadata may be restored, never links, grades, or access decisions."""
    if not isinstance(value, dict) or type(value.get("schema")) is not int or value["schema"] != 2:
        return None
    ids, pct, exact, stamp = (value.get(k) for k in ("ids", "pct", "exact", "time"))
    if (not isinstance(ids, list) or not 1 <= len(ids) <= 8192
            or not all(isinstance(id_, str) and 0 < len(id_) <= 128 for id_ in ids)
            or len(set(ids)) != len(ids) or not isinstance(programs, list)
            or set(ids) != {str(p["id"]) for p in programs if isinstance(p, dict) and "id" in p}
            or type(pct) not in (int, float) or not 0 <= pct <= 100 or type(exact) is not bool
            or type(stamp) is not int or not 0 < stamp <= int(time.time() * 1000)):
        return None
    observed, expected, measured, eligible = (value.get(k) for k in ("observed", "expected", "programs", "eligiblePrograms"))
    if (not all(type(n) is int and 0 < n <= 2**53-1 for n in (observed, expected, measured, eligible))
            or not measured <= eligible <= len(ids) or observed < measured or expected < eligible or observed > expected
            or exact and (observed != expected or measured != eligible)):
        return None
    return {"schema": 2, "ids": ids, "pct": pct, "exact": exact, "time": stamp,
            "observed": observed, "expected": expected, "programs": measured, "eligiblePrograms": eligible}


def _protect_inflight(method):
    """Serialize the decision to restart with starting a native foreground operation."""
    @wraps(method)
    def protected(self, *args, **kwargs):
        with self._update_gate:
            if self._restarting:
                return {"ok": False, "error": "Началась установка обновления."}
            self._update_work += 1
        try:
            return method(self, *args, **kwargs)
        finally:
            with self._update_gate:
                self._update_work -= 1
    # pywebview uses getfullargspec when generating JS APIs, not __wrapped__.
    protected.__signature__ = inspect.signature(method)
    return protected


class Bridge:
    PUBLIC_METHODS = (
        "quiz_pages", "quiz_jump_page", "study_ai", "study_pdf_topics", "study_assignment_doc", "cancel_assignment_draft", "lesson_pdf_page", "study_summary_page", "save_study_summary_pdf",
        "study_ai_settings", "save_study_ai_settings", "manage_study_ai_keys",
        "bootstrap", "resume", "login", "refresh", "dashboard_panel", "load_home_cache", "save_home_cache", "topics", "course_filter", "curriculum", "saved_plan_target", "open_saved_link", "start_program", "sign_student_card",
        "programs", "student_section", "course_image", "pdf_page", "log_event",
        "get_log_path", "begin_inbox_sync", "conversations", "conversation_messages", "send_message",
        "search_people", "send_to_user", "mark_conversation_read", "mark_notification_read",
        "recordings", "activity_pick", "activity_delete_file", "activity_submit", "app_version", "check_for_update",
        "logout", "settings", "set_autostart", "set_notification_sounds", "course_progress", "course_progress_batch",
        "window_command", "refresh_update", "install_update", "update_notice", "acknowledge_update_notice",
        "document_pick", "document_check", "document_check_progress", "document_open_link", "set_appearance",
        "set_meeting_subscription",
    )

    def __dir__(self):
        # Avoid recursive inspection of WebView2's COM objects by pywebview.
        return list(self.PUBLIC_METHODS)

    def __init__(self):
        self.client = SDOClient()
        self._study_ai = StudyAI(LOG_DIR / "study-ai.sqlite3")
        self._study_keys_lock = threading.Lock()
        self.files = StudentFiles(self.client)
        self.student_sections = StudentSections(self.client, self.files)
        self.window = None
        self.cached_data = None
        self._activity_files = {}
        self._lock = SessionLock()
        self.client.before_background_read = self._lock.before_read
        self.client.pace_background_read = self._lock.pace_read
        self._home_cache_lock = threading.Lock()
        self._tray = None
        self._quitting = False
        self._maximized = False
        self._stop = threading.Event()
        self._inbox_sync = InboxSync()
        self._frame_ready = threading.Event()
        self._installed_version = resource_path("web/version.txt").read_text(encoding="ascii").strip()
        self._update_platform = "windows" if os.name == "nt" else "linux"
        self._update_supported = bool(getattr(sys, "frozen", False) and
                                      (os.name == "nt" or sys.platform.startswith("linux")))
        self._update_journal = UpdateJournal(LOG_DIR, application_executable(), self._update_platform)
        self._update_gate = threading.Lock()
        self._update_work = 0
        self._restarting = False
        self._first_check_done = not self._update_supported
        self._release_status = {}
        self._notice_lock = threading.Lock()
        self._startup_verified = False
        self._no_notice = False
        self._history_loading = False
        self._history_fallback = None
        self._release_check_lock = threading.Lock()
        self._documents = {}
        self._document_check_lock = threading.Lock()
        self._document_progress = {"completed": 0, "total": 0}

    def bind_window(self, window):
        self.window = window
        window.events.shown += lambda: logger.info("window_shown")
        window.events.loaded += lambda: logger.info("window_loaded")
        window.events.closing += self._closing
        window.events.maximized += self._window_maximized
        window.events.restored += self._window_restored

    def bootstrap(self):
        try:
            username = credential_store.get_password(SERVICE, "__last_user__")
            password = credential_store.get_password(SERVICE, username) if username else None
        except Exception:
            logger.exception("credential_bootstrap_failed")
            return {"ok": False, "username": ""}
        return {"saved": bool(username and password), "username": username or ""}

    @staticmethod
    def _home_cache_path(username):
        key = hashlib.sha256(username.encode("utf-8")).hexdigest()
        return LOG_DIR / "dashboard-cache" / (key + ".json")

    # Old URL-indexed progress and live plan objects are replaced by presentation rows.
    _home_keys = ("programs", "overallProgress", "days", "panels", "profile", "dashboard")

    def _read_home_cache(self, username):
        # Caller holds the lock; account identity is never accepted from the JS on load.
        if not username:
            return {}
        try:
            path = self._home_cache_path(username)
            raw = json.loads(display_plan_cache.read_private(path, 8_000_000))
            if not isinstance(raw, dict):
                return {}
            # Legacy 1.72 files have no owner field or presentation snapshot. Keep their
            # unrelated dashboard fields, not the obsolete all-disciplines percentage.
            if "_owner" in raw and raw["_owner"] != path.stem:
                return {}
            out = {k:raw[k] for k in self._home_keys if k in raw}
            if "overallProgress" in out:
                out["overallProgress"] = _safe_overall_snapshot(out["overallProgress"],out.get("programs"))
            if raw.get("_owner") == path.stem:
                view=display_plan_cache.presentation(raw.get("planPresentation"),out.get("programs"))
                if view:out["planPresentation"]=view
                teachers=display_plan_cache.synced_teachers(raw.get("syncedTeachers"),out.get("programs"))
                if teachers:out["syncedTeachers"]=teachers
            return out
        except (OSError, ValueError, RecursionError, TypeError):
            return {}

    def load_home_cache(self, expected_username=None):
        with self._home_cache_lock:
            username = self.client.username
            if expected_username is not None and expected_username != username:
                return {}  # A late renderer callback from a superseded login.
            return self._read_home_cache(username)

    def save_home_cache(self, username, data):
        with self._home_cache_lock:
            if not self.client.username or username != self.client.username or not isinstance(data, dict):
                return
            prior=self._read_home_cache(username)
            snapshot={k:prior[k] for k in self._home_keys if k in prior}
            snapshot.update({k:data[k] for k in self._home_keys if k in data})
            if "overallProgress" in snapshot:
                programs=snapshot.get("programs")
                # Explicit null clears a superseded metric. Omission during a partial
                # refresh retains the last valid schema-2 measurement for this roster.
                snapshot["overallProgress"] = _safe_overall_snapshot(snapshot["overallProgress"],programs)
            view=display_plan_cache.presentation(data.get("planPresentation"),snapshot.get("programs"),prior.get("planPresentation"))
            if view:snapshot["planPresentation"]=view
            teachers=display_plan_cache.synced_teachers(data.get("syncedTeachers"),snapshot.get("programs"),prior.get("syncedTeachers"))
            if teachers:snapshot["syncedTeachers"]=teachers
            panels = snapshot.get("panels")
            if isinstance(panels, dict):
                snapshot["panels"] = {key: panels[key] for key in ("calendar", "deadlines") if key in panels}
            path = self._home_cache_path(username)
            snapshot["_owner"]=path.stem
            temp = None
            try:
                text = json.dumps(snapshot, ensure_ascii=False,allow_nan=False)
                if len(text.encode("utf-8")) > 8_000_000:
                    return
                display_plan_cache.private_parent(path.parent,create=True)
                with tempfile.NamedTemporaryFile(dir=path.parent, encoding="utf-8", mode="w", delete=False) as handle:
                    temp = Path(handle.name)
                    if os.name=="posix":os.fchmod(handle.fileno(),0o600)
                    handle.write(text)
                temp.replace(path)
            except (OSError,ValueError,TypeError,RecursionError):
                logger.warning("home_cache_write_failed")
            finally:
                if temp:
                    try:
                        temp.unlink(missing_ok=True)
                    except OSError:
                        pass

    def app_version(self):
        return "v" + self._installed_version.removesuffix(".0")

    def window_command(self, command):
        if command == "minimize":
            self.window.minimize()
        elif command == "toggle_maximize":
            if os.name == "nt":
                from .platforms.windows_window import toggle_maximize

                toggle_maximize(self.window)
            elif self._maximized:
                self.window.restore()
            else:
                self.window.maximize()
        elif command == "drag" and os.name != "nt":
            from .platforms.linux_window import begin_drag

            begin_drag(self.window.uid)
        elif command == "close":
            if os.name == "nt":
                self._quit()
            else:
                self.window.destroy()

    def _window_maximized(self):
        self._maximized = True
        self.window.evaluate_js("window.setWindowMaximized?.(true)")

    def _window_restored(self):
        self._maximized = False
        self.window.evaluate_js("window.setWindowMaximized?.(false)")

    def _confirm_launch(self):
        # A first normal launch never creates a receipt. A native rollback opens
        # the previous executable *without* OSEK_UPDATE_READY.
        with self._notice_lock:
            if self._startup_verified:
                return
            if self._update_supported:
                acknowledged, previous = confirm_update_started()
                if acknowledged:
                    self._update_journal.confirm(previous, self._installed_version)
            self._startup_verified = True

    def _load_notice_history(self, old, target):
        notes = release_catalog.history(old, target, self._update_platform)
        with self._notice_lock:
            self._update_journal.add_history(target, notes)
            self._history_fallback = notes
            self._history_loading = False

    def update_notice(self):
        with self._notice_lock:
            if not self._update_supported or not self._startup_verified or self._no_notice:
                return None
            receipt = self._update_journal.pending(self._installed_version)
            if not receipt:
                self._no_notice = True
                return None
            if receipt.pop("_history"):
                if self._history_fallback is not None:
                    receipt.update(self._history_fallback)
                else:
                    if not self._history_loading:
                        self._history_loading = True
                        threading.Thread(target=self._load_notice_history,
                                         args=(receipt["fromVersion"], receipt["toVersion"]), daemon=True).start()
                    return None
            return receipt

    def acknowledge_update_notice(self, notice_id):
        with self._notice_lock:
            ok = self._update_supported and self._update_journal.acknowledge(self._installed_version, notice_id)
            if ok:
                self._no_notice = True
            return {"ok": ok}

    def check_for_update(self):
        status = self._release_status
        return {"supported": self._update_supported, "checked": self._first_check_done,
                **{k: status[k] for k in ("version", "ready", "working", "error", "phase", "received", "total") if k in status}}

    def refresh_update(self, background=False):
        if not self._update_supported or not self._release_check_lock.acquire(blocking=False):
            return self.check_for_update()
        try:
            if self._restarting:
                return self.check_for_update()
            prior_status = self._release_status
            self._release_status = {"working": True, **({"version": prior_status["version"], "phase": "prepare"}
                                                        if prior_status.get("ready") else {})}
            logger.info("update_check_start background=%d", bool(background))
            result = check_release(self._installed_version)
            self._first_check_done = True
            previous = self._update_journal.ready(self._installed_version)
            if result.get("ok"):
                if not result.get("version") or release_catalog.version(result["version"]) <= release_catalog.version(self._installed_version):
                    result = {"ok": True}
                if previous and (previous.get("version") != result.get("version") or
                                 previous.get("digest", previous.get("sha256")) != result.get("digest", result.get("sha256"))):
                    self._update_journal.forget_ready(self._installed_version)
            failed_install = update_error() if background else ""
            if (not result.get("ok") and release_catalog.valid_cached(
                    previous, self._installed_version, self._update_platform) and verified_cached(previous)):
                # Offline: use only an already verified local package, verify again
                # at install time. An online withdrawal is not an offline failure.
                result = {**previous, "ok": True, "ready": True}
            elif result.get("version") and release_catalog.version(result["version"]) > release_catalog.version(self._installed_version):
                target = result["version"]
                def publish_progress(phase, received, total):
                    # Swap a complete immutable snapshot; the WebView may poll
                    # from a second thread while this worker is writing bytes.
                    self._release_status = {"working": True, "version": target, "phase": phase,
                                            "received": received, "total": total}
                publish_progress("prepare", None, None)
                logger.info("update_download_start")
                result = download_release(result, publish_progress)
                if result.get("ready"):
                    self._update_journal.save_ready(self._installed_version, result)
            if background and result.get("ready") and prior_status.get("version") == result.get("version"):
                failed_install = prior_status.get("error", "") if prior_status.get("ready") else failed_install
            if (failed_install and not result.get("error") and
                    (not result.get("version") or not previous or previous.get("version") == result["version"])):
                result = {**result, "error": failed_install}
            logger.info("update_check_done ready=%d error=%d", bool(result.get("ready")), bool(result.get("error")))
            self._release_status = result
        except (OSError, ValueError, TypeError) as error:
            logger.warning("update_check_invalid type=%s", type(error).__name__)
            self._release_status = {"error": release_catalog.CHECK_ERROR}
        finally:
            self._first_check_done = True
            self._release_check_lock.release()
        return self.check_for_update()

    def install_update(self):
        with self._release_check_lock:
            release = self._release_status
            if (not self._update_supported or not release.get("ready")
                    or release_catalog.version(release["version"]) <= release_catalog.version(self._installed_version)):
                return {"ok": False, "error": "Нет проверенного обновления для установки."}
            with self._update_gate:
                if self._update_work or self._restarting:
                    return {"ok": False, "deferred": True}
                self._restarting = True
            logger.info("update_install_start")
            try:
                result = install_release(release)
            except Exception:
                # A failed helper must never terminate a working client.
                logger.exception("update_install_exception")
                result = {"ok": False, "error": "Обновление не установлено. Попробуйте ещё раз."}
            if result.get("ok"):
                self._release_status = {"working": True}
                self._quit()
            else:
                with self._update_gate:
                    self._restarting = False
                self._release_status = {**release, "error": result["error"]}
            return result

    def _release_background(self):
        if not self._update_supported:
            return
        while not self._stop.is_set():
            self.refresh_update(background=True)
            if self._stop.wait(15 * 60):
                break

    def resume(self):
        logger.info("auth_resume_start")
        try:
            if self.client.username and self.cached_data is not None:
                logger.info("auth_resume_cached")
                return {"ok": True, "username": self.client.username, "data": self.cached_data}
            username = credential_store.get_password(SERVICE, "__last_user__")
            password = credential_store.get_password(SERVICE, username) if username else None
            if not username or not password:
                return {"ok": False, "error": "Сохранённый вход не найден"}
            with self._lock.hold(ACTIVE_WORK):
                self.client.login(username, password)
                cached = self.load_home_cache().get("dashboard")
                data = cached if isinstance(cached, dict) and isinstance(cached.get("courses"), list) else self.client.dashboard()
                self.cached_data = data
            logger.info("auth_resume_success")
            return {"ok": True, "username": username, "data": data, "cached_dashboard": data is cached}
        except SDOError as error:
            logger.warning("auth_resume_failed type=SDOError")
            return {"ok": False, "error": str(error)}
        except Exception as error:
            logger.exception("auth_resume_failed type=%s", type(error).__name__)
            return {"ok": False, "error": "Не удалось прочитать сохранённый вход"}

    def login(self, username: str, password: str):
        logger.info("auth_login_start")
        try:
            with self._lock.hold(ACTIVE_WORK):
                self._inbox_sync.reset()
                self.client.login(username, password)
                self.files = StudentFiles(self.client)
                self.student_sections = StudentSections(self.client, self.files)
                self._activity_files.clear()
                credential_store.set_password(SERVICE, username.strip(), password)
                credential_store.set_password(SERVICE, "__last_user__", username.strip())
                cached = self.load_home_cache().get("dashboard")
                data = cached if isinstance(cached, dict) and isinstance(cached.get("courses"), list) else self.client.dashboard()
                self.cached_data = data
            logger.info("auth_login_success")
            return {"ok": True, "username": username.strip(), "data": data, "cached_dashboard": data is cached}
        except SDOError as error:
            logger.warning("auth_login_failed type=SDOError")
            return {"ok": False, "error": str(error)}
        except Exception as error:
            logger.exception("auth_login_failed type=%s", type(error).__name__)
            return {"ok": False, "error": "Не удалось сохранить вход в системном хранилище учётных данных"}

    def refresh(self):
        logger.info("data_refresh_start")
        try:
            account = (self.client, self.client.username)
            with self._lock.hold(STANDARD, interruptible=True):
                if account != (self.client, self.client.username):
                    raise SDOError("Учётная запись изменилась")
                self.cached_data = self.client.dashboard()
                logger.info("data_refresh_success")
                return {"ok": True, "data": self.cached_data}
        except DeferredRead:
            return deferred_result()
        except SDOError as error:
            logger.warning("data_refresh_failed type=SDOError")
            return {"ok": False, "error": str(error)}

    def dashboard_panel(self, panel, background=False):
        if panel in ("notifications", "calendar"):
            result = self._inbox_read(panel, background is True)
            if result["ok"] and panel == "notifications":
                snapshot = result["data"]
                return {"ok": True, "data": {"notifications": snapshot["items"], "unread_notifications": snapshot["unread"]}}
            return result
        return self._section_operation("dashboard_panel", self.client.dashboard_panel, panel,
                                       priority=STANDARD if background is True else NAVIGATION,
                                       interruptible=background is True)

    def course_filter(self, course_id, enabled=None):
        with self._home_cache_lock:
            username = self.client.username
            if not username or not str(course_id).isdecimal():
                return None
            key = hashlib.sha256(f"{username}\0{course_id}".encode()).hexdigest()
            path = LOG_DIR / "course-filters" / key
            try:
                if enabled is True:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.touch()
                elif enabled is False:
                    path.unlink(missing_ok=True)
                return path.is_file()
            except OSError:
                return None

    def topics(self, course_url: str):
        return self._section_operation("course", self.student_sections.course, course_url, priority=NAVIGATION)

    def course_progress_batch(self, items):
        return measure_batch(self, items)

    def course_progress(self, course_url: str, refresh=False):
        return self._section_operation("course_progress", self.student_sections.course_progress, course_url, refresh, interruptible=True)

    @_protect_inflight
    def start_program(self, program):
        try:
            with self._lock.hold(ACTIVE_WORK):
                self.student_sections.start_program(program)
            return {"ok": True}
        except SDOError as error:
            return {"ok": False, "error": str(error)}

    @_protect_inflight
    def sign_student_card(self, program):
        with self._lock.hold(ACTIVE_WORK):
            return self._section_operation("sign_student_card", self.student_sections.sign_student_card,
                                           program, priority=ACTIVE_WORK)

    def saved_plan_target(self, owner, program, semester, descriptor, include_content=True):
        return self._section_operation("saved_plan_target", self.student_sections.saved_target,
                                       owner, program, semester, descriptor, bool(include_content), priority=NAVIGATION)

    def open_saved_link(self, owner, program, semester, descriptor):
        def follow():
            if owner != self.client.username:
                raise SDOError("Учётная запись изменилась")
            return self.student_sections.open_bookmark(owner,program,semester,descriptor,self.load_home_cache(owner))
        return self._section_operation("open_saved_link",follow,priority=NAVIGATION)

    def curriculum(self, program="", refresh=False):
        try:
            account = (self.client, self.client.username)
            with self._lock.hold(IDLE_REFRESH, interruptible=True):
                if account != (self.client, self.client.username):
                    raise SDOError("Учётная запись изменилась")
                programs = self.student_sections.programs()
                if not programs:
                    raise SDOError("СДО не показала учебные программы")
                if not program:
                    program = next((item["id"] for item in programs if item["active"]), programs[0]["id"])
                if not any(item["id"] == program for item in programs):
                    raise SDOError("Учебная программа не найдена в текущей учётной записи")
                items = (self.student_sections.curriculum(program, refresh=True) if refresh is True
                         else self.student_sections.curriculum(program))
                logger.info("curriculum_loaded count=%d", len(items))
                return {"ok": True, "items": list(items), "complete": getattr(items, "complete", False),
                        "semesters": getattr(items, "semesters", []), "selectedSemester": getattr(items, "selected", ""),
                        "semesterPeriod": getattr(items, "semester_period", None),
                        "diagnostics": getattr(items, "diagnostics", {})}
        except DeferredRead:
            return deferred_result()
        except SDOError as error:
            logger.warning("curriculum_failed type=SDOError")
            return {"ok": False, "error": str(error)}

    def programs(self):
        return self._section_operation("programs", self.student_sections.programs, priority=IDLE_REFRESH, interruptible=True)

    def student_section(self, section, program="", material_url="", foreground=False, activity=False):
        section_name = section if section in {
            "documents", "schedule", "grades", "official", "webinars", "news",
            "profile", "material", "event", "calendar_day", "recording", "teacher",
        } else "unknown"
        try:
            kind = urlsplit(material_url).path.split("/")[:3] if section == "material" and isinstance(material_url, str) else []
        except ValueError:
            kind = []  # Normal URL validation remains in the content reader.
        active = section == "material" and (activity is True or len(kind) == 3 and kind[1] == "mod"
                                            and kind[2] in {"quiz", "assign", "assignauto", "assignpractice"})
        priority = (ACTIVE_WORK if active else NAVIGATION if foreground is True else
                    BACKGROUND if section == "calendar_day" else STANDARD if section == "profile" else NAVIGATION)
        return self._section_operation(
            section_name, self.student_sections.read, section, program, material_url, section == "material",
            priority=priority, interruptible=priority < NAVIGATION,
        )

    def course_image(self, url, decorative=False):
        return self._section_operation("image", self.files.image, url,
                                       priority=IDLE_REFRESH if decorative is True else NAVIGATION,
                                       interruptible=decorative is True)

    def set_meeting_subscription(self, identity, subscribed):
        return self._section_operation("meeting_subscription", self.student_sections.set_meeting_subscription, identity, subscribed, priority=NAVIGATION)

    def _study_keys(self):
        empty = {"active": "", "profiles": {}}
        if not self.client.username:
            return empty
        config = json.loads(credential_store.get_password(SERVICE + "-study-ai", self.client.username) or "{}")
        if isinstance(config.get("profiles"), dict):
            return config
        if config.get("key") and config.get("mode") in ("gemini", "relay"):
            config["name"] = "Gemini" if config["mode"] == "gemini" else "Сервер ОСЭК"
            return {"active": "legacy", "profiles": {"legacy": config}}
        return empty

    def _study_config(self):
        try:
            state = self._study_keys()
            active = state["profiles"].get(state["active"], {})
            return active if active.get("mode") == "gemini" else {"mode": "gemini"}
        except Exception:
            logger.exception("study_config_failed")
            return {"mode": "gemini"}

    def study_ai_settings(self):
        state = self._study_keys()
        return {"active": state["active"], "profiles": [
            {
                "id": identity,
                "name": profile["name"],
                "mode": profile["mode"],
                "limits": self._study_ai.key_limits(profile.get("key", "")),
            }
            for identity, profile in state["profiles"].items() if profile.get("mode") == "gemini"
        ]}

    @_protect_inflight
    def save_study_ai_settings(self, key, name):
        from uuid import uuid4
        username = self.client.username
        if not username or not all(isinstance(value, str) for value in (key, name)):
            return {"ok": False, "error": "Некорректные настройки ИИ."}
        key, name = key.strip(), name.strip()
        if not name or len(name) > 60 or not key:
            return {"ok": False, "error": "Введите ключ и название длиной до 60 символов."}
        try:
            if len(key) > 1024 or any(not 33 <= ord(c) <= 126 for c in key):
                raise ValueError()
            with self._study_keys_lock:
                state = self._study_keys()
                identity = uuid4().hex
                state["profiles"][identity] = {"name": name, "mode": "gemini", "key": key}
                state["active"] = identity
                credential_store.set_password(SERVICE + "-study-ai", username, json.dumps(state, ensure_ascii=False))
            return {"ok": True}
        except ValueError:
            return {"ok": False, "error": "Проверьте формат ключа Gemini."}
        except Exception:
            logger.exception("study_key_save_failed")
            return {"ok": False, "error": "Не удалось сохранить ключ в системном хранилище учётных данных."}

    @_protect_inflight
    def manage_study_ai_keys(self, action, identity=""):
        username = self.client.username
        if not username:
            return {"ok": False, "error": "Сначала войдите в СДО."}
        try:
            with self._study_keys_lock:
                state = self._study_keys()
                profiles = state["profiles"]
                if action == "clear":
                    state["profiles"] = profiles = {
                        key: value for key, value in profiles.items() if value.get("mode") != "gemini"
                    }
                elif action == "select" and profiles.get(identity, {}).get("mode") == "gemini":
                    state["active"] = identity
                elif action == "remove" and identity in profiles:
                    del profiles[identity]
                else:
                    return {"ok": False, "error": "Подключение уже недоступно."}
                if state["active"] not in profiles:
                    state["active"] = next(iter(profiles), "")
                credential_store.set_password(SERVICE + "-study-ai", username, json.dumps(state, ensure_ascii=False))
            return {"ok": True}
        except Exception:
            logger.exception("study_keys_manage_failed")
            return {"ok": False, "error": "Не удалось изменить сохранённые подключения."}

    @_protect_inflight
    def quiz_pages(self, token):
        return self._section_operation("quiz_pages", self.student_sections.quiz_pages, token, priority=ACTIVE_WORK)

    @_protect_inflight
    def study_ai(self, scope, payload, cached_only=False):
        import base64
        from .study_ai import _quiz_media
        kind = "quiz" if isinstance(payload, dict) and "questions" in payload else "question"
        media = {}
        if kind == "quiz" and not cached_only:
            seen_urls = []
            for question in payload.get("questions", []) if isinstance(payload.get("questions"), list) else ():
                if not isinstance(question, dict):
                    continue
                for url in question.get("images") or ():
                    if not isinstance(url, str):
                        continue
                    if url.startswith("data:image/") and ";base64," in url:
                        header, _, b64_data = url.partition(";base64,")
                        ctype = header[5:].split(";", 1)[0].strip().lower()
                        if ctype in {"image/jpeg", "image/jpg", "image/png", "image/webp", "image/gif"} and 0 < len(b64_data) <= 6_000_000:
                            media[url] = ("image/jpeg" if ctype == "image/jpg" else ctype, b64_data.replace("\n", "").replace("\r", ""))
                        continue
                    if url.startswith("https://sdo.i-spo.ru/") and url not in seen_urls:
                        seen_urls.append(url)
                        if len(seen_urls) >= 12:
                            break
                if len(seen_urls) >= 12:
                    break
            for url in seen_urls:
                try:
                    with self._lock.hold(priority=ACTIVE_WORK):
                        resp = self.client._authenticated_response(url)
                    ctype = (resp.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
                    if ctype in {"image/jpeg", "image/png", "image/webp", "image/gif"} and 0 < len(resp.content) <= 4 * 1024 * 1024:
                        media[url] = (ctype, base64.b64encode(resp.content).decode("ascii"))
                except Exception:
                    continue
        prev_media = getattr(_quiz_media, "images", None)
        _quiz_media.images = media if media else None
        try:
            return self._study_ai.run(self.client.username, kind, scope, payload, self._study_config(), cached_only)
        finally:
            _quiz_media.images = prev_media

    @_protect_inflight
    def study_pdf_topics(self, topics, mode="generate"):
        from .study_ai import AIError
        username = self.client.username
        try:
            if (not username or mode not in ("cached", "generate")
                    or not isinstance(topics, list) or not 1 <= len(topics) <= 100):
                raise AIError("Некорректный список подтем.")
            if any(not isinstance(topic, dict) or not isinstance(topic.get("url"), str)
                   or not 1 <= len(topic["url"]) <= 1500 or not isinstance(topic.get("title"), str)
                   or not isinstance(topic.get("pdfs"), list) or len(topic["pdfs"]) > 20
                   or not isinstance(topic.get("text", ""), str)
                   or (mode != "cached" and not topic["pdfs"] and not topic.get("text", "").strip())
                   or any(not isinstance(url, str) or not 1 <= len(url) <= 1500 for url in topic["pdfs"])
                   for topic in topics):
                raise AIError("Некорректные ссылки на материалы подтем.")

            def load(url):
                with self._lock.hold(NAVIGATION):
                    if self.client.username != username:
                        raise AIError("Учётная запись изменилась. Откройте материал заново.")
                    return self.student_sections.lesson_pdf(url)

            config = self._study_config() if mode != "cached" else {}
            return {"ok": True, "data": self._study_ai.topic_summaries(username, topics, config, load, mode)}
        except (AIError, SDOError) as error:
            return {"ok": False, "error": str(error)}
        except Exception as error:
            logger.exception("study_pdf_failed type=%s", type(error).__name__)
            return {"ok": False, "error": "Не удалось подготовить PDF-конспект."}

    def lesson_pdf_page(self, url, index):
        from .documents import render_pdf_page

        def page():
            return render_pdf_page(self.student_sections.lesson_pdf(url), index)

        return self._section_operation("lesson_pdf", page, priority=NAVIGATION)

    def cancel_assignment_draft(self):
        self._draft_gen = getattr(self, "_draft_gen", 0) + 1
        return {"ok": True}

    # Черновик Word: загрузка PDF, запрос Gemini и проверка данных перед записью.
    @_protect_inflight
    def study_assignment_doc(self, course, number, title, source_title, url, instructions, profile=None, output="docx"):
        from .assignment_material import lesson_parts
        from .platforms.assignment_doc import document, filename, requires_tables
        from .study_ai import AIError

        username = self.client.username
        draft_gen = getattr(self, "_draft_gen", 0)
        try:
            if output not in ("pdf", "docx"):
                raise AIError("Неизвестный формат черновика.")
            essay = number == "" and url == "" and isinstance(course, str)
            if essay and isinstance(instructions, str):
                instructions = re.sub(
                    r"(?im)^[ \t]*(?:5[.)]\s*)?загрузите\s+файл\s+ответа\s+в\s+(?:сдо|sdo)\s+и\s+отправьте\s+на\s+проверку[.!]?[ \t]*$",
                    "", instructions.replace("\xa0", " ").replace("\r", "")).strip()
            values = (title, source_title, instructions) if essay else (course, number, title, source_title, url, instructions)
            if (not username or any(not isinstance(value, str) or not value.strip() for value in values)
                    or (not essay and not re.fullmatch(r"[0-9]+(?:\.[0-9]+)*", number))
                    or len(instructions) > 16000 or any(len(value) > 1500 for value in values[:-1])):
                raise AIError("Укажите дисциплину, номер темы, учебный материал и задания.")
            fields = ("name", "group", "specialty")
            cache = content_cache.entry(username, "profile", "assignment")
            with self._lock.hold(priority=ACTIVE_WORK):
                if self.client.username != username:
                    raise AIError("Учётная запись изменилась.")
                if profile is not None:
                    if not isinstance(profile, dict) or any(
                        not isinstance(profile.get(key), str) or not 1 <= len(profile[key].strip()) <= 250
                        for key in fields
                    ):
                        raise AIError("Заполните ФИО, группу и специальность.")
                    student = {key: profile[key].strip() for key in fields}
                else:
                    student = self._assignment_student(cache)
                if any(not student.get(key) for key in fields):
                    return {"ok": False, "profile": student, "error": "Уточните данные для титула."}
                content_cache.store(cache, json.dumps(student, ensure_ascii=False).encode())
                config = self._study_config()
                if not config.get("key"):
                    raise AIError("Выберите ключ Gemini в настройках ИИ.")
                materials = None if essay else lesson_parts(self.student_sections, url)
            # ФИО и группа нужны только для локального титула.
            context = {"discipline": course, "topic": f"{number}. {title}",
                       "assignment": instructions}
            if essay:
                context = {"topic": title, "assignment": instructions}
            if getattr(self, "_draft_gen", 0) != draft_gen:
                return {"ok": True, "saved": False, "cancelled": True}
            try:
                tasks = self._study_ai.assignment(config["key"], context, materials)
            except TimeoutError:
                raise AIError("Gemini не успел ответить. Попробуйте ещё раз.")
            except OSError as error:
                if "Timeout" in type(error).__name__:
                    raise AIError("Gemini не успел ответить. Попробуйте ещё раз.")
                raise AIError("Не удалось связаться с Gemini. Проверьте интернет и попробуйте ещё раз.")
            if getattr(self, "_draft_gen", 0) != draft_gen:
                return {"ok": True, "saved": False, "cancelled": True}
            normalized_instructions = instructions.translate(str.maketrans("aceopxykmtbhACEOPXYKMTBH", "асеорхукмтвнАСЕОРХУКМТВН"))
            numbered = set(re.findall(r"(?im)(?:^|\n)\s*задание\s*№?\s*(\d+)\s*[.):—-]", normalized_instructions))
            wants_tables = requires_tables(instructions)
            valid_tasks = isinstance(tasks, list) and 1 <= len(tasks) <= 30 and (
                len(numbered) < 2 or len(tasks) >= len(numbered))
            if valid_tasks:
                for task in tasks:
                    if (not isinstance(task, dict) or not isinstance(task.get("heading"), str)
                            or not task["heading"].strip() or not isinstance(task.get("paragraphs"), list)
                            or not all(isinstance(text, str) and text.strip() for text in task["paragraphs"])):
                        valid_tasks = False
                        break
                    tables = task.get("tables", [])
                    if not isinstance(tables, list):
                        valid_tasks = False
                        break
                    for table in tables:
                        if (not isinstance(table, dict) or ("caption" in table and not isinstance(table["caption"], str))
                                or not isinstance(table.get("headers"), list) or not 1 <= len(table["headers"]) <= 12
                                or not all(isinstance(value, str) and value.strip() for value in table["headers"])
                                or not isinstance(table.get("rows"), list) or not table["rows"]
                                or any(not isinstance(row, list) or len(row) != len(table["headers"])
                                       or not all(isinstance(value, str) for value in row)
                                       for row in table["rows"])):
                            valid_tasks = False
                            break
                    if not task["paragraphs"] and not tables:
                        valid_tasks = False
                        break
            if not valid_tasks or (wants_tables and not any(task.get("tables") for task in tasks)):
                raise AIError("Gemini вернул неполные задания. Попробуйте ещё раз.")
            laws = []
            for task in tasks:
                raw_laws = task.get("laws", [])
                if isinstance(raw_laws, list):
                    for item in raw_laws:
                        if isinstance(item, str) and item.strip():
                            laws.append(item.strip())
            draft = document(course, number, title, student["name"], student["group"], student["specialty"],
                             tasks, source_title, laws=laws, instructions=instructions)
            suggestion = filename(course, number, **student, assignment=title if essay else "", instructions=instructions)
            if self.client.username != username:
                raise AIError("Учётная запись изменилась.")
            if getattr(self, "_draft_gen", 0) != draft_gen:
                return {"ok": True, "saved": False, "cancelled": True}
            # Even when an assignment asks for PDF, save only an editable Word draft.
            needs_pdf = output == "pdf"
            selected = self.window.create_file_dialog(webview.FileDialog.SAVE, save_filename=str(Path(suggestion).with_suffix(".docx")),
                                                       file_types=("Word (*.docx)",))
            if not selected:
                return {"ok": True, "saved": False}
            path = Path(selected if isinstance(selected, str) else selected[0])
            if path.suffix.lower() != ".docx":
                path = path.with_suffix(".docx")
            if self.client.username != username:
                raise AIError("Учётная запись изменилась.")
            original = path
            for index in range(1, 1000):
                if index > 1:
                    path = original.with_name(f"{original.stem} ({index}){original.suffix}")
                word = path
                try:
                    with word.open("xb" if needs_pdf else "wb") as stream:
                        stream.write(draft)
                    break
                except FileExistsError:
                    continue
            else:
                raise AIError("Выберите другое имя для черновика.")
            result = {"ok": True, "saved": True, "pages": None, "times": True,
                      "wordName": word.name, "filename": word.name, "requiresPdf": needs_pdf}
            try:
                if os.name == "nt":
                    os.startfile(path)
                else:
                    subprocess.Popen(["xdg-open", str(path.resolve())], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError:
                return {**result, "opened": False}
            return {**result, "opened": True}
        except (AIError, SDOError) as error:
            return {"ok": False, "error": str(error)}
        except OSError:
            logger.exception("assignment_file_failed")
            return {"ok": False, "error": "Не удалось сохранить черновик. Проверьте имя файла и доступ к папке."}
        except Exception as error:
            logger.exception("study_assignment_failed type=%s", type(error).__name__)
            return {"ok": False, "error": "Не удалось создать черновик. Проверьте соединение и настройки Gemini."}

    def _assignment_student(self, cache):
        saved = content_cache.read(cache, 4096)
        if saved:
            return json.loads(saved)
        profile = self.load_home_cache().get("profile")
        if not profile:
            profile = self.student_sections.read("profile")
        fields = {item["label"].casefold(): item["value"] for item in profile.get("fields", [])}
        values = {key: next((value for label, value in fields.items() if label.startswith(prefix)), "")
                  for key, prefix in (("group", ("группа", "учебная группа", "номер группы")),
                                      ("specialty", ("специальность", "направление подготовки")))}
        values["name"] = profile.get("identity", {}).get("name", "")
        programs = profile.get("programs", [])
        if not values["specialty"] and (program := next((item for item in programs if item.get("active")), None)):
            values["specialty"] = re.sub(r"^\d{2}\.\d{2}\.\d{2}\s+", "", program.get("label", "")).strip()
        return values

    def _summary_pdf_bytes(self, title, url):
        from .study_ai import AIError
        from .summary_pdf import summary_pdf
        result = self.study_pdf_topics([{"url": url, "title": title, "pdfs": []}], "cached")
        if not result["ok"] or not result["data"]:
            raise AIError(result.get("error", "Сначала подготовьте конспект."))
        data = result["data"][0]
        return summary_pdf(title[:400], data["markdown"], data["warning"])

    def study_summary_page(self, title, url, index):
        from .documents import render_pdf_page
        try:
            pdf = self._summary_pdf_bytes(title, url)
            with self._lock.hold(NAVIGATION):
                return {"ok": True, "data": render_pdf_page(pdf, index)}
        except Exception as error:
            logger.exception("study_summary_render_failed type=%s", type(error).__name__)
            return {"ok": False, "error": "Не удалось открыть страницу конспекта."}

    @_protect_inflight
    def save_study_summary_pdf(self, title, url):
        try:
            import re
            filename = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", title[:100]).strip(" .") or "Конспект"
            pdf = self._summary_pdf_bytes(title, url)
            selected = self.window.create_file_dialog(webview.FileDialog.SAVE, save_filename=f"{filename} — конспект.pdf",
                                                       file_types=("PDF (*.pdf)",))
            if selected:
                path = Path(selected if isinstance(selected, str) else selected[0])
                path.write_bytes(pdf)
            return {"ok": True, "saved": bool(selected)}
        except Exception as error:
            logger.exception("study_summary_save_failed type=%s", type(error).__name__)
            return {"ok": False, "error": "Не удалось сохранить PDF-конспект."}

    def pdf_page(self, url, index):
        return self._section_operation("pdf", self.files.pdf_page, url, index, priority=NAVIGATION)

    def recordings(self, page, title):
        return self._section_operation("recordings", self.student_sections.recordings, page, title, priority=NAVIGATION)

    @_protect_inflight
    def activity_pick(self, token):
        try:
            section = self.student_sections
            limit = section.validate_activity_attachments(token)
            result = self.window.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=limit != 1)
            if not result:
                return {"ok": True, "names": None}
            with self._lock.hold(ACTIVE_WORK):
                if section is not self.student_sections:
                    raise SDOError("Учётная запись изменилась")
                section.validate_activity_attachments(token, len(result), result)
                self._activity_files[token] = result
                while len(self._activity_files) > 35:
                    del self._activity_files[next(iter(self._activity_files))]
            try:
                sizes = [Path(entry).stat().st_size for entry in result]
            except OSError:
                sizes = []
            return {"ok": True, "names": [Path(entry).name for entry in result], "sizes": sizes}
        except SDOError as error:
            return {"ok": False, "error": str(error)}

    @_protect_inflight
    def document_pick(self):
        section = self.student_sections
        result = self.window.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=False)
        if not result:
            return {"ok": True, "cancelled": True}
        try:
            entry = read_document(result[0])
        except (DocumentError, OSError, UnicodeError, ValueError) as error:
            message = str(error) if isinstance(error, DocumentError) else "Не удалось прочитать выбранный файл."
            return {"ok": False, "error": message}
        with self._lock.hold():
            if section is not self.student_sections:
                return {"ok": False, "error": "Учётная запись изменилась."}
            self._documents["primary"] = entry
        return {"ok": True, "file": entry.metadata()}

    @_protect_inflight
    def document_check(self, group):
        if not isinstance(group, str) or group not in GROUPS:
            return {"ok": False, "error": "Выберите тип работы."}
        if not self._document_check_lock.acquire(blocking=False):
            return {"ok": False, "error": "Проверка уже выполняется."}
        self._document_progress = {"completed": 0, "total": 0}
        try:
            with self._lock.hold():
                document = self._documents.get("primary")
                section = self.student_sections
            if document is None:
                return {"ok": False, "error": "Сначала выберите документ."}

            def report(completed, total):
                self._document_progress = {"completed": completed, "total": total}

            cancelled = lambda: section is not self.student_sections or self._stop.is_set()
            results = check_online(document, group, report, cancelled)
            return {"ok": True, "results": results}
        except DocumentError as error:
            return {"ok": False, "error": str(error)}
        except Exception as error:
            logger.exception("document_check_failed type=%s", type(error).__name__)
            return {"ok": False, "error": "Не удалось завершить поиск совпадений."}
        finally:
            self._document_check_lock.release()

    def document_check_progress(self):
        return self._document_progress

    def document_open_link(self, url):
        return {"ok": open_check_link(url)}

    @_protect_inflight
    def quiz_jump_page(self, token, target_page, values):
        return self._section_operation(
            "quiz_jump_page", self.student_sections.jump_quiz_page,
            token, target_page, values, priority=ACTIVE_WORK,
        )

    @_protect_inflight
    def activity_delete_file(self, token, filename):
        return self._section_operation(
            "activity_delete_file", self.student_sections.delete_activity_file,
            token, filename, priority=ACTIVE_WORK,
        )

    @_protect_inflight
    def activity_submit(self, token, button, values, include_files):
        with self._lock.hold(ACTIVE_WORK):
            selected = self._activity_files.get(token, ())
            result = self._section_operation(
                "activity_submit", self.student_sections.submit_activity, token, button, values,
                selected if include_files else (),
            )
            still_pending = token in self.student_sections.forms.pending
            if not still_pending:
                self._activity_files.pop(token, None)
            if not result["ok"]:
                result["recoverable"] = still_pending
            return result

    def _section_operation(self, name, operation, *arguments, priority=STANDARD, interruptible=None):
        started = time.monotonic()
        logger.info("section_start section=%s", name)
        try:
            account = (self.client, self.client.username)
            with self._lock.hold(priority, interruptible=interruptible):
                if account != (self.client, self.client.username):
                    raise SDOError("Учётная запись изменилась")
                waited = time.monotonic() - started
                if waited >= .25:
                    logger.info("section_wait section=%s ms=%d", name, waited * 1000)
                if not self.client.username:
                    raise SDOError("Сначала войдите в СДО")
                data = operation(*arguments)
            logger.info("section_loaded section=%s ms=%d", name, (time.monotonic() - started) * 1000)
            return {"ok": True, "data": data}
        except DeferredRead:
            return deferred_result()
        except SDOError as error:
            logger.warning("section_failed section=%s ms=%d", name, (time.monotonic() - started) * 1000, exc_info=True)
            if isinstance(error,CourseAccessRevoked):
                return {"ok": False, "denied": True, "error": str(error)}
            return {"ok": False, "error": str(error)}
        except Exception as error:
            if name in {"conversation", "send_message", "direct_message", "people_search"}:
                logger.warning("section_failed section=%s type=%s", name, type(error).__name__)
            else:
                logger.exception("section_failed section=%s type=%s", name, type(error).__name__)
            return {"ok": False, "error": "Не удалось прочитать ответ СДО"}

    def log_event(self, kind: str, detail: str = ""):
        # Never pass free-form JS errors, course IDs or conversation IDs to the log.
        if not isinstance(kind, str) or not isinstance(detail, str):
            return {"ok": False}
        if kind == "startup" and detail == "interface_ready":
            self._confirm_launch()
        if kind == "startup" and detail == "frame_ready":
            self._frame_ready.set()
        if kind in {"course", "message_open", "notification"}:
            logger.info("ui_%s", kind)
        elif kind == "ui_error" and re.fullmatch(r"script:[0-9]{1,6}:[0-9]{1,6}", detail):
            logger.error("ui_script_error location=%s", detail)
        elif kind in UI_EVENTS:
            level = logging.ERROR if kind == "ui_error" else logging.INFO
            logger.log(level, "ui_%s detail=%s", kind, detail if detail in UI_EVENTS[kind] else "unknown")
        return {"ok": True}

    def get_log_path(self):
        return str(log_path() or "Нет доступа к папке журнала")

    def _watch_startup(self):
        if not self._frame_ready.wait(30) and not self._stop.is_set():
            logger.warning("ui_frame_timeout seconds=30 shown=%d loaded=%d",
                           self.window.events.shown.is_set(), self.window.events.loaded.is_set())

    def _inbox_account(self):
        return self.client, self.client.username, self.student_sections

    def begin_inbox_sync(self, owner):
        # JS calls this only after the receiving account's UI is ready. Merely
        # arm the timer here: the caller never waits for the session or the SDO.
        account = self._inbox_account()
        if not owner or owner != account[1] or self._stop.is_set():
            return {"ok": False}
        self._inbox_sync.begin(account)
        return {"ok": True}

    def _inbox_read(self, kind, background, account=None, *, periodic=False):
        account = self._inbox_account() if account is None else account
        since = self._inbox_sync.now() - (3 if periodic else 0)
        changed = False
        try:
            with self._lock.hold(BACKGROUND if background else NAVIGATION, interruptible=background):
                if not account[1] or account != self._inbox_account():
                    raise SDOError("Учётная запись изменилась")
                data = self._inbox_sync.recent(account, kind, since)
                if data is None:
                    self._lock.before_read()
                    if kind == "messages":
                        data = self.client.conversations()
                    elif kind == "calendar":
                        data = self.client.dashboard_panel("calendar")
                    else:
                        # A persisted dashboard is display-only, not an authenticated
                        # page or a current notification cursor.
                        data = self.client.notification_snapshot(self.client._get("/my/"))
                    changed = self._inbox_sync.observe(account, kind, data)
            if periodic and changed and not self._quitting and account == self._inbox_account():
                if kind == "messages":
                    self._notify("Есть новые сообщения в СДО", "message")
                elif kind == "notifications":
                    self._notify("Есть новые уведомления в СДО", "notification")
            return {"ok": True, "data": data}
        except DeferredRead:
            return deferred_result()
        except Exception as error:
            logger.warning("inbox_read_failed kind=%s type=%s", kind, type(error).__name__)
            return {"ok": False, "error": str(error) if isinstance(error, SDOError) else "Не удалось получить данные СДО"}

    def conversations(self, background=False):
        result = self._inbox_read("messages", background is True)
        return {"ok": True, "items": result["data"]} if result["ok"] else result

    def search_people(self, query):
        return self._section_operation("people_search", self.client.search_people, query, priority=NAVIGATION)

    @_protect_inflight
    def send_to_user(self, user_id, body):
        return self._section_operation("direct_message", self.client.send_to_user, user_id, body, priority=NAVIGATION)

    def mark_conversation_read(self, conversation_id):
        return self._section_operation("conversation_read", self.client.mark_conversation_read, conversation_id, priority=NAVIGATION)

    def mark_notification_read(self, notification_id):
        return self._section_operation("notification_read", self.client.mark_notification_read, notification_id, priority=NAVIGATION)

    def conversation_messages(self, conversation_id: int):
        result = self._section_operation("conversation", self.client.conversation_messages, conversation_id, priority=NAVIGATION)
        return {"ok": True, "items": result["data"]} if result["ok"] else result

    @_protect_inflight
    def send_message(self, conversation_id: int, text: str):
        result = self._section_operation("send_message", self.client.send_message, conversation_id, text, priority=NAVIGATION)
        return {"ok": True} if result["ok"] else result

    def logout(self):
        logger.info("auth_logout")
        username = credential_store.get_password(SERVICE, "__last_user__")
        if username:
            try:
                credential_store.delete_password(SERVICE, username)
                credential_store.delete_password(SERVICE, "__last_user__")
            except PasswordDeleteError:
                logger.info("auth_logout_saved_entry_absent")
        with self._lock.hold(ACTIVE_WORK), self._home_cache_lock:
            self._inbox_sync.reset()
            cache_owner = self.client.username or username
            self.client.close()
            self.client = SDOClient()
            self.client.before_background_read = self._lock.before_read
            self.client.pace_background_read = self._lock.pace_read
            if cache_owner:
                try:
                    self._home_cache_path(cache_owner).unlink(missing_ok=True)
                except OSError:
                    logger.warning("home_cache_delete_failed")
            self.files = StudentFiles(self.client)
            self.student_sections = StudentSections(self.client, self.files)
            self._activity_files.clear()
            self.cached_data = None
            self._documents.clear()
        self.window.clear_cookies()
        return {"ok": True}

    def settings(self):
        return {"nativeDrag": os.name != "nt", "maximized": self._maximized, "autostart": self._autostart_enabled(), "sounds": ENABLED_SOUNDS.is_file(),
                "theme": read_theme(APPEARANCE_FILE)}

    def set_appearance(self, theme):
        with self._lock.hold():
            return {"ok": write_theme(APPEARANCE_FILE, theme)}

    def set_notification_sounds(self, enabled: bool):
        try:
            if enabled:
                ENABLED_SOUNDS.touch()
            else:
                ENABLED_SOUNDS.unlink(missing_ok=True)
            return {"ok": True}
        except OSError:
            logger.warning("notification_setting_failed")
            return {"ok": False, "error": "Не удалось сохранить настройки звука"}

    def set_autostart(self, enabled: bool):
        if os.name != "nt":
            return {"ok": False, "error": "Автозагрузка доступна только в Windows"}
        import winreg

        try:
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
                if enabled:
                    command = f'"{application_executable()}"'
                    if not getattr(sys, "frozen", False):
                        command += ' -m sdo_reborn'
                    winreg.SetValueEx(key, "ОСЭК-Remastered", 0, winreg.REG_SZ, command)
                else:
                    try:
                        winreg.DeleteValue(key, "ОСЭК-Remastered")
                    except FileNotFoundError:
                        logger.info("autostart_entry_already_absent")
            return {"ok": True, "autostart": enabled}
        except OSError:
            return {"ok": False, "error": "Не удалось изменить автозагрузку"}

    def _autostart_enabled(self):
        if os.name != "nt":
            return False
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
                winreg.QueryValueEx(key, "ОСЭК-Remastered")
                return True
        except OSError:
            return False

    def _start_linux_tray(self):
        try:
            from .platforms.linux_tray import LinuxTray

            self._tray = LinuxTray(resource_path("assets/icon.png"), self.window.show, self._quit)
        except Exception:
            logger.exception("tray_start_failed")

    def _closing(self):
        if not self._quitting and self._tray and self._tray.visible:
            self.window.hide()
            return False
        return True

    def _quit(self):
        self._quitting = True
        self._stop.set()
        self._inbox_sync.reset()
        try:
            self.client.close()
        finally:
            try:
                if self._tray:
                    self._tray.stop()
            finally:
                self.window.destroy()

    def _start_tray(self):
        if os.name != "nt":
            return
        try:
            import pystray
            from pystray._util import win32

            class NotificationIcon(pystray.Icon):
                def _notify(self, message, title=None):
                    # Windows' NIIF_NOSOUND suppresses the balloon's default sound.
                    self._message(
                        win32.NIM_MODIFY, win32.NIF_INFO, szInfo=message,
                        szInfoTitle=title or self.title, dwInfoFlags=0x10,
                    )

            menu = pystray.Menu(
                pystray.MenuItem("Открыть ОСЭК-Remastered", lambda: self.window.show(), default=True),
                pystray.MenuItem("Выход", self._quit),
            )
            self._tray = NotificationIcon("ОСЭК-Remastered", icon_image(), "ОСЭК-Remastered", menu)
            ready = threading.Event()

            def show_icon(icon):
                icon.visible = True
                ready.set()

            self._tray.run_detached(setup=show_icon)
            ready.wait(timeout=2)
        except Exception:
            logger.exception("tray_start_failed")
            self._tray = None

    def _notify(self, message, sound):
        if self._quitting:
            return False
        delivered = bool(os.name == "nt" and self._tray and self._tray.visible)
        if delivered:
            self._tray.notify(message, "ОСЭК-Remastered")
        if ENABLED_SOUNDS.is_file():
            path = resource_path(f"web/sounds/{sound}.wav")
            try:
                if os.name == "nt":
                    import winsound

                    winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_ASYNC)
                    delivered = True
                else:
                    player = shutil.which("pw-play") or shutil.which("paplay") or shutil.which("aplay")
                    if player:
                        subprocess.run([player, str(path)], timeout=4, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL, check=True)
                        delivered = True
            except (OSError, RuntimeError, subprocess.SubprocessError):
                logger.warning("notification_sound_failed")
        return delivered

    def _publish_inbox(self, account, kind, data):
        if not self._quitting and account == self._inbox_account():
            payload = json.dumps([account[1], kind, data])
            self.window.evaluate_js(f"window.refreshInbox?.(...{payload})")

    def _background(self):
        while job := self._inbox_sync.next(self._stop):
            account, kind = job
            try:
                result = self._inbox_read(kind, True, account, periodic=True)
                if result.get("deferred"):
                    self._inbox_sync.defer(account, kind)
                else:
                    self._inbox_sync.completed(account, kind)
                    if result["ok"]:
                        self._publish_inbox(account, kind, result["data"])
            except Exception as error:
                logger.warning("inbox_poll_failed kind=%s type=%s", kind, type(error).__name__)


def main():
    setup_logging()
    logger.info("app_start")
    configure_media()
    if os.name == "nt":
        from .platforms.windows_window import require_webview2

        logger.info("winforms_import_start")
        require_webview2()
        logger.info("winforms_ready renderer=edgechromium")
    if sys.platform == "linux" and getattr(sys, "frozen", False):
        from .platforms.desktop import register_launcher

        try:
            register_launcher(application_executable(), resource_path("assets/icon.png"))
        except OSError:
            logger.warning("launcher_registration_failed")
    # Each running copy must serve its own UI assets, including when an older copy is in the tray.
    webview.settings["DEFAULT_HTTP_PORT"] = 0
    webview.settings["DRAG_REGION_SELECTOR"] = (
        ".pywebview-drag-region, .app-header, "
        ".app-header :not(:is(button, summary, a, input, select, textarea, .nav-popover), "
        ":is(button, summary, a, .nav-popover) *)"
    )
    webview.settings["DRAG_REGION_DIRECT_TARGET_ONLY"] = True
    if os.name != "nt":
        webview.settings["DRAG_REGION_SELECTOR"] = ".native-drag-only"
    logger.info("bridge_create")
    bridge = Bridge()
    logger.info("window_create")
    window = webview.create_window(
        "OSEK" if os.name == "nt" else "OSEK Linux", str(resource_path("web/index.html")), js_api=bridge,
        width=1180, height=840 if os.name == "nt" else 780, min_size=(850, 600), background_color="#091632",
        frameless=True, easy_drag=False,
    )
    run_js = window.run_js

    def run_bridge_js(script):
        # PyWebView builds its API with new Function, which the UI CSP blocks.
        if "window.pywebview = {" in script:
            script += """
            window.pywebview._createApi = function (functions) {
                for (const {func} of functions) {
                    const path = func.split('.');
                    const name = path.pop();
                    const api = path.reduce((parent, key) => (parent[key] ??= {}), this.api);
                    this._returnValuesCallbacks[func] = {};
                    api[name] = (...args) => {
                        const id = String(Math.random()).slice(2);
                        const result = new Promise((resolve, reject) => this._checkValue(func, resolve, reject, id));
                        this._jsApiCallback(func, args, id);
                        return result;
                    };
                }
            };
            """
        return run_js(script if os.name == "nt" else script + "\n;true;")

    window.run_js = run_bridge_js

    if os.name == "nt":
        from .platforms.windows_window import center_in_work_area, guard_window_move

        window.events.before_show += center_in_work_area
        window.events.before_show += guard_window_move
        window.evaluate_js = window.run_js
    else:
        # Use the raw WebKit callback instead of evaluate_js, which calls eval.
        def send_gtk_js(script):
            from webview.platforms.gtk import BrowserView, glib

            def deliver():
                view = BrowserView.instances.get(window.uid)
                if view is not None:
                    view.webview.evaluate_javascript(script, -1, None, None, None, None)

            # The WebKit loop can stop before a reply to the close command is delivered.
            glib.idle_add(deliver)

        window.evaluate_js = send_gtk_js
    bridge.bind_window(window)
    logger.info("window_bound")

    def startup():
        if os.name == "nt":
            bridge._start_tray()
        else:
            from webview.platforms.gtk import glib

            from .platforms.linux_window import track_press

            glib.idle_add(track_press, window.uid)
            glib.idle_add(bridge._start_linux_tray)
        threading.Thread(target=bridge._release_background, daemon=True).start()
        threading.Thread(target=bridge._background, daemon=True).start()

    threading.Thread(target=bridge._watch_startup, daemon=True).start()
    logger.info("webview_start")
    webview.start(
        startup,
        icon=None if os.name == "nt" else str(resource_path("assets/icon.png")),
        gui="edgechromium" if os.name == "nt" else "gtk",
        private_mode=False,
        storage_path=str(Path(os.environ.get("APPDATA", Path.home())) / "SDO-Reborn"),
    )
    logger.info("webview_stopped")


if __name__ == "__main__":
    main()
