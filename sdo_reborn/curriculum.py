"""Read student-visible curriculum cards. Never resolve a course by its name or enrollment."""
import re
from copy import deepcopy
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlencode, urljoin, urlparse, urlunparse

from bs4 import BeautifulSoup
from .client import SDOError, safe_url

SEMESTER = re.compile(r"(?:выбран(?:ный)?\s*[:–—-]?\s*)?(?:семестр\s*№?\s*(\d{1,2})|(\d{1,2})\s*(?:-?[йый]+\s*)?семестр)(?:\s*\((?:выбран|текущий)\))?", re.I)
PARAMS = {"sem", "semester", "semestr", "semesterid", "semester_id", "semestr_id", "term"}
LOCKED = re.compile(r"\bдоступ\s+(?:к\s+семестру\s+)?закрыт\b", re.I)


def clean(text):
    return " ".join(str(text).replace("ё", "е").replace("Ё", "Е").split())


def text(tag):
    return tag.get_text(" ", strip=True) if tag else ""


def number(tag):
    match = SEMESTER.fullmatch(clean(text(tag)))
    return str(int(match.group(1) or match.group(2))) if match and int(match.group(1) or match.group(2)) else ""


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
        self.diagnostics = {}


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
    if parsed.path not in {"/", "/index.php"} or parsed.params or parsed.fragment or query.get("pid") != [pid]:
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
    if not form or form.get("method", "get").lower() != "get" or name not in PARAMS or (select.has_attr("onchange") and not re.fullmatch(r"\s*this\.form\.submit\(\)\s*;?\s*", str(select["onchange"]))):
        return ""
    action = _safe(form.get("action") or base, base)
    parsed = urlparse(action)
    if parsed.path not in {"/", "/index.php"} or parsed.params or parsed.fragment or len(form.select("select[name]")) != 1:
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


_TAGS = (
    "option, a, button, h2, h3, h4, h5, [aria-current], [aria-selected], "
    "[role=tab], [role=option], [role=combobox], [role=menuitem], "
    "[aria-controls], [data-bs-toggle], [data-toggle], .dropdown-toggle, "
    ".select2-selection__rendered, .filter-option-inner-inner, [data-url], [data-href]"
)
# Parsed as literal data only, never executed. Anything but a single redirect is rejected.
_REDIRECT = re.compile(r"""\s*(?:window\.)?location(?:\.href)?\s*=\s*(["'])([^"'\\<>]+)\1\s*;?\s*(?:return false;?\s*)?$""")


@dataclass
class Nav:
    links: dict = field(default_factory=dict)
    panes: dict = field(default_factory=dict)
    selected: str = ""
    signals: set = field(default_factory=set)
    controls: set = field(default_factory=set)
    options: set = field(default_factory=set)


def _navigation(page, pid, base):
    nav = Nav()
    candidates, urls, panes = {}, {}, {}
    root = page.select_one("#frontpage-available-course-list") or page.select_one("#region-main") or page
    def mark(n, signal):
        candidates.setdefault(n, set()).add(signal)

    tags = list(page.select(_TAGS))
    # A common dropdown uses a plain <div><small>Выбран</small>Семестр 3</div>
    # as its trigger. Require the exact *visible* label and a unique semester.
    for word in page.find_all(string=re.compile(r"^\s*Выбран(?:ный)?(?:\s*[:–—-].*|\s+семестр.*)?\s*$", re.I)):
        tag = word.parent
        for _ in range(3):
            if tag is None or tag.name in {"option","body","html","[document]"}:
                break
            if number(tag) and not _hidden(tag):
                mark(number(tag), "label")
                nav.controls.add("selectedLabel")
                break
            tag = tag.parent
    for tag in tags:
        if _hidden(tag):
            continue
        n = number(tag)
        if not n and tag.name != "option" and tag.get("aria-label"):
            m = SEMESTER.fullmatch(clean(tag["aria-label"]))
            if m and int(m.group(1) or m.group(2)):
                n = str(int(m.group(1) or m.group(2)))
        if not n:
            continue
        urls.setdefault(n, set())
        if tag.name == "option" and tag.find_parent("select"):
            nav.controls.add("nativeSelect")
            nav.options.add(n)
            if re.fullmatch(r"[0-9]+", str(tag.get("value", ""))):
                nav.controls.add("numericOption")
            select = tag.find_parent("select")
            if tag.has_attr("selected"):
                mark(n, "native")
            if select.get("onchange"):
                nav.controls.add("changeHandler")
            if select.find_parent("form"):
                nav.controls.add("form")
            if not disabled(tag):
                target = _semester_url(tag.get("value"), pid, base) or _form_option(select, tag, pid, base)
                if target:
                    urls[n].add(target)
            continue
        classes = set(tag.get("class", []))
        parent = tag.parent
        if (tag.get("aria-current") in {"page","true"} or tag.get("aria-selected") == "true"
                or "active" in classes or parent and parent.name == "li" and "active" in parent.get("class", [])):
            mark(n, "current")
        if (tag.get("role") == "combobox" or classes & {"dropdown-toggle","select2-selection__rendered","filter-option-inner-inner"}
                or tag.get("data-toggle") == "dropdown" or tag.get("data-bs-toggle") == "dropdown"):
            mark(n, "label")
            nav.controls.add("customSelector")
        if tag.name in {"h2","h3","h4","h5"} and not tag.find_parent(class_="columnGrid"):
            mark(n, "heading")
        if (tag.get("role") in {"option","menuitem","tab"} or "dropdown-item" in classes
                or tag.get("data-toggle") in {"tab","pill"} or tag.get("data-bs-toggle") in {"tab","pill"}):
            nav.options.add(n)
        if disabled(tag):
            continue
        action = tag.get("onclick") or ""
        if action and not _REDIRECT.fullmatch(action):
            nav.controls.add("customHandler")
            continue
        raw = _REDIRECT.fullmatch(action).group(2) if action else (
            tag.get("data-url") or tag.get("data-href") or tag.get("href"))
        target = _semester_url(raw, pid, base)
        if target:
            urls[n].add(target)
            nav.controls.add("planLink")
            nav.options.add(n)
        elif raw and str(raw).strip() not in {"#",""}:
            nav.controls.add("otherTarget")
        if (tag.get("role") == "tab" or tag.get("data-toggle") in {"tab","pill"}
                or tag.get("data-bs-toggle") in {"tab","pill"}):
            nav.controls.add("tab")
            ref = tag.get("aria-controls")
            if not ref:
                fragment = tag.get("data-bs-target") or tag.get("data-target") or tag.get("href") or ""
                ref = fragment[1:] if fragment.startswith("#") else ""
            if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.:-]{0,100}", ref or ""):
                continue
            hits = root.find_all(id=ref, limit=2)
            if len(hits) != 1:
                continue
            pane = hits[0]
            if ((pane.get("role") != "tabpanel" and "tab-pane" not in pane.get("class", []))
                     or _hidden(pane.parent) or pane.has_attr("inert") or pane.has_attr("disabled")
                     or pane.get("aria-disabled") == "true" or set(pane.get("class", [])) & {"disabled","locked"}
                     or pane.find_parent(class_="columnGrid")):
                continue
            panes.setdefault(n, {})[ref] = pane
            if "active" in pane.get("class", []) and not _hidden(pane):
                mark(n, "tab")
    nav.links = {n: next(iter(v)) if len(v)==1 else "" for n,v in urls.items()}
    for n, refs in panes.items():
        if len(refs)==1 and sum(1 for v in panes.values() if next(iter(refs)) in v)==1:
            nav.panes[n]=next(iter(refs.values()))
    if len(candidates)==1:
        nav.selected, nav.signals = next(iter(candidates.items()))
        nav.links.setdefault(nav.selected, "")
    else:
        nav.signals = set().union(*candidates.values()) if candidates else set()
    return nav


def _read_scope(root, pid, semester, url):
    if any(LOCKED.search(clean(str(label))) and not _hidden(label.parent)
           and not label.parent.find_parent(class_="columnGrid")
           and "columnGrid" not in label.parent.get("class", [])
           for label in root.find_all(string=LOCKED)):
        return [], "locked"
    cards, partial = _cards(root, pid, semester, url)
    if cards:
        return cards, "partial" if partial else "loaded"
    for label in root.find_all(string=True):
        if not _hidden(label.parent) and clean(label).casefold().rstrip(".") in {
            "нет дисциплин","в этом семестре нет дисциплин","в этом семестре дисциплин нет","дисциплины отсутствуют"
        }:
            return [], "empty"
    return [], "unavailable"


def _declared_pane(pane):
    # A real, enabled, labelled tab explicitly targets this one panel. Normalise
    # ONLY the inactive wrapper, never reveal nested hidden cards/restricted tabs.
    root = deepcopy(pane)
    if "active" not in root.get("class", []):
        root["class"] = [*root.get("class", []), "active"]
    root.attrs.pop("hidden", None)
    root.attrs.pop("aria-hidden", None)
    return root


def parse_plan(client, soup, pid, base):
    nav = _navigation(soup, pid, base)
    current = nav.selected
    if current and current in nav.panes:
        scope = _declared_pane(nav.panes[current])
    else:
        scope = soup.select_one("#frontpage-available-course-list") or soup.select_one("#region-main") or soup
        if nav.panes:
            # Labeled panels are read once with their own semester; don't duplicate
            # or classify them as unassigned if the initial selection is ambiguous.
            scope = deepcopy(scope)
            pane_ids = {pane.get("id") for pane in nav.panes.values()}
            for pane in scope.select("[id]"):
                if pane.get("id") in pane_ids:
                    pane.decompose()
    rows, kind = _read_scope(scope, pid, current, base)
    result = CurriculumRows(rows, selected=current)
    states, sources, reasons = {}, {}, {}
    def record(n, state, source, reason=""):
        states[n] = state
        sources[n] = source
        reasons[n] = reason or ("confirmed" if state in {"loaded","empty","locked"} else "unsupported_content")
    if current:
        record(current, kind, "page")
    # Only already provided panels and explicit same-program, read-only links.
    visited = {base}
    for sem, url in nav.links.items():
        if sem == current:
            continue
        if sem in nav.panes:
            extra, state = _read_scope(_declared_pane(nav.panes[sem]), pid, sem, base)
            record(sem, state, "panel")
            result.extend(extra)
            continue
        if not url or url in visited or len(visited) >= 24:
            record(sem, "unavailable", "none", "limit" if len(visited)>=24 and url else "no_read_link")
            continue
        visited.add(url)
        try:
            page = BeautifulSoup(client._get(url), "html.parser")
            actual = _navigation(page, pid, url)
            if actual.selected != sem:
                record(sem, "unavailable", "get", "response_mismatch")
                continue
            target = (_declared_pane(actual.panes[sem]) if sem in actual.panes else
                      page.select_one("#frontpage-available-course-list") or page.select_one("#region-main") or page)
            extra, state = _read_scope(target, pid, sem, url)
        except SDOError:
            record(sem, "unavailable", "get", "read_failed")
            continue
        record(sem, state, "get")
        result.extend(extra)
    messages = {"locked":"Доступ закрыт по учебному плану", "unavailable":"Не удалось подтвердить данные семестра",
                "empty":"В этом семестре нет дисциплин", "partial":"Данные семестра получены не полностью", "loaded":""}
    result.semesters = [{"semester": n, "status": state, "reason": reasons[n], "selected": n == current,
                         "message": messages[state]} for n,state in states.items()]
    # A heading alone confirms *which page* is open, but not how many semesters exist.
    result.complete = bool(current and current in nav.links and nav.options and (len(nav.links)>1 or current in nav.options)
                           and all(s in {"loaded","locked","empty"} for s in states.values()))
    # Export schema only. No raw HTML, attribute names/values, URLs, credentials,
    # program/course IDs, names, actual grades, title, or navigation history.
    result.diagnostics = {"format":"osek-plan-1", "selectedSemester": current, "visibleCards":len(rows),
                          "selectionSignals":sorted(nav.signals), "controlKinds": sorted(nav.controls),
                          "semesters":[{"semester":n,"state":state,"source":sources[n],"reason":reasons[n]}
                                       for n,state in states.items()]}
    return result
