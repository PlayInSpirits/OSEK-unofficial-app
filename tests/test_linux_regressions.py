import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from bs4 import BeautifulSoup

from sdo_reborn import app
from sdo_reborn.activity_forms import ActivityForms
from sdo_reborn.client import SDOClient, SDOError
from sdo_reborn.document_check import read_document
from sdo_reborn.documents import StudentFiles
from sdo_reborn.sections import StudentSections, project_content
from sdo_reborn.summary_pdf import summary_pdf

BASE = "https://sdo.i-spo.ru/mod/quiz/attempt.php"
PDF = "https://sdo.i-spo.ru/pluginfile.php/12/resources/lecture.pdf"


class LinuxRegressions(unittest.TestCase):
    def test_start_program_invalidates_cached_curriculum_only_after_success(self):
        client = SDOClient()
        self.addCleanup(client.close)
        section = StudentSections(client)
        with (
            patch.object(section, "programs", return_value=[{"id": "12"}]),
            patch.object(SDOClient, "start_program") as start,
            patch.object(SDOClient, "curriculum", side_effect=[[{"title": "До"}], [{"title": "После"}]]) as curriculum,
        ):
            self.assertEqual(section.curriculum("12"), [{"title": "До"}])
            start.side_effect = SDOError("СДО недоступна")
            with self.assertRaises(SDOError):
                section.start_program("12")
            self.assertEqual(section.curriculum("12"), [{"title": "До"}])
            self.assertEqual(curriculum.call_count, 1)
            start.side_effect = None
            section.start_program("12")
            self.assertEqual(section.curriculum("12"), [{"title": "После"}])
            with self.assertRaises(SDOError):
                section.start_program("99")
            self.assertEqual(start.call_count, 2)

    def test_activity_attachment_validation_rechecks_remaining_capacity(self):
        section = StudentSections(SimpleNamespace())
        with patch.object(ActivityForms, "upload_limit", side_effect=[2, 1, 0]):
            self.assertEqual(section.validate_activity_attachments("form"), 2)
            with self.assertRaisesRegex(SDOError, "не больше 1"):
                section.validate_activity_attachments("form", 2)
            with self.assertRaisesRegex(SDOError, "Все места"):
                section.validate_activity_attachments("form")

    def test_start_program_reads_a_fresh_link_without_exposing_its_token(self):
        client = SDOClient()
        self.addCleanup(client.close)
        with patch.object(client, "_get", side_effect=[
            '<a href="/?pid=12&amp;start=old">Начать обучение</a>',
            '<a href="/?pid=12&amp;start=fresh">Начать обучение</a>',
            '<div>Дисциплины</div>',
        ]) as get:
            self.assertEqual(client.curriculum("12"), [
                {"title": "Начать обучение", "url": "", "start_program": "12"},
            ])
            client.start_program("12")
            self.assertEqual(get.call_args.args, ("https://sdo.i-spo.ru/?pid=12&start=fresh",))
            self.assertNotIn("12", client._program_starts)

    def test_start_program_rejects_foreign_links_and_missing_actions(self):
        client = SDOClient()
        self.addCleanup(client.close)
        for html in ('<a href="https://example.com/">Начать обучение</a>', '<div>Нет действия</div>'):
            with self.subTest(html=html), patch.object(client, "_get", return_value=html) as get:
                with self.assertRaises(SDOError):
                    client.start_program("12")
                get.assert_called_once_with("/?pid=12")

    def test_prefetch_keeps_install_separate_and_failed_install_can_be_retried(self):
        bridge = app.Bridge()
        self.addCleanup(bridge.client.close)
        quit_app = self.enterContext(patch.object(bridge, "_quit"))
        self.enterContext(patch.object(app, "update_error", return_value=""))
        release = {"ok": True, "version": "0.72.0"}
        ready = {**release, "ready": True}
        with (
            patch.object(app, "check_release", return_value=release),
            patch.object(app, "download_release", return_value=ready) as download,
            patch.object(app, "install_release", side_effect=[
                {"ok": False, "error": "Ошибка"},
                {"ok": True},
            ]) as install,
        ):
            self.assertTrue(bridge.refresh_update(background=True)["ready"])
            download.assert_called_once_with(release)
            install.assert_not_called()
            self.assertFalse(bridge.install_update()["ok"])
            self.assertTrue(bridge.check_for_update()["ready"])
            self.assertTrue(bridge.install_update()["ok"])
            quit_app.assert_called_once_with()
            self.assertEqual(bridge.check_for_update(), {"working": True})

    def test_filters_untrusted_content_and_keeps_college_links(self):
        soup = BeautifulSoup(
            '<div><script>hidden script</script><span hidden>hidden widget</span>'
            '<a href="https://example.com/">foreign</a>'
            '<a href="javascript:alert(1)">unsafe</a>'
            '<a href="/course/view.php?id=8" onclick="blocked()">course</a>'
            '<a href="/mod/quiz/view.php?sesskey=secret">token link</a></div>',
            "html.parser",
        )
        projected = json.dumps(project_content(soup.div, BASE))
        self.assertIn("https://sdo.i-spo.ru/course/view.php?id=8", projected)
        for forbidden in ("script", "hidden widget", "example.com", "javascript:", "sesskey", "onclick"):
            self.assertNotIn(forbidden, projected)

    def test_forms_keep_private_fields_away_from_the_ui_and_skip_foreign_targets(self):
        form = (
            '<form method="post" action="{action}"><input type="hidden" name="sesskey" value="private">'
            '<input type="radio" name="answer" value="yes"><button>Отправить</button></form>'
        )
        soup = BeautifulSoup(
            '<main id="region-main">' + form.format(action="https://example.com/mod/quiz/processattempt.php")
            + form.format(action="/mod/quiz/processattempt.php") + "</main>", "html.parser",
        )
        client = SimpleNamespace()
        forms = ActivityForms(client)
        descriptions = forms.describe(soup, BASE, project_content)
        self.assertEqual(len(descriptions), 1)
        self.assertNotIn("private", json.dumps(descriptions))
        with self.assertRaises(SDOError):
            forms.submit(descriptions[0]["token"], 0, {"answer": "invalid"}, [])

    def test_pdf_is_reused_after_reopening_but_never_shared_between_accounts(self):
        content = summary_pdf("Материал", "История России")
        with TemporaryDirectory() as cache, patch.dict("os.environ", {"XDG_CACHE_HOME": cache, "LOCALAPPDATA": cache}):
            a = StudentFiles(SimpleNamespace(username="a"))
            reopened = StudentFiles(SimpleNamespace(username="a"))
            b = StudentFiles(SimpleNamespace(username="b"))
            with patch.object(StudentFiles, "_download_pdf", return_value=content) as download:
                self.assertEqual(a.pdf_document(PDF), content)
                self.assertEqual(reopened.pdf_document(PDF), content)
                download.assert_called_once_with(PDF, False)
                self.assertEqual(b.pdf_document(PDF), content)
                self.assertEqual(download.call_count, 2)

    def test_document_reader_extracts_text_from_a_local_pdf(self):
        content = summary_pdf("Материал", "История России")
        with TemporaryDirectory() as directory:
            path = Path(directory) / "lesson.pdf"
            path.write_bytes(content)
            document = read_document(path)
            self.assertTrue(document.paginated)
            self.assertIn("История России", document.parts[0])
