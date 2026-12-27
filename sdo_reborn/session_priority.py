"""One owner for the mutable SDO session; prefer live work over queued background reads."""
from collections import deque
from contextlib import contextmanager
import threading
import time

IDLE_REFRESH, BACKGROUND, STANDARD, NAVIGATION, ACTIVE_WORK = range(5)
BACKGROUND_GET_TIMEOUT = (4, 8)  # connect, inter-byte inactivity; not a whole-response deadline


class DeferredRead(Exception):
    """A background read was abandoned at an independent GET boundary, not a portal failure."""


def deferred_result():
    return {"ok": False, "deferred": True, "reason": "foreground"}


class SessionLock:
    def __init__(self):
        self.condition = threading.Condition()
        self.owner = None
        self.depth = 0
        self.waiters = tuple(deque() for _ in range(ACTIVE_WORK + 1))
        self.level = IDLE_REFRESH
        self.interruptible = False

    @contextmanager
    def hold(self, priority=None, *, interruptible=None):
        if priority is not None and (type(priority) is not int or not IDLE_REFRESH <= priority <= ACTIVE_WORK):
            raise ValueError("Invalid session priority")
        ident = threading.get_ident()
        with self.condition:
            nested = self.owner == ident
            level = (self.level if nested else STANDARD) if priority is None else priority
            previous = (self.level, self.interruptible)
            if not nested:
                token = object()
                queue = self.waiters[level]
                queue.append(token)
                self.condition.notify_all()
                try:
                    self.condition.wait_for(lambda: self.owner is None and queue[0] is token
                                            and not any(self.waiters[level + 1:]))
                    self.owner = ident
                finally:
                    queue.remove(token)
                    self.condition.notify_all()
            self.level = max(self.level, level) if nested else level
            self.interruptible = ((self.interruptible if nested else False) if interruptible is None
                                  else bool(interruptible) and (not nested or self.interruptible))
            self.depth += 1
        try:
            yield
        finally:
            with self.condition:
                self.depth -= 1
                if nested:
                    self.level, self.interruptible = previous
                else:
                    self.owner = None
                    self.level, self.interruptible = IDLE_REFRESH, False
                    self.condition.notify_all()

    def _may_defer(self):
        return self.owner == threading.get_ident() and self.interruptible and self.level < NAVIGATION

    def pace_read(self, delay):
        # Wait on the same condition as the queue so a manual click does not
        # wait out the rate limiter of an unsent automatic request.
        with self.condition:
            if self._may_defer():
                if self.condition.wait_for(lambda: any(self.waiters[self.level + 1:]), delay):
                    raise DeferredRead
                return
        time.sleep(delay)

    def before_read(self):
        # Never unlock and subsequently resume a partially parsed plan under a
        # different cookie/session/authorization state. Unwind instead; the UI
        # preserves its last validated snapshot and can ask again later.
        with self.condition:
            if self._may_defer():
                if any(self.waiters[self.level + 1:]):
                    raise DeferredRead
                return BACKGROUND_GET_TIMEOUT
        return 20
