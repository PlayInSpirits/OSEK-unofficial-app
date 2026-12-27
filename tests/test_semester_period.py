"""Unit tests for extracting and caching current semester date spans from the plan header."""
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from sdo_reborn import app, display_plan_cache
from sdo_reborn.client import SDOClient
from sdo_reborn.sections import StudentSections
from test_personal_semesters import own, url
from test_semester_curriculum import SITE, card


def plan_page(pid, student, mapping, current, intervals, *, marker=True, content="", extra=""):
    choices = "".join(
        f'<a class="dropdown-item" href="{url(pid, student, v)}#">Семестр {s}</a>'
        for s, v in mapping.items()
    )
    items = []
    for idx, entry in enumerate(intervals):
        if len(entry) == 3:
            period, iv, label = entry
            href = url(pid, student, period, iv)
            cls = ' class="active"' if idx == 0 else ""
            items.append(f'<li{cls}><a href="{href}">{label}</a></li>')
        else:
            label, is_active = entry
            cls = ' class="active"' if is_active else ""
            items.append(f'<li{cls}>{label}</li>')
    return (
        (own(student) if marker else "")
        + '<div class="eduplan-header"><div class="header-btns">'
        + f'<a class="dropdown-toggle" data-toggle="dropdown" id="synthetic-toggle-{current}" '
          f'aria-haspopup="true" aria-expanded="false" href="#">Семестр {current}</a>'
        + choices
        + '<div class="frame jce"><ul class="slidee">'
        + "".join(items)
        + "</ul></div></div></div>"
        + extra
        + content
    )


class SemesterPeriodTests(unittest.TestCase):
    def setUp(self):
        self.client = SDOClient()
        self.addCleanup(self.client.close)
        self.client.username = "synthetic-student"
        self.bridge = app.Bridge.__new__(app.Bridge)
        self.bridge._lock = app.SessionLock()
        self.bridge._home_cache_lock = threading.Lock()
        self.bridge.client = self.client
        self.bridge.student_sections = StudentSections(self.client)
        self.pages = {}
        patcher = patch.object(self.client, "_get", side_effect=self.pages.__getitem__)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _set_programs(self, items):
        links = "".join(f'<a href="/?pid={pid}">{label}</a>' for pid, label in items)
        self.pages["/"] = f'<nav class="side-nav"><div class="myprograms">{links}</div></nav>'
        self.bridge.student_sections = StudentSections(self.client)

    def test_single_interval_returns_iso_semester_period(self):
        pid, u = "12", "607"
        self._set_programs([(pid, "Программа А")])
        self.pages[f"/?pid={pid}"] = plan_page(
            pid, u, {"3": "608"}, "3",
            [("608", "16", "01.09.2026 - 31.12.2026")],
            content=card("Базы данных", "В процессе изучения", "/course/view.php?id=101"),
        )
        self.pages[url(pid, u, "608", "16")] = self.pages[f"/?pid={pid}"]
        result = self.bridge.curriculum(pid)
        self.assertTrue(result["ok"])
        self.assertEqual(
            result["semesterPeriod"],
            {"semester": "3", "start": "2026-09-01", "end": "2026-12-31"},
        )

    def test_multiple_intervals_merge_to_full_semester_span(self):
        pid, u = "12", "607"
        self._set_programs([(pid, "Программа А")])
        intervals = [
            ("608", "16", "01.09.2026 - 31.10.2026"),
            ("608", "17", "01.11.2026 – 31.12.2026"),
        ]
        self.pages[f"/?pid={pid}"] = plan_page(
            pid, u, {"3": "608"}, "3", intervals,
            content=card("Базы данных", "В процессе изучения", "/course/view.php?id=101"),
        )
        self.pages[url(pid, u, "608", "17")] = plan_page(
            pid, u, {"3": "608"}, "3", [intervals[1], intervals[0]],
            content=card("Базы данных", "В процессе изучения", "/course/view.php?id=101"),
        )
        result = self.bridge.curriculum(pid)
        self.assertTrue(result["ok"])
        self.assertEqual(
            result["semesterPeriod"],
            {"semester": "3", "start": "2026-09-01", "end": "2026-12-31"},
        )

    def test_two_programs_return_distinct_semester_periods(self):
        u = "607"
        self._set_programs([("12", "Программа 1"), ("34", "Программа 2")])
        self.pages["/?pid=12"] = plan_page(
            "12", u, {"3": "608"}, "3",
            [("608", "16", "01.09.2026 - 31.12.2026")],
            content=card("Алгоритмы", "В процессе изучения", "/course/view.php?id=101"),
        )
        self.pages["/?pid=34"] = plan_page(
            "34", u, {"5": "710"}, "5",
            [("710", "22", "15.01.2027 - 30.05.2027")],
            content=card("Право", "В процессе изучения", "/course/view.php?id=202"),
        )
        first = self.bridge.curriculum("12")
        second = self.bridge.curriculum("34")
        self.assertEqual(first["semesterPeriod"], {"semester": "3", "start": "2026-09-01", "end": "2026-12-31"})
        self.assertEqual(second["semesterPeriod"], {"semester": "5", "start": "2027-01-15", "end": "2027-05-30"})

    def test_invalid_dates_and_conflicts_return_none(self):
        pid, u = "12", "607"
        self._set_programs([(pid, "Программа А")])
        for idx, label in enumerate(("31.12.2026 - 01.09.2026", "99.99.2026 - 01.01.2027")):
            self.pages[f"/?pid={pid}"] = plan_page(
                pid, u, {"3": "608"}, "3",
                [("608", str(10 + idx), label)],
                content=card("Базы данных", "В процессе изучения", "/course/view.php?id=101"),
            )
            self.bridge.student_sections = StudentSections(self.client)
            result = self.bridge.curriculum(pid, refresh=True)
            self.assertIsNone(result["semesterPeriod"])

        # Period conflict: foreign viewer in active link yields scope_mismatch/period_conflict -> None
        self.pages[f"/?pid={pid}"] = (
            own(u)
            + '<div class="eduplan-header"><div class="header-btns">'
            + '<a class="dropdown-toggle" data-toggle="dropdown" href="#">Семестр 3</a>'
            + f'<a class="dropdown-item" href="{url(pid, "999", "608")}#">Семестр 3</a>'
            + '<div class="frame jce"><ul class="slidee">'
            + f'<li class="active"><a href="{url(pid, "999", "608", "16")}">01.09.2026 - 31.12.2026</a></li>'
            + "</ul></div></div></div>"
            + card("Базы данных", "В процессе изучения", "/course/view.php?id=101")
        )
        self.bridge.student_sections = StudentSections(self.client)
        result = self.bridge.curriculum(pid, refresh=True)
        self.assertIsNone(result["semesterPeriod"])

    def test_active_li_without_anchor_is_parsed(self):
        pid, u = "12", "607"
        self._set_programs([(pid, "Программа А")])
        self.pages[f"/?pid={pid}"] = plan_page(
            pid, u, {"2": "502"}, "2",
            [("01.02.2026 — 30.06.2026", True)],
            content=card("Физика", "В процессе изучения", "/course/view.php?id=105"),
        )
        result = self.bridge.curriculum(pid)
        self.assertTrue(result["ok"])
        self.assertEqual(
            result["semesterPeriod"],
            {"semester": "2", "start": "2026-02-01", "end": "2026-06-30"},
        )

    def test_display_plan_cache_allowlists_and_validates_semester_period(self):
        now = int(time.time() * 1000) - 1000
        programs = [{"id": "41", "label": "Программа"}]
        base_row = {"title": "Информатика", "grade": "В процессе изучения", "semester": "3", "status": "active", "courseId": "307"}

        valid = {
            "schema": 1,
            "plans": [{
                "program": "41",
                "time": now,
                "complete": True,
                "rows": [base_row],
                "semesterPeriod": {
                    "semester": "3",
                    "start": "2026-09-01",
                    "end": "2026-12-31",
                    "url": "https://private.invalid/secret",
                    "extra": "drop-me",
                },
            }],
        }
        stored = display_plan_cache.presentation(valid, programs)
        plan = stored["plans"][0]
        self.assertEqual(
            plan["semesterPeriod"],
            {"semester": "3", "start": "2026-09-01", "end": "2026-12-31"},
        )

        # Bad dates or omitted field never produce semesterPeriod
        for bad in (
            None,
            {"semester": "3", "start": "2026-12-31", "end": "2026-09-01"},
            {"semester": "3", "start": "2026-02-31", "end": "2026-05-01"},
            {"semester": "0", "start": "2026-09-01", "end": "2026-12-31"},
            {"semester": "3", "start": "1999-09-01", "end": "2026-12-31"},
        ):
            payload = {
                "schema": 1,
                "plans": [{
                    "program": "41",
                    "time": now,
                    "complete": True,
                    "rows": [base_row],
                    **({"semesterPeriod": bad} if bad is not None else {}),
                }],
            }
            cleaned = display_plan_cache.presentation(payload, programs)["plans"][0]
            self.assertNotIn("semesterPeriod", cleaned)

        # Also check through Bridge home cache persistence
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with patch.object(app, "LOG_DIR", Path(tmp.name)):
            self.bridge.save_home_cache(
                self.client.username,
                {"programs": programs, "planPresentation": valid},
            )
            loaded = self.bridge.load_home_cache(self.client.username)
            self.assertEqual(
                loaded["planPresentation"]["plans"][0]["semesterPeriod"],
                {"semester": "3", "start": "2026-09-01", "end": "2026-12-31"},
            )


if __name__ == "__main__":
    unittest.main()
