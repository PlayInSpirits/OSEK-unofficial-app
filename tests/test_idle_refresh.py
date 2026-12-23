"""Public Bridge paths, owned interval and cooperative priorities, without a portal account."""
import json
import threading
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from sdo_reborn import app
from sdo_reborn.inbox_sync import InboxSync, INTERVAL, DEFER_RETRY, KINDS
from sdo_reborn.session_priority import ACTIVE_WORK, BACKGROUND, IDLE_REFRESH, NAVIGATION, STANDARD


class IdleRefreshTests(unittest.TestCase):
    def setUp(self):
        stack = self.enterContext(ExitStack())
        root = stack.enter_context(TemporaryDirectory())
        stack.enter_context(patch.object(app, "LOG_DIR", Path(root)))
        self.b = app.Bridge()
        self.addCleanup(self.b.client.close)
        self.b.client.username = "test-student"
        self.tasks, self.results = {}, {}

    def go(self, key, fn):
        def task():
            try:
                self.results[key] = fn()
            except Exception as e:
                self.results[key] = e
        t = self.tasks[key] = threading.Thread(target=task, daemon=True)
        t.start()

    def queue(self, priority):
        lock = self.b._lock
        with lock.condition:
            self.assertTrue(lock.condition.wait_for(lambda: bool(lock.waiters[priority]), timeout=2))

    def done(self):
        for t in self.tasks.values():
            t.join(3)
            self.assertFalse(t.is_alive())
        self.assertFalse(any(isinstance(r, Exception) for r in self.results.values()), self.results)

    def test_saturated_queue_order_through_real_bridge(self):
        b = self.b
        order = []
        def record(tag, ret):
            order.append((tag, b._lock.level))
            return ret
        with (patch.object(b.student_sections, "programs", side_effect=lambda: record("programs", [])),
              patch.object(b.client, "conversations", side_effect=lambda: record("inbox", [])),
              patch.object(b.client, "dashboard_panel", side_effect=lambda *_: record("deadlines", {})),
              patch.object(b.student_sections, "course", side_effect=lambda *_: record("course", {})),
              patch.object(b.student_sections, "submit_activity", side_effect=lambda *_: record("submit", {}))):
            with b._lock.hold(ACTIVE_WORK):
                for key, rank, call in [
                    ("programs", IDLE_REFRESH, b.programs),
                    ("inbox", BACKGROUND, lambda: b.conversations(True)),
                    ("deadlines", STANDARD, lambda: b.dashboard_panel("deadlines", True)),
                    ("course", NAVIGATION, lambda: b.topics("fixture")),
                    ("submit", ACTIVE_WORK, lambda: b.activity_submit("token", "finish", {}, False)),
                ]:
                    self.go(key, call); self.queue(rank)
                self.assertEqual(order, [])
            self.done()
        self.assertEqual(order, [("submit", ACTIVE_WORK), ("course", NAVIGATION), ("deadlines", STANDARD),
                                 ("inbox", BACKGROUND), ("programs", IDLE_REFRESH)])
        self.assertTrue(all(v["ok"] for v in self.results.values()), self.results)

    def test_unsent_idle_read_yields_pacing_slot_to_communications(self):
        b = self.b
        started = threading.Event()
        reached = []
        def plan():
            started.set()
            b._lock.pace_read(5)  # would otherwise occupy the session for 5 s; never hit wire
            reached.append("catalog")
            return []
        with (patch.object(b.student_sections, "programs", side_effect=plan),
              patch.object(b.client, "conversations", side_effect=lambda: reached.append("inbox") or [])):
            self.go("catalog", b.programs)
            self.assertTrue(started.wait(2))
            self.go("messages", lambda: b.conversations(True))
            self.done()
        self.assertEqual(reached, ["inbox"])
        self.assertTrue(self.results["catalog"].get("deferred"))
        self.assertTrue(self.results["messages"]["ok"])

    def test_message_calendar_dashboard_and_click_ranks(self):
        b = self.b
        levels = []
        def capture(value):
            levels.append(b._lock.level)
            return value
        with (patch.object(b.client, "conversations", side_effect=lambda: capture([])),
              patch.object(b.client, "_get", return_value=""),
              patch.object(b.client, "notification_snapshot", side_effect=lambda *_: capture({"items":[], "unread":0})),
              patch.object(b.client, "dashboard_panel", side_effect=lambda *_: capture({})),
              patch.object(b.client, "dashboard", side_effect=lambda: capture({})),
              patch.object(b.student_sections, "read", side_effect=lambda *_: capture({})),
              patch.object(b.files, "image", side_effect=lambda *_: capture({}))):
            for view in (b.conversations, lambda bg: b.dashboard_panel("calendar", bg),
                         lambda bg: b.dashboard_panel("notifications", bg)):
                self.assertTrue(view(False)["ok"])
                self.assertTrue(view(True)["ok"])
            self.assertTrue(b.student_section("profile")["ok"])
            self.assertTrue(b.student_section("calendar_day")["ok"])
            self.assertTrue(b.student_section("calendar_day", "", "", True)["ok"])
            self.assertTrue(b.refresh()["ok"])
            self.assertTrue(b.course_image("fixture", True)["ok"])
            self.assertTrue(b.course_image("fixture")["ok"])
        self.assertEqual(levels, [NAVIGATION, BACKGROUND]*3 + [STANDARD, BACKGROUND, NAVIGATION, STANDARD, IDLE_REFRESH, NAVIGATION])
        with b._lock.hold(IDLE_REFRESH, interruptible=True), b._lock.hold():
            self.assertEqual(b._lock.level, IDLE_REFRESH)  # implicit nested locks inherit even the lowest level
        with self.assertRaises(ValueError), b._lock.hold(priority=True):
            pass

    def test_periodic_baseline_two_ticks_resume_and_logout_no_cross_account(self):
        b = self.b
        now = [1000.0]
        sync = b._inbox_sync = InboxSync(lambda: now[0])
        lock = threading.Condition()
        publishes = []
        wire = []
        incoming = [0]
        class Window:
            def evaluate_js(_, code):
                with lock:
                    publishes.append(json.loads(code.split("(...",1)[1][:-1]))
                    lock.notify_all()
        b.window = Window()
        def fetch(kind, data):
            self.assertEqual(b._lock.level, BACKGROUND)
            wire.append((kind, b.client.username))
            return data
        def wait(n):
            with lock:
                self.assertTrue(lock.wait_for(lambda: len(publishes) >= n, timeout=3))
        def tick(value):
            with sync._cv:
                now[0] = value
                sync._cv.notify_all()
        with (patch.object(b.client, "dashboard_panel", side_effect=lambda _: fetch("calendar", {"events":[]})),
              patch.object(b.client, "_get", return_value="html"),
              patch.object(b.client, "notification_snapshot", side_effect=lambda *_: fetch("notifications", {
                  "unread": incoming[0], "items": [{"id":x} for x in range(incoming[0])]})),
              patch.object(b.client, "conversations", side_effect=lambda: fetch("messages", [{"id":1,"unread":incoming[0]}])),
              patch.object(b, "_notify") as notify):
            self.go("native", b._background)
            try:
                self.assertFalse(b.begin_inbox_sync("wrong")["ok"])
                with b._lock.hold(NAVIGATION):
                    self.assertTrue(b.begin_inbox_sync("test-student")["ok"])
                    self.queue(BACKGROUND)
                    self.assertEqual(wire, [])  # opening a course never waits for the entry baseline
                    self.assertTrue(b.begin_inbox_sync("test-student")["ok"])
                wait(3)
                notify.assert_not_called()
                self.assertEqual([x[1] for x in publishes], list(KINDS))
                self.assertEqual([x[0] for x in wire], list(KINDS))
                tick(1599); time.sleep(.025)
                self.assertEqual(len(wire), 3)
                incoming[0] = 2
                tick(1600); wait(6)
                self.assertEqual(notify.call_count, 2)
                tick(1000 + 5*INTERVAL); wait(9)  # wake after sleep: one pass only
                self.assertEqual(len(wire), 9)
                self.assertEqual(notify.call_count, 2)
                sync.reset()  # logout invalidates timer and pending deliveries
                original = b._inbox_account()
                b.client.username = "new-student"
                b._publish_inbox(original, "messages", ["do-not-deliver"])
                tick(9000); time.sleep(.025)
                self.assertEqual(len(publishes), 9)
                self.assertTrue(b.begin_inbox_sync("new-student")["ok"]); wait(12)
                self.assertTrue(all(p[0] == "new-student" for p in publishes[-3:]))
                self.assertEqual(notify.call_count, 2)  # new owner: silent baseline
            finally:
                b._stop.set(); sync.reset()
            self.done()

    def test_deferred_inbox_category_retries_itself_not_both_other_categories(self):
        b = self.b; clock = [10.0]
        sync = b._inbox_sync = InboxSync(lambda: clock[0])
        account = b._inbox_account()
        self.assertTrue(b.begin_inbox_sync(account[1])["ok"])
        self.assertEqual(sync.next(b._stop), (account, "calendar"))
        sync.defer(account, "calendar")
        self.assertEqual(sync.next(b._stop), (account, "notifications"))
        self.assertEqual(sync.next(b._stop), (account, "messages"))
        clock[0] += DEFER_RETRY
        self.assertEqual(sync.next(b._stop), (account, "calendar"))
        clock[0] = 10 + INTERVAL
        self.assertEqual(sync.next(b._stop), (account, "notifications"))

    def test_baseline_inflight_calendar_then_immediate_course_before_other_inbox(self):
        b = self.b
        entered, finish, clicked = threading.Event(), threading.Event(), threading.Event()
        sequence = []
        def calendar(_):
            sequence.append("calendar")
            entered.set()
            if not finish.wait(3):
                raise TimeoutError("calendar fixture")
            return {"events":[]}
        def course(_):
            sequence.append("course")
            clicked.set()
            return {"title":"fixture"}
        with (patch.object(b.client, "dashboard_panel", side_effect=calendar),
              patch.object(b.client, "_get", side_effect=lambda *_: sequence.append("notification-page") or "page"),
              patch.object(b.client, "notification_snapshot", return_value={"unread":0, "items":[]}),
              patch.object(b.client, "conversations", side_effect=lambda: sequence.append("messages") or []),
              patch.object(b, "_publish_inbox"),
              patch.object(b.student_sections, "course", side_effect=course)):
            self.go("native", b._background)
            self.assertTrue(b.begin_inbox_sync(b.client.username)["ok"])
            try:
                self.assertTrue(entered.wait(2))
                self.go("user", lambda: b.topics("course")); self.queue(NAVIGATION)
                finish.set()
                self.assertTrue(clicked.wait(2))
                self.assertEqual(sequence[:2], ["calendar","course"])
            finally:
                finish.set(); b._stop.set(); b._inbox_sync.reset()
            self.done()

    def test_decorative_stream_yields_without_committing_partial_image(self):
        from unittest.mock import Mock
        from requests import Response
        from sdo_reborn.client import BASE
        b = self.b
        first, release = threading.Event(), threading.Event()
        url = BASE + "/theme/sample.png"
        reply = Response()
        reply.status_code = 200
        reply.url = url
        reply.close = Mock()
        def chunks(chunk_size):
            first.set()
            if not release.wait(3): raise TimeoutError()
            yield b"partial"
            self.fail("continued downloading an idle image after navigation")
        reply.iter_content = chunks
        with (patch.object(b.client.session, "request", return_value=reply) as wire,
              patch.object(b.student_sections, "course", return_value={}),
              patch('sdo_reborn.documents.content_cache.store') as store):
            self.go("asset", lambda: b.course_image(url,True))
            try:
                self.assertTrue(first.wait(2))
                self.go("course", lambda: b.topics("fixture")); self.queue(NAVIGATION)
            finally: release.set()
            self.done()
            self.assertTrue(self.results["asset"]["deferred"])
            self.assertTrue(self.results["course"]["ok"])
            self.assertEqual(wire.call_args.kwargs["timeout"], (4,8))
            reply.close.assert_called_once()
            store.assert_not_called()
