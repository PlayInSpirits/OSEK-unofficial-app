"""Private, read-only presentation of a student's last curriculum. Never an access cache."""
from collections import Counter
from datetime import date
import os
import re
import stat
import time
from urllib.parse import parse_qs, urlsplit

ID = re.compile(r"[1-9][0-9]{0,15}\Z")
SEMESTER = re.compile(r"[1-9][0-9]?\Z")
ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}\Z")
STATUSES = {"active", "completed", "debt", "overdue", "unknown"}
MAX_PLANS, MAX_ROWS = 192, 5000
NOT_TEXT = re.compile(r"(?:[\x00-\x1f\x7f]|<[^>]*>|://|(?:javascript|data|mailto|file):|(?:^|\s)Bearer\s+|/(?:course|user|login)/\w+\.php|\b(?:sesskey|token|password)=)", re.I)


def saved_link(value, kind, identity, program=""):
    """An exact, credential-free portal bookmark, never a new enrollment grant."""
    if not isinstance(identity,str) or not ID.fullmatch(identity) or kind not in ("course","teacher"):
        return ""
    path="/course/view.php" if kind=="course" else "/user/profile.php"
    if not isinstance(value,str) or not value or len(value)>512 or any(ord(c)<33 or ord(c)==127 for c in value):
        return ""
    try:
        parsed=urlsplit(value); fields=parse_qs(parsed.query,keep_blank_values=True)
    except ValueError:
        return ""
    allowed={"id","pid"} if kind=="course" else {"id","pid","course"}
    if (parsed.scheme!="https" or parsed.netloc!="sdo.i-spo.ru" or parsed.path!=path or parsed.fragment
            or set(fields)-allowed or fields.get("id")!=[identity]
            or any(len(v)!=1 or not ID.fullmatch(v[0]) for v in fields.values())
            or program and "pid" in fields and fields["pid"]!=[program]):
        return ""
    return value


def _text(value, limit, required=False):
    return isinstance(value, str) and len(value)<=limit and not NOT_TEXT.search(value) and (not required or bool(value.strip()))


def _stamp(value, now):
    return type(value) is int and 0 < value <= now


def _measurement(value, now):
    if not isinstance(value,dict) or not _stamp(value.get("time"),now):
        return None
    n,m=value.get("completed"),value.get("total")
    if type(n) is not int or type(m) is not int or not 0 <= n <= m <= 10_000_000:
        return None
    return {"completed":n,"total":m,"time":value["time"]}


def _row(raw, now):
    if not isinstance(raw,dict) or not _text(raw.get("title"),512,required=True):
        return None
    grade=raw.get("grade","")
    sem=raw.get("semester","")
    status=raw.get("status")
    if (not _text(grade,128) or not isinstance(sem,str) or (sem and not SEMESTER.fullmatch(sem))
            or not isinstance(status,str) or status not in STATUSES):
        return None
    cid=raw.get("courseId","")
    out={"title":raw["title"].strip(),"grade":grade.strip(),"semester":sem,"status":status,
         "courseId":cid if isinstance(cid,str) and ID.fullmatch(cid) else ""}
    course=saved_link(raw.get("courseUrl"),"course",out["courseId"])
    if course and status in {"active","debt","overdue"}:out["courseUrl"]=course
    # Routing hint only, no profile URL, session parameters or offline access.
    # An explicit empty hint means the last confirmed row had no supported profile link.
    if "teacherId" in raw:
        teacher_id=raw["teacherId"]
        out["teacherId"]=teacher_id if isinstance(teacher_id,str) and ID.fullmatch(teacher_id) else ""
        teacher=saved_link(raw.get("teacherUrl"),"teacher",out["teacherId"])
        if teacher:out["teacherUrl"]=teacher
    for k,limit in (("teacher",160),("hours",64),("control",128)):
        if k in raw and _text(raw[k],limit) and raw[k].strip():
            out[k]=raw[k].strip()
    progress=_measurement(raw.get("progress"),now)
    if progress is not None:
        out["progress"]=progress
    return out


def _menu(raw):
    """Compact presentation only: no routes, access decisions, dates or raw portal content."""
    rows=raw.get("semesters")
    if not isinstance(rows,list) or not 1<=len(rows)<=99:return {}
    states={}
    for entry in rows:
        if not isinstance(entry,dict):return {}
        n=entry.get("semester"); state=entry.get("status")
        if (not isinstance(n,str) or not SEMESTER.fullmatch(n) or n in states or
                not isinstance(state,str) or state not in {"loaded","partial","unavailable","locked","empty"}):return {}
        states[n]=state
    selected=raw.get("selectedSemester")
    return {"semesters":[{"semester":n,"status":state} for n,state in states.items()],
            "selectedSemester":selected if isinstance(selected,str) and selected in states else ""}


def _semester_period(raw):
    if not isinstance(raw, dict):
        return None
    start, end = raw.get("start"), raw.get("end")
    sem = raw.get("semester", "")
    if (not isinstance(start, str) or not isinstance(end, str)
            or not ISO_DATE.fullmatch(start) or not ISO_DATE.fullmatch(end)
            or not isinstance(sem, str) or (sem and not SEMESTER.fullmatch(sem))):
        return None
    try:
        s, e = date.fromisoformat(start), date.fromisoformat(end)
    except ValueError:
        return None
    if not (2000 <= s.year <= 2100 and 2000 <= e.year <= 2100 and s <= e):
        return None
    return {"semester": sem, "start": start, "end": end}


def _plans(value, programs, now):
    if (not isinstance(value,dict) or type(value.get("schema")) is not int or value["schema"]!=1
            or not isinstance(value.get("plans"),list) or len(value["plans"])>MAX_PLANS or not isinstance(programs,list)):
        return {}
    allowed={str(p["id"]) for p in programs if isinstance(p,dict) and type(p.get("id")) in (str,int) and ID.fullmatch(str(p["id"]))}
    plans={}; duplicates=set(); total=0
    for raw in value["plans"]:
        if not isinstance(raw,dict):continue
        pid=raw.get("program")
        if not isinstance(pid,str) or pid not in allowed:continue
        if pid in plans:
            duplicates.add(pid);continue
        if (type(raw.get("complete")) is not bool or not _stamp(raw.get("time"),now)
                or not isinstance(raw.get("rows"),list)):
            continue
        total+=len(raw["rows"])
        if total>MAX_ROWS:return {}
        rows=[_row(r,now) for r in raw["rows"]]
        # Never pass off missing/corrupt rows as a complete plan.
        if any(r is None for r in rows):continue
        if not rows and not raw["complete"]:continue
        plan = {"program":pid,"time":raw["time"],"complete":raw["complete"],"rows":rows,**_menu(raw)}
        period = _semester_period(raw.get("semesterPeriod"))
        if period is not None:
            plan["semesterPeriod"] = period
        plans[pid] = plan
    for pid in duplicates:plans.pop(pid,None)
    return plans


def _merge(old,new):
    if old is None:return new
    if old["time"]>new["time"] or (
            not new["complete"] and (old["complete"] or len(old["rows"])>len(new["rows"]))):
        # Keep the older, better plan itself, but accept any fresher numerical
        # measurement from a positively matched row. Each has its own timestamp.
        old,new=new,old
    # Carry an earlier result only across an unambiguous course in this program+semester;
    # neither its URL nor any permission is remembered. The old timestamp stays intact.
    def key(r):return (r["semester"],r["courseId"],r["status"])
    old_counts=Counter(key(row) for row in old["rows"])
    new_counts=Counter(key(row) for row in new["rows"])
    measured={key(row):row["progress"] for row in old["rows"] if row["courseId"] and row.get("progress") and old_counts[key(row)]==1}
    for row in new["rows"]:
        k=key(row); p=measured.get(k)
        if p and new_counts[k]==1 and p["time"]>row.get("progress",{}).get("time",0):
            row["progress"]=p
    return new


def presentation(value, programs, previous=None):
    now=int(time.time()*1000)
    plans=_plans(previous,programs,now)
    for pid,p in _plans(value,programs,now).items():
        plans[pid]=_merge(plans.get(pid),p)
    return {"schema":1,"plans":list(plans.values())} if plans else None


def _safe_avatar(value):
    if not isinstance(value, str) or not value or len(value) > 512 or any(ord(c) < 33 or ord(c) == 127 for c in value):
        return ""
    try:
        parsed = urlsplit(value)
        fields = parse_qs(parsed.query, keep_blank_values=True)
    except ValueError:
        return ""
    if (parsed.scheme != "https" or parsed.netloc != "sdo.i-spo.ru" or parsed.fragment
            or not parsed.path.startswith(("/pluginfile.php/", "/theme/"))
            or set(fields) - {"rev"}
            or any(len(v) != 1 or not re.fullmatch(r"\d{1,16}", v[0]) for v in fields.values())):
        return ""
    return value


def synced_teachers(value, programs, previous=None):
    """Account-scoped teacher directory derived from the student's own curriculum."""
    if not isinstance(programs, list):
        return None
    allowed = {str(p["id"]) for p in programs if isinstance(p, dict) and type(p.get("id")) in (str, int) and ID.fullmatch(str(p["id"]))}
    if not allowed:
        return None

    def parse(raw_obj):
        if (not isinstance(raw_obj, dict) or type(raw_obj.get("schema")) is not int
                or raw_obj["schema"] != 1 or not isinstance(raw_obj.get("items"), list)
                or len(raw_obj["items"]) > 300):
            return None
        parsed = {}
        for entry in raw_obj["items"]:
            if not isinstance(entry, dict):
                continue
            uid = entry.get("userId")
            name = entry.get("name")
            if not isinstance(uid, str) or not ID.fullmatch(uid) or not _text(name, 160, required=True):
                continue
            profile_url = saved_link(entry.get("profileUrl"), "teacher", uid)
            if not profile_url:
                continue
            raw_programs = entry.get("programs")
            if not isinstance(raw_programs, list):
                continue
            progs = []
            for pid in raw_programs:
                if isinstance(pid, str) and pid in allowed and pid not in progs:
                    progs.append(pid)
            if not progs:
                continue
            raw_subjects = entry.get("subjects")
            subjects = []
            if isinstance(raw_subjects, list):
                for subject in raw_subjects:
                    if _text(subject, 200, required=True):
                        cleaned = subject.strip()
                        if cleaned not in subjects:
                            subjects.append(cleaned)
                            if len(subjects) >= 30:
                                break
            item = {
                "userId": uid,
                "name": name.strip(),
                "profileUrl": profile_url,
                "subjects": subjects,
                "programs": progs,
            }
            avatar = _safe_avatar(entry.get("avatar"))
            if avatar:
                item["avatar"] = avatar
            parsed[uid] = item
        return parsed

    prev_map = parse(previous) or {}
    incoming_map = parse(value)
    if incoming_map is None:
        merged = prev_map
    elif value.get("complete") is True:
        merged = incoming_map
    else:
        merged = {uid: {**item, "subjects": list(item["subjects"]), "programs": list(item["programs"])}
                  for uid, item in prev_map.items()}
        for uid, item in incoming_map.items():
            if uid in merged:
                existing = merged[uid]
                existing["name"] = item["name"]
                existing["profileUrl"] = item["profileUrl"]
                if item.get("avatar"):
                    existing["avatar"] = item["avatar"]
                for subject in item["subjects"]:
                    if subject not in existing["subjects"] and len(existing["subjects"]) < 30:
                        existing["subjects"].append(subject)
                for pid in item["programs"]:
                    if pid not in existing["programs"]:
                        existing["programs"].append(pid)
            else:
                merged[uid] = item
    return {"schema": 1, "items": list(merged.values())} if merged else None


def private_parent(path, create=False):
    if create:path.mkdir(mode=0o700,parents=True,exist_ok=True)
    s=path.lstat()
    if not stat.S_ISDIR(s.st_mode):
        raise OSError("Unexpected cache directory")
    if os.name=="posix" and stat.S_IMODE(s.st_mode)!=0o700:
        path.chmod(0o700)


def read_private(path, max_bytes):
    private_parent(path.parent)
    if path.is_symlink():
        raise OSError("Unexpected cache link")
    fd=os.open(path,os.O_RDONLY|getattr(os,"O_NOFOLLOW",0)|getattr(os,"O_NONBLOCK",0)|getattr(os,"O_BINARY",0))
    with os.fdopen(fd,"rb") as f:
        s=os.fstat(f.fileno())
        if not stat.S_ISREG(s.st_mode) or (os.name=="posix" and s.st_nlink!=1) or s.st_size>max_bytes:
            raise OSError("Unexpected cache file")
        if os.name=="posix" and stat.S_IMODE(s.st_mode)!=0o600:os.fchmod(f.fileno(),0o600)
        content=f.read(max_bytes+1)
        if len(content)>max_bytes:raise OSError("Cache too large")
        return content.decode("utf-8")
