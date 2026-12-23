"""Read student-visible curriculum cards. Never resolve a course by its name or enrollment."""
import re
from urllib.parse import parse_qs, urlencode, urljoin, urlparse, urlunparse

from bs4 import BeautifulSoup
from .client import BASE, SDOError, safe_url

SEMESTER = re.compile(r"(?:выбран\s*[:–-]?\s*)?(?:семестр\s*№?\s*(\d{1,2})|(\d{1,2})\s*(?:-й\s*)?семестр)", re.I)
PARAMS = {"sem", "semester", "semestr", "semesterid", "semester_id", "semestr_id", "term"}
LOCKED = re.compile(r"\bдоступ\s+(?:к\s+семестру\s+)?закрыт\b", re.I)


def clean(text):
    return " ".join(str(text).replace("ё", "е").replace("Ё", "Е").split())


def text(tag):
    return tag.get_text(" ", strip=True) if tag else ""


def number(tag):
    match = SEMESTER.fullmatch(clean(text(tag)))
    return str(int(match.group(1) or match.group(2))) if match else ""


def _hidden(tag):
    for node in [tag, *tag.parents]:
        styles = str(node.get("style", "")).lower().replace(" ", "")
        classes = set(node.get("class", []))
        if (node.has_attr("hidden") or node.get("aria-hidden") == "true"
                or classes & {"d-none","hidden"} or ("tab-pane" in classes and "active" not in classes)
                or "display:none" in styles or "visibility:hidden" in styles
                or node.name in {"script","style","template","noscript"}):
            return True
    return False


def disabled(tag):
    for node in [tag, *tag.parents]:
        styles = str(node.get("style", "")).lower().replace(" ", "")
        if (node.has_attr("disabled") or node.has_attr("inert") or node.has_attr("hidden")
                or str(node.get("aria-disabled", "")).lower() == "true"
                or str(node.get("aria-hidden", "")).lower() == "true"
                or set(node.get("class", [])) & {"disabled", "locked", "d-none", "hidden"}
                or any(k in styles for k in ("display:none", "pointer-events:none", "visibility:hidden"))):
            return True
    return False


def status(grade):
    # Read the grade label, not the coloured badge for the type of examination.
    value = clean(grade).casefold().strip(" .:;")
    if value in {"зачтено","зачтен","отлично","хорошо","удовлетворительно","сдано","сдан","3","4","5"}:
        return "completed"
    if value in {"не зачтено","незачтено","не зачтен","не сдано","не сдан","неудовлетворительно",
                 "задолженность","академическая задолженность","2"}:
        return "debt"
    if value in {"просрочено","просрочен","срок истек","срок сдачи истек"}:
        return "overdue"
    if value in {"в процессе изучения","в процессе обучения","изучается"}:
        return "active"
    return "unknown"


class CurriculumRows(list):
    def __init__(self, iterable=(), *, semesters=(), complete=False, selected=""):
        super().__init__(iterable)
        self.semesters = list(semesters)
        self.complete = complete
        self.selected = selected


def _safe(href, base):
    try:
        return safe_url(urljoin(base, str(href))) if href else ""
    except (ValueError, SDOError):
        return ""


def course_link(link, pid, base):
    if not link or disabled(link) or link.has_attr("onclick"):
        return "", ""
    href = _safe(link.get("href"), base)
    parts = urlparse(href)
    query = parse_qs(parts.query, keep_blank_values=True)
    identity = query.get("id", [])
    if (parts.path != "/course/view.php" or parts.params or parts.fragment or set(query) - {"id","pid"}
            or len(identity) != 1 or not re.fullmatch(r"[0-9]{1,16}", identity[0])
            or int(identity[0]) <= 1 or ("pid" in query and query["pid"] != [pid])):
        return "", ""
    return href, identity[0]


def _cards(root, pid, sem, base):
    rows = []
    unparsed = False
    for card in root.select(".columnGrid"):
        if _hidden(card):
            continue
        heading = card.select_one("h5")
        if not text(heading):
            unparsed = True
            continue
        teacher = card.select_one(".course-teacher-plan-name")
        teacher_link = teacher.select_one('a[href*="/user/profile.php"]') if teacher else None
        avatar = card.select_one("img.userpicture[src]")
        grade = text(card.select_one(".rate-span"))
        state = status(grade)
        candidates = [course_link(link, pid, base) for link in heading.select("a[href]")]
        links = set(pair for pair in candidates if pair[0])
        href, cid = next(iter(links)) if len(links) == 1 else ("", "")
        granted = bool(href and not LOCKED.search(clean(text(card))))
        rows.append({"title": text(heading), "program": pid, "semester": sem, "grade": grade,
                     "status": state, "accessible": granted, "readOnly": granted and state == "completed", "url": href if granted else "",
                     "course_id": cid if granted else "", "teacher": text(teacher),
                     "teacher_url": _safe(teacher_link.get("href"), base) if teacher_link else "",
                     "teacher_avatar": _safe(avatar.get("src"), base) if avatar else "",
                     "hours": text(card.select_one(".time-span")), "control": text(card.select_one(".control-div"))})
    return rows, unparsed


def _semester_url(href, pid, base):
    url = _safe(href, base)
    parsed = urlparse(url)
    query = parse_qs(parsed.query, keep_blank_values=True)
    if parsed.path != "/" or parsed.params or parsed.fragment or query.get("pid") != [pid]:
        return ""
    keys = set(query) - {"pid"}
    if (len(keys) != 1 or not keys <= PARAMS
            or any(len(values) != 1 or not re.fullmatch(r"[0-9]{1,16}", values[0]) for values in query.values())):
        return ""
    return url


def _form_option(select, opt, pid, base):
    # A numerical option by itself is not a request. Only submit an actual visible,
    # same-program GET selector with explicitly supplied, numeric read-only fields.
    form = select.find_parent("form")
    name = select.get("name")
    if not form or form.get("method", "get").lower() != "get" or name not in PARAMS or select.has_attr("onchange"):
        return ""
    action = _safe(form.get("action") or base, base)
    parsed = urlparse(action)
    if parsed.path != "/" or parsed.params or parsed.fragment or len(form.select("select[name]")) != 1:
        return ""
    fields = {}
    for control in form.select("input[name],button[name],textarea[name]"):
        key = control.get("name")
        if (control.name != "input" or control.get("type","").lower() != "hidden" or key != "pid"
                or key in fields or control.get("value") != pid):
            return ""
        fields[key] = pid
    if fields.get("pid") != pid:
        return ""  # An HTML GET form replaces the action query string.
    fields[name] = opt.get("value", "")
    return _semester_url(urlunparse(parsed._replace(query=urlencode(fields))), pid, base)


def _navigation(root, pid, base):
    """Report only the visible site's links, not a series of constructed semester IDs."""
    targets, selected = {}, set()
    for tag in root.select("option, a, button, h2, h3, h4, h5, [aria-current]"):
        if _hidden(tag):
            continue
        n = number(tag)
        if not n:
            continue
        if tag.name == "option" and tag.find_parent("select"):
            select = tag.find_parent("select")
            if tag.has_attr("selected"):
                selected.add(n)
            target = _semester_url(tag.get("value"), pid, base)
            if not target:
                target = _form_option(select, tag, pid, base)
            targets[n] = target if not disabled(tag) else ""
        elif tag.name in {"a", "button"}:
            if ("active" in tag.get("class", []) or tag.get("aria-current") in {"page","true"}
                    or tag.get("aria-selected") == "true" or tag.get("aria-expanded") in {"true","false"}
                    and tag.name == "button" and not tag.has_attr("href")):
                selected.add(n)
            target = _semester_url(tag.get("href"), pid, base) if tag.name == "a" else ""
            if target and not disabled(tag) and not tag.has_attr("onclick"):
                targets[n] = target
            else:
                targets.setdefault(n, "")
        elif tag.name in {"h2","h3","h4","h5"}:
            selected.add(n)
    return targets, next(iter(selected)) if len(selected) == 1 else ""


def parse_plan(client, soup, pid, base):
    result = CurriculumRows()

    def inspect(page, url, expected=""):
        root = page.select_one("#frontpage-available-course-list") or page.select_one("#region-main") or page
        # Some templates put the selector above the content region.
        nav, selected = _navigation(page, pid, url)
        n = selected or (expected if not nav else "")
        if expected and selected != expected:
            return nav, "", [], "unavailable"
        # A visible, plan-level lock outranks markup still present behind the notice.
        if any(LOCKED.search(clean(str(label))) and not _hidden(label.parent)
               and not label.parent.find_parent(class_="columnGrid")
               and "columnGrid" not in label.parent.get("class", [])
               for label in root.find_all(string=LOCKED)):
            return nav, n, [], "locked"
        cards, partial = _cards(root, pid, n, url)
        if cards:
            return nav, n, cards, "partial" if partial else "loaded"
        if any(clean(label).casefold().rstrip(".") in {"нет дисциплин", "в этом семестре нет дисциплин",
                                                        "в этом семестре дисциплин нет", "дисциплины отсутствуют"}
               for label in root.stripped_strings) and not root.select_one(".columnGrid"):
            return nav, n, [], "empty"
        return nav, n, [], "unavailable"

    targets, current, rows, kind = inspect(soup, base)
    result.extend(rows)
    result.selected = current
    states = {}
    if current:
        states[current] = kind
    # Keep a read budget independent of any numbers in the selector.
    visited = {base}
    for sem, url in targets.items():
        if sem == current:
            continue
        if not url or url in visited or len(visited) >= 24:
            states[sem] = "unavailable"
            continue
        visited.add(url)
        try:
            page = BeautifulSoup(client._get(url), "html.parser")
            _, actual, extra, state = inspect(page, url, sem)
        except SDOError:
            states[sem] = "unavailable"
            continue
        # No guessing if a GET redirected or returned the default semester instead.
        if actual != sem:
            states[sem] = "unavailable"
            continue
        states[sem] = state
        result.extend(extra)
    messages = {"locked":"Доступ закрыт по учебному плану", "unavailable":"Не удалось подтвердить данные семестра",
                "empty":"В этом семестре нет дисциплин", "partial":"Данные семестра получены не полностью", "loaded":""}
    result.semesters = [{"semester": n, "status": state, "selected": n == current, "message": messages[state]} for n,state in states.items()]
    result.complete = bool(current and targets and current in targets and kind in {"loaded","locked","empty"}
                           and all(s in {"loaded","locked","empty"} for s in states.values()))
    return result
