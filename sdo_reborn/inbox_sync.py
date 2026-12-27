"""One account-local clock for message, notification and calendar reads; no credentials on disk."""
import threading
import time

KINDS = ("calendar", "notifications", "messages")
INTERVAL = 10 * 60
DEFER_RETRY = 15


class InboxSync:
    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._cv = threading.Condition()
        self._account = None
        self._due = {}
        self._samples = {}

    def now(self):
        return self._clock()

    def reset(self):
        with self._cv:
            self._account = None
            self._due.clear()
            self._samples.clear()
            self._cv.notify_all()

    def begin(self, account):
        with self._cv:
            if self._account != account:
                self._account = account
                now = self._clock()
                self._due = dict.fromkeys(KINDS, now)
                self._samples.clear()
                self._cv.notify_all()

    def next(self, stop):
        # One consumer. Advance each due time from the actual start; never replay
        # missed ticks after sleep. Only an uncompleted deferral retries sooner.
        with self._cv:
            while not stop.is_set():
                if self._account is None:
                    self._cv.wait()
                    continue
                kind = min(self._due, key=self._due.get)
                now = self._clock()
                delay = self._due[kind] - now
                if delay <= 0:
                    self._due[kind] = now + INTERVAL
                    return self._account, kind
                self._cv.wait(delay)
        return None

    def completed(self, account, kind):
        # The worker may have waited behind a long exam after claiming this
        # slot. Never run a second overdue tick just after the response.
        with self._cv:
            if self._account == account:
                self._due[kind] = self._clock() + INTERVAL

    def defer(self, account, kind):
        with self._cv:
            if self._account == account:
                self._due[kind] = self._clock() + DEFER_RETRY

    def recent(self, account, kind, since):
        # Manual clicks get a fresh read unless a matching request completed
        # while the click waited. A scheduled read may reuse a just-opened tab.
        with self._cv:
            hit = self._samples.get(kind) if self._account == account else None
            return hit[1] if hit and hit[0] >= since else None

    def observe(self, account, kind, data):
        with self._cv:
            if account != self._account:
                return False
            previous = self._samples.get(kind)
            self._samples[kind] = (self._clock(), data)
            if not previous or kind == "calendar":
                return False  # silent baseline
            if kind == "messages":
                counts = {row["id"]: int(row.get("unread") or 0) for row in previous[1]}
                return any(int(row.get("unread") or 0) > counts.get(row["id"], 0) for row in data)
            def unread(snapshot):
                return {v.get("id") or (v.get("title"), v.get("time")) for v in snapshot["items"] if not v.get("read")}
            return bool(unread(data) - unread(previous[1]))
