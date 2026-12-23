"""Public bridge, normal fixture files and simulated native workers; never use the network."""
import hashlib
import inspect
import json
import os
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import requests

from sdo_reborn import app, release_catalog as rc
from sdo_reborn.platforms import linux_updates, windows_updates
from sdo_reborn.update_journal import acknowledge_launch

CONTENT = b"offline fixture"
SHA = hashlib.sha256(CONTENT).hexdigest()


def release(raw, body="", target="both", **fields):
    names = []
    if target in {"both", "linux"}:
        names.append(f"OSEK-Linux-v{rc.normalized(raw)}-x86_64.tar.gz")
    if target in {"both", "windows"}:
        names.append(f"OSEK-Windows-v{raw}.zip")
    return {"draft": False, "prerelease": False, "tag_name": "OSEK-v"+raw, "body": body,
            "assets": [{"name": n, "size": len(CONTENT), "state": "uploaded", "digest": "sha256:"+SHA}
                       for n in names], **fields}


class Response:
    def __init__(self, rows, extra=False, status=200):
        self.rows = rows
        self.links = {"next": {"url": "https://not-authorized.invalid/untrusted", "rel": "next"}} if extra else {}
        self.status_code = status

    def iter_content(self, size):
        yield json.dumps(self.rows).encode()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def raise_for_status(self):
        pass


class CatalogTests(unittest.TestCase):
    def test_numeric_and_complete_range_even_when_pages_unordered(self):
        for module in (windows_updates, linux_updates):
            with self.subTest(module=module.__name__):
                # Include a release note even when that intermediate version did not ship this OS binary.
                pages = [Response([release("1.70", "- Новый календарь."), release("1.60", "Исключить базовую версию.")], True),
                         Response([release("1.63", "- Добавили поиск.", target="none"),
                                   release("1.61", "- Починили вход."), release("1.80", "Черновик.", draft=True),
                                   release("3.9", "Предварительная версия.", prerelease=True)])]
                with patch.object(rc.requests, "get", side_effect=pages) as fetch:
                    result = module.check_release("1.60")
                self.assertEqual(fetch.call_count, 2)
                self.assertEqual([x.args[0] for x in fetch.call_args_list], [rc.API, rc.API])
                self.assertEqual([x.kwargs["params"]["page"] for x in fetch.call_args_list], [1, 2])
                self.assertTrue(all(not x.kwargs["allow_redirects"] for x in fetch.call_args_list))
                self.assertEqual(result["version"], "1.70.0")
                self.assertEqual(result["notes"], {"items": ["Починили вход.", "Добавили поиск.", "Новый календарь."],
                                                  "partial": False, "more": 0})
                self.assertGreater(rc.version("1.60"), rc.version("1.9"))
                self.assertEqual(rc.version("1.6"), rc.version("1.6.0"))

    def test_markup_removed_duplicates_merged_and_missing_description_reported(self):
        rows = [release("1.61", "## Изменения\n- **Новый [поиск](https://test.invalid).**\n"
                        "<script>hidden(1)</script>\n```sh\nnot a change\n```\n**Full Changelog**: https://test.invalid"),
                release("1.62", "Новый поиск."), release("1.63", "")]
        self.assertEqual(rc.notes_for(rows, "1.60", "1.63", "windows"),
                         {"items": ["Новый поиск."], "more": 0, "partial": True})
        self.assertFalse(rc.notes_for([], "1.60", "1.70", "linux")["items"])
        self.assertNotIn("Новый поиск.", rc.notes_for(rows, None, "1.63", "linux")["items"])
        many = [release("1."+str(i), f"Правка номер {i}") for i in range(61, 71)]
        snippet = rc.notes_for(many, "1.60", "1.70", "linux")
        self.assertEqual((len(snippet["items"]), snippet["more"]), (3, 7))
        self.assertIn("Правка номер 61", snippet["items"])
        self.assertIn("Правка номер 70", snippet["items"])

    def test_no_downgrade_and_partial_catalog_never_installs(self):
        for raw in ["1.65", "1.65.0", "1.64", "0.99"]:
            with patch.object(rc, "_pages", return_value=[release(raw)]):
                self.assertEqual(windows_updates.check_release("1.65"), {"ok": True})
        for failure in (Response([], status=403), requests.Timeout()):
            with patch.object(rc.requests, "get", side_effect=[Response([release("8.0")], True), failure]):
                self.assertFalse(linux_updates.check_release("1.60")["ok"])
        self.assertFalse(rc.valid_cached({"tag": "../other", "version": "2.0.0"}, "1.0", "linux"))

    def test_linux_historical_channel_not_offered_to_windows(self):
        row = release("1.61.0", "Обновление Linux.", target="linux", tag_name="OSEK-Linux-v1.61.0")
        with patch.object(rc, "_pages", return_value=[row]):
            self.assertEqual(linux_updates.check_release("1.60")["digest"], SHA)
            self.assertEqual(windows_updates.check_release("1.60"), {"ok": True})


class BridgeInstallTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(app, "LOG_DIR", self.root))
        self.exe = self.root / "installed" / "OSEK-Linux"
        self.exe.parent.mkdir()
        self.exe.write_bytes(b"fixture executable only")
        self.enterContext(patch.object(app, "application_executable", return_value=self.exe))
        self.enterContext(patch.object(app, "update_error", return_value=""))
        self.enterContext(patch.dict(os.environ, {"OSEK_UPDATE_READY": ""}))
        self.enterContext(patch.object(rc.requests, "get", side_effect=AssertionError("network not mocked")))

    def opened(self, ver="1.60", platform="linux", packaged=True):
        bridge = app.Bridge()
        bridge._installed_version = rc.normalized(ver)
        bridge._update_supported = packaged
        bridge._update_platform = platform
        bridge._first_check_done = not packaged
        self.addCleanup(bridge.client.close)
        return bridge

    def startup(self, bridge, marker=None):
        os.environ["OSEK_UPDATE_READY"] = str(marker) if marker else ""
        with patch.object(app, "confirm_update_started",
                          side_effect=lambda: acknowledge_launch(self.exe, bridge._update_platform)):
            bridge.log_event("startup", "bridge_ready")
            bridge.log_event("startup", "frame_ready")
            self.assertFalse(bridge._startup_verified)
            bridge.log_event("startup", "interface_ready")

    def native_stage(self, platform, old):
        stage = (self.exe.parent if platform == "windows" else self.exe.parent.parent) / ".osek-update-fixture"
        stage.mkdir(exist_ok=True)
        backup = stage / ("previous-internal" if platform == "windows" else "OSEK-Linux/_internal") / "web/version.txt"
        if old is not None:
            backup.parent.mkdir(parents=True, exist_ok=True)
            backup.write_text(old)
        return stage / ("ready" if platform == "windows" else "started")

    def catalog(self, platform="linux"):
        rows = [release("1.61", "Поиск по предметам."), release("1.70", "Удобнее выбирать даты.")]
        with patch.object(rc, "_pages", return_value=rows):
            return rc.check_release("1.60.0", platform)

    def test_normal_source_clean_and_same_version_have_no_notice(self):
        for packaged in (True, False):
            b = self.opened(packaged=packaged); self.startup(b)
            self.assertIsNone(b.update_notice())
            self.assertFalse(b.acknowledge_update_notice("invented")["ok"])
            if not packaged:
                self.assertEqual(b.refresh_update(), {"supported": False, "checked": True})
                self.assertFalse(b.install_update()["ok"])
        b = self.opened()
        self.startup(b, self.native_stage("linux", "1.60.0"))
        self.assertIsNone(b.update_notice())

    def test_download_is_not_install_and_confirmed_receipt_survives_restart_until_shown(self):
        for platform in ("linux", "windows"):
            with self.subTest(platform=platform):
                # Different installation directory = separate receipt.
                self.exe = self.root / platform / "app"
                self.exe.parent.mkdir()
                self.exe.write_bytes(b"fixture")
                with patch.object(app, "application_executable", return_value=self.exe):
                    old = self.opened(platform=platform)
                    item = self.catalog(platform)
                    helper = Mock(return_value={"ok": True})
                    with patch.object(app, "check_release", return_value=item), \
                         patch.object(app, "download_release", return_value={**item, "ready": True}), \
                         patch.object(app, "install_release", helper), patch.object(old, "_quit") as quit_app:
                        self.assertTrue(old.refresh_update(background=True)["ready"])
                        self.startup(old)
                        self.assertIsNone(old.update_notice())
                        helper.assert_not_called(); quit_app.assert_not_called()
                        self.assertTrue(old.install_update()["ok"])
                        helper.assert_called_once(); quit_app.assert_called_once()
                    not_installed = self.opened("1.70", platform); self.startup(not_installed)
                    self.assertIsNone(not_installed.update_notice())
                    fresh = self.opened("1.70", platform)
                    marker = self.native_stage(platform, "1.60.0")
                    self.startup(fresh, marker)
                    self.assertTrue(marker.exists())
                    notice = fresh.update_notice()
                    self.assertEqual((notice["fromVersion"], notice["toVersion"]), ("1.60.0", "1.70.0"))
                    self.assertEqual(notice["items"], item["notes"]["items"])
                    # If not actually rendered/acknowledged, the next launch must still present it.
                    again = self.opened("1.70", platform); self.startup(again)
                    self.assertEqual(again.update_notice(), notice)
                    self.assertFalse(again.acknowledge_update_notice("wrong")["ok"])
                    self.assertTrue(again.acknowledge_update_notice(notice["id"])["ok"])
                    later = self.opened("1.70", platform); self.startup(later)
                    self.assertIsNone(later.update_notice())

    def test_migration_without_new_receipt_uses_real_backup_and_published_history(self):
        for platform in ("linux", "windows"):
            with self.subTest(platform=platform):
                self.exe = self.root / platform / "bin"
                self.exe.parent.mkdir(); self.exe.write_bytes(b"fixture")
                with patch.object(app, "application_executable", return_value=self.exe):
                    b = self.opened("1.70", platform)
                    with patch.object(rc, "_pages", return_value=[
                            release("1.60", "Не включать старое."), release("1.65", "Изменение из середины."),
                            release("1.70", "Последнее изменение.")]) as github:
                        self.startup(b, self.native_stage(platform, "1.60.0"))
                        deadline = time.monotonic() + 2
                        while (notice := b.update_notice()) is None and time.monotonic() < deadline:
                            time.sleep(.005)
                        self.assertEqual(notice["items"], ["Изменение из середины.", "Последнее изменение."])
                        self.assertEqual(notice["fromVersion"], "1.60.0")
                        github.assert_called_once()

    def test_legacy_unknown_previous_never_invents_source_even_without_network(self):
        b = self.opened("1.70")
        self.startup(b, self.native_stage("linux", None))
        with patch.object(rc.requests, "get", side_effect=requests.Timeout()):
            deadline = time.monotonic() + 2
            while (notice := b.update_notice()) is None and time.monotonic() < deadline:
                time.sleep(.005)
            self.assertIsNone(notice["fromVersion"])
            self.assertTrue(notice["partial"])
            self.assertEqual(notice["items"], [])

    def test_no_receipt_for_wrong_handshake_failed_helper_or_rollback(self):
        wrong = self.root / "elsewhere" / ".osek-update-wrong" / "started"
        wrong.parent.mkdir(parents=True)
        b = self.opened("1.70")
        self.startup(b, wrong)
        self.assertFalse(wrong.exists()); self.assertIsNone(b.update_notice())
        b = self.opened()
        item = self.catalog()
        b._release_status = {**item, "ready": True}
        with patch.object(app, "install_release", return_value={"ok":False, "error":"failed"}), \
             patch.object(b, "_quit") as quit_app:
            self.assertFalse(b.install_update()["ok"])
            quit_app.assert_not_called()
        b = self.opened(); self.startup(b)
        self.assertIsNone(b.update_notice())

    def test_disk_verified_offline_cache_only_and_revoke_withdrawn_metadata(self):
        b = self.opened()
        result = self.catalog()
        cache = self.root / "cache"
        cache.mkdir()
        file = cache / "OSEK-Linux-v1.70.0-x86_64.tar.gz"
        b._update_journal.save_ready("1.60", result)
        with patch.object(linux_updates, "_cache_dir", return_value=cache), \
             patch.object(app, "verified_cached", linux_updates.verified_cached), \
             patch.object(app, "check_release", return_value={"ok": False, "error": "offline"}):
            self.assertNotIn("ready", b.refresh_update())
            file.write_bytes(CONTENT[::-1])  # Same length, wrong bytes.
            self.assertNotIn("ready", b.refresh_update())
            file.write_bytes(CONTENT)
            self.assertTrue(b.refresh_update()["ready"])
        with patch.object(app, "check_release", return_value={"ok": True}):
            self.assertNotIn("ready", b.refresh_update())
            self.assertIsNone(b._update_journal.ready("1.60"))

    def test_native_inflight_blocks_restart_until_completed_and_releases_gate_on_failure(self):
        b = self.opened()
        item = self.catalog()
        b._release_status = {**item, "ready": True}
        entrance, finish = threading.Event(), threading.Event()

        def inflight(*args):
            entrance.set(); finish.wait(2)
            return {"ok": True}
        with patch.object(b, "_section_operation", side_effect=inflight), \
             patch.object(app, "install_release", return_value={"ok": True}) as install, patch.object(b, "_quit"):
            t = threading.Thread(target=lambda: b.activity_submit("token", "save", {}, False)); t.start()
            self.assertTrue(entrance.wait(1))
            self.assertEqual(b.install_update(), {"ok": False, "deferred": True}); install.assert_not_called()
            finish.set(); t.join(2)
            self.assertTrue(b.install_update()["ok"])
            self.assertFalse(b.activity_submit("token", "save", {}, False)["ok"])
            self.assertEqual(inspect.getfullargspec(b.activity_submit).args,
                             ["self", "token", "button", "values", "include_files"])

    def test_block_immediately_when_metadata_arrived_while_download_inflight(self):
        b = self.opened()
        item = self.catalog()
        called, done = threading.Event(), threading.Event()
        def download(r, report):
            report("download", 23, 100)
            called.set(); done.wait(2); return {**r, "ready": True}
        with patch.object(app, "check_release", return_value=item), patch.object(app, "download_release", download):
            t = threading.Thread(target=lambda: b.refresh_update(background=True)); t.start()
            self.assertTrue(called.wait(1))
            self.assertEqual(b.check_for_update(), {"checked": True, "supported": True, "working": True, "version":"1.70.0",
                                                  "phase":"download", "received":23, "total":100})
            done.set(); t.join(2)
            self.assertTrue(b.check_for_update()["ready"])
