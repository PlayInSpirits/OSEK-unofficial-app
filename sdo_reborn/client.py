"""Strictly scoped browser-session client for the college Moodle site."""

from __future__ import annotations

import json
import re
import subprocess
import time
from dataclasses import asdict, dataclass
from urllib.parse import parse_qs, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from .diagnostic_log import logger
from .platforms import native

BASE = "https://sdo.i-spo.ru"
HOST = "sdo.i-spo.ru"
USER_AGENT = "OSEK-Linux (unofficial student desktop client)"

# Moodle dispatches these data reads as POST; never infer read-only from arbitrary
# method names. Mutations/uploads and their redirects keep original semantics.
_BACKGROUND_AJAX_READS = frozenset({
    "core_calendar_get_action_events_by_timesort", "core_calendar_get_calendar_event_by_id",
    "message_popup_get_popup_notifications", "message_popup_get_unread_popup_notification_count",
    "core_message_get_conversations", "core_message_get_self_conversation",
})


class SDOError(Exception):
    """A deliberately non-sensitive error displayed to the user."""


class CourseAccessRevoked(SDOError):
    """The refreshed, fully verified portal scope no longer offers the exact link."""


class SDONotFound(SDOError):
    """The requested page was not found (may follow a successful POST redirect)."""


class _AuthenticationRequired(SDOError):
    """An HTTP authentication response that a safe read may retry once."""


@dataclass
class Course:
    id: int
    title: str
    url: str


@dataclass
class Event:
    title: str
    when: str
    description: str
    url: str
    kind: str
    id: str = ""


def safe_url(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SDOError("Некорректная ссылка")
    value = value.strip()
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise SDOError("Некорректная ссылка")
    try:
        url = urljoin(BASE + "/", value)
        parsed = urlparse(url)
        allowed = (parsed.scheme == "https" and parsed.hostname == HOST
                   and parsed.port is None and parsed.username is None and parsed.password is None
                   and parsed.netloc.casefold() == HOST)
    except ValueError:
        raise SDOError("Некорректная ссылка") from None
    if not allowed:
        raise SDOError("Ссылка ведёт за пределы СДО")
    return url


def student_card_notice(soup, program):
    for modal in soup.select('.modal[data-open="1"]'):
        button = modal.select_one('[okevent="local_edu/signmodal-signmodalESB"]')
        title = modal.select_one('.modal-title')
        body = modal.select_one('.modal-body')
        if button is not None and not button.has_attr('disabled') and title and body:
            return {"program": program, "title": title.get_text(" ", strip=True),
                    "message": body.get_text(" ", strip=True)}
    return None


class SDOClient:
    def __init__(self):
        self.before_background_read = None
        self.pace_background_read = None
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT})
        self.username: str | None = None
        self._password: str | None = None
        self._last_request = 0.0
        self.dashboard_html = ""
        self._program_starts = {}
        self._plan_identity = None  # short-lived and scoped to this authenticated client only

    def close(self):
        self._plan_identity = None
        self.dashboard_html = ""
        self._password = None
        self.session.close()

    def _request(self, method: str, path: str, *, data=None, json=None, stream=False, headers=None,
                 readonly_ajax=False) -> requests.Response:
        url = safe_url(path)
        from .plan_periods import period_route
        period_scope = period_route(url, BASE+"/") if method.upper()=="GET" and "periodid=" in url else None
        # Only independent reads may yield. Login mutates cookies, uploads and
        # every redirect from a POST are one atomic operation and never retried here.
        path_only = urlparse(url).path
        # A decorative course/avatar asset is also a bounded, discardable GET.
        # Other streamed transfers (uploads, rendered documents) are unchanged.
        independent_get = method == "GET" and (not stream or path_only.startswith(("/theme/", "/pluginfile.php/"))) and path_only != "/login/index.php"
        policy = getattr(self, "before_background_read", None) if independent_get or readonly_ajax else None
        for hop in range(6):
            hop_policy = policy if independent_get or hop == 0 else None
            if hop_policy:
                hop_policy()
            area = next((name for name in ("login", "course", "mod/quiz", "mod/assign", "mod/gbooks",
                                            "pluginfile.php", "repository", "calendar", "message", "lib/ajax")
                         if urlparse(url).path.startswith("/" + name)), "other")
            elapsed = time.monotonic() - self._last_request
            if elapsed < 0.5:
                pace = getattr(self, "pace_background_read", None) if hop_policy else None
                (pace or time.sleep)(0.5 - elapsed)
            try:
                started = time.monotonic()
                timeout = hop_policy() if hop_policy else 20
                response = self.session.request(
                    method, url, data=data, json=json, timeout=timeout, allow_redirects=False,
                    stream=stream, headers=headers,
                )
            except requests.RequestException as error:
                logger.warning("sdo_request_failed method=%s area=%s hop=%d ms=%d type=%s",
                               method, area, hop, (time.monotonic() - started) * 1000, type(error).__name__)
                raise SDOError("Не удалось связаться с СДО") from None
            logger.info(
                "sdo_response method=%s area=%s hop=%d status=%d ms=%d",
                method, area, hop, response.status_code, (time.monotonic() - started) * 1000,
            )
            if (method.upper() == "GET" and urlparse(url).path == "/course/view.php"
                    and not stream and response.status_code == 200 and not response.is_redirect):
                self._last_request = started
            else:
                self._last_request = time.monotonic()
            if response.is_redirect:
                location = response.headers.get("Location", "")
                response.close()
                url = safe_url(urljoin(url, location))
                if period_scope:
                    if urlparse(url).path == "/login/index.php":
                        raise _AuthenticationRequired("Сессия СДО истекла")
                    next_scope = period_route(url, BASE+"/")
                    if not next_scope or next_scope[1][:3] != period_scope[1][:3] or (
                            period_scope[1][3] and next_scope[1][3] != period_scope[1][3]):
                        raise SDOError("СДО перенаправила чтение за пределы выбранного периода")
                if response.status_code in (301, 302, 303) and method.upper() == "POST":
                    method, data, json = "GET", None, None
                    headers = None
                elif method.upper() == "POST":
                    raise SDOError("СДО перенаправила отправку формы без подтверждения")
                continue
            if response.status_code >= 400:
                response.close()
                error = _AuthenticationRequired if response.status_code in (401, 403) else (SDONotFound if response.status_code == 404 else SDOError)
                raise error(f"СДО вернула ошибку HTTP {response.status_code}")
            return response
        raise SDOError("Слишком много перенаправлений СДО")

    @staticmethod
    def _logged_in(html: str) -> bool:
        return "logout.php" in html

    @classmethod
    def _is_authenticated_response(cls, response) -> bool:
        if urlparse(response.url).path == "/login/index.php":
            return False
        content_type = getattr(response, "headers", {}).get("Content-Type", "").split(";", 1)[0].strip().lower()
        if content_type and content_type not in {"text/html", "application/xhtml+xml"}:
            return True
        return cls._logged_in(response.text)

    def login(self, username: str, password: str):
        username = username.strip()
        if not username or not password:
            raise SDOError("Введите логин и пароль")
        self._plan_identity = None
        self.dashboard_html = ""
        self.session.cookies.clear()
        page = self._request("GET", "/login/index.php").text
        token = _parse_native("parse-login-token", page)
        fields = {"username": username, "password": password}
        if token is not None:
            fields["logintoken"] = token
        response = self._request("POST", "/login/index.php", data=fields)
        fields.clear()
        if not self._logged_in(response.text):
            raise SDOError("Вход не удался. Проверьте логин и пароль на сайте")
        self.username = username
        self._password = password

    def _get(self, path: str) -> str:
        return self._authenticated_response(path).text

    def _authenticated_response(self, path: str, *, headers=None) -> requests.Response:
        try:
            response = self._request("GET", path, headers=headers)
        except _AuthenticationRequired:
            if not self.username or not self._password:
                raise
        else:
            if self._is_authenticated_response(response):
                return response
            response.close()
            if not self.username or not self._password:
                raise SDOError("Нужно войти в СДО")
        self.login(self.username, self._password)
        response = self._request("GET", path, headers=headers)
        if not self._is_authenticated_response(response):
            response.close()
            raise SDOError("Сессия СДО истекла")
        return response

    def dashboard(self) -> dict:
        html = self._get("/my/")
        self.dashboard_html = html
        from .plan_periods import own_ids
        self._plan_identity = (self.username, time.monotonic(), own_ids(BeautifulSoup(html, "html.parser")))
        return {
            "courses": [asdict(item) for item in parse_courses(html)],
            "events": [], "deadlines": [], "notifications": [],
            "unread_notifications": 0, "profile": self.profile(html),
        }

    def dashboard_panel(self, panel):
        if panel == "calendar":
            return {"events": [asdict(item) for item in parse_events(self._get("/calendar/view.php?view=upcoming"))]}
        html = self.dashboard_html
        if not html:
            raise SDOError("Сначала загрузите главную страницу")
        if panel == "deadlines":
            return {"deadlines": self.deadlines(html)}
        if panel == "notifications":
            notifications = self.notification_snapshot(html)
            return {"notifications": notifications["items"], "unread_notifications": notifications["unread"]}
        raise SDOError("Неизвестный блок главной страницы")

    @staticmethod
    def profile(html: str) -> dict:
        return _parse_native("parse-profile", html)

    def _message_context(self):
        html = self._get("/message/index.php")
        soup = BeautifulSoup(html, "html.parser")
        link = soup.select_one('.usermenu a[href*="profile.php"]')
        match = re.search(r"[?&]id=(\d+)", link.get("href", "")) if link else None
        if not match:
            raise SDOError("Не удалось определить учётную запись для сообщений")
        return html, int(match.group(1))

    def conversations(self) -> list[dict]:
        html, user_id = self._message_context()
        data = self._ajax(html, "core_message_get_conversations", {"userid": user_id, "limitfrom": 0, "limitnum": 50})
        own = self._ajax(html, "core_message_get_self_conversation", {"userid": user_id})
        if not isinstance(data, dict):
            raise SDOError("Не удалось загрузить сообщения")
        rows = data.get("conversations", [])
        if isinstance(own, dict) and own.get("id") and not any(row.get("id") == own["id"] for row in rows):
            rows.insert(0, own)
        items = []
        for row in rows:
            if not isinstance(row, dict) or not row.get("id"):
                continue
            other_id = None
            avatar = _safe_avatar(row.get("imageurl"))
            if row.get("type") == 1 and isinstance(row.get("members"), list):
                for member in row["members"]:
                    if isinstance(member, dict):
                        mid = member.get("id")
                        if type(mid) is int and mid > 0 and mid != user_id:
                            other_id = mid
                            if not avatar:
                                avatar = _safe_avatar(member.get("profileimageurl") or member.get("profileimageurlsmall"))
                            break
            item = {"id": row.get("id"), "name": row.get("name") or "Сообщения себе", "unread": row.get("unreadcount", 0)}
            if other_id is not None:
                item["userId"] = other_id
            if avatar:
                item["avatar"] = avatar
            items.append(item)
        return items

    def conversation_messages(self, conversation_id: int) -> list[dict]:
        html, user_id = self._message_context()
        data = self._ajax(html, "core_message_get_conversation_messages", {"currentuserid": user_id, "convid": int(conversation_id), "limitfrom": 0, "limitnum": 100})
        if not isinstance(data, dict):
            raise SDOError("Не удалось загрузить переписку")
        result = []
        for row in data.get("messages", []):
            if isinstance(row, dict):
                result.append({"text": BeautifulSoup(str(row.get("text", "")), "html.parser").get_text(" ", strip=True), "mine": row.get("useridfrom") == user_id, "time": row.get("timecreated", 0)})
        return result

    def mark_conversation_read(self, conversation_id: int):
        html, user_id = self._message_context()
        result = self._ajax(html, "core_message_mark_all_conversation_messages_as_read", {
            "userid": user_id, "conversationid": int(conversation_id),
        }, allow_empty=True)
        if result is None:
            raise SDOError("СДО не подтвердила отметку о прочтении переписки")

    def search_people(self, term: str) -> list[dict]:
        if not isinstance(term, str) or not 2 <= len(term.strip()) <= 120:
            raise SDOError("Введите от 2 до 120 символов для поиска")
        html, user_id = self._message_context()
        data = self._ajax(html, "core_message_message_search_users", {
            "userid": user_id, "search": term.strip(), "limitfrom": 0, "limitnum": 20,
        })
        if not isinstance(data, dict):
            raise SDOError("СДО не ответила на поиск собеседников")
        rows = []
        for group in ("contacts", "noncontacts"):
            for person in data.get(group, []):
                conversations = person.get("conversations") or []
                direct = next(
                    (item["id"] for item in conversations if item.get("type") == 1 and item.get("id")),
                    None,
                )
                rows.append({
                    "userId": person["id"], "id": direct, "name": person["fullname"],
                    "canMessage": bool(person.get("canmessage")), "isContact": group == "contacts",
                    "avatar": _safe_avatar(person.get("profileimageurl") or person.get("profileimageurlsmall")),
                })
        return rows

    def send_to_user(self, user_id: int, text: str):
        if not isinstance(text, str) or not text.strip() or len(text) > 10000:
            raise SDOError("Введите сообщение длиной до 10 000 символов")
        html, _ = self._message_context()
        data = self._ajax(html, "core_message_send_instant_messages", {
            "messages": [{"touserid": int(user_id), "text": text.strip(), "textformat": 0}],
        })
        if not isinstance(data, list) or not data or int(data[0].get("msgid") or 0) <= 0:
            raise SDOError("СДО не подтвердила доставку первого сообщения")

    def send_message(self, conversation_id: int, text: str):
        if not isinstance(text, str) or not text.strip() or len(text) > 10000:
            raise SDOError("Введите сообщение длиной до 10 000 символов")
        html, _ = self._message_context()
        data = self._ajax(html, "core_message_send_messages_to_conversation", {"conversationid": int(conversation_id), "messages": [{"text": text.strip(), "textformat": 0}]})
        if not isinstance(data, list) or not data:
            raise SDOError("СДО не подтвердила отправку сообщения")

    def _plan_viewer(self, soup, pid):
        from .plan_periods import own_ids, period_route
        if not self.username:
            return ""
        found = own_ids(soup)
        snapshot = self._plan_identity
        fresh = snapshot and snapshot[0] == self.username and time.monotonic()-snapshot[1] < 600
        if fresh:
            found |= snapshot[2]
        if not found and not fresh and any(
                (route:=period_route(a["href"], BASE+"/")) and route[1][0]==pid
                for a in soup.select("a[href*='periodid='][href*='viewuser=']")):
            # One ordinary authenticated dashboard read if the plan has no account chrome.
            # Its own profile/notification marker, not a candidate viewuser, establishes identity.
            try:
                found = own_ids(BeautifulSoup(self._get("/my/"), "html.parser"))
            except SDOError:
                return ""
            self._plan_identity = (self.username, time.monotonic(), found)
        return next(iter(found)) if len(found)==1 else "!" if found else ""

    def curriculum(self, pid: str, *, only_context=None, only_semester="") -> list[dict]:
        if not pid.isdecimal():
            raise SDOError("Некорректная учебная программа")
        soup = BeautifulSoup(self._get(f"/?pid={pid}"), "html.parser")
        result = []
        notice = student_card_notice(soup, pid)
        if notice:
            result.append({"title": notice["title"], "student_card": notice})
        if only_context is None and not only_semester:
            self._program_starts.pop(pid, None)
        for link in soup.select("a[href]"):
            if link.get_text(" ", strip=True).casefold() == "начать обучение":
                url = safe_url(link["href"])
                if only_context is None and not only_semester:
                    self._program_starts[pid] = url
                return result + [{"title": "Начать обучение", "url": "", "start_program": pid}]
        from .curriculum import parse_plan
        parsed = parse_plan(self, soup, pid, safe_url(f"/?pid={pid}"), viewer=self._plan_viewer(soup, pid),
                            only_context=only_context, only_semester=only_semester)
        parsed[:0] = result
        return parsed

    def sign_student_card(self, pid):
        if not isinstance(pid, str) or not pid.isdecimal():
            raise SDOError("Некорректная учебная программа")
        path = f"/?pid={pid}"
        soup = BeautifulSoup(self._get(path), "html.parser")
        if student_card_notice(soup, pid) is None:
            return
        # Match the site's signmodalESB action; never send it during page reads.
        response = self._request("POST", "/local/edu/signmodal/signajax.php",
                                 data={"action": "save_sign_esb_user"})
        response.close()
        soup = BeautifulSoup(self._get(path), "html.parser")
        if student_card_notice(soup, pid) is not None:
            raise SDOError("СДО пока не подтвердила подпись. Обновите учебный план перед повтором.")

    def start_program(self, pid):
        # Refresh the page so an expired link or session token is never replayed.
        self.curriculum(pid)
        url = self._program_starts.pop(pid, None)
        if url is None:
            raise SDOError("СДО больше не предлагает начать обучение. Обновите учебный план.")
        self._get(url)

    def _ajax(self, page_html: str, method: str, args: dict, *, allow_empty=False):
        match = re.search(r'''["']?sesskey["']?\s*[:=]\s*["']?([a-zA-Z0-9]+)''', page_html)
        if not match:
            return None
        payload = [{"index": 0, "methodname": method, "args": args}]
        try:
            response = self._request(
                "POST", f"/lib/ajax/service.php?sesskey={match.group(1)}&info={method}", json=payload,
                **({"readonly_ajax": True} if method in _BACKGROUND_AJAX_READS else {}),
            )
            result = response.json()
            if isinstance(result, list) and result and not result[0].get("error") and "data" in result[0]:
                data = result[0]["data"]
                return True if allow_empty and data is None else data
        except (SDOError, ValueError, KeyError, TypeError):
            return None
        return None

    def deadlines(self, my_html: str) -> list[dict]:
        data = self._ajax(
            my_html, "core_calendar_get_action_events_by_timesort",
            {"timesortfrom": int(time.time()), "timesortto": int(time.time()) + 90 * 86400, "limitnum": 30},
        )
        return _parse_native("parse-deadlines", json.dumps(data))

    def _notification_context(self):
        page = self._get("/message/output/popup/notifications.php")
        soup = BeautifulSoup(page, "html.parser")
        area = soup.select_one('[data-region="notification-area"][data-user-id]')
        if not area or not area["data-user-id"].isdecimal():
            raise SDOError("СДО не показала учётную запись для уведомлений")
        return page, int(area["data-user-id"])

    def notification_snapshot(self, my_html: str) -> dict:
        soup = BeautifulSoup(my_html, "html.parser")
        area = soup.select_one('[data-region="notification-area"][data-user-id]')
        uid = area.get("data-user-id", "") if area else ""
        user_id = int(uid) if uid.isdecimal() else self._notification_context()[1]
        data = self._ajax(my_html, "message_popup_get_popup_notifications", {"useridto": user_id, "limit": 20, "offset": 0})
        if not isinstance(data, dict) or not isinstance(data.get("unreadcount"), int):
            raise SDOError("СДО не вернула состояние уведомлений")
        return _parse_native("parse-notifications", json.dumps(data))

    def notifications(self, my_html: str) -> list[dict]:
        return self.notification_snapshot(my_html)["items"]

    def mark_notification_read(self, notification_id: int) -> dict:
        page, user_id = self._notification_context()
        result = self._ajax(page, "core_message_mark_notification_read", {"notificationid": int(notification_id)})
        if not isinstance(result, dict) or result.get("notificationid") != int(notification_id):
            raise SDOError("СДО не подтвердила прочтение уведомления")
        unread = self._ajax(page, "message_popup_get_unread_popup_notification_count", {"useridto": user_id})
        return {"unread": unread if isinstance(unread, int) else None}

    def topics(self, course_url: str, html=None, *, confirm_identity=False) -> list[dict]:
        parsed = urlparse(safe_url(course_url))
        if parsed.path != "/course/view.php" or not parse_qs(parsed.query).get("id"):
            raise SDOError("Некорректная ссылка на курс")
        soup = BeautifulSoup(self._get(course_url) if html is None else html, "html.parser")
        if confirm_identity:
            requested = parse_qs(parsed.query)["id"][0]
            markers = {c[7:] for c in (soup.body.get("class",[]) if soup.body else [])
                       if isinstance(c,str) and re.fullmatch(r"course-[0-9]+",c)}
            canonical = soup.select_one("head link[rel~=canonical][href]")
            if canonical:
                route = urlparse(safe_url(urljoin(course_url, canonical["href"])))
                if route.path != "/course/view.php":
                    raise SDOError("СДО вернула другую страницу вместо предмета")
                markers.update(parse_qs(route.query).get("id",[]))
            if markers and markers != {requested}:
                raise SDOError("СДО вернула страницу другого предмета")
        course = soup.select_one("#region-main .course-content")
        if not course:
            raise SDOError("СДО не вернула список тем этого курса")
        result = []
        seen = set()
        restrictions_selector = ".availabilityinfo, .activity-availability, [data-region='availabilityinfo']"
        restricted = {}
        for activity in course.select(".activity"):
            notice = activity.select_one(restrictions_selector)
            name = activity.select_one(".activityname, .activityinstance, .instancename")
            if not notice or not name or not notice.get_text(strip=True):
                continue
            actual_link = name if name.name == "a" else name.select_one('a[href*="/mod/"]')
            if actual_link and actual_link.get("href"):
                continue
            title_node = name.select_one(".instancename") or name
            title = " ".join(part.strip() for part in title_node.strings
                             if part.strip() and not part.find_parent(class_="accesshide"))
            if not title:
                continue
            module = next((cls[8:] for cls in activity.get("class", []) if cls.startswith("modtype_")), "")
            topics = list(dict.fromkeys(
                link.get_text(" ", strip=True) for link in notice.select("a, strong, b")
                if link.get_text(strip=True)
            ))
            conditions = list(dict.fromkeys(row.get_text(" ", strip=True) for row in notice.select("li") if row.get_text(strip=True)))
            if not conditions:
                conditions = [notice.get_text(" ", strip=True)]
            if title and (module or re.search(r"тест|задание|экзамен|аттестаци", title, re.IGNORECASE)):
                if not module:
                    module = "quiz" if "тест" in title.casefold() else "assign"
                restricted[id(activity)] = {"title": title, "url": "", "kind": module,
                                            "locked": True, "conditions": conditions, "required_topics": topics}
        for link in course.select('.sectionname, .activity, a[href*="/mod/"]'):
            if link.find_parent(class_="activityinline"):
                continue
            if "activity" in link.get("class", []):
                if id(link) in restricted:
                    result.append(restricted[id(link)])
                continue
            if link.find_parent(class_=lambda cls: cls in {"availabilityinfo", "activity-availability"}) or link.find_parent(attrs={"data-region": "availabilityinfo"}):
                continue
            if "sectionname" in link.get("class", []):
                title = link.get_text(" ", strip=True)
                if title:
                    result.append({"title": title, "url": "", "kind": "раздел"})
                continue
            try:
                url = safe_url(link.get("href", "").replace("&amp;", "&"))
            except SDOError:
                continue
            if url in seen:
                continue
            seen.add(url)
            title = " ".join(
                part.strip() for part in link.strings
                if part.strip() and not part.find_parent(class_="accesshide")
            ) or link.get("title") or ""
            if not title:
                parent = link.find_parent(class_="activity")
                title = parent.get_text(" ", strip=True)[:120] if parent else ""
            if title:
                info = link.find_parent(class_="activity")
                status = info.select_one(".automatic-completion-conditions") if info else None
                completion = status.get_text(" ", strip=True) if status else ""
                indicators = re.findall(r"(?:^|\s)(Не удалось выполнить|Выполнено|Надо сделать|Сделать|Done|To do|Failed)\s*:", completion, re.IGNORECASE)
                completed = None if not indicators else all(
                    indicator.casefold() in {"выполнено", "done"} for indicator in indicators
                )
                grade = info.select_one(".activity-grade, [data-region='activity-grade']") if info else None
                desc_node = info.select_one(".activity-description, .description-inner, .availabilityinfo, .activity-availability") if info else None
                desc_text = desc_node.get_text(" ", strip=True) if desc_node else ""
                optional = bool(_OPTIONAL_NOTE_RE.search(desc_text))
                entry = {
                    **({"grade": grade.get_text(" ", strip=True)} if grade else {}),
                    "title": title, "url": url, "kind": urlparse(url).path.split("/")[2],
                    "completion": completion, "completed": completed,
                }
                if optional:
                    entry["optional"] = True
                result.append(entry)
        return result

    def course_progress(self, course_url: str) -> dict:
        return calculate_course_progress(self.topics(course_url))


_OPTIONAL_TITLE_RE = re.compile(
    r"(?:самостоятельн\w*\s+работ|рекоменд(?:уем|ован)\w*|необязательн\w*|по\s+желанию|дополнительн\w*\s+(?:задани|работ|материал))",
    re.IGNORECASE,
)
_OPTIONAL_NOTE_RE = re.compile(
    r"(?:рекоменд(?:уем|ован)\w*\s+(?:для\s+)?выполнен|необязательн\w*|по\s+желанию)",
    re.IGNORECASE,
)
_REQUIRED_ASSESSMENT_RE = re.compile(
    r"(?:итогов\w*\s+тест|аттестаци|экзамен|зач[её]т|практическ\w*\s+заняти|задани[ея]\s*\d|тестов\w*\s+вопрос|контрольн\w*\s+работ)",
    re.IGNORECASE,
)
_REQUIRED_KINDS = {"quiz", "assign", "assignpractice", "assignauto"}


def _norm_topic_title(text: str) -> str:
    return " ".join(str(text or "").split()).casefold()


def calculate_course_progress(items: list[dict]) -> dict:
    """Count completed/total only for required course activities.

    Excludes independent work ("Самостоятельная работа") and items marked as
    recommended/optional unless a restricted activity explicitly lists them in
    `required_topics`. When prerequisite metadata is present on the page,
    non-assessment items (topics/pages/videos) count only if listed as a
    prerequisite of a subsequent activity.
    """
    required_titles = {
        _norm_topic_title(req)
        for item in items
        if isinstance(item, dict)
        for req in (item.get("required_topics") or [])
        if _norm_topic_title(req)
    }
    has_prereq_metadata = bool(required_titles)
    current_section = ""
    tracked = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if item.get("kind") == "раздел":
            current_section = str(item.get("title") or "")
            continue
        completed = item.get("completed")
        is_locked = item.get("locked") is True
        if completed is None and not is_locked:
            continue
        title = str(item.get("title") or "").strip()
        norm_title = _norm_topic_title(title)
        kind = str(item.get("kind") or "").casefold()
        is_prereq = bool(norm_title and norm_title in required_titles)
        is_optional = (
            item.get("optional") is True
            or bool(_OPTIONAL_TITLE_RE.search(title))
            or bool(_OPTIONAL_TITLE_RE.search(current_section))
        )
        is_assessment = kind in _REQUIRED_KINDS or bool(_REQUIRED_ASSESSMENT_RE.search(title))
        if is_locked:
            if not is_optional and (is_assessment or is_prereq):
                tracked.append(False)
            continue
        if is_prereq:
            tracked.append(bool(completed))
            continue
        if is_optional:
            continue
        if has_prereq_metadata and not is_assessment:
            continue
        tracked.append(bool(completed))
    return {"completed": sum(tracked), "total": len(tracked)}


def _safe_avatar(raw) -> str:
    if not isinstance(raw, str) or not raw:
        return ""
    try:
        url = safe_url(raw)
    except SDOError:
        return ""
    return url if urlparse(url).path.startswith(("/pluginfile.php/", "/theme/")) else ""


def _parse_native(command, html):
    try:
        return json.loads(native.run(command, data=html.encode()))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        logger.warning("sdo_parse_failed command=%s type=%s", command, type(error).__name__)
        raise SDOError("Не удалось прочитать страницу СДО") from None


def parse_courses(html: str) -> list[Course]:
    return [Course(**row) for row in _parse_native("parse-courses", html)]


def parse_events(html: str) -> list[Event]:
    return [Event(**row) for row in _parse_native("parse-events", html)]
