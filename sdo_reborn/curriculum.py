"""Read student-visible curriculum cards. Never resolve a course by its name or enrollment."""
import re
from copy import deepcopy
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlencode, urljoin, urlparse, urlunparse

from bs4 import BeautifulSoup
from .client import SDOError, safe_url
from .plan_periods import DateMenu, merge_interval_rows, own_ids, period_route, semester_span, visible_intervals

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


def confirmed_row_key(row):
    # Identity of the exact *visible link and disposition*, not just its subject name.
    return tuple(row.get(k,"") for k in ("program","semester","title","course_id","url","accessible",
                                          "status","readOnly","teacher","teacher_url"))


class CurriculumRows(list):
    def __init__(self, iterable=(), *, semesters=(), complete=False, selected="", semester_period=None):
        super().__init__(iterable)
        self.semesters = list(semesters)
        self.complete = complete
        self.selected = selected
        self.semester_period = semester_period
        self.diagnostics = {}
        # Internal only; the Bridge exports list(items), not these routing hints.
        self.period_contexts = {}
        self.proven_partial = set()
        self.unsafe_semesters = set()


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


def teacher_profile_id(href):
    parsed=urlparse(href)
    fields=parse_qs(parsed.query,keep_blank_values=True)
    if (parsed.scheme!="https" or parsed.netloc!="sdo.i-spo.ru" or parsed.path!="/user/profile.php"
            or parsed.params or parsed.fragment or set(fields)-{"id","course","pid"} or not fields.get("id")
            or any(len(v)!=1 or not re.fullmatch(r"[0-9]{1,16}",v[0]) for v in fields.values())):
        return ""
    return fields["id"][0] if re.fullmatch(r"[1-9][0-9]{0,15}",fields["id"][0]) else ""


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
        teacher_links={url for a in teacher.select("a[href]") if not disabled(a) and not a.has_attr("onclick")
                       and (url:=_safe(a["href"],base)) and teacher_profile_id(url)} if teacher else set()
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
                     "teacher_url": next(iter(teacher_links)) if len(teacher_links)==1 else "",
                     "teacher_avatar": _safe(avatar.get("src"), base) if avatar else "",
                     "hours": text(card.select_one(".time-span")), "control": text(card.select_one(".control-div"))})
    return rows, unparsed


def _semester_url(href, pid, base):
    url = _safe(href, base)
    parsed = urlparse(url)
    query = parse_qs(parsed.query, keep_blank_values=True)
    if (str(href or "").lstrip().startswith("#") or parsed.path not in {"/", "/index.php"}
            or parsed.params or query.get("pid") != [pid]):
        return ""
    keys = set(query) - {"pid"}
    if (len(keys) != 1 or not keys <= PARAMS
            or any(len(values) != 1 or not re.fullmatch(r"[0-9]{1,16}", values[0]) for values in query.values())):
        return ""
    # A document anchor on an otherwise proven plan GET is not sent over HTTP;
    # strip it locally. A bare #fragment alone must never become a request.
    return urlunparse(parsed._replace(fragment=""))


# Only known parameter *names* may appear in diagnostics. An extra alias in this
# list describes a link; it does not authorize requests for that parameter.
_DIAGNOSTIC_KEYS = PARAMS | {"id", "sid", "s", "semid", "period", "periodid", "termid", "viewuser", "intervalid"}
def _target_shape(raw, via, pid, base):
    """Report the shape of one visible control, never a URL, value, ID or handler."""
    shape = {"via": via, "kind": "absent", "hints": []}
    value = str(raw or "").strip()
    if not value:
        return shape
    if len(value) > 2048:
        shape["kind"] = "unclassified"
        return shape
    if value.startswith("#") or value.lower().startswith("javascript:"):
        shape["kind"] = ("placeholder" if value == "#" else "fragment") if value.startswith("#") else "script"
        return shape
    if via == "option" and re.fullmatch(r"[0-9]+", value):
        shape["kind"] = "numericOption"
        return shape
    url = _safe(value, base)
    if not url:
        shape["kind"] = "outsideOrInvalid"
        return shape
    parsed = urlparse(url)
    shape["kind"] = {"/": "root", "/index.php": "index"}.get(parsed.path, "otherPath")
    try:
        query = parse_qs(parsed.query, keep_blank_values=True, max_num_fields=24)
    except ValueError:
        shape["hints"] = ["tooManyFields"]
        return shape
    flags = set()
    flags.add("programAbsent" if "pid" not in query else
              "programMatches" if query["pid"] == [pid] else "programDiffers")
    for key in query:
        if key == "pid":
            continue
        flags.add(key if key in _DIAGNOSTIC_KEYS else "otherKey")
    values = [v for vals in query.values() for v in vals]
    if values:
        numeric = [bool(re.fullmatch(r"[0-9]{1,16}", v)) for v in values]
        flags.add("numericValues" if all(numeric) else "mixedValues" if any(numeric) else "nonNumericValues")
    if any(len(vals)>1 for vals in query.values()):
        flags.add("repeatedKey")
    if parsed.fragment:
        flags.add("hasFragment")
    if parsed.params:
        flags.add("pathParameters")
    shape["hints"] = sorted(flags)
    return shape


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
    targets: dict = field(default_factory=dict)
    periods: dict = field(default_factory=dict)
    blocked: dict = field(default_factory=dict)

    def observe(self, n, via, kind=None, shape=None):
        target = shape if shape is not None else {"via": via, "kind": kind, "hints": []}
        bucket = self.targets.setdefault(n, [])
        if target not in bucket and len(bucket) < 6:
            bucket.append(target)


def _navigation(page, pid, base, viewer=""):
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
            if disabled(tag):
                nav.observe(n, "option", "disabled")
            else:
                nav.observe(n, "option", shape=_target_shape(tag.get("value"), "option", pid, base))
                form = select.find_parent("form")
                if form:
                    if str(form.get("method", "get")).lower() == "get":
                        nav.observe(n, "getForm", shape=_target_shape(form.get("action") or base, "getForm", pid, base))
                    else:
                        nav.observe(n, "form", "nonGet")
                if select.get("onchange"):
                    nav.observe(n, "change", "handler")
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
            nav.observe(n, "control", "dropdown")
        if tag.name in {"h2","h3","h4","h5"} and not tag.find_parent(class_="columnGrid"):
            mark(n, "heading")
        if (tag.get("role") in {"option","menuitem","tab"} or "dropdown-item" in classes
                or tag.get("data-toggle") in {"tab","pill"} or tag.get("data-bs-toggle") in {"tab","pill"}):
            nav.options.add(n)
        if disabled(tag):
            nav.observe(n, "control", "disabled")
            continue
        action = tag.get("onclick") or ""
        if action and not _REDIRECT.fullmatch(action):
            nav.controls.add("customHandler")
            nav.observe(n, "click", "handler")
            continue
        if action:
            raw, via = _REDIRECT.fullmatch(action).group(2), "literalRedirect"
        else:
            via = next((name for name in ("data-url", "data-href", "href") if tag.get(name)), "control")
            raw = tag.get(via) if via != "control" else None
        if raw:
            nav.observe(n, via, shape=_target_shape(raw, via, pid, base))
        target = _semester_url(raw, pid, base)
        # Evidence from actual college markup: labelled, enabled, direct semester anchors.
        # Neither an interval date nor the same URL pasted into JS/data attributes is a switcher.
        if not target and tag.name=="a" and via=="href":
            personal = period_route(raw, base)
            if personal:
                _,(program,account,period,interval)=personal
                if program != pid or viewer != account:
                    nav.blocked[n] = "account_unconfirmed" if not viewer else "scope_mismatch"
                else:
                    nav.periods.setdefault(n,set()).add(period)
                    target = personal[0]
        if target:
            urls[n].add(target)
            nav.controls.add("planLink")
            nav.options.add(n)
        elif raw and str(raw).strip() not in {"#",""}:
            nav.controls.add("otherTarget")
        if (tag.get("role") == "tab" or tag.get("data-toggle") in {"tab","pill"}
                or tag.get("data-bs-toggle") in {"tab","pill"}):
            nav.controls.add("tab")
            nav.observe(n, "control", "tab")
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
    for n, periods in nav.periods.items():
        # An opaque period must not be assigned to different semester labels.
        if len(periods)!=1 or any(n!=k and periods & vals for k,vals in nav.periods.items()):
            nav.blocked[n]="period_conflict"
            nav.links[n]=""
        elif not nav.links[n] and n not in nav.blocked:
            # Multiple different dates are not alternative semester numbers. Prefer the
            # one explicit semester-level href when available; do not strip an interval to create one.
            general=[u for u in urls[n] if (v:=period_route(u,base)) and not v[1][3]]
            if len(general)==1 and all(period_route(u,base) for u in urls[n]):
                nav.links[n]=general[0]
            else:
                nav.blocked[n]="period_conflict"
    for n in nav.blocked: nav.links[n]=""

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


def _period_confirmation(nav, sem, expected, active):
    if nav.selected!=sem or sem in nav.blocked:
        return False
    labelled = nav.periods.get(sem, set())
    # The active date belongs to the displayed period, not to the local choice.
    # Require explicit corroboration from the page (never trust the request URL alone).
    return bool((active or labelled) and (not active or active=={expected})
                and (not labelled or labelled=={expected}))


PLAN_GET_BUDGET = 24  # initial plan counts once; both kinds of explicit link share the remaining budget


def _interval_rows(client, pid, viewer, sem, period, start_rows, start_state, menu, visited, proven):
    """Only the fixed menu of this already verified semester; never invent or recurse into new routes."""
    if start_state == "locked":
        return start_rows,start_state,""  # the SEMESTER explicitly denied access
    links=menu.links.get(period,{})
    if not links:
        if menu.unverified and start_state in {"loaded","empty"}:
            if len(menu.active)==1 and menu.active_periods=={period}:
                proven.update(confirmed_row_key(r) for r in start_rows if r.get("url") or r.get("teacher_url"))
            return start_rows,"partial","separate_intervals"
        return start_rows,start_state,""
    active_ids={i for p,i in menu.active if p==period}
    if len(active_ids)>1:
        return [],"unavailable","period_conflict"
    covered=set(); contradicted=False
    groups=[]; observed=set(); incomplete=menu.unverified or bool(set(menu.links)-{period})
    if len(active_ids)==1 and menu.active=={(period,next(iter(active_ids)))}:
        covered.update(active_ids);groups.append(start_rows);observed.add(start_state)
        if start_state not in {"loaded","empty","locked"}:incomplete=True
    if len(links)==1 and set(links)==covered and not incomplete:
        return start_rows,start_state,""
    for iid,href in links.items():
        if iid in covered:continue
        if len(visited)>=PLAN_GET_BUDGET or href in visited:
            incomplete=True;continue
        visited.add(href)
        try:
            page=BeautifulSoup(client._get(href),"html.parser")
            ids=own_ids(page)
            nav=_navigation(page,pid,href,viewer)
            check=visible_intervals(page,pid,viewer,href,_hidden,disabled)
            if ((ids and ids!={viewer}) or not _period_confirmation(nav,sem,period,check.active_periods)
                    or check.active!={(period,iid)}):
                # Never borrow rows from a date the server didn't select. A missing/ignored
                # future date doesn't overturn a previously verified *different* date;
                # a conflicting signed-in user, however, invalidates the entire lookup.
                if ids and ids!={viewer}:contradicted=True
                incomplete=True;continue
            if (check.unverified or set(check.links)-{period} or
                    set(check.links.get(period,{}))-set(links)):
                incomplete=True  # do not recursively crawl a changing menu
            root=(_declared_pane(nav.panes[sem]) if sem in nav.panes else
                  page.select_one("#frontpage-available-course-list") or page.select_one("#region-main") or page)
            rows,state=_read_scope(root,pid,sem,href)
            if state not in {"loaded","locked","empty","partial"}:
                incomplete=True;continue
            if state=="partial":incomplete=True
            covered.add(iid);observed.add(state);groups.append(rows)
        except SDOError:
            incomplete=True
    if not covered:
        display=[dict(r,accessible=False,readOnly=False,url="",course_id="",teacher_url="",teacher_avatar="") for r in start_rows]
        return display,"partial" if display else "unavailable","separate_intervals"
    verified_rows={confirmed_row_key(r) for group in groups for r in group if r.get("url") or r.get("teacher_url")}
    if not active_ids and start_rows and incomplete:
        # Keep visible initial cards as display only if their specific interval was never confirmed.
        groups.append([dict(r,accessible=False,readOnly=False,url="",course_id="",teacher_url="",teacher_avatar="") for r in start_rows])
    merged,conflict=merge_interval_rows(groups)
    if incomplete or conflict or set(links)-covered:
        if not conflict and not contradicted:
            proven.update(k for row in merged if (k:=confirmed_row_key(row)) in verified_rows)
        return merged,"partial","period_conflict" if conflict or contradicted else "separate_intervals"
    return merged,"loaded" if merged else ("locked" if observed=={"locked"} else "empty"),""


def parse_plan(client, soup, pid, base, *, viewer="", only_context=None, only_semester=""):
    nav = _navigation(soup, pid, base, viewer)
    menu=visible_intervals(soup,pid,viewer,base,_hidden,disabled)
    active=menu.active_periods
    pending_intervals={}
    semester_rows={}
    current = nav.selected
    wanted=only_semester
    # A cached ordinal can select a view, never identify a route or an account.
    # Re-derive opaque periods from the current student's newly read menu.
    if wanted and (not viewer or viewer=="!" or wanted in nav.blocked or
                   (wanted not in nav.links and wanted!=current)):
        unavailable=CurriculumRows()
        if viewer=="!" or wanted in nav.blocked:unavailable.unsafe_semesters.add(wanted)
        return unavailable
    if only_context is not None:
        # A previous live response is a routing hint, never permission to replay
        # a saved link. This is a freshly fetched root of the same program.
        expected_pid, expected_user, wanted, expected_period=only_context
        if viewer!=expected_user or pid!=expected_pid or wanted in nav.blocked:
            return CurriculumRows()
        if current==wanted:
            if not _period_confirmation(nav,wanted,expected_period,active):
                return CurriculumRows()
        else:
            offered=period_route(nav.links.get(wanted),base)
            if not offered or offered[1][:3]!=(pid,viewer,expected_period):
                return CurriculumRows()  # removed, disabled, ambiguous or different semester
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
    rows, kind = _read_scope(scope, pid, current, base) if not wanted or wanted==current else ([], "unavailable")
    result = CurriculumRows(rows, selected=current)
    result.unsafe_semesters.update(nav.blocked)
    states, sources, reasons = {}, {}, {}
    def record(n, state, source, reason=""):
        states[n] = state
        sources[n] = source
        reasons[n] = reason or ("confirmed" if state in {"loaded","empty","locked"} else "unsupported_content")
    current_periods = nav.periods.get(current,set())
    invalid_current = viewer=="!" or (current and current in nav.blocked and nav.blocked[current] in {"scope_mismatch","period_conflict"}) or (
        current_periods and not _period_confirmation(nav,current,next(iter(current_periods)),active))
    if invalid_current:
        result.clear()
        if current:
            record(current,"unavailable","page","scope_mismatch" if viewer=="!" else "period_conflict")
    elif current:
        record(current,kind,"page")
        period=next(iter(current_periods or active),"")
        span = semester_span(menu, period)
        if span:
            result.semester_period = {"semester": current, **span}
        if (not wanted or wanted==current) and period and viewer and _period_confirmation(nav,current,period,active):
            pending_intervals[current]=(period,menu,"page")
    elif not wanted:
        span = semester_span(menu)
        if span:
            result.semester_period = {"semester": "", **span}
    # Only already provided panels and explicit same-program, read-only links.
    semester_rows[current]=list(result)
    visited = {base}
    for sem, url in nav.links.items():
        if sem == current or (wanted and sem!=wanted):
            continue
        if viewer=="!":
            record(sem, "unavailable", "none", "scope_mismatch")
            continue
        if sem in nav.panes:
            extra, state = _read_scope(_declared_pane(nav.panes[sem]), pid, sem, base)
            record(sem, state, "panel")
            semester_rows[sem]=extra
            continue
        if not url or url in visited or len(visited) >= PLAN_GET_BUDGET:
            record(sem, "unavailable", "none", "limit" if len(visited)>=PLAN_GET_BUDGET and url else nav.blocked.get(sem, "no_read_link"))
            continue
        visited.add(url)
        try:
            page = BeautifulSoup(client._get(url), "html.parser")
            actual = _navigation(page, pid, url, viewer)
            bound = period_route(url,base)
            date_menu=visible_intervals(page,pid,viewer,url,_hidden,disabled) if bound else DateMenu()
            active_on_page=date_menu.active_periods
            if (only_semester or viewer) and (own:=own_ids(page)) and own!={viewer}:
                record(sem, "unavailable", "get", "scope_mismatch")
                continue
            if bound:
                ids = own_ids(page)
                if ((ids and ids!={viewer}) or not _period_confirmation(actual,sem,bound[1][2],active_on_page)
                        or (bound[1][3] and date_menu.active!={bound[1][2:]})):
                    record(sem, "unavailable", "get", "scope_mismatch" if ids and ids!={viewer} else "period_conflict")
                    continue
            if actual.selected != sem:
                record(sem, "unavailable", "get", "response_mismatch")
                continue
            target = (_declared_pane(actual.panes[sem]) if sem in actual.panes else
                      page.select_one("#frontpage-available-course-list") or page.select_one("#region-main") or page)
            extra, state = _read_scope(target, pid, sem, url)
        except SDOError:
            record(sem, "unavailable", "get", "read_failed")
            continue
        record(sem,state,"get")
        semester_rows[sem]=extra
        if bound:pending_intervals[sem]=(bound[1][2],date_menu,"get")
    # Reserve the budget for semester navigation before reading interval-specific views.
    for sem,(period,dates,src) in pending_intervals.items():
        merged,state,reason=_interval_rows(client,pid,viewer,sem,period,semester_rows[sem],states[sem],dates,visited,result.proven_partial)
        semester_rows[sem]=merged
        record(sem,state,src,reason)
        if state in {"loaded","empty","locked"}:
            result.period_contexts[sem]=(pid,viewer,sem,period)
    result[:]=[r for group in semester_rows.values() for r in group]
    messages = {"locked":"Доступ закрыт по учебному плану", "unavailable":"Не удалось подтвердить данные семестра",
                "empty":"В этом семестре нет дисциплин", "partial":"Данные семестра получены не полностью", "loaded":""}
    details={"account_unconfirmed":"Не удалось подтвердить, что ссылка ведёт в ваш учебный план.",
             "scope_mismatch":"Ссылка или страница не соответствует выбранному учебному плану.",
             "period_conflict":"Сайт не подтвердил, что страница относится к выбранному периоду.",
             "separate_intervals":"Не все данные этого семестра удалось подтвердить."}
    result.semesters = [{"semester": n, "status": state, "reason": reasons[n], "selected": n == current,
                         "message": details.get(reasons[n],messages[state])} for n,state in states.items()]
    # A heading alone confirms *which page* is open, but not how many semesters exist.
    result.complete = bool(not wanted and current and current in nav.links and nav.options and (len(nav.links)>1 or current in nav.options)
                           and all(s in {"loaded","locked","empty"} for s in states.values()))
    # Export schema only. No raw HTML, attribute names/values, URLs, credentials,
    # program/course IDs, names, actual grades, title, or navigation history.
    result.diagnostics = {"format":"osek-plan-2", "selectedSemester": current, "visibleCards":len(rows),
                          "selectionSignals":sorted(nav.signals), "controlKinds": sorted(nav.controls),
                          "semesters":[{"semester":n,"state":state,"source":sources[n],"reason":reasons[n],
                                        "targets":nav.targets.get(n, [])}
                                       for n,state in states.items()]}
    return result
