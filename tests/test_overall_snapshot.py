"""The aggregate cache is display metadata owned by the active user, never an access cache."""
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from sdo_reborn import app


def fixture(user):
    bridge = app.Bridge.__new__(app.Bridge)
    bridge.client = SimpleNamespace(username=user)
    bridge._home_cache_lock = threading.Lock()
    return bridge


class OverallSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.payload = {"programs": [{"id": "12"}], "overallProgress": {
            "schema": 2, "ids": ["12"], "pct": 19.8, "observed": 10, "expected": 10,
            "programs": 1, "eligiblePrograms": 1, "exact": True, "time": int(time.time() * 1000)-5000}}

    def test_owner_isolation_and_metadata_only(self):
        a, b = fixture("student-a"), fixture("student-b")
        with tempfile.TemporaryDirectory() as tmp, patch.object(app, "LOG_DIR", Path(tmp)):
            self.payload["overallProgress"]["url"] = "unused field must not survive"
            a.save_home_cache("student-a", self.payload)
            self.assertEqual(a.load_home_cache()["overallProgress"]["pct"], 19.8)
            self.assertNotIn("url", a.load_home_cache()["overallProgress"])
            self.assertEqual(b.load_home_cache(), {})
            b.save_home_cache("student-a", {})
            self.assertEqual(a.load_home_cache()["overallProgress"]["observed"], 10)

    def test_malformed_snapshot_or_different_roster_not_restored(self):
        a = fixture("student-a")
        with tempfile.TemporaryDirectory() as tmp, patch.object(app, "LOG_DIR", Path(tmp)):
            for change in ({"schema": 1}, {"eligiblePrograms":0}, {"eligiblePrograms":2}, {"eligiblePrograms":None}, {"pct": -1}, {"pct": float("nan")}, {"ids": ["99"]},
                           {"programs": 2}, {"time": 0}, {"exact": "yes"},
                           {"observed": 2}, {"pct": True}, {"ids": ["12", "12"]}):
                with self.subTest(change=change):
                    original = self.payload | {"overallProgress": self.payload["overallProgress"] | change}
                    a.save_home_cache("student-a", original)
                    self.assertIsNone(a.load_home_cache()["overallProgress"])
                    # Also reject an old or corrupt disk file, without losing the otherwise valid cache.
                    a._home_cache_path("student-a").write_text(json.dumps(original), encoding="utf-8")
                    self.assertIsNone(a.load_home_cache()["overallProgress"])
                    self.assertEqual(a.load_home_cache()["programs"], self.payload["programs"])


    def test_exact_excludes_archive_only_programs(self):
        programs=[{"id":"12"},{"id":"77"}]
        active=self.payload["overallProgress"]|{"ids":["12","77"]}
        self.assertEqual(app._safe_overall_snapshot(active,programs)["exact"],True)
        self.assertIsNone(app._safe_overall_snapshot(active|{"eligiblePrograms":2},programs))
