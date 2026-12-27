"""Read-only, account-scoped semester links explicitly supplied by the college UI."""
import re
from collections import Counter, defaultdict
from datetime import date
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urljoin, urlparse, urlunparse
from .client import BASE, SDOError, safe_url

ID = re.compile(r"[1-9][0-9]{0,15}\Z")
DATES = re.compile(r"\d{2}\.\d{2}\.\d{4}\s*[-–—]\s*\d{2}\.\d{2}\.\d{4}\Z")
DATE_PARTS = re.compile(r"(\d{2})\.(\d{2})\.(\d{4})\s*[-–—]\s*(\d{2})\.(\d{2})\.(\d{4})\Z")
INTERVALS = ".eduplan-header .header-btns .frame.jce ul.slidee li a[href]"


def _parse_date_range(raw):
    match = DATE_PARTS.fullmatch(str(raw or "").strip())
    if not match:
        return None
    try:
        start = date(int(match.group(3)), int(match.group(2)), int(match.group(1)))
        end = date(int(match.group(6)), int(match.group(5)), int(match.group(4)))
    except ValueError:
        return None
    if not (2000 <= start.year <= 2100 and 2000 <= end.year <= 2100 and start <= end):
        return None
    return start, end


def own_ids(soup):
    """Trusted account chrome only (never a teacher, course, period link or JS)."""
    values = set()
    for node in soup.select('.usermenu a[href], [data-region="notification-area"][data-user-id]'):
        if node.find_parent(class_='columnGrid') or node.find_parent(['main','article']) or node.find_parent(id='region-main'):
            continue
        if node.get("data-region") == "notification-area":
            uid = str(node.get("data-user-id", ""))
        else:
            try:
                parts = urlparse(safe_url(str(node.get("href", ""))))
            except (ValueError, SDOError):
                continue
            query = parse_qs(parts.query, keep_blank_values=True)
            if parts.path != "/user/profile.php" or parts.params or parts.fragment or len(query.get("id", []))!=1:
                continue
            uid=query["id"][0]
        if ID.fullmatch(uid):
            values.add(uid)
    return values


def period_route(raw, base):
    """Return sanitized URL + (program, viewer, period, interval) or None; never builds an ID."""
    if not isinstance(raw, str) or not raw.strip() or raw.lstrip().startswith("#") or len(raw)>2048:
        return None
    try:
        parts = urlparse(safe_url(urljoin(base, raw)))
        q = parse_qs(parts.query, keep_blank_values=True, max_num_fields=4, strict_parsing=True)
    except (ValueError, SDOError):
        return None
    fields={"pid","viewuser","periodid"}
    if (parts.path!="/" or parts.params or parts.fragment or set(q) not in (fields,fields|{"intervalid"})
            or any(len(v)!=1 or not ID.fullmatch(v[0]) for v in q.values())):
        return None
    return (urlunparse(parts._replace(fragment="")), (q["pid"][0],q["viewuser"][0],q["periodid"][0],q.get("intervalid",[""])[0]))


@dataclass
class DateMenu:
    links: dict = field(default_factory=lambda:defaultdict(dict))
    active: set = field(default_factory=set)
    ranges: dict = field(default_factory=lambda:defaultdict(list))
    active_ranges: list = field(default_factory=list)
    unverified: bool = False

    @property
    def active_periods(self):
        return {p for p,i in self.active}


def semester_span(menu, period=""):
    spans = menu.ranges.get(period) if period and menu.ranges.get(period) else menu.active_ranges
    if not spans:
        return None
    return {"start": min(s for s, _ in spans).isoformat(), "end": max(e for _, e in spans).isoformat()}


def visible_intervals(page, pid, viewer, base, is_hidden, disabled):
    """Only explicit visible date anchors from the school's period header."""
    menu=DateMenu()
    for a in page.select(INTERVALS):
        if is_hidden(a) or not DATES.fullmatch(a.get_text(" ",strip=True)):
            continue
        parsed = period_route(a.get("href"),base)
        valid = parsed and parsed[1][:2] == (pid,viewer) and parsed[1][3]
        current="active" in a.find_parent("li").get("class", [])
        span = _parse_date_range(a.get_text(" ", strip=True))
        if span:
            if valid:
                menu.ranges[parsed[1][2]].append(span)
            if current and (valid or not parsed):
                menu.active_ranges.append(span)
        if current:
            menu.active.add(parsed[1][2:] if valid else ("",""))
        if disabled(a) or a.has_attr("onclick"):
            if not current and not disabled(a):menu.unverified=True
            continue
        if valid:
            period, interval=parsed[1][2:]
            menu.links[period].setdefault(interval,parsed[0])
        else:
            menu.unverified=True
    if not menu.active_ranges:
        for li in page.select(".eduplan-header .header-btns .frame.jce ul.slidee li.active"):
            if is_hidden(li):
                continue
            span = _parse_date_range(li.get_text(" ", strip=True))
            if not span:
                continue
            anchor = li.select_one("a[href]")
            if anchor is not None:
                parsed = period_route(anchor.get("href"), base)
                if parsed and parsed[1][:2] != (pid, viewer):
                    continue
            menu.active_ranges.append(span)
    return menu


def merge_interval_rows(groups):
    """Within ONE semester only. Ambiguous identities never create a grant."""
    result=[]; positions={}; sources=defaultdict(set); fingerprints=defaultdict(set); ambiguous=set()
    for index,rows in enumerate(groups):
        occurrences=Counter()
        for row in rows:
            visible=tuple(row.get(k,'') for k in ('title','teacher','hours','control'))
            state=tuple(row.get(k,'') for k in ('status','grade','accessible','readOnly'))
            cid=row.get("course_id")
            signature=(visible,state)
            if cid:
                key=("id",cid)
            else:
                occurrences[signature]+=1  # two indistinguishable no-id cards on one page stay two cards
                key=("text",signature,occurrences[signature])
            sources[key].add(index);fingerprints[visible].add(key)
            if key not in positions:
                positions[key]=len(result);result.append(dict(row))
            else:
                seen=result[positions[key]]
                if row.get("teacher_url","")!=seen.get("teacher_url",""):
                    seen.update(teacher_url="",teacher_avatar="")
                if cid and (visible!=tuple(seen.get(k,'') for k in ('title','teacher','hours','control'))
                        or state!=tuple(seen.get(k,'') for k in ('status','grade','accessible','readOnly'))):
                    ambiguous.add(key)
    for keys in fingerprints.values():
        # A linkless item cannot be identified as the live link with the same name.
        # If two intervals disagree on status/grant, preserve rows but permit neither.
        if len(keys)<2 or all(k[0]=="id" for k in keys) or len(set.union(*(sources[k] for k in keys)))<2:
            continue
        states={tuple(result[positions[k]].get(f,'') for f in ('status','grade','accessible','readOnly')) for k in keys}
        if len(states)>1:ambiguous.update(keys)
    for k in ambiguous:
        result[positions[k]].update(grade="",status="unknown",accessible=False,readOnly=False,url="",course_id="",teacher_url="",teacher_avatar="")
    return result, bool(ambiguous)
