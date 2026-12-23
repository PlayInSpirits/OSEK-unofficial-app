"""Small, read-only waves of authorized progress measurements (not a general HTTP bridge)."""
from concurrent.futures import ThreadPoolExecutor
from email.utils import parsedate_to_datetime
import re
import threading
import time
from urllib.parse import parse_qs, urlsplit

import requests

from .client import SDOError, safe_url
from .session_priority import STANDARD, BACKGROUND_GET_TIMEOUT, DeferredRead, deferred_result

MAX_ITEMS = 3
GRANT_TTL = 300  # display measurements only; opening course/teacher/material never uses a batch grant
MAX_PAGE = 8 * 1024**2
START_GAP = 0.5
DEADLINE = 16


def _course_url(value):
    if not isinstance(value, str) or len(value) > 1024:
        raise SDOError("Некорректная ссылка на курс")
    url = safe_url(value)
    p = urlsplit(url)
    q = parse_qs(p.query, keep_blank_values=True)
    if (p.path != "/course/view.php" or p.fragment or set(q) - {"id","pid"} or "id" not in q
            or any(len(v) != 1 or not re.fullmatch(r"[0-9]{1,16}", v[0]) for v in q.values())
            or int(q["id"][0]) <= 1):
        raise SDOError("Некорректная ссылка на курс")
    return url


def _grant(sections, url, now):
    # This is intentionally narrower than navigation: never load a plan, log in,
    # use a persisted URL as authority, or fetch a student/teacher profile in a batch.
    programs = getattr(sections, "_programs", None)
    if not programs:
        return None, True
    missing = False
    for program in programs:
        pair = sections._curriculum.get(program.get("id"))
        if not pair or not 0 <= now - pair[0] < GRANT_TTL:
            missing = True
            continue
        for row in pair[1]:
            if (row.get("accessible") is True and not row.get("stale") and row.get("url") == url
                    and row.get("status") in {"active","debt","overdue"} and not row.get("readOnly")):
                return row, False
    return None, missing


def _headers_for(session, url):
    # Prepare the exact request on the coordinator before workers start. Only
    # cookies applicable to this specific HTTPS URL leave the live session,
    # and only as a read-only header. Do not copy credentials, jars, hooks or adapters.
    p = requests.Request("GET", url).prepare()
    cookie = requests.cookies.get_cookie_header(session.cookies.copy(), p)
    h = {k: session.headers[k] for k in ("User-Agent", "Accept", "Accept-Encoding") if k in session.headers}
    if cookie:
        h["Cookie"] = cookie
    return h


class _Wave:
    def __init__(self, gate, client):
        self.gate = gate
        self.cv = gate.condition
        self.owner = threading.get_ident()
        self.last = client._last_request
        self.rate_delay = 0

    def _check(self):
        if self.gate.owner != self.owner or any(self.gate.waiters[STANDARD + 1:]) or self.rate_delay:
            raise DeferredRead

    def checkpoint(self):
        with self.cv:
            self._check()

    def before_send(self):
        # The same origin-wide half-second start spacing as the main client.
        # Overlap slow responses, NOT three immediate hits on Moodle.
        with self.cv:
            while True:
                self._check()
                delay = START_GAP - (time.monotonic() - self.last)
                if delay <= 0:
                    self.last = time.monotonic()
                    return
                self.cv.wait(delay)

    def back_off(self, header):
        try:
            delay = int(header) if re.fullmatch(r"\d{1,8}", header) else parsedate_to_datetime(header).timestamp()-time.time()
        except (ValueError,TypeError,OverflowError):
            delay = 60
        with self.cv:
            self.rate_delay = max(self.rate_delay, int(max(1, delay)))
            self.cv.notify_all()


def _download(url, headers, wave):
    # Each worker owns a fresh transport. Responses may set cookies in its local
    # jar; that jar is discarded. Redirects (including login) are never followed.
    with requests.Session() as session:
        req = requests.Request("GET", url, headers=headers).prepare()
        settings = session.merge_environment_settings(req.url, {}, True, None, None)
        wave.before_send()
        deadline = time.monotonic() + DEADLINE
        # Send exactly one prepared request via the adapter. Unlike Session.send,
        # this cannot prepare a redirect, run cookie hooks, or swallow a redirect body.
        with session.get_adapter(req.url).send(req, timeout=BACKGROUND_GET_TIMEOUT, **settings) as r:
            wave.checkpoint()
            if r.status_code == 429 or (r.status_code == 503 and "Retry-After" in r.headers):
                wave.back_off(r.headers.get("Retry-After",""))
                raise DeferredRead
            if r.status_code != 200 or r.url != url:
                raise SDOError("СДО не вернула подтверждённую страницу курса")
            data = bytearray()
            read = getattr(r.raw, "read1", None) or r.raw.read
            while True:
                wave.checkpoint()
                if time.monotonic() >= deadline:
                    raise SDOError("СДО долго не отвечает")
                # read1 returns available bytes, rather than waiting to fill a large buffer.
                chunk = read(65536, decode_content=True)
                if not chunk:
                    break
                data.extend(chunk)
                if len(data) > MAX_PAGE:
                    raise SDOError("Слишком большая страница курса")
            try:
                html = data.decode(r.encoding or "utf-8","replace")
            except LookupError:
                raise SDOError("Неизвестная кодировка страницы курса") from None
            return html


def _measure(client, url, headers, wave):
    try:
        html = _download(url, headers, wave)
        wave.checkpoint()
        if not client._logged_in(html):
            raise SDOError("СДО не подтвердила вход для чтения прогресса")
        # html is always supplied: this parser can't issue a request or login.
        tracked=[item["completed"] for item in client.topics(url, html=html, confirm_identity=True) if item.get("completed") is not None]
        return {"ok":True,"data":{"completed":sum(tracked),"total":len(tracked)}}
    except DeferredRead:
        return deferred_result()
    except SDOError as e:
        return {"ok":False,"error":str(e)}
    except (OSError, requests.RequestException, ValueError):
        return {"ok":False,"error":"Не удалось измерить прогресс этого предмета"}
    except Exception:
        # Some urllib3 decompression/stream errors are not RequestsExceptions.
        # Never pass URLs, headers, exception strings or page contents to JS.
        return {"ok":False,"error":"Не удалось прочитать страницу предмета"}


def measure_batch(bridge, items):
    if not isinstance(items,list) or not 1 <= len(items) <= MAX_ITEMS:
        return {"ok":False,"error":"За один раз можно проверить от одного до трёх предметов"}
    order = []
    refresh = {}
    for item in items:
        try:
            if not isinstance(item,dict) or set(item)-{"url","refresh"} or type(item.get("refresh",False)) is not bool:
                raise SDOError("Некорректные данные предмета")
            url = _course_url(item.get("url"))
            order.append(url)
            refresh[url] = refresh.get(url,False) or item.get("refresh",False)
        except (SDOError,ValueError):
            order.append(None)

    client, sections, username = bridge.client, bridge.student_sections, bridge.client.username
    if not username:
        return {"ok":False,"error":"Сначала войдите в СДО"}
    def same():
        return (client,sections,username) == (bridge.client,bridge.student_sections,bridge.client.username)
    try:
        # The owner stays on the coordinator until every in-flight response is
        # closed. Thus login, logout, a form POST, and ordinary mutable reads
        # never interleave with a wave. A queued foreground operation cancels
        # pending sends/reads; we never try to interrupt a POST or retry it.
        with bridge._lock.hold(STANDARD,interruptible=True):
            if not same(): return deferred_result()
            bridge._lock.before_read()
            now=time.monotonic()
            cooldown=getattr(sections,"_progress_backoff",0)-now
            if cooldown>0:
                return {"ok":False,"deferred":True,"reason":"rate_limit","retryAfter":int(cooldown)+1}
            results={None:{"ok":False,"error":"Некорректная ссылка на курс"}}
            pending={}
            for url,force in refresh.items():
                grant, missing = _grant(sections,url,now)
                if not grant:
                    results[url] = ({"ok":False,"deferred":True,"reason":"plan_refresh"} if missing else
                                    {"ok":False,"error":"Учебный план не подтвердил доступ к этому предмету"})
                    continue
                cached=sections._courses.get(url)
                if (not force and cached and 0 <= now-cached[0] < 90
                        and bool(cached[1].get("readOnly")) == (grant.get("readOnly") is True)):
                    results[url]={"ok":True,"data":dict(cached[1]["progress"])}
                else:
                    pending[url]=_headers_for(client.session,url)
            if pending:
                wave=_Wave(bridge._lock,client)
                try:
                    with ThreadPoolExecutor(max_workers=min(MAX_ITEMS,len(pending)),thread_name_prefix="osek-progress") as pool:
                        futures={url:pool.submit(_measure,client,url,h,wave) for url,h in pending.items()}
                        for url,f in futures.items():
                            results[url]=f.result()
                finally:
                    client._last_request=max(client._last_request,wave.last)
                if wave.rate_delay:
                    sections._progress_backoff=time.monotonic()+wave.rate_delay
                    return {"ok":False,"deferred":True,"reason":"rate_limit","retryAfter":wave.rate_delay}
            bridge._lock.before_read()
            if not same(): return deferred_result()
            return {"ok":True,"items":[results[url] for url in order]}
    except DeferredRead:
        return deferred_result()
