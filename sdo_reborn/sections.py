"""Read the student-facing sections without running the site's JavaScript."""

import json
import re
import time
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from urllib.parse import parse_qs, unquote, urlencode, urljoin, urlparse, urlunparse

from bs4 import BeautifulSoup
from bs4.element import NavigableString

from .activity_forms import UPLOAD_MODULES, ActivityForms, QuizFinishNotFound
from .client import CourseAccessRevoked, SDOError, parse_events, safe_url
from .library import LIBRARY_HOST, WebinarLibrary, public_url
from .platforms import content_cache
from .activity_forms.quiz_pages import read_other_pages

PROGRAM_ACTIONS = {
    "documents": "docs",
    "schedule": "kug",
    "grades": "ezk",
    "official": "notice_official",
}
SECTION_SELECTORS = {
    "documents": "#frontpage-available-course-list .table-responsive",
    "schedule": "#frontpage-available-course-list .programs_schedule table",
    "grades": "#frontpage-available-course-list .esd_page",
    "official": "#frontpage-available-course-list",
    "webinars": ".maincalendar",
    "news": ".orgs_news",
    "profile": ".userprofile",
    "material": "#region-main [role='main']",
}
ALLOWED_TAGS = {
    "a", "b", "blockquote", "br", "caption", "code", "dd", "div", "dl",
    "dt", "em", "figcaption", "figure", "h1", "h2", "h3", "h4", "h5",
    "h6", "hr", "i", "img", "li", "ol", "p", "pre", "section", "small",
    "source", "span", "strong", "sub", "sup", "table", "tbody", "td",
    "th", "thead", "tr", "u", "ul", "video", "audio",
}
IGNORED_TAGS = {
    "script", "style", "template", "noscript", "form", "input", "button",
    "iframe", "object", "embed", "svg", "select", "textarea",
}
MEDIA_HOSTS = {"sdo.i-spo.ru", "media2.sdo.support", LIBRARY_HOST}
SCHEDULE_STYLES = {"backwhite", "backgray"}
INLINE_IMAGE = re.compile(r"data:image/(?:png|jpeg|gif|webp);base64,[A-Za-z0-9+/=\r\n]+")


class NoBookPages(SDOError):
    """An electronic book contains no downloadable PDF or page images."""


def quiz_history_table(soup):
    for table in soup.select("#region-main table"):
        headers = [cell.get_text(" ", strip=True).casefold() for cell in table.select("th")]
        if ("quizattemptsummary" in table.get("class", [])
                or ("попытка" in headers and "состояние" in headers
                    and any(label.startswith(("баллы", "оценка")) for label in headers))):
            return table
    return None


def _quiz_closed(value):
    # Positive state only; an available attempt/review link alone proves nothing.
    return bool(re.match(r"^(?:finished|completed|заверш[её]н(?:а|о)?)(?=$|[\s.,:;])", value.strip(), re.I))


def _verified_finish(response, context):
    url = urlparse(safe_url(response.url))
    query = parse_qs(url.query)
    soup = BeautifulSoup(response.text, "html.parser")
    if url.path == "/mod/quiz/review.php" and query.get("attempt") == [context.attempt]:
        for row in soup.select("#region-main table.quizreviewsummary tr, #region-main table.generaltable tr"):
            key, val = row.find("th"), row.find("td")
            if key and val and key.get_text(" ", strip=True).strip(":").casefold() in {"состояние", "статус", "state", "status"}:
                if _quiz_closed(val.get_text(" ", strip=True)):
                    return soup
    if not context.module or url.path != "/mod/quiz/view.php" or query.get("id") != [context.module]:
        return None
    history = quiz_history_table(soup)
    rows = history.select("tr") if history else []
    heads = [x.get_text(" ", strip=True).casefold() for x in rows[0].find_all(["th", "td"], recursive=False)] if rows else []
    state = next((i for i, h in enumerate(heads) if h in {"состояние", "статус", "state", "status"}), None)
    if state is not None:
        for row in rows[1:]:
            cols = row.find_all(["th", "td"], recursive=False)
            if len(cols) <= state or not _quiz_closed(cols[state].get_text(" ", strip=True)):
                continue
            for link in row.select("a[href]"):
                try:
                    dest = urlparse(safe_url(urljoin(response.url, link["href"])))
                except (SDOError, ValueError):
                    continue
                if dest.path == "/mod/quiz/review.php" and parse_qs(dest.query).get("attempt") == [context.attempt]:
                    return soup
    return None


def quiz_upload_rules(soup):
    root = soup.select_one("#region-main #intro, #region-main .activity-description") or soup.select_one("#region-main")
    if not root:
        return ""
    return "\n".join(dict.fromkeys(
        text for p in (root.select("p, li") or [root])
        if re.search(r"pdf|\.7z|\.zip|формат.{0,18}файл", text := p.get_text(" ", strip=True), re.I)
    ))


def quiz_start_details(soup):
    main = soup.select_one("#region-main")
    details = []
    if not main:
        return details
    intro = main.select_one("#intro, .activity-description")
    if intro:
        details.append(project_content(intro, safe_url("/mod/quiz/view.php")))
    elif rules := quiz_upload_rules(soup):
        details.append({"tag": "p", "attrs": {}, "children": [rules]})
    for label in ("Разрешено попыток", "Ограничение по времени", "Метод оценивания", "Проходная оценка"):
        text = main.find(string=re.compile(r"^\s*" + label + r"\s*:"))
        if text is not None:
            field = text.parent.find_parent(["p", "li"]) or text.parent
            details.append({"tag": "p", "attrs": {}, "children": [field.get_text(" ", strip=True)]})
    return details


def quiz_time_left(soup):
    for node in soup.select("[data-timeleft], [data-seconds-left], [data-remaining]"):
        for attr in ("data-timeleft", "data-seconds-left", "data-remaining"):
            raw = str(node.get(attr, "")).strip()
            if raw.isdigit() and int(raw) > 0:
                return int(raw)
    for script in soup.find_all("script"):
        source = script.get_text()
        for pattern in (
            r"(?:M\.mod_quiz\.)?timer\.init\s*\(\s*(?:[^,()]+,\s*)?(\d+)\b",
            r"[\"']timeleft[\"']\s*:\s*(\d+)\b",
            r"\btimeleft\s*=\s*(\d+)\b",
            r"init_timer\s*\(\s*(?:[^,()]+,\s*)?(\d+)\b",
        ):
            match = re.search(pattern, source)
            if match:
                seconds = int(match.group(1))
                if seconds > 0:
                    return seconds
    for selector in ("#quiz-time-left", "#quiz-timer", "#quiz-timer-wrapper", ".quiz-timer"):
        node = soup.select_one(selector)
        if not node:
            continue
        parts = re.search(r"(?:(\d+):)?(\d{1,2}):(\d{2})", node.get_text(" ", strip=True))
        if parts:
            hours = int(parts.group(1) or 0)
            minutes = int(parts.group(2))
            seconds = int(parts.group(3))
            total = hours * 3600 + minutes * 60 + seconds
            if total > 0:
                return total
    return 0


def quiz_verdict(soup):
    for line in soup.select("#region-main .quizgrade, #region-main .feedback, #region-main p, #region-main td"):
        status = line.get_text(" ", strip=True)
        if re.fullmatch(r"(?:Тест:?\s*)?(?:не ?зач[её]т|зач[её]т|зачт[её]но|не зачт[её]но|сдан|не сдан)[.!]?", status, re.IGNORECASE):
            return [{"tag": "p", "attrs": {}, "children": [status]}]
    return []


def quiz_result_details(soup, history):
    text = soup.select_one("#region-main").get_text(" ", strip=True)
    rows = history.select("tr")
    headers = [cell.get_text(" ", strip=True).casefold() for cell in rows[0].find_all(["td", "th"], recursive=False)] if rows else []
    number = r"(\d+(?:[.,]\d+)?)"
    ratio = rf"{number}\s*(?:/|из)\s*{number}"
    threshold = re.search(r"Проходная оценка\s*:\s*" + ratio, text, re.IGNORECASE)
    grade = re.search(r"(?:Высшая оценка|Итоговая оценка|Ваша оценка)\s*:\s*" + ratio, text, re.IGNORECASE)
    value = lambda raw: Decimal(raw.replace(",", "."))
    state_column = headers.index("состояние") if "состояние" in headers else None
    pending_grading = False
    for row in rows[1:]:
        cells = row.find_all(["td", "th"], recursive=False)
        if state_column is not None and len(cells) > state_column:
            if not re.match(r"Заверш", cells[state_column].get_text(strip=True), re.IGNORECASE):
                continue
        if re.search(r"ещ[её]\s+не\s+оценен|не\s+оценен[оа]?|not\s+yet\s+graded", row.get_text(" ", strip=True), re.IGNORECASE):
            pending_grading = True
            break
    title = "Полученная оценка"
    if grade:
        earned, maximum = map(value, grade.groups())
    else:
        marks = []
        for label in ("оценка", "баллы"):
            column = next((i for i, header in enumerate(headers) if re.match(label + r"\s*(?:/|из)", header)), None)
            maximum_match = re.search(number, headers[column]) if column is not None else None
            if not maximum_match:
                continue
            for row in rows[1:]:
                cells = row.find_all(["td", "th"], recursive=False)
                if len(cells) > column:
                    mark = re.fullmatch(number, cells[column].get_text(strip=True))
                    if mark:
                        marks.append(value(mark[1]))
            if marks:
                if label == "баллы":
                    title = "Баллы"
                break
        if not marks or (len(marks) != 1 and not re.search(r"Метод оценивания\s*:\s*Высшая оценка", text, re.IGNORECASE)):
            if pending_grading:
                return [{"tag": "p", "attrs": {}, "children": ["Статус: на оценивании"]}]
            return quiz_verdict(soup)
        earned, maximum = max(marks), value(maximum_match[1])
    fmt = lambda n: f"{n:.2f}".replace(".", ",")
    facts = [f"{title}: {fmt(earned)} из {fmt(maximum)}"]
    if threshold and maximum > 0:
        required, scale = map(value, threshold.groups())
        if scale > 0:
            passed = earned * scale >= required * maximum
            if passed:
                facts.append("Тест: сдан")
            elif pending_grading:
                facts.append("Статус: на оценивании")
            else:
                facts.append("Тест: не сдан")
            if not passed:
                limit = re.search(r"(?:Разрешено попыток|Попыток разрешено|Количество попыток)\s*:\s*(\d+|не ограничено|неограниченно)", text, re.IGNORECASE)
                completed = 0
                for row in rows[1:] if state_column is not None else []:
                    cells = row.find_all(["td", "th"], recursive=False)
                    if len(cells) > state_column and re.match(r"Заверш", cells[state_column].get_text(strip=True), re.IGNORECASE):
                        completed += 1
                if completed:
                    facts.append(f"Попыток: {completed}" + (f" из {limit[1]}" if limit else " · лимит не указан"))
    elif pending_grading:
        facts.append("Статус: на оценивании")
    details = [{"tag": "p", "attrs": {}, "children": [fact]} for fact in facts]
    return details if len(facts) > 1 else details + quiz_verdict(soup)


def quiz_review_view_url(url, soup):
    for link in soup.select("#region-main a[href], #page-navbar a[href], .breadcrumb a[href]"):
        address = urlparse(urljoin(url, link["href"]))
        query = parse_qs(address.query)
        if address.path == "/mod/quiz/view.php" and query.get("id", [""])[0].isdigit():
            try:
                return safe_url(urlunparse(address._replace(query=urlencode({"id": query["id"][0]}), fragment="")))
            except (SDOError, ValueError):
                continue
    module_id = parse_qs(urlparse(url).query).get("cmid", [""])[0]
    return safe_url(f"/mod/quiz/view.php?id={module_id}") if module_id.isdigit() else ""


def project_content(node, base):
    if isinstance(node, NavigableString):
        return str(node) if type(node) is NavigableString else ""
    if (node.name in IGNORED_TAGS or node.has_attr("hidden")
            or node.get("aria-hidden") == "true"
            or re.search(r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)\b", node.get("style", ""), re.IGNORECASE)):
        return ""
    classes = set(node.get("class", []))
    if {"sr-only", "accesshide", "course-content"}.intersection(classes):
        return ""
    if (classes.intersection({"d-none", "hidden", "hide", "invisible"})
            or node.get("id") in {"connection-error", "connection-ok", "quiz-timer-wrapper"}):
        return ""
    if "cont_video" in classes:
        # The remote player supplies its own buttons and timers in sibling nodes.
        # The native WebView player already renders those controls.
        video = node.find("video", recursive=False)
        if video is not None:
            return project_content(video, base)
    if {"mob_name", "name-hide"} <= classes and node.find_parent(class_="mvideo_container"):
        return ""
    children = [project_content(child, base) for child in node.children]
    if node.name not in ALLOWED_TAGS:
        return {"tag": "div", "attrs": {}, "children": children}
    attrs = {}
    if node.name == "a" and node.get("href"):
        href = node["href"]
        if not href.startswith("#"):
            try:
                url = urljoin(base, href)
                if urlparse(base).hostname == LIBRARY_HOST and urlparse(url).hostname == LIBRARY_HOST:
                    public_url(url)
                else:
                    safe_url(url)
                parsed = urlparse(url)
                if "sesskey" not in parse_qs(parsed.query) and not parsed.path.startswith("/login/"):
                    attrs["href"] = url
            except (SDOError, ValueError):
                attrs.clear()
    source = node.get("src") or (node.get("data-src") if node.name in {"video", "audio", "source"} else None)
    if node.name in {"img", "video", "audio", "source"} and source:
        try:
            src = urljoin(base, source)
            parsed = urlparse(src)
            if node.name == "img":
                if len(src) <= 8_000_000 and INLINE_IMAGE.fullmatch(src):
                    attrs["src"] = src
                else:
                    attrs["src"] = public_url(src) if parsed.hostname == LIBRARY_HOST and urlparse(base).hostname == LIBRARY_HOST else safe_url(src)
            elif parsed.scheme == "https" and parsed.hostname in MEDIA_HOSTS and parsed.port is None:
                attrs["src"] = src
            else:
                return ""
        except (SDOError, ValueError):
            return ""
    if node.name == "video" and not attrs.get("src") and node.get("data-setup"):
        try:
            setup = json.loads(node["data-setup"])
        except (ValueError, TypeError):
            setup = {}
        sources = setup.get("sources") if isinstance(setup, dict) else None
        for file in sources if isinstance(sources, list) else []:
            if not isinstance(file, dict) or not isinstance(file.get("src"), str):
                continue
            try:
                media = urlparse(urljoin(base, file["src"]))
                if media.scheme == "https" and media.hostname in MEDIA_HOSTS and media.port is None:
                    children.append({"tag": "source", "attrs": {"src": media.geturl()}, "children": []})
            except ValueError:
                continue
    if node.name == "source" and node.get("type") in {"video/mp4", "video/webm", "audio/mpeg", "application/vnd.apple.mpegurl"}:
        attrs["type"] = node["type"]
    if node.name == "img":
        attrs["alt"] = node.get("alt", "")
    if node.name in {"td", "th"}:
        for attr in ("colspan", "rowspan"):
            value = node.get(attr, "")
            if value.isdecimal() and 1 < int(value) <= 100:
                attrs[attr] = value
    if node.name == "table" and "schedule" in node.get("class", []):
        attrs["class"] = "schedule-grid"
    schedule_classes = SCHEDULE_STYLES.intersection(node.get("class", []))
    if schedule_classes:
        attrs["class"] = " ".join(sorted(schedule_classes))
    return {"tag": node.name, "attrs": attrs, "children": children}


def has_projected_content(node):
    if isinstance(node, str):
        return bool(node.strip())
    return node["tag"] in {"img", "video", "audio"} or any(
        has_projected_content(child) for child in node["children"]
    )


class StudentSections:
    def __init__(self, client, files=None):
        self.client = client
        self.files = files
        self.home = None
        self._courses = {}
        self._quiz_rules = {}
        self._assign_rules = {}
        self._curriculum = {}
        self._programs = None
        self.calendar_html = ""
        self.meeting_months = {}
        self.meeting_subscriptions = {}
        self.forms = ActivityForms(client)
        self.library = WebinarLibrary(client, project_content)

    def start_program(self, program):
        if not any(item["id"] == program for item in self.programs()):
            raise SDOError("Учебная программа не найдена")
        self.client.start_program(program)
        self._curriculum.pop(program, None)
        self.home = None
        self._programs = None

    def sign_student_card(self, program):
        if not any(item["id"] == program for item in self.programs()):
            raise SDOError("Учебная программа не найдена")
        self.client.sign_student_card(program)
        self._curriculum.pop(program, None)
        self.home = None
        self._programs = None

    def validate_activity_attachments(self, token, count=0, paths=()):
        limit = self.forms.upload_limit(token)
        if limit is not None:
            if limit <= 0:
                raise SDOError("Все места для вложений заняты")
            if count > limit:
                raise SDOError(f"Можно выбрать не больше {limit} файлов")
        if paths:
            self.forms.validate_files(token, paths)
        return limit

    def curriculum(self, program, refresh=False):
        cached = self._curriculum.get(program)
        if not refresh and cached and time.monotonic() - cached[0] < 120:
            return cached[1]
        from .curriculum import CurriculumRows
        try:
            items = self.client.curriculum(program)
        except SDOError:
            if not cached or not any("semester" in row for row in cached[1]):
                raise
            items = CurriculumRows()
        if isinstance(items, CurriculumRows) and not items.complete and cached:
            # Previously seen incomplete semesters remain visible as stale, never actionable.
            states = {s["semester"]: s["status"] for s in items.semesters}
            observed = {(row.get("semester"),row.get("title")) for row in items}
            for previous in cached[1]:
                semester = previous.get("semester")
                if (semester is None or states.get(semester) in {"loaded", "locked", "empty"}
                        or (semester, previous.get("title")) in observed):
                    continue
                items.append(dict(previous, accessible=False, readOnly=False, url="", course_id="", stale=True))
        self._curriculum[program] = (time.monotonic(), items)
        return items

    def saved_target(self, owner, program, semester, descriptor, include_content=True):
        """A last-seen row selects a fresh official plan lookup; it never grants a URL."""
        from .curriculum import CurriculumRows, confirmed_row_key, teacher_profile_id
        error="Не удалось проверить сохранённую ссылку."
        if (not owner or self.client.username!=owner or not isinstance(descriptor,dict)
                or not isinstance(program,str) or not re.fullmatch(r"[1-9][0-9]{0,15}",program)
                or not isinstance(semester,str) or not re.fullmatch(r"[1-9][0-9]?",semester)):
            raise SDOError(error)
        kind=descriptor.get("kind"); title=descriptor.get("title"); cid=descriptor.get("courseId")
        teacher=descriptor.get("teacher",""); tid=descriptor.get("teacherId")
        if (kind not in ("course","teacher") or not isinstance(title,str) or not 0<len(title)<=512
                or not isinstance(cid,str) or cid and not re.fullmatch(r"[1-9][0-9]{0,15}",cid)
                or kind=="course" and not cid or kind=="teacher" and (not isinstance(teacher,str)
                    or not 0<len(teacher)<=160 or tid is None and not cid or tid is not None and (
                        not isinstance(tid,str) or not re.fullmatch(r"[1-9][0-9]{0,15}",tid)))):
            raise SDOError(error)
        if not any(row["id"]==program for row in self.programs()):
            raise SDOError("Учебная программа не найдена в текущей учётной записи.")
        def scope_of(fresh):
            state=next((x for x in getattr(fresh,"semesters",[]) if x.get("semester")==semester),None)
            rows=[r for r in fresh if r.get("semester")==semester and r.get("program")==program and not r.get("stale")]
            matches=[(i,r) for i,r in enumerate(rows) if r.get("title")==title and (not cid or r.get("course_id")==cid)]
            matched=matches[0] if len(matches)==1 else None
            if matched:
                r=matched[1]
                if kind=="course":
                    if r.get("accessible") is not True or r.get("status") not in ("active","overdue","debt"):matched=None
                else:
                    actual=teacher_profile_id(r.get("teacher_url",""))
                    if not actual or r.get("teacher")!=teacher or tid is not None and tid!=actual:matched=None
            bad=(semester in getattr(fresh,"unsafe_semesters",()) or state and state.get("reason") in
                 ("scope_mismatch","period_conflict","response_mismatch","account_unconfirmed"))
            if bad or not state:return None,rows,None,bool(bad)
            if state["status"]=="partial":
                if not matched or confirmed_row_key(matched[1]) not in getattr(fresh,"proven_partial",set()):
                    return state,rows,None,False
            return state,rows,matched,False
        fresh=self.client.curriculum(program,only_semester=semester)
        state,rows,match,unsafe=scope_of(fresh)
        if not unsafe and (not state or state["status"]=="unavailable" or (state["status"]=="partial" and not match)):
            # Normal official parser, only this already listed program. Direct client call:
            # no old plan, offline fallback, enrolled-course lookup, or guessed address.
            fresh=self.client.curriculum(program)
            state,rows,match,unsafe=scope_of(fresh)
        if unsafe or not state or state["status"] not in ("loaded","locked","empty","partial") or (
                state["status"]=="partial" and not match):
            raise SDOError("Не удалось подтвердить ссылку на эту дисциплину в вашем учебном плане.")
        partial=state["status"]=="partial"
        # A partial response establishes the clicked row only. Never remove other cached rows
        # or claim this is a complete semester in the local UI/cache.
        if partial:
            rows=[match[1]];match=(0,match[1])
        prior=self._curriculum.get(program)
        previous=prior[1] if prior else []
        merged=CurriculumRows([r for r in previous if r.get("semester")!=semester]+rows,
                              selected=getattr(fresh,"selected",""))
        old_states=getattr(previous,"semesters",[])
        merged.complete=bool(not partial and getattr(previous,"complete",False) and any(x["semester"]==semester for x in old_states))
        merged.semesters=[x for x in old_states if x["semester"]!=semester]+[state]
        merged.period_contexts=dict(getattr(previous,"period_contexts",{}))
        merged.period_contexts.pop(semester,None)
        if semester in getattr(fresh,"period_contexts",{}):
            merged.period_contexts[semester]=fresh.period_contexts[semester]
        merged.semester_period = getattr(fresh, "semester_period", None) or getattr(previous, "semester_period", None)
        self._curriculum[program]=(prior[0] if prior and not partial else float("-inf"),merged)
        out={"items":rows,"semester":state,"selectedSemester":getattr(fresh,"selected",""),
             "semesterPeriod":getattr(fresh,"semester_period",None),"index":-1}
        if state["status"] not in ("loaded","partial") or not match:return out
        index,row=match
        if include_content:
            if kind=="course":
                # Reuse the grant inside THIS locked foreground operation, never from disk or another request.
                out["topics"]=self._read_granted_course(row,True)
            else:
                out["reader"]=self.read("teacher","",row["teacher_url"])
        out["index"]=index
        return out

    def _targeted_grant(self, programs, candidate):
        """None means no unique proven live context: use the existing full-plan check."""
        contexts=set()
        previous=[]
        for program in programs:
            cached=self._curriculum.get(program["id"])
            if not cached:continue
            rows=cached[1]
            for row in rows:
                if row.get("accessible") is not True or row.get("stale") or row.get("url")!=candidate:
                    continue
                context=getattr(rows,"period_contexts",{}).get(row.get("semester"))
                if not context:return None
                contexts.add(context)
                previous.append(row)
        if len(contexts)!=1:return None
        context=contexts.pop()
        confirmed=False
        try:
            # Even an expired *in-memory* hint may select which semester to recheck;
            # only the freshly authorized and verified scope can grant the course.
            fresh=self.client.curriculum(context[0],only_context=context)
            from .curriculum import confirmed_row_key
            confirmed=getattr(fresh,"period_contexts",{}).get(context[2])==context
            evidence=getattr(fresh,"proven_partial",())
            if confirmed or evidence:
                matches=[row for row in fresh if row.get("semester")==context[2] and
                         row.get("accessible") is True and not row.get("stale") and row.get("url")==candidate
                         and (confirmed or confirmed_row_key(row) in evidence)]
                if matches and len({(r.get("status"),r.get("readOnly")) for r in matches})==1:
                    for row in previous:row.update(matches[0])
                    return matches[0]
        except SDOError:
            pass
        self._courses.pop(candidate,None)
        if confirmed:
            for row in previous:
                row.update(accessible=False, readOnly=False, url="", course_id="", stale=True)
            raise CourseAccessRevoked("Учебный план больше не предлагает перейти в этот предмет.")
        # An interrupted verification isn't a new denial from the portal. Keep its
        # routing context for a quick retry but expire any old grant for background reads.
        cached=self._curriculum.get(context[0])
        if cached:self._curriculum[context[0]]=(float("-inf"),cached[1])
        raise SDOError("Не удалось подтвердить доступ к предмету. Попробуйте ещё раз.")

    def require_curriculum_course(self, url, *, recheck=False):
        # The enrollment/dashboard roster and client-supplied course IDs are never
        # an authorization source. Only match the *exact* URL the curriculum offered.
        candidate = safe_url(url)
        programs=self.programs()
        if recheck:
            verified=self._targeted_grant(programs,candidate)
            if verified is not None:
                return verified
        for program in programs:
            try:
                # If we already had to fetch the full plan on this call, don't
                # immediately fetch that same plan a second time for a legacy grant.
                before=self._curriculum.get(program["id"])
                rows = self.curriculum(program["id"])
                newly_loaded=self._curriculum.get(program["id"]) is not before
            except SDOError:
                continue
            def matches(row):
                return row.get("accessible") is True and not row.get("stale") and row.get("url") == candidate
            found = next((row for row in rows if matches(row)), None)
            if found:
                if recheck and not newly_loaded:
                    fresh = self.curriculum(program["id"], refresh=True)
                    found = next((row for row in fresh if matches(row)), None)
                if found:
                    return found
        raise SDOError("Учебный план не подтвердил доступ к этому предмету. Обновите список курсов.")

    def _course_data(self, url, refresh=False, *, opening=False):
        grant = self.require_curriculum_course(url, recheck=opening)
        return self._read_granted_course(grant,refresh)

    def open_bookmark(self, owner, program, semester, descriptor, snapshot):
        """Follow only a previously offered bookmark; never crawl the plan to open a page.

        Known denials in the current plan take precedence over a prior presentation.
        Disk rows are read selections, not live grants or permission to submit work.
        """
        from .display_plan_cache import ID, SEMESTER, saved_link
        from .curriculum import teacher_profile_id
        error="Ссылка на страницу недоступна."
        if (owner!=self.client.username or not owner or not isinstance(program,str) or not ID.fullmatch(program)
                or not isinstance(semester,str) or not SEMESTER.fullmatch(semester) or not isinstance(descriptor,dict)):
            raise SDOError(error)
        kind=descriptor.get('kind'); title=descriptor.get('title'); cid=descriptor.get('courseId','')
        teacher=descriptor.get('teacher',''); tid=descriptor.get('teacherId','')
        if (kind not in ('course','teacher') or not isinstance(title,str) or not title or len(title)>512
                or not isinstance(cid,str) or cid and not ID.fullmatch(cid)
                or kind=='course' and not cid or kind=='teacher' and (not isinstance(tid,str) or not ID.fullmatch(tid)
                or not isinstance(teacher,str) or not teacher)):
            raise SDOError(error)
        current=self._curriculum.get(program)
        plan=current[1] if current else None
        state=next((x.get('status') for x in getattr(plan,'semesters',[]) if x.get('semester')==semester),None)
        if state in ('locked','empty') or semester in getattr(plan,'unsafe_semesters',()):
            raise CourseAccessRevoked(error)
        matching=[r for r in (plan or []) if r.get('semester')==semester and r.get('title')==title and not r.get('stale')]
        row=None
        if kind=='course':
            found=[r for r in matching if r.get('course_id')==cid and r.get('accessible') is True
                   and r.get('status') in ('active','debt','overdue','completed') and saved_link(r.get('url'),kind,cid,program)]
        else:
            found=[r for r in matching if r.get('teacher')==teacher and teacher_profile_id(r.get('teacher_url',''))==tid
                   and saved_link(r.get('teacher_url'),kind,tid,program)]
        if len(found)==1: row=dict(found[0])
        elif matching or state=='loaded':
            # A present but changed/closed row or confirmed missing row is not a cache fallback.
            raise CourseAccessRevoked(error)
        cached=row is None
        if cached:
            plans=snapshot.get('planPresentation',{}).get('plans',[]) if isinstance(snapshot,dict) else []
            prior=next((p for p in plans if p.get('program')==program),None)
            if not prior or any(s.get('semester')==semester and s.get('status') in ('locked','empty') for s in prior.get('semesters',[])):
                raise SDOError(error)
            matches=[r for r in prior.get('rows',[]) if r.get('semester')==semester and r.get('title')==title]
            if kind=='course':
                matches=[r for r in matches if r.get('courseId')==cid and r.get('status') in ('active','debt','overdue')]
            else:
                matches=[r for r in matches if r.get('teacher')==teacher and r.get('teacherId')==tid and (not cid or r.get('courseId')==cid)]
            if len(matches)!=1:raise SDOError(error)
            saved=matches[0]
            identity=cid if kind=='course' else tid
            field='courseUrl' if kind=='course' else 'teacherUrl'
            path='/course/view.php' if kind=='course' else '/user/profile.php'
            # Earlier snapshots recorded only the positively matched numeric ID. Its canonical
            # public Moodle route is equivalent to following the same saved bookmark.
            url=saved_link(saved.get(field),kind,identity,program) if field in saved else saved_link('https://sdo.i-spo.ru'+path+'?id='+identity,kind,identity,program)
            if not url:raise SDOError(error)
            row={'program':program,'semester':semester,'title':title,'status':saved.get('status'),
                 'teacher':saved.get('teacher',''),'course_id':saved.get('courseId',''),'accessible':kind=='course'}
            row['url' if kind=='course' else 'teacher_url']=url
        result={'items':[row],'semester':{'semester':semester,'status':'loaded'},'index':0,'direct':True,'cached':cached}
        if kind=='course':
            # Page reading does not mint a live study-plan grant from a disk bookmark.
            result['topics']=self._read_granted_course(row,True,confirm_identity=True,cache_result=not cached)
        else:
            result['reader']=self.read('teacher','',row['teacher_url'])
        return result

    def _read_granted_course(self,grant,refresh,*,confirm_identity=False,cache_result=True):
        url = grant["url"]
        readonly = grant.get("readOnly") is True
        cached = self._courses.get(url)
        if not refresh and cached and bool(cached[1].get("readOnly")) == readonly and time.monotonic() - cached[0] < 90:
            return cached[1]
        html = self.client._get(url)
        items = self.client.topics(url, html, confirm_identity=True) if confirm_identity else self.client.topics(url, html)
        soup = BeautifulSoup(html, "html.parser")
        lead = soup.select(
            "#region-main .course-content .section-summary .summarytext,"
            "#region-main .course-content .activityinline .description-inner"
        )
        overview = [project_content(node, url) for node in lead if node.get_text(strip=True)]
        tracked = [item["completed"] for item in items if item.get("completed") is not None]
        if readonly:
            # Show titles/grade only; a viewable historical course is not permission
            # to initiate a new test or submission from this client.
            items = [dict(item, url="") for item in items]
            overview = [{"tag": "p", "attrs": {}, "children": [node.get_text(" ", strip=True)]} for node in lead]
        data = {"items": items, "overview": overview, "readOnly": readonly,
                "progress": {"completed": sum(tracked), "total": len(tracked)}}
        if cache_result:
            self._courses[url] = (time.monotonic(), data)
            if len(self._courses) > 50:
                del self._courses[next(iter(self._courses))]
        return data

    def course_progress(self, url, refresh=False):
        return self._course_data(url, refresh=refresh)["progress"]

    def course(self, url):
        return self._course_data(url, refresh=True, opening=True)

    def recordings(self, page, title):
        return self.library.catalog(self._home(), page, title)

    def student_contact(self, final_url):
        query = parse_qs(urlparse(final_url).query)
        user_id = query.get("id", [""])[0]
        if not user_id.isdecimal():
            raise SDOError("СДО не указала получателя сообщения")
        messages_html, me = self.client._message_context()
        address = {"referenceuserid": me, "userids": [int(user_id)], "includeprivacyinfo": True}
        members = self.client._ajax(messages_html, "core_message_get_member_info", address)
        if not isinstance(members, list) or not members:
            raise SDOError("СДО не показала получателя для этого курса. Можно поискать преподавателя в разделе «Сообщения».")
        person = members[0]
        if int(person.get("id", 0)) != int(user_id):
            raise SDOError("СДО вернула другой профиль")
        thread = self.client._ajax(messages_html, "core_message_get_conversation_between_users", {"userid": me, "otheruserid": int(user_id)})
        avatar = person.get("profileimageurl") or person.get("profileimageurlsmall") or ""
        if avatar:
            try:
                avatar = safe_url(avatar)
            except SDOError:
                avatar = ""
        return {
            "name": person["fullname"], "userId": int(user_id),
            "id": thread.get("id") if isinstance(thread, dict) else None,
            "canMessage": not person.get("isblocked") and person.get("canmessage") not in (False, 0),
            "avatar": avatar,
        }

    def _material(self, url, soup):
        title = soup.select_one("#page-header h1")
        module = urlparse(url).path.split("/")[2]
        forms = self.forms.describe(soup, url, project_content)
        blocks = self._material_blocks(soup, url, allow_empty=bool(forms))
        submission_visible = False
        if module in UPLOAD_MODULES:
            submission_visible = bool(soup.select_one(
                "#region-main .submissionstatussubmitted, #region-main .submissionstatusdraft, "
                "#region-main .submissiongraded, #region-main .feedbacktable"
            )) or any(
                (
                    re.search(r"ответ на задание|ответ в виде файла|file submissions?", row.get_text(" ", strip=True), re.IGNORECASE)
                    and row.select_one("a[href]")
                ) or (
                    re.search(r"ответ в виде текста|online text", row.get_text(" ", strip=True), re.IGNORECASE)
                    and (cell := row.find("td")) is not None and bool(cell.get_text(" ", strip=True))
                ) or (
                    re.search(r"состояние ответа|submission status", row.get_text(" ", strip=True), re.IGNORECASE)
                    and (cell := row.find("td")) is not None
                    and bool(re.search(r"отправлено|сдан|черновик|оценено|submitted|graded|draft", cell.get_text(" ", strip=True), re.IGNORECASE))
                )
                for row in soup.select("#region-main tr")
            )
            for form in soup.select("#region-main form[method='get'][action]"):
                action = urlparse(urljoin(url, form["action"]))
                if action.path != f"/mod/{module}/view.php":
                    continue
                fields = {field["name"]: field.get("value", "") for field in form.select("input[type='hidden'][name]")}
                if fields.get("action") not in {"editsubmission", "submit"}:
                    continue
                button = form.select_one("button, input[type='submit']")
                if button:
                    submission_visible = True
                    label = button.get_text(" ", strip=True) or button.get("value", "Редактировать ответ")
                    href = safe_url(urlunparse(action._replace(query=urlencode(fields))))
                    blocks.append({"tag": "a", "attrs": {"href": href}, "children": [label]})
            module_id = parse_qs(urlparse(url).query).get("id", [""])[0]
            action_param = parse_qs(urlparse(url).query).get("action", [""])[0]
            rules = quiz_upload_rules(soup)
            if module_id.isdigit() and rules:
                self._assign_rules[f"{module}:{module_id}"] = rules
            if any(form["upload"] for form in forms):
                effective_rules = rules or (self._assign_rules.get(f"{module}:{module_id}", "") if module_id.isdigit() else "")
                if not effective_rules and module_id.isdigit() and action_param == "editsubmission":
                    try:
                        view_url = safe_url(f"/mod/{module}/view.php?id={module_id}")
                        parsed_rules = quiz_upload_rules(BeautifulSoup(self.client._get(view_url), "html.parser"))
                        if parsed_rules:
                            self._assign_rules[f"{module}:{module_id}"] = parsed_rules
                            effective_rules = parsed_rules
                    except SDOError:
                        pass
                if effective_rules:
                    for form in forms:
                        if form["upload"]:
                            self.forms.set_upload_rules(form, effective_rules)
        interactive = module in UPLOAD_MODULES | {"quiz", "askquest", "forum"}
        path = urlparse(url).path
        if path == "/mod/quiz/view.php":
            module_id = parse_qs(urlparse(url).query).get("id", [""])[0]
            if module_id.isdigit():
                self._quiz_rules[module_id] = quiz_upload_rules(soup)
        if path == "/mod/quiz/attempt.php" and any(form["upload"] for form in forms):
            module_id = parse_qs(urlparse(url).query).get("cmid", [""])[0]
            view = safe_url("/mod/quiz/view.php?id=" + module_id) if module_id.isdigit() else quiz_review_view_url(url, soup)
            if view:
                module_id = parse_qs(urlparse(view).query)["id"][0]
                if module_id not in self._quiz_rules:
                    try:
                        self._quiz_rules[module_id] = quiz_upload_rules(BeautifulSoup(self.client._get(view), "html.parser"))
                    except SDOError:
                        pass
                for form in forms:
                    if form["upload"]:
                        self.forms.set_upload_rules(form, self._quiz_rules.get(module_id, ""))
        quiz_review = path == "/mod/quiz/review.php"
        if path in {"/mod/quiz/summary.php", "/mod/quiz/view.php"}:
            seen_hrefs = {
                b.get("attrs", {}).get("href", "")
                for b in blocks if isinstance(b, dict) and b.get("tag") == "a"
            }
            found_return = any(urlparse(h).path == "/mod/quiz/attempt.php" for h in seen_hrefs if h)
            for form in soup.select("#region-main form[action]"):
                action = urlparse(urljoin(url, form["action"]))
                if action.path != "/mod/quiz/attempt.php":
                    continue
                if form.get("method", "get").lower() == "post" and form.select_one("input[name='sesskey']"):
                    continue
                params = {k: v[0] for k, v in parse_qs(action.query).items()
                          if k in {"attempt", "cmid", "page"} and len(v) == 1 and v[0].isdecimal()}
                for field in form.select("input[type='hidden'][name]"):
                    key, val = field["name"], field.get("value", "")
                    if key in {"attempt", "cmid", "page"} and val.isdecimal():
                        params[key] = val
                if "attempt" not in params:
                    continue
                try:
                    href = safe_url(urlunparse(action._replace(query=urlencode(params), fragment="")))
                except (SDOError, ValueError):
                    continue
                if href in seen_hrefs:
                    continue
                button = form.select_one("button, input[type='submit']")
                label = (button.get_text(" ", strip=True) or button.get("value", "") if button else "") or "← Вернуться к попытке"
                blocks.append({"tag": "a", "attrs": {"href": href}, "children": [label]})
                seen_hrefs.add(href)
                found_return = True
            if path == "/mod/quiz/summary.php" and not found_return and forms:
                query = parse_qs(urlparse(url).query)
                attempt_id = query.get("attempt", [""])[0]
                cmid_val = query.get("cmid", [""])[0]
                if attempt_id.isdecimal():
                    params = {"attempt": attempt_id}
                    if cmid_val.isdecimal():
                        params["cmid"] = cmid_val
                    href = safe_url("/mod/quiz/attempt.php?" + urlencode(params))
                    blocks.append({"tag": "a", "attrs": {"href": href}, "children": ["← Вернуться к попытке"]})
        time_left = quiz_time_left(soup) if path in {"/mod/quiz/attempt.php", "/mod/quiz/summary.php"} else 0
        review_link = ""
        history = quiz_history_table(soup) if path == "/mod/quiz/view.php" else None
        if history is not None:
            for link in history.select("a[href]"):
                projected = project_content(link, url)
                href = projected.get("attrs", {}).get("href", "") if isinstance(projected, dict) else ""
                if urlparse(href).path == "/mod/quiz/review.php":
                    review_link = href
            blocks = quiz_start_details(soup) + quiz_result_details(soup, history)
        if quiz_review and quiz_history_table(soup) is None:
            view_url = quiz_review_view_url(url, soup)
            if view_url:
                try:
                    original = self.client._authenticated_response(view_url)
                    table = quiz_history_table(BeautifulSoup(original.text, "html.parser"))
                except SDOError:
                    table = None
                if table is not None:
                    blocks.append({"tag": "section", "attrs": {}, "children": [
                        {"tag": "h2", "attrs": {}, "children": ["История попыток"]},
                        project_content(table, view_url),
                    ]})
        instructions = ""
        if module in UPLOAD_MODULES:
            from .assignment_material import assignment_instructions
            instructions = assignment_instructions(soup, url)
        course_ref = None
        for anchor in soup.select(".breadcrumb a[href], #page-navbar a[href]"):
            try:
                candidate = safe_url(urljoin(url, anchor["href"]))
            except (ValueError, SDOError):
                continue
            parsed_candidate = urlparse(candidate)
            cid = parse_qs(parsed_candidate.query).get("id", [""])[0]
            if parsed_candidate.path == "/course/view.php" and cid.isdecimal():
                course_ref = {"title": anchor.get_text(" ", strip=True), "url": candidate}
                break
        return {
            "title": title.get_text(" ", strip=True) if title else "",
            "blocks": blocks, "forms": forms, "url": url,
            **({"course": course_ref} if course_ref else {}),
            **({"assignmentInstructions": instructions} if instructions else {}),
            "quizReviewUrl": review_link,
            "quizRetry": history is not None,
            **({"quizTimeLeft": time_left} if time_left > 0 else {}),
            "notice": "СДО не предоставила поддерживаемую форму для этого экрана." if interactive and not submission_visible and not forms and not quiz_review and history is None else "",
        }

    def jump_quiz_page(self, token, target_page, values):
        url, soup = self.forms.jump_quiz_page(token, target_page, values)
        return self._material(url, soup)

    def delete_activity_file(self, token, filename):
        return self.forms.delete_existing_file(token, filename)

    def quiz_pages(self, token):
        info, groups = self.forms.attempt(token)

        def parse_forms(soup, url):
            return ActivityForms(self.client).describe(soup, url, project_content)
        return read_other_pages(self.client, info, groups, parse_forms)

    def submit_activity(self, token, button, values, paths):
        try:
            url, soup = self.forms.submit(token, button, values, paths)
        except QuizFinishNotFound as context:
            # GET-only reconciliation. Do not retry POST or the upload, even after 404.
            lookups = [context.source]
            if context.module:
                lookups.append(safe_url("/mod/quiz/view.php?id=" + context.module))
            else:
                # The review endpoint uses the same session and enforces Moodle review permissions.
                # Only request the exact attempt ID from this user's bound form.
                lookups.append(safe_url("/mod/quiz/review.php?attempt=" + context.attempt))
            seen = set()
            for source in ([None] if context.response is not None else []) + lookups:
                try:
                    response = context.response if source is None else self.client._authenticated_response(source)
                    if response.url in seen or not self.client._logged_in(response.text):
                        continue
                    seen.add(response.url)
                    soup = _verified_finish(response, context)
                    if soup is None:
                        continue
                except SDOError:
                    continue
                try:
                    material = self._material(response.url, soup)
                except SDOError:
                    # Even a new Moodle result layout must not undo positive status evidence.
                    material = {"title": "Результат попытки", "url": response.url, "forms": [],
                                "blocks": [{"tag": "p", "attrs": {}, "children": ["Попытка завершена."]}]}
                # Preserve the validated state but don't claim unverified attachment delivery.
                material["notice"] = "Попытка завершена." + (
                    " Проверьте вложение в истории попытки: сохранение файла отдельно не подтверждено."
                    if paths else "")
                material["attemptCompleted"] = True
                return material
            raise SDOError("После отправки СДО вернула HTTP 404. Статус этой попытки подтвердить не удалось. "
                           "Проверьте историю попыток. Повторной отправки не было.") from None
        return self._material(url, soup)

    def _home(self):
        if self.home is None:
            self.home = BeautifulSoup(self.client._get("/"), "html.parser")
        return self.home

    def programs(self):
        if self._programs is not None:
            return self._programs
        rows = []
        seen = set()
        for item in self._home().select(".side-nav .myprograms"):
            label = item.select_one(".sidenav-title")
            for link in item.select("a[href]"):
                url = urlparse(link["href"])
                query = parse_qs(url.query)
                pid = query.get("pid", [""])[0]
                if url.path == "/" and set(query) == {"pid"} and pid.isdecimal() and pid not in seen:
                    seen.add(pid)
                    rows.append({"id": pid, "label": label.get_text(" ", strip=True) if label else "", "active": "active" in link.get("class", [])})
        self._programs = rows
        return rows

    def _section_url(self, section, program):
        if section == "profile":
            link = self._home().select_one('.usermenu a[href*="/user/profile.php"]')
        elif section == "webinars":
            link = self._home().select_one('a[href*="action=bbb_calendar"]')
        elif section == "news":
            link = self._home().select_one('a[href*="to=news"]')
        else:
            action = PROGRAM_ACTIONS.get(section)
            if not action or not isinstance(program, str) or not program.isdecimal():
                raise SDOError("Выберите учебную программу")
            links = self._home().select(f'.side-nav a[href*="action={action}"][href*="pid="]')
            link = next((entry for entry in links if parse_qs(urlparse(entry["href"]).query).get("pid") == [program]), None)
        if link is None:
            raise SDOError("СДО не показала ссылку на этот раздел для текущей учётной записи")
        return safe_url(link["href"])

    def _material_blocks(self, soup, url, allow_empty=False):
        if urlparse(url).path == "/mod/gbooks/view.php":
            book = soup.select_one("#wowbook")
            pages = book.select('img[src*="/mod_gbooks/pages/"]') if book else []
            for number, image in enumerate(pages, 1):
                image["alt"] = f"Страница {number}"
            blocks = []
            for pdf in soup.select('a[href*="pdf="]'):
                pdf_url = urljoin(url, pdf["href"])
                parsed = urlparse(pdf_url)
                if parsed.path == "/mod/gbooks/view.php" and parsed.netloc == urlparse(url).netloc:
                    blocks.append({"tag": "a", "attrs": {"href": safe_url(pdf_url)}, "children": ["Просмотреть PDF"]})
                    break
            blocks.extend(project_content(image, url) for image in pages)
            if not blocks:
                raise NoBookPages("СДО не вернула страницы электронной книги")
            return blocks
        blocks = soup.select(SECTION_SELECTORS["material"])
        blocks = [block for block in blocks if not block.find_parent(attrs={"role": "main"})]
        result = []
        for block in blocks:
            frame = block.select_one("iframe[src]")
            if frame and urlparse(url).path == "/mod/nwresource/view.php":
                src = safe_url(urljoin(url, frame["src"]))
                if not urlparse(src).path.startswith("/pluginfile.php/"):
                    raise SDOError("СДО вернула неизвестный адрес файла материала")
                if urlparse(src).path.lower().endswith(".pdf"):
                    result.append({"tag": "a", "attrs": {"href": src}, "children": ["Просмотреть PDF"], "embeddedPdf": src})
                    continue
                response = self.client._request("GET", src)
                mime = getattr(response, "headers", {}).get("Content-Type", "").split(";")[0].strip()
                if mime != "text/html" or urlparse(response.url).path == "/login/index.php":
                    raise SDOError("СДО не вернула HTML содержимое материала")
                document = BeautifulSoup(response.text, "html.parser")
                if document.body is None:
                    raise SDOError("HTML файл материала не содержит текста для отображения")
                result.append(project_content(document.body, response.url))
            else:
                projected = project_content(block, url)
                if has_projected_content(projected):
                    result.append(projected)
        if not result and not allow_empty:
            raise SDOError("СДО не вернула содержимое учебного материала")
        return result

    def _profile(self, soup, url):
        account = self.client.profile(str(soup))
        photo = soup.select_one(".userprofile img.userpicture[src]")
        account["avatar"] = ""
        if photo and self.files:
            try:
                account["avatar"] = self.files.image(urljoin(url, photo["src"]))
            except SDOError:
                account["avatar"] = ""
        fields = {}
        labels = soup.select(".userprofile .profile-properties-label")
        values = soup.select(".userprofile .profile-properties-content")
        for label, value in zip(labels, values):
            fields.setdefault(label.get_text(" ", strip=True).rstrip(":"), value.get_text(" ", strip=True))
        return {
            "blocks": [], "identity": account,
            "fields": [{"label": key, "value": val} for key, val in fields.items() if key and val],
            "programs": self.programs(),
        }

    def _webinars(self, soup, url):
        calendar = soup.select_one(".maincalendar")
        if not calendar:
            raise SDOError("СДО не вернула календарь вебинаров")
        month = calendar.select_one(".calendar-controls h2")
        controls = []
        for key, label in (("previous", "← Предыдущий месяц"), ("next", "Следующий месяц →")):
            link = calendar.select_one(f".calendar-controls a.{key}[href]")
            if link:
                controls.append({"title": label, "url": safe_url(urljoin(url, link["href"]))})
        events = {}
        for link in calendar.select("a[data-event-id]"):
            identity = link["data-event-id"]
            day = link.find_parent("td")
            if not identity.isdecimal() or not day or identity in events:
                continue
            date = day.get("data-day-timestamp", "")
            time = link.parent.get_text(" ", strip=True).split(" ", 1)[0]
            events[identity] = {
                "id": identity, "title": link.get_text(" ", strip=True),
                "date": int(date) if date.isdecimal() else None,
                "time": time if len(time) == 5 and time[2] == ":" else "",
            }
        return {
            "blocks": [], "month": month.get_text(" ", strip=True) if month else "",
            "controls": controls, "events": list(events.values()),
        }

    def _event(self, identity):
        if not isinstance(identity, str) or not identity.isdecimal():
            raise SDOError("СДО не указала идентификатор события")
        if not self.calendar_html:
            self.calendar_html = self.client._get("/calendar/view.php?view=upcoming")
        data = self.client._ajax(self.calendar_html, "core_calendar_get_calendar_event_by_id", {"eventid": int(identity)})
        event = data.get("event") if isinstance(data, dict) else None
        if not event:
            self.calendar_html = ""
            raise SDOError("СДО не вернула сведения об этом событии")
        blocks = []
        for label, key in (("Дата и время", "formattedtime"), ("Место", "formattedlocation")):
            if event.get(key):
                value = BeautifulSoup(event[key], "html.parser").get_text(" ", strip=True)
                blocks.append(self._event_fact(label, value.replace(" ,", ",")))
        description = BeautifulSoup(event.get("description") or "", "html.parser")
        subscription = None
        if event.get("eventtype") == "bbbevents":
            try:
                facts, subscription = self._meeting_facts(identity, event.get("timestart"))
                blocks.extend(facts)
            except SDOError:
                blocks.append(self._event_fact("Сведения о встрече", "Не удалось загрузить карточку встречи из СДО."))
        if description.get_text(strip=True).casefold() not in {"ввв событие", "bbb событие"}:
            for link in description.select('a[href*="calendar/view.php"]'):
                link.unwrap()
            if description.get_text(strip=True) or description.select_one("img, video, audio"):
                blocks.append(project_content(description, "https://sdo.i-spo.ru/calendar/"))
        return {"title": event["name"], "blocks": blocks, "subscription": subscription}

    @staticmethod
    def _event_fact(label, value):
        return {"tag": "p", "attrs": {}, "children": [
            {"tag": "strong", "attrs": {}, "children": [label + ": "]}, value,
        ]}

    def _meeting_facts(self, identity, timestamp):
        unavailable = self._event_fact("Сведения о встрече", "СДО не опубликовала карточку и материалы для этого занятия.")
        if not isinstance(timestamp, int) or timestamp <= 0:
            return [unavailable], None
        local = datetime.fromtimestamp(timestamp, timezone(timedelta(hours=3)))
        month = local.year, local.month
        if month not in self.meeting_months:
            url = f"/?action=bbb_calendar&view=month&time={timestamp}"
            soup = BeautifulSoup(self.client._get(url), "html.parser")
            self.meeting_months[month] = {
                link["data-event-id"]: link["href"]
                for link in soup.select(".maincalendar a[data-event-id][href]")
            }
        target = self.meeting_months[month].get(identity)
        if not target:
            return [unavailable], None
        target = safe_url(target)
        parsed = urlparse(target)
        params = parse_qs(parsed.query)
        if parsed.path != "/" or params.get("action") != ["bbb_calendar"] or not params.get("id"):
            return [unavailable], None
        page = BeautifulSoup(self.client._get(target), "html.parser")
        facts = []
        for label, selector in (
            ("Курс или организация", "#region-main .course__name"),
            ("Преподаватель", "#region-main .teacher__name"),
            ("Статус", "#region-main .bbb__calendar-message-block"),
        ):
            node = page.select_one(selector)
            if node and node.get_text(strip=True):
                facts.append(self._event_fact(label, node.get_text(" ", strip=True)))
        subscription = self._subscription_button(page)
        if subscription:
            self.meeting_subscriptions[identity] = target
        else:
            self.meeting_subscriptions.pop(identity, None)
        return facts or [unavailable], subscription[2] if subscription else None

    @staticmethod
    def _subscription_button(page):
        button = page.select_one("#region-main #subscribe_button[eventid][user]")
        if not button or button.has_attr("hidden") or "display:none" in re.sub(r"\s+", "", button.get("style", "")).lower():
            return None
        event_id, user_id = button["eventid"], button["user"]
        label = button.get_text(" ", strip=True).casefold()
        if not (event_id.isdecimal() and user_id.isdecimal() and label in {"подписаться", "отписаться"}):
            return None
        return event_id, user_id, label == "отписаться"

    def set_meeting_subscription(self, identity, subscribed):
        if not isinstance(identity, str) or not isinstance(subscribed, bool):
            raise SDOError("Некорректный запрос подписки")
        target = self.meeting_subscriptions.get(identity)
        if not target:
            raise SDOError("Сначала откройте карточку мероприятия")
        button = self._subscription_button(BeautifulSoup(self.client._get(target), "html.parser"))
        if not button:
            raise SDOError("СДО больше не предлагает подписку на это мероприятие")
        event_id, account, current = button
        _, user_id = self.client._message_context()
        if int(account) != user_id:
            raise SDOError("СДО вернула другой аккаунт для подписки")
        if current != subscribed:
            with self.client._request(
                "POST", "/local/bbbevents/ajax.php",
                data={"action": "subscribe", "eventid": event_id, "userid": account},
                headers={"X-Requested-With": "XMLHttpRequest"},
            ) as response:
                if response.text.strip() != ("1" if subscribed else "0"):
                    raise SDOError("СДО не подтвердила подписку. Откройте мероприятие заново.")
        return {"subscribed": subscribed}

    def lesson_pdf(self, url):
        return self.files.lesson_pdf(url, lambda: self.read("material", "", url))

    def read(self, section, program="", material_url="", prefer_local_pdf=False):
        if section == "teacher":
            url = safe_url(material_url)
            if urlparse(url).path != "/user/profile.php":
                raise SDOError("Ссылка на профиль преподавателя не поддерживается")
            contact = self.student_contact(url)
            return {"title": contact["name"], "contact": contact, "blocks": []}
        if section == "event":
            return self._event(material_url)
        if section == "recording":
            return self.library.detail(material_url)
        if section == "calendar_day":
            parsed = urlparse(safe_url(material_url))
            query = parse_qs(parsed.query)
            if parsed.path != "/calendar/view.php" or query.get("view") != ["day"]:
                raise SDOError("СДО не указала день календаря")
            html = self.client._get(material_url)
            soup = BeautifulSoup(html, "html.parser")
            heading = soup.select_one(".calendar-controls h2, #region-main h2")
            return {
                "title": heading.get_text(" ", strip=True) if heading else "События дня",
                "blocks": [], "events": [asdict(item) for item in parse_events(html)],
            }
        if section not in SECTION_SELECTORS:
            raise SDOError("Неизвестный раздел")
        if section in {"material", "webinars"} and material_url:
            url = safe_url(material_url)
        else:
            url = self._section_url(section, program)
        parsed = urlparse(url)
        if section == "material" and not parsed.path.startswith(("/mod/", "/message/index.php")):
            raise SDOError("Эта ссылка не является учебным материалом")
        if section == "webinars" and material_url:
            query = parse_qs(parsed.query)
            if parsed.path != "/" or query.get("action") != ["bbb_calendar"] or set(query) - {"action", "time", "view"}:
                raise SDOError("Некорректная ссылка календаря вебинаров")
        if section == "material":
            static_paths = {f"/mod/{name}/view.php" for name in ("page", "book", "nwresource", "gbooks", "resource")}
            query = parse_qs(parsed.query)
            identity = {key: values for key, values in query.items() if key != "forceview"}
            cacheable = parsed.path in static_paths and set(identity) <= {"id", "chapterid", "cmid"}
            canonical = parsed._replace(query=urlencode(sorted(identity.items()), doseq=True), fragment="").geturl()
            if prefer_local_pdf and parsed.path.startswith("/mod/") and self.files.cached_lesson_pdf(canonical):
                return {"localLessonPdf": canonical, "blocks": [], "url": url}
            cached = content_cache.entry(self.client.username, "lesson", canonical) if cacheable and self.client.username else None
            if cached:
                saved = content_cache.read(cached, 2_000_000)
                if saved:
                    try:
                        return json.loads(saved)
                    except (ValueError, UnicodeError):
                        pass
            response = self.client._authenticated_response(url, headers={"Cache-Control": "no-cache, no-store"})
            content_type = getattr(response, "headers", {}).get("Content-Type", "").split(";", 1)[0].strip().lower()
            if content_type == "application/pdf":
                pdf_target = safe_url(response.url)
                if not urlparse(pdf_target).path.lower().endswith(".pdf"):
                    pdf_target = url
                return {"title": "", "blocks": [{"tag": "a", "attrs": {"href": pdf_target},
                                                 "children": ["PDF"], "embeddedPdf": pdf_target}],
                        "forms": [], "url": url}
            if content_type.startswith("image/"):
                img_target = safe_url(response.url)
                filename = unquote(urlparse(img_target).path.rsplit("/", 1)[-1]) or "Изображение"
                return {"title": "", "blocks": [{"tag": "img", "attrs": {"src": img_target, "alt": filename}, "children": []}],
                        "forms": [], "url": url}
            if content_type and content_type not in {"text/html", "application/xhtml+xml", "text/plain"}:
                file_target = safe_url(response.url)
                filename = unquote(urlparse(file_target).path.rsplit("/", 1)[-1]) or "Файл"
                return {"title": "", "blocks": [
                    {"tag": "p", "attrs": {}, "children": [f"Этот материал СДО является файлом ({filename}). Откройте его через браузер на сайте СДО."]},
                    {"tag": "a", "attrs": {"href": file_target}, "children": [filename]},
                ], "forms": [], "url": url}
            soup = BeautifulSoup(response.text, "html.parser")
            if urlparse(response.url).path == "/message/index.php":
                return {"blocks": [], "contact": self.student_contact(response.url)}
            result = self._material(response.url, soup)
            resolved = urlparse(response.url)
            if cached and resolved.path in static_paths and not result["forms"] and result["blocks"]:
                snapshot = json.dumps(result, ensure_ascii=False).encode()
                if len(snapshot) <= 2_000_000 and b"sesskey" not in snapshot.lower():
                    content_cache.store(cached, snapshot)
            return result
        soup = BeautifulSoup(self.client._get(url), "html.parser")
        if section == "profile":
            return self._profile(soup, url)
        if section == "webinars":
            return self._webinars(soup, url)
        blocks = soup.select(SECTION_SELECTORS[section])
        if section == "documents":
            for block in blocks:
                for table in block.select("table"):
                    header = table.select_one("thead tr")
                    if not header:
                        continue
                    names = [cell.get_text(" ", strip=True) for cell in header.find_all(["th", "td"], recursive=False)]
                    if "Квитанции" in names and "Статус оплаты" in names:
                        keep = names.index("Статус оплаты") + 1
                        for row in table.select("tr"):
                            for cell in row.find_all(["td", "th"], recursive=False)[keep:]:
                                cell.decompose()
        if not blocks:
            raise SDOError("СДО не вернула содержимое этого раздела")
        return {
            "title": "",
            "blocks": [project_content(block, url) for block in blocks],
        }
