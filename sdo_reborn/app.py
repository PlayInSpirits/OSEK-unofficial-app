"""Desktop shell for the local student interface."""

from __future__ import annotations

import hashlib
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
from contextlib import contextmanager
from pathlib import Path

import webview
from keyring.errors import PasswordDeleteError
from PIL import Image

from .client import SDOClient, SDOError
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
)

logger = logging.getLogger("osek")
UI_EVENTS = {
    "startup": {"bridge_ready", "settings_ready", "bootstrap_ready", "frame_ready"},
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
DEFAULT_APPEARANCE = "graphite"
APPEARANCES = {DEFAULT_APPEARANCE, "night", "cobalt", "cream", "pine", "plum"}


def resource_path(name: str) -> Path:
    if getattr(sys, "frozen", None) == "windows_exe":
        return Path(sys.executable).parent / name
    root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return root / name


def icon_image() -> Image.Image:
    return Image.open(resource_path("assets/icon.png")).convert("RGBA")


class SessionLock:
    """Keep the HTTP session serialized and let foreground work pass queued reads."""

    def __init__(self):
        self.condition = threading.Condition()
        self.owner = None
        self.depth = 0
        self.urgent = 0

    @contextmanager
    def hold(self, priority=False):
        ident = threading.get_ident()
        with self.condition:
            if self.owner != ident:
                self.urgent += int(priority)
                try:
                    self.condition.wait_for(
                        lambda: self.owner is None and (priority or self.urgent == 0)
                    )
                    self.owner = ident
                finally:
                    self.urgent -= int(priority)
            self.depth += 1
        try:
            yield
        finally:
            with self.condition:
                self.depth -= 1
                if not self.depth:
                    self.owner = None
                    self.condition.notify_all()

class Bridge:
    PUBLIC_METHODS = (
        "quiz_pages", "study_ai", "study_pdf_topics", "study_assignment_doc", "lesson_pdf_page", "study_summary_page", "save_study_summary_pdf",
        "study_ai_settings", "save_study_ai_settings", "manage_study_ai_keys",
        "bootstrap", "resume", "login", "refresh", "dashboard_panel", "load_home_cache", "save_home_cache", "topics", "course_filter", "curriculum", "start_program", "sign_student_card",
        "programs", "student_section", "course_image", "pdf_page", "log_event",
        "get_log_path", "conversations", "conversation_messages", "send_message",
        "search_people", "send_to_user", "mark_conversation_read", "mark_notification_read",
        "recordings", "activity_pick", "activity_submit", "app_version", "check_for_update",
        "logout", "settings", "set_autostart", "set_notification_sounds", "course_progress",
        "window_command", "refresh_update", "install_update",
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
        self._home_cache_lock = threading.Lock()
        self._tray = None
        self._quitting = False
        self._maximized = False
        self._stop = threading.Event()
        self._frame_ready = threading.Event()
        self._installed_version = resource_path("web/version.txt").read_text(encoding="ascii").strip()
        self._release_status = {"ok": False}
        self._release_check_lock = threading.Lock()
        self._documents = {}
        self._document_check_lock = threading.Lock()
        self._document_progress = {"completed": 0, "total": 0}

    def bind_window(self, window):
        self.window = window
        window.events.shown += lambda: logger.info("window_shown")
        window.events.loaded += lambda: logger.info("window_loaded")
        window.events.loaded += confirm_update_started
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

    def load_home_cache(self):
        with self._home_cache_lock:
            username = self.client.username
            if not username:
                return {}
            try:
                path = self._home_cache_path(username)
                if path.stat().st_size <= 8_000_000:
                    data = json.loads(path.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        return data
            except (OSError, ValueError):
                pass
            return {}

    def save_home_cache(self, username, data):
        with self._home_cache_lock:
            if not self.client.username or username != self.client.username or not isinstance(data, dict):
                return
            keys = ("programs", "plans", "progress", "days", "panels", "profile", "dashboard")
            snapshot = {key: data[key] for key in keys if key in data}
            panels = snapshot.get("panels")
            if isinstance(panels, dict):
                snapshot["panels"] = {key: panels[key] for key in ("calendar", "deadlines") if key in panels}
            text = json.dumps(snapshot, ensure_ascii=False)
            if len(text.encode("utf-8")) > 8_000_000:
                return
            path = self._home_cache_path(username)
            temp = None
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(dir=path.parent, encoding="utf-8", mode="w", delete=False) as handle:
                    temp = Path(handle.name)
                    handle.write(text)
                temp.replace(path)
            except OSError:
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
        self.window.evaluate_js("window.setWindowMaximized(true)")

    def _window_restored(self):
        self._maximized = False
        self.window.evaluate_js("window.setWindowMaximized(false)")

    def check_for_update(self):
        status = self._release_status
        result = {key: status[key] for key in ("version", "ready", "working", "error") if key in status}
        if not result.get("working") and not result.get("error") and (failure := update_error()):
            result["error"] = failure
        return result

    def refresh_update(self, background=False):
        if not self._release_check_lock.acquire(blocking=False):
            return self.check_for_update()
        try:
            if background and self._release_status.get("ready"):
                return self.check_for_update()
            self._release_status = {"working": True}
            logger.info("update_check_start background=%d", bool(background))
            result = check_release(self._installed_version)
            if result.get("version"):
                self._release_status = {"working": True, "version": result["version"]}
                logger.info("update_download_start")
                result = download_release(result)
            logger.info("update_check_done ready=%d error=%d", bool(result.get("ready")), bool(result.get("error")))
            self._release_status = result
            return self.check_for_update()
        finally:
            self._release_check_lock.release()

    def install_update(self):
        with self._release_check_lock:
            release = self._release_status
            if not release.get("ready"):
                return {"ok": False, "error": "Сначала скачайте обновление."}
            logger.info("update_install_start")
            result = install_release(release)
            logger.info("update_install_requested ok=%d", bool(result.get("ok")))
            if result["ok"]:
                self._release_status = {"working": True}
                self._quit()
            else:
                self._release_status = {**release, "error": result["error"]}
            return result

    def _release_background(self):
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
            with self._lock.hold():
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
            with self._lock.hold():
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
            with self._lock.hold():
                self.cached_data = self.client.dashboard()
                logger.info("data_refresh_success")
                return {"ok": True, "data": self.cached_data}
        except SDOError as error:
            logger.warning("data_refresh_failed type=SDOError")
            return {"ok": False, "error": str(error)}

    def dashboard_panel(self, panel):
        with self._lock.hold():
            return self._section_operation("dashboard_panel", self.client.dashboard_panel, panel)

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
        return self._section_operation("course", self.student_sections.course, course_url, priority=True)

    def course_progress(self, course_url: str, refresh=False):
        return self._section_operation("course_progress", self.student_sections.course_progress, course_url, refresh)

    def start_program(self, program):
        try:
            with self._lock.hold():
                self.student_sections.start_program(program)
            return {"ok": True}
        except SDOError as error:
            return {"ok": False, "error": str(error)}

    def sign_student_card(self, program):
        with self._lock.hold(priority=True):
            return self._section_operation("sign_student_card", self.student_sections.sign_student_card,
                                           program, priority=True)

    def curriculum(self, program=""):
        try:
            with self._lock.hold():
                programs = self.student_sections.programs()
                if not programs:
                    raise SDOError("СДО не показала учебные программы")
                if not program:
                    program = next((item["id"] for item in programs if item["active"]), programs[0]["id"])
                if not any(item["id"] == program for item in programs):
                    raise SDOError("Учебная программа не найдена в текущей учётной записи")
                items = self.student_sections.curriculum(program)
                logger.info("curriculum_loaded count=%d", len(items))
                return {"ok": True, "items": items}
        except SDOError as error:
            logger.warning("curriculum_failed type=SDOError")
            return {"ok": False, "error": str(error)}

    def programs(self):
        return self._section_operation("programs", self.student_sections.programs)

    def student_section(self, section, program="", material_url="", foreground=False):
        section_name = section if section in {
            "documents", "schedule", "grades", "official", "webinars", "news",
            "profile", "material", "event", "calendar_day", "recording", "teacher",
        } else "unknown"
        return self._section_operation(
            section_name, self.student_sections.read, section, program, material_url, section == "material",
            priority=foreground is True and section == "material",
        )

    def course_image(self, url):
        return self._section_operation("image", self.files.image, url)

    def set_meeting_subscription(self, identity, subscribed):
        return self._section_operation("meeting_subscription", self.student_sections.set_meeting_subscription, identity, subscribed)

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
            {"id": identity, "name": profile["name"], "mode": profile["mode"]}
            for identity, profile in state["profiles"].items() if profile.get("mode") == "gemini"
        ]}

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

    def quiz_pages(self, token):
        return self._section_operation("quiz_pages", self.student_sections.quiz_pages, token, priority=True)

    def study_ai(self, scope, payload, cached_only=False):
        kind = "quiz" if isinstance(payload, dict) and "questions" in payload else "question"
        return self._study_ai.run(self.client.username, kind, scope, payload, self._study_config(), cached_only)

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
                with self._lock.hold(False):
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

        return self._section_operation("lesson_pdf", page, priority=True)

    # Черновик Word: загрузка PDF, запрос Gemini и проверка данных перед записью.
    def study_assignment_doc(self, course, number, title, source_title, url, instructions, profile=None, output="docx"):
        from .platforms.assignment_doc import document, filename, needs_tables
        from .study_ai import AIError

        username = self.client.username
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
                    or (not essay and not re.fullmatch(r"[0-9]+(?:\.[0-9]+)+", number))
                    or len(instructions) > 16000 or any(len(value) > 1500 for value in values[:-1])):
                raise AIError("Укажите дисциплину, номер темы, учебный материал и задания.")
            fields = ("name", "group", "specialty")
            cache = content_cache.entry(username, "profile", "assignment")
            with self._lock.hold(priority=True):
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
                pdf = None if essay else self.student_sections.lesson_pdf(url)
            # ФИО и группа нужны только для локального титула.
            context = {"discipline": course, "topic": f"{number}. {title}", "specialty": student["specialty"],
                       "assignment": instructions}
            if essay:
                context = {"topic": title, "assignment": instructions}
            tasks = self._study_ai.assignment(config["key"], context, pdf)
            numbered = set(re.findall(r"(?im)(?:^|\n)\s*задание\s+(\d+)", instructions))
            wants_tables = needs_tables(instructions)
            valid_tasks = isinstance(tasks, list) and 1 <= len(tasks) <= 30 and (
                not numbered or len(tasks) == len(numbered))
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
            from .summary_pdf import assignment_pdf
            render = assignment_pdf if output == "pdf" else document
            draft = render(course, number, title, student["name"], student["group"], student["specialty"], tasks, source_title)
            pages = None
            if output == "pdf":
                import pypdfium2
                with pypdfium2.PdfDocument(draft) as generated:
                    pages = len(generated)
            suggestion = filename(course, number, **student, assignment=title if essay else "")
            if self.client.username != username:
                raise AIError("Учётная запись изменилась.")
            selected = self.window.create_file_dialog(webview.FileDialog.SAVE, save_filename=str(Path(suggestion).with_suffix("." + output)),
                                                       file_types=("PDF (*.pdf)" if output == "pdf" else "Word (*.docx)",))
            if not selected:
                return {"ok": True, "saved": False}
            path = Path(selected if isinstance(selected, str) else selected[0])
            if path.suffix.lower() != "." + output:
                path = path.with_suffix("." + output)
            path.write_bytes(draft)
            try:
                if os.name == "nt":
                    os.startfile(path)
                else:
                    subprocess.Popen(["xdg-open", str(path.resolve())], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError:
                return {"ok": True, "saved": True, "pages": pages, "opened": False}
            return {"ok": True, "saved": True, "pages": pages, "opened": True}
        except (AIError, SDOError) as error:
            return {"ok": False, "error": str(error)}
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
            with self._lock.hold(False):
                return {"ok": True, "data": render_pdf_page(pdf, index)}
        except Exception as error:
            logger.exception("study_summary_render_failed type=%s", type(error).__name__)
            return {"ok": False, "error": "Не удалось открыть страницу конспекта."}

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
        return self._section_operation("pdf", self.files.pdf_page, url, index)

    def recordings(self, page, title):
        return self._section_operation("recordings", self.student_sections.recordings, page, title)

    def activity_pick(self, token):
        try:
            section = self.student_sections
            limit = section.validate_activity_attachments(token)
            result = self.window.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=limit != 1)
            if not result:
                return {"ok": True, "names": None}
            with self._lock.hold():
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

    def activity_submit(self, token, button, values, include_files):
        with self._lock.hold(priority=True):
            selected = self._activity_files.pop(token, ())
            return self._section_operation(
                "activity_submit", self.student_sections.submit_activity, token, button, values,
                selected if include_files else (),
            )

    def _section_operation(self, name, operation, *arguments, priority=False):
        started = time.monotonic()
        logger.info("section_start section=%s", name)
        try:
            with self._lock.hold(priority):
                waited = time.monotonic() - started
                if waited >= .25:
                    logger.info("section_wait section=%s ms=%d", name, waited * 1000)
                if not self.client.username:
                    raise SDOError("Сначала войдите в СДО")
                data = operation(*arguments)
            logger.info("section_loaded section=%s ms=%d", name, (time.monotonic() - started) * 1000)
            return {"ok": True, "data": data}
        except SDOError as error:
            logger.warning("section_failed section=%s ms=%d", name, (time.monotonic() - started) * 1000, exc_info=True)
            return {"ok": False, "error": str(error)}
        except Exception as error:
            logger.exception("section_failed section=%s type=%s", name, type(error).__name__)
            return {"ok": False, "error": "Не удалось прочитать ответ СДО"}

    def log_event(self, kind: str, detail: str = ""):
        # Never pass free-form JS errors, course IDs or conversation IDs to the log.
        if not isinstance(kind, str) or not isinstance(detail, str):
            return {"ok": False}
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

    def conversations(self):
        try:
            with self._lock.hold():
                rows = self.client.conversations()
            logger.info("messages_list_loaded count=%d", len(rows))
            return {"ok": True, "items": rows}
        except Exception as error:
            logger.exception("messages_list_failed type=%s", type(error).__name__)
            return {"ok": False, "error": str(error) if isinstance(error, SDOError) else "Не удалось загрузить сообщения"}

    def search_people(self, query):
        return self._section_operation("people_search", self.client.search_people, query)

    def send_to_user(self, user_id, body):
        return self._section_operation("direct_message", self.client.send_to_user, user_id, body)

    def mark_conversation_read(self, conversation_id):
        return self._section_operation("conversation_read", self.client.mark_conversation_read, conversation_id)

    def mark_notification_read(self, notification_id):
        return self._section_operation("notification_read", self.client.mark_notification_read, notification_id)

    def conversation_messages(self, conversation_id: int):
        try:
            with self._lock.hold():
                rows = self.client.conversation_messages(conversation_id)
            logger.info("messages_thread_loaded count=%d", len(rows))
            return {"ok": True, "items": rows}
        except Exception as error:
            logger.exception("messages_thread_failed type=%s", type(error).__name__)
            return {"ok": False, "error": str(error) if isinstance(error, SDOError) else "Не удалось загрузить переписку"}

    def send_message(self, conversation_id: int, text: str):
        try:
            with self._lock.hold():
                self.client.send_message(conversation_id, text)
            logger.info("message_sent")
            return {"ok": True}
        except Exception as error:
            logger.exception("message_send_failed type=%s", type(error).__name__)
            return {"ok": False, "error": str(error) if isinstance(error, SDOError) else "Не удалось отправить сообщение"}

    def logout(self):
        logger.info("auth_logout")
        username = credential_store.get_password(SERVICE, "__last_user__")
        if username:
            try:
                credential_store.delete_password(SERVICE, username)
                credential_store.delete_password(SERVICE, "__last_user__")
            except PasswordDeleteError:
                logger.info("auth_logout_saved_entry_absent")
        with self._lock.hold(priority=True), self._home_cache_lock:
            cache_owner = self.client.username or username
            self.client.close()
            self.client = SDOClient()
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
        try:
            theme = APPEARANCE_FILE.read_text(encoding="ascii").strip()
        except (OSError, UnicodeError):
            theme = DEFAULT_APPEARANCE
        return {"nativeDrag": os.name != "nt", "autostart": self._autostart_enabled(), "sounds": ENABLED_SOUNDS.is_file(),
                "theme": theme if theme in APPEARANCES else DEFAULT_APPEARANCE}

    def set_appearance(self, theme):
        if not isinstance(theme, str) or theme not in APPEARANCES:
            return {"ok": False}
        try:
            with self._lock.hold():
                temp = APPEARANCE_FILE.with_suffix(".tmp")
                temp.write_text(theme, encoding="ascii")
                temp.replace(APPEARANCE_FILE)
            return {"ok": True}
        except OSError:
            return {"ok": False}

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
        if not self._quitting and account == (self.client, self.client.username):
            payload = json.dumps([account[1], kind, data])
            self.window.evaluate_js(f"window.refreshInbox?.(...{payload})")

    def _background(self):
        previous_notifications = None
        previous_unread = None
        previous_account = None
        while not self._stop.wait(120):
            account = None
            try:
                with self._lock.hold():
                    if not self.client.username:
                        previous_account = None
                        continue
                    account = (self.client, self.client.username)
                    if account != previous_account:
                        previous_notifications = previous_unread = None
                        previous_account = account
                    items = self.client.notification_snapshot(self.client._get("/my/"))
                current = {item.get("id") or (item.get("title"), item.get("time"))
                           for item in items["items"] if not item.get("read")}
                if previous_notifications is not None and current - previous_notifications:
                    self._notify("Есть новые уведомления в СДО", "notification")
                previous_notifications = current
                self._publish_inbox(account, "notifications", items)
            except Exception as error:
                logger.exception("notification_poll_failed type=%s", type(error).__name__)
                if account is None:
                    continue
            try:
                with self._lock.hold():
                    if account != (self.client, self.client.username):
                        continue
                    conversations = self.client.conversations()
                current_unread = {row["id"]: int(row.get("unread") or 0) for row in conversations}
                if previous_unread is not None and any(
                    count > previous_unread.get(key, 0) for key, count in current_unread.items()
                ):
                    self._notify("Есть новые сообщения в СДО", "message")
                previous_unread = current_unread
                self._publish_inbox(account, "messages", conversations)
            except Exception as error:
                logger.exception("message_poll_failed type=%s", type(error).__name__)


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
