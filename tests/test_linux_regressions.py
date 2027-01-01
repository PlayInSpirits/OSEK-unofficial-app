import json
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import MagicMock, call, patch
from zipfile import ZipFile

from bs4 import BeautifulSoup

from sdo_reborn import app
from sdo_reborn.activity_forms import ActivityForms
from sdo_reborn.client import SDOClient, SDOError
from sdo_reborn.document_check import read_document
from sdo_reborn.documents import StudentFiles
from sdo_reborn.platforms.assignment_doc import TABLE_PROMPT, document
from sdo_reborn.sections import StudentSections, project_content
from sdo_reborn.study_ai import AIError, StudyAI
from sdo_reborn.summary_pdf import summary_pdf

BASE = "https://sdo.i-spo.ru/mod/quiz/attempt.php"
PDF = "https://sdo.i-spo.ru/pluginfile.php/12/resources/lecture.pdf"


class LinuxRegressions(unittest.TestCase):
    def test_static_topic_is_reused_per_account_but_quiz_reloads(self):
        client = SDOClient()
        self.addCleanup(client.close)
        client.username = "student-one"
        sections = StudentSections(client)
        topic = "https://sdo.i-spo.ru/mod/page/view.php?id=17"
        result = {"blocks": ["Текст"], "forms": []}

        def response(url, **kwargs):
            return SimpleNamespace(url=url, text="")

        with (
            TemporaryDirectory() as directory,
            patch("sdo_reborn.platforms.content_cache.LOG_DIR", Path(directory)),
            patch.object(client, "_authenticated_response", side_effect=response) as request,
            patch.object(sections, "_material", return_value=result),
        ):
            self.assertEqual(sections.read("material", material_url=topic), result)
            self.assertEqual(StudentSections(client).read("material", material_url=topic), result)
            self.assertEqual(request.call_count, 1)
            client.username = "student-two"
            self.assertEqual(sections.read("material", material_url=topic), result)
            sections.read("material", material_url=BASE)
            sections.read("material", material_url=BASE)
            self.assertEqual(request.call_count, 4)

    def test_launcher_retargets_the_same_menu_entry(self):
        from sdo_reborn.platforms.desktop import register_launcher

        with TemporaryDirectory() as directory, patch.dict("os.environ", {"XDG_DATA_HOME": directory}):
            root = Path(directory)
            executable = root / "Первая папка" / "OSEK-Linux"
            moved = root / "Вторая папка" / "OSEK-Linux"
            icon = root / "icon.png"
            register_launcher(executable, icon)
            target = root / "applications" / "osek-launcher.desktop"
            initial_mtime = target.stat().st_mtime_ns
            register_launcher(executable, icon)
            self.assertEqual(target.stat().st_mtime_ns, initial_mtime)
            register_launcher(moved, icon)
            self.assertEqual(list(target.parent.glob("*.desktop")), [target])
            self.assertIn(f'Exec="{moved}"', target.read_text())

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
        bridge._update_supported = True  # Simulated packaged app; no GitHub or native installer.
        bridge._installed_version = "0.71.0"
        self.enterContext(patch.object(bridge._update_journal, "ready", return_value=None))
        self.enterContext(patch.object(bridge._update_journal, "save_ready"))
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
            download.assert_called_once()
            args = download.call_args.args
            self.assertEqual(args[0], release)
            self.assertTrue(callable(args[1]))
            install.assert_not_called()
            self.assertFalse(bridge.install_update()["ok"])
            self.assertTrue(bridge.check_for_update()["ready"])
            self.assertTrue(bridge.install_update()["ok"])
            quit_app.assert_called_once_with()
            self.assertEqual(bridge.check_for_update(), {"working": True, "checked": True, "supported": True})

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

    def test_assignment_upload_uses_draft_root_not_breadcrumb_metadata(self):
        forms = ActivityForms(SimpleNamespace())
        settings = {
            "filepicker": {"repositories": {"1": {"type": "upload", "id": 1}}},
            "client_id": "picker", "itemid": 42, "context": {"id": 7},
            "path": [{"name": "Файлы", "path": "/"}],
        }

        def request(method, url, *, data, headers):
            fields = dict(data.fields)
            self.assertEqual(fields["savepath"], "/")
            self.assertEqual(fields["itemid"], "42")
            self.assertEqual(fields["repo_upload_file"][0], "answer.docx")
            return SimpleNamespace(json=lambda: {"file": "answer.docx"})

        forms.client._request = request
        with TemporaryDirectory() as directory:
            path = Path(directory) / "answer.docx"
            path.write_bytes(b"fixture")
            forms._upload(path, settings, "fixture")

    def test_book_page_is_saved_and_reused_by_new_viewer(self):
        image = "https://sdo.i-spo.ru/pluginfile.php/7/mod_gbooks/pages/1.png"
        with (
            TemporaryDirectory() as directory,
            patch("sdo_reborn.platforms.content_cache.LOG_DIR", Path(directory)),
            patch.object(StudentFiles, "_download", return_value=bytes.fromhex(
                "89504e470d0a1a0a0000000d4948445200000001000000010804000000b51c0c02"
                "0000000b4944415478da6364f80f00010501012718e3660000000049454e44ae426082"
            )) as download,
        ):
            first = StudentFiles(SimpleNamespace(username="alice")).image(image)
            second = StudentFiles(SimpleNamespace(username="alice")).image(image)
            self.assertEqual(second, first)
            self.assertTrue(first.startswith("data:image/png;base64,"))
            download.assert_called_once()
            self.assertEqual(len(list(Path(directory).glob("content-cache/*/image/*"))), 1)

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
                self.assertEqual(len(list(Path(cache).rglob("*.pdf"))), 1)
                self.assertEqual(b.pdf_document(PDF), content)
                self.assertEqual(download.call_count, 2)

    def test_book_only_images_are_all_cached_in_a_complete_pdf(self):
        import io

        from PIL import Image
        from pypdfium2 import PdfDocument

        from sdo_reborn.documents import data_url

        url = "https://sdo.i-spo.ru/mod/gbooks/view.php?id=17"
        pages = [f"https://sdo.i-spo.ru/pluginfile.php/7/mod_gbooks/pages/{index}.png" for index in range(3)]
        blocks = [{"tag": "img", "attrs": {"src": page}, "children": []} for page in pages]
        buffer = io.BytesIO()
        Image.new("RGB", (10, 10), "white").save(buffer, "PNG")
        image = data_url(buffer.getvalue(), "image/png")
        with (
            TemporaryDirectory() as directory,
            patch("sdo_reborn.platforms.content_cache.LOG_DIR", Path(directory)),
            patch.object(StudentFiles, "image", return_value=image) as load_image,
        ):
            first = StudentFiles(SimpleNamespace(username="alice"))
            result = first.lesson_pdf(url, lambda: {"blocks": blocks})
            with PdfDocument(result) as pdf:
                self.assertEqual(len(pdf), 3)
            self.assertEqual([call.args[0] for call in load_image.call_args_list], pages)
            reopened = StudentFiles(SimpleNamespace(username="alice"))
            self.assertEqual(reopened.lesson_pdf(url + "&forceview=1", lambda: self.fail("Requested SDO")), result)

    def test_topic_view_uses_word_pdf_before_requesting_sdo(self):
        client = SDOClient()
        self.addCleanup(client.close)
        client.username = "alice"
        topic = "https://sdo.i-spo.ru/mod/gbooks/view.php?id=17&lang=ru"
        pdf = summary_pdf("Тема", "Полный материал", "")
        link = {"tag": "a", "attrs": {"href": PDF}, "children": ["PDF"]}
        with (
            TemporaryDirectory() as directory,
            patch("sdo_reborn.platforms.content_cache.LOG_DIR", Path(directory)),
            patch.object(StudentFiles, "pdf_document", return_value=pdf),
            patch.object(client, "_authenticated_response", side_effect=AssertionError("Requested SDO")),
        ):
            StudentFiles(client).lesson_pdf(topic, lambda: {"blocks": [link]})
            files = StudentFiles(client)
            sections = StudentSections(client, files)
            variant = topic + "&forceview=1#page"
            result = sections.read("material", material_url=variant, prefer_local_pdf=True)
            self.assertEqual(result["localLessonPdf"], topic)
            self.assertEqual(sections.lesson_pdf(result["localLessonPdf"]), pdf)
            files._lesson_cache_path(topic).write_bytes(b"%PDF-1.4 truncated")
            self.assertEqual(files.cached_lesson_pdf(topic), b"")

    def test_quiz_can_retry_immediately_while_documents_have_separate_cooldowns(self):
        study = StudyAI(Path("unused.sqlite3"))
        with (
            patch("sdo_reborn.study_ai.time.monotonic", return_value=100) as clock,
            patch.object(study, "direct") as request,
        ):
            study._timed_request("key", "quiz", {})
            study._timed_request("key", "pdf_topics", [])
            study.assignment("key", {"topic": "Тема"}, b"%PDF-")
            study._timed_request("key", "quiz", {})
            for kind in ("summary", "assignment"):
                with self.assertRaisesRegex(AIError, "120 с"):
                    study._timed_request("key", kind, {})
            clock.return_value = 219.1
            with self.assertRaisesRegex(AIError, "1 с"):
                study._timed_request("key", "pdf_topics", [])
            clock.return_value = 220
            study._timed_request("key", "pdf_topics", [])
            self.assertEqual(request.call_count, 5)

    def test_word_table_is_editable_ooxml_and_supports_six_columns(self):
        import io

        table = {"caption": "Результаты", "headers": ["№", "Показатель", "№", "Источник", "Значение", "Примечание"],
                 "rows": [["1", "А", "2", "Б", "3", "В"]]}
        draft = document("Курс", "1.1", "Тема", "Иванов И И", "Группа", "Специальность",
                         [{"heading": "Таблица", "paragraphs": [], "tables": [table]}], "Материал")
        with ZipFile(io.BytesIO(draft)) as archive:
            xml = archive.read("word/document.xml").decode()
        self.assertIn("<w:tbl>", xml)
        self.assertNotIn("<w:tblHeader", xml)
        self.assertEqual(xml.count("<w:gridCol"), 6)
        self.assertIn("Результаты", xml)
        self.assertIn("Примечание", xml)

    def test_table_prompt_is_separate_from_plain_assignment_prompt(self):
        self.assertIn("tables", TABLE_PROMPT)
        self.assertIn("headers в исходном порядке", TABLE_PROMPT)

    def test_gemini_retries_on_503(self):
        for kind, payload in (
            ("quiz", {"questions": []}),
            ("pdf_topics", [("topic-1", "Тема", [b"%PDF-"])]),
            ("assignment", ({"topic": "Тема", "assignment": "Задание"}, b"%PDF-")),
        ):
            unavailable = MagicMock(status_code=503)
            success = MagicMock(status_code=200)
            success.json.return_value = {
                "candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "[]"}]}}],
            }
            with (
                patch("sdo_reborn.study_ai.requests.post", side_effect=[unavailable] * 4 + [success]) as post,
                patch("sdo_reborn.study_ai.time.sleep") as delay,
            ):
                self.assertEqual(StudyAI.direct("key", kind, payload), [])
                self.assertEqual(post.call_count, 5)
                self.assertEqual(unavailable.close.call_count, 4)
                self.assertEqual(delay.call_args_list, [call(value) for value in [6, 9, 12, 15]])

    def test_exhausted_503_unlocks_manual_retry_and_403_does_not_retry(self):
        study = StudyAI(Path("unused"))
        with (
            patch("sdo_reborn.study_ai.requests.post", return_value=MagicMock(status_code=503)) as post,
            patch("sdo_reborn.study_ai.time.sleep"),
        ):
            with self.assertRaisesRegex(AIError, "503"):
                study._timed_request("key", "quiz", {})
            self.assertEqual(post.call_count, 5)
            post.return_value = MagicMock(status_code=403)
            post.return_value.json.return_value = {}
            with self.assertRaises(AIError):
                study._timed_request("key", "quiz", {})
            self.assertEqual(post.call_count, 6)

    def test_pdf_summary_waits_five_minutes_and_reports_read_timeout(self):
        from requests.exceptions import ReadTimeout

        topic = {"url": PDF, "title": "Тема", "pdfs": [PDF]}
        with (
            TemporaryDirectory() as directory,
            patch("sdo_reborn.study_ai.requests.post", side_effect=ReadTimeout) as request,
        ):
            study = StudyAI(Path(directory) / "study.sqlite3")
            with self.assertRaisesRegex(AIError, "не ответил за 5 минут"):
                study.topic_summaries("student", [topic], {"mode": "gemini", "key": "fixture"},
                                      lambda _: b"%PDF-", "generate")
            request.assert_called_once()
            self.assertEqual(request.call_args.kwargs["timeout"], (7, 300))

    def test_saved_summary_reopens_after_restart_without_contacting_gemini_or_sdo(self):
        topic = {"url": "https://sdo.i-spo.ru/mod/page/view.php?id=17", "title": "Тема", "pdfs": [PDF]}
        text = "## Определение\nУчебный пример"
        with (
            TemporaryDirectory() as directory,
            patch.object(StudyAI, "direct", return_value=[
                {"topicId": "topic-1", "markdown": text, "warning": ""},
            ]) as gemini,
            patch.object(StudentFiles, "_download_pdf", return_value=summary_pdf("Тема", text)) as download,
            patch.dict("os.environ", {"XDG_CACHE_HOME": directory, "LOCALAPPDATA": directory}),
        ):
            path = Path(directory) / "study-ai.sqlite3"
            files = StudentFiles(SimpleNamespace(username="alice"))
            files.pdf_document(PDF)
            StudyAI(path).topic_summaries("alice", [topic], {"mode": "gemini", "key": "fixture"},
                                         StudentFiles(SimpleNamespace(username="alice")).pdf_document, "generate")
            saved = StudyAI(path).topic_summaries("alice", [topic], {}, None, "cached")
            self.assertEqual(saved, [{"index": 0, "markdown": text, "warning": ""}])
            self.assertTrue(summary_pdf(topic["title"], saved[0]["markdown"]).startswith(b"%PDF-"))
            self.assertEqual(StudyAI(path).topic_summaries("bob", [topic], {}, None, "cached"), [])
            gemini.assert_called_once()
            download.assert_called_once()

    def test_document_reader_extracts_text_from_a_local_pdf(self):
        content = summary_pdf("Материал", "История России")
        with TemporaryDirectory() as directory:
            path = Path(directory) / "lesson.pdf"
            path.write_bytes(content)
            document = read_document(path)
            self.assertTrue(document.paginated)
            self.assertIn("История России", document.parts[0])


class WholeQuizTests(unittest.TestCase):
    @staticmethod
    def page(index):
        return f"""<main id="region-main">
          <form action="/mod/quiz/processattempt.php" method="post">
          <input type="hidden" name="sesskey" value="k">
          <input type="hidden" name="attempt" value="42">
          <input type="hidden" name="thispage" value="{index}">
          <input type="hidden" name="nextpage" value="{1 if not index else -1}">
          <div class="que multichoice"><div class="qtext">Вопрос {index}</div>
          <label><input type="radio" name="q{index}" value="1">Да</label>
          <label><input type="radio" name="q{index}" value="0">Нет</label></div>
          <button>Далее</button></form></main>
          <a class="qnbutton" href="?attempt=42&page=0">1</a>
          <a class="qnbutton" href="?attempt=42&page=1">2</a>"""

    def setUp(self):
        self.client = MagicMock()
        self.sections = StudentSections(self.client)
        self.token = self.sections.forms.describe(BeautifulSoup(self.page(0), "html.parser"),
                                                  BASE + "?attempt=42&page=0", project_content)[0]["token"]
        self.other = SimpleNamespace(url=BASE + "?attempt=42&page=1", text=self.page(1))
        self.client._authenticated_response.return_value = self.other

    def test_reads_linked_questions_without_consuming_form(self):
        groups = self.sections.quiz_pages(self.token)
        self.assertEqual(groups[0]["widgets"][0]["name"], "q1")
        self.client._authenticated_response.assert_called_once_with(self.other.url)
        self.assertIn(self.token, self.sections.forms.pending)

    def test_wrong_attempt_missing_page_and_incomplete_navigation(self):
        for page in [self.page(0), self.page(1).replace('value="42"', 'value="43"'),
                     self.page(1) + '<a class="qnbutton" href="?attempt=42&page=1">3</a>']:
            self.other.text = page
            with self.assertRaises(SDOError):
                self.sections.quiz_pages(self.token)

    def test_one_request_for_all_questions_then_local_lookup(self):
        questions = [{"id": i, "question": str(i), "multiple": False,
                      "options": [{"id": 0, "text": "Да"}, {"id": 1, "text": "Нет"}]} for i in range(2)]
        answers = [{"questionId": i, "optionIds": [i]} for i in range(2)]
        with TemporaryDirectory() as directory, patch.object(StudyAI, "direct", return_value=answers) as send:
            path = Path(directory) / "ai.db"
            payload = {"questions": questions}
            result = StudyAI(path).run("a", "quiz", "all", payload, {"key": "fixture"})
            self.assertEqual(result["data"], answers)
            saved = StudyAI(path).run("a", "quiz", "other", {"questions": [dict(questions[1], id=0)]}, cached_only=True)
            self.assertEqual(saved["data"], [{"questionId": 0, "optionIds": [1]}])
            send.assert_called_once_with("fixture", "quiz", payload)

    def test_mix_pdf_and_text_in_one_summary(self):
        topics = [{"url": "a", "title": "A", "pdfs": [PDF]}, {"url": "b", "title": "B", "pdfs": [], "text": "Текст"}]
        answers = [{"topicId": f"topic-{i}", "markdown": "Пример", "warning": ""} for i in (1, 2)]
        with TemporaryDirectory() as directory, patch.object(StudyAI, "direct", return_value=answers) as send:
            pdf = summary_pdf("Тема", "Материал")
            StudyAI(Path(directory) / "ai.db").topic_summaries("a", topics, {"mode": "gemini", "key": "fixture"},
                                                               lambda url: pdf, "generate")
            send.assert_called_once_with("fixture", "pdf_topics", [("topic-1", "A", [pdf]), ("topic-2", "B", ["Текст"])])

class EssayAttachmentTests(unittest.TestCase):
    def test_attachment_manager_bound_to_question_not_editor(self):
        html = """<main id="region-main">
          <form method="post" action="/mod/quiz/processattempt.php">
          <input type="hidden" name="sesskey" value="k">
          <div class="que essay"><div class="qtext">Задание</div>
          <input type="hidden" name="q12:1_attachments" value="42">
          <input type="checkbox" name="q12:1_:flagged"><div class="filemanager"></div></div>
          <input type="submit" value="Закончить попытку..."></form>
          <script>M.form_filemanager.init(Y, {"itemid":42,"maxfiles":1});</script></main>"""
        forms = ActivityForms(MagicMock())
        def describe(source):
            return forms.describe(BeautifulSoup(source, "html.parser"), BASE + "?attempt=12", project_content)
        form, = describe(html)
        self.assertTrue(form["upload"])
        self.assertEqual(forms.upload_limit(form["token"]), 1)
        self.assertTrue(form["groups"][0]["content"])
        self.assertEqual(describe(html.replace('value="42"', 'value="43"')), [])

    def test_draft_without_course_or_pdf_excludes_upload_step(self):
        bridge = SimpleNamespace(_update_gate=threading.Lock(), _restarting=False, _update_work=0,
                                 client=MagicMock(), _lock=MagicMock(), _study_config=MagicMock(),
                                 _study_ai=MagicMock(), window=MagicMock(), student_sections=MagicMock())
        bridge.client.username = "test"
        bridge._study_config.return_value = {"key": "fixture"}
        bridge._study_ai.assignment.return_value = [{"heading": "Ответ", "paragraphs": ["Пример"]}]
        with TemporaryDirectory() as tmp, patch.object(app.content_cache, "store"), patch.object(app.subprocess, "Popen"):
            path = Path(tmp) / "draft.docx"
            bridge.window.create_file_dialog.return_value = str(path)
            for title, system in [("Задание 1", "СДО"), ("Задание 2*", "SDO")]:
                instructions = f"5. Смысловой вопрос\n4. Название файла\n5. Загрузите файл ответа в {system} и отправьте на проверку."
                result = app.Bridge.study_assignment_doc(bridge, "", "", title, title, "", instructions,
                    {"name":"Тест Пример", "group":"1", "specialty":"Пример"})
                self.assertTrue(result.get("saved"), result)
                _, context, material = bridge._study_ai.assignment.call_args.args
                self.assertIsNone(material)
                self.assertEqual(context, {"topic":title, "assignment":"5. Смысловой вопрос\n4. Название файла"})
                with ZipFile(path) as doc:
                    self.assertIn(title, doc.read("word/document.xml").decode())
            bridge.student_sections.lesson_pdf.assert_not_called()


class AvatarResolutionTests(unittest.TestCase):
    def test_large_avatar_preferred_and_reused(self):
        small = "https://sdo.i-spo.ru/pluginfile.php/7/user/icon/boost/f2?rev=9"
        large = small.replace("/f2?", "/f1?")
        files = StudentFiles(SimpleNamespace(username="test"))
        with TemporaryDirectory() as tmp, patch("sdo_reborn.platforms.content_cache.LOG_DIR", Path(tmp)), \
                patch.object(files, "_download", return_value=Path("web/icon.png").read_bytes()) as download:
            self.assertEqual(files.image(small), files.image(large))
            download.assert_called_once_with(large, 12 * 1024 * 1024)

    def test_invalid_full_size_falls_back_to_original_photo(self):
        small = "https://sdo.i-spo.ru/pluginfile.php/7/user/icon/boost/f3"
        files = StudentFiles(SimpleNamespace(username=""))
        with patch.object(files, "_download", side_effect=[b"bad", Path("web/icon.png").read_bytes()]) as download:
            self.assertTrue(files.image(small).startswith("data:image/png"))
            self.assertEqual([args[0][0] for args in download.call_args_list], [small[:-1]+"1", small])


class CourseProgressTests(unittest.TestCase):
    def test_open_course_supplies_progress_and_explicit_refresh_bypasses_cache(self):
        client = MagicMock()
        client._get.return_value = '<div id="region-main"></div>'
        client.topics.side_effect = [
            [{"completed": True}, {"completed": False}, {"completed": None}, {}],
            [{"completed": True}, {"completed": True}],
        ]
        sections = StudentSections(client)
        url = 'https://sdo.i-spo.ru/course/view.php?id=17'
        sections._programs = [{"id": "12"}]
        client.curriculum.return_value = [{"accessible": True, "url": url}]
        self.assertEqual(sections.course(url)["progress"], {"completed": 1, "total": 2})
        self.assertEqual(sections.course_progress(url), {"completed": 1, "total": 2})
        client._get.assert_called_once_with(url)
        self.assertEqual(sections.course_progress(url, True), {"completed": 2, "total": 2})
        self.assertEqual(client._get.call_count, 2)

    def test_progress_counts_only_required_items_and_prerequisites(self):
        from sdo_reborn.client import calculate_course_progress
        items = [
            {"kind": "раздел", "title": "Раздел 1"},
            {"kind": "page", "title": "Тема 1.1", "completed": True},
            {"kind": "page", "title": "Тема 1.2 (дополнительная)", "completed": False},
            {"kind": "assignauto", "title": "Самостоятельная работа 1.1", "completed": True},
            {"kind": "assign", "title": "Задание 1", "completed": False},
            {"kind": "quiz", "title": "Тестовые вопросы", "completed": True, "optional": True},
            {"kind": "раздел", "title": "Рекомендуемые задания"},
            {"kind": "assignpractice", "title": "Практическое занятие 1", "completed": False},
            {"kind": "раздел", "title": "Итоговая аттестация"},
            {
                "kind": "quiz",
                "title": "Итоговое тестирование",
                "locked": True,
                "required_topics": ["Тема 1.1", "Задание 1"],
            },
        ]
        # Required: Тема 1.1 (True, prerequisite) + Задание 1 (False, prerequisite & assessment)
        # + Итоговое тестирование (False, locked required assessment)
        self.assertEqual(calculate_course_progress(items), {"completed": 1, "total": 3})

    def test_progress_excludes_optional_when_no_prerequisites_exist(self):
        from sdo_reborn.client import calculate_course_progress
        items = [
            {"kind": "assignauto", "title": "Самостоятельная работа 1.1", "completed": False},
            {"kind": "assign", "title": "Задание 1", "completed": True},
            {"kind": "quiz", "title": "Итоговое тестирование", "completed": False},
            {"kind": "page", "title": "Рекомендуемое для выполнения", "completed": True},
        ]
        self.assertEqual(calculate_course_progress(items), {"completed": 1, "total": 2})

    def test_progress_handles_only_optional_items_without_error(self):
        from sdo_reborn.client import calculate_course_progress
        items = [
            {"kind": "assignauto", "title": "Самостоятельная работа 1.1", "completed": True},
            {"kind": "page", "title": "Дополнительный материал", "completed": False},
        ]
        self.assertEqual(calculate_course_progress(items), {"completed": 0, "total": 0})


class QuizUploadRulesTests(unittest.TestCase):
    def test_rules_follow_attempt_and_limit_only_direct_pdf(self):
        from reportlab.pdfgen.canvas import Canvas
        from sdo_reborn.sections import quiz_upload_rules, quiz_start_details
        soup = BeautifulSoup("""<main id="region-main"><div id="intro">
        <p>PDF-файл должен содержать не более 10 страниц. Если больше, используйте ZIP.</p>
        <p>В качестве ответа Вы загружаете файл в формате: .pdf /.7z /.zip</p>
        </div></main>""", "html.parser")
        self.assertIn('10 страниц', str(quiz_start_details(soup)))
        section = StudentSections(MagicMock())
        section._quiz_rules['5'] = quiz_upload_rules(soup)
        attempt = BeautifulSoup("""<main id="region-main"><div role="main">
        <form method="post" action="/mod/quiz/processattempt.php">
        <input type="hidden" name="sesskey" value="k">
        <div class="que essay"><div class="qtext">Задание</div>
        <input type="hidden" name="q12:1_attachments" value="42">
        <div class="form-filetypes-descriptions">PDF .pdf Архив .zip .7z</div></div>
        <input type="submit" value="Закончить попытку..."></form></div>
        <script>M.form_filemanager.init(Y, {"itemid":42,"maxfiles":1});</script></main>""", "html.parser")
        form, = section._material(BASE + '?attempt=12&cmid=5', attempt)['forms']
        self.assertIn('10 страниц', form['uploadRules'])
        self.assertEqual(form['allowedExtensions'], ['.7z', '.pdf', '.zip'])
        check = lambda path: section.validate_activity_attachments(form['token'], 1, [path])
        with self.assertRaisesRegex(SDOError, "принимает"):
            check('draft.docx')
        check('work.ZIP')
        with TemporaryDirectory() as folder:
            for count in (10, 11):
                path = Path(folder) / f'{count}.pdf'
                pdf = Canvas(str(path))
                for _ in range(count):
                    pdf.showPage()
                pdf.save()
                if count == 10:
                    check(path)
                else:
                    with self.assertRaisesRegex(SDOError, 'ZIP'):
                        check(path)


class AssignmentFormatTests(unittest.TestCase):
    def test_pdf_draft_saves_word_only(self):
        bridge = SimpleNamespace(_update_gate=threading.Lock(), _restarting=False, _update_work=0,
                                 client=MagicMock(), _lock=MagicMock(), _study_config=MagicMock(), _study_ai=MagicMock(), window=MagicMock())
        bridge.client.username = "test"
        bridge._study_config.return_value = {"key": "fixture"}
        bridge._study_ai.assignment.return_value = [{
            "heading": "Ответ", "paragraphs": ["Пример & пояснение"],
            "tables": [{"headers": ["Название", "Описание"], "rows": [["Пример", "Значение"]]}],
        }]
        with TemporaryDirectory() as tmp, patch.object(app.content_cache, "store"), patch.object(app.subprocess, "Popen"):
            path = Path(tmp) / "draft.pdf"
            bridge.window.create_file_dialog.return_value = str(path)
            result = app.Bridge.study_assignment_doc(bridge, "Экология", "", "Задание 1", "Задание 1", "",
                "Заполните таблицу", {"name":"Тест Пример", "group":"1", "specialty":"Пример"}, "pdf")
            self.assertTrue(result.get("saved"), result)
            self.assertTrue(result.get("requiresPdf"))
            self.assertTrue(bridge.window.create_file_dialog.call_args.kwargs["save_filename"].endswith(".docx"))
            self.assertFalse(path.exists())
            with ZipFile(path.with_suffix(".docx")) as archive:
                xml = archive.read("word/document.xml").decode()
                self.assertIn("<w:tbl>", xml)
                self.assertIn("<w:pageBreakBefore/>", xml)
                self.assertNotIn("txbxContent", xml)
                self.assertIn('w:sz w:val="28"', archive.read("word/styles.xml").decode())

    def test_cancelled_draft_skips_save_dialog(self):
        bridge = SimpleNamespace(_update_gate=threading.Lock(), _restarting=False, _update_work=0,
                                 client=MagicMock(), _lock=MagicMock(), _study_config=MagicMock(), _study_ai=MagicMock(), window=MagicMock())
        bridge.client.username = "test"
        bridge._study_config.return_value = {"key": "fixture"}

        def cancel_during_ai(*_args):
            app.Bridge.cancel_assignment_draft(bridge)
            return [{"heading": "Ответ", "paragraphs": ["Пример"]}]

        bridge._study_ai.assignment.side_effect = cancel_during_ai
        with patch.object(app.content_cache, "store"):
            result = app.Bridge.study_assignment_doc(bridge, "Экология", "", "Задание 1", "Задание 1", "",
                "Опишите пример", {"name":"Тест Пример", "group":"1", "specialty":"Пример"}, "docx")
        self.assertTrue(result.get("ok"))
        self.assertFalse(result.get("saved"))
        self.assertTrue(result.get("cancelled"))
        bridge.window.create_file_dialog.assert_not_called()


class MultianswerClozeTests(unittest.TestCase):
    def test_multianswer_without_qtext_extracts_formulation_and_cleans_labels(self):
        from sdo_reborn.activity_forms import ActivityForms
        from sdo_reborn.sections import project_content

        html = """<main id="region-main"><form id="responseform" method="post" action="https://sdo.i-spo.ru/mod/quiz/processattempt.php?cmid=42">
        <input type="hidden" name="attempt" value="100"/>
        <input type="hidden" name="sesskey" value="abc"/>
        <div id="question-100-3" class="que multianswer deferredfeedback notyetanswered">
          <div class="content"><div class="formulation clearfix">
            <h4 class="accesshide">Текст вопроса</h4>
            <p>Первый термин: <span class="subquestion"><label class="accesshide" for="q1">Ответ {$a} Вопрос 3</label><input id="q1" type="text" name="q100:3_sub1_answer" value=""/></span>,
            второй: <span class="subquestion"><label class="accesshide" for="q2">Ответ {$a} Вопрос 3</label><input id="q2" type="text" name="q100:3_sub2_answer" value=""/></span>.</p>
          </div></div>
        </div>
        <button type="submit" name="next" value="1">Закончить попытку...</button>
        </form></main>"""
        soup = BeautifulSoup(html, "html.parser")
        forms = ActivityForms(MagicMock()).describe(
            soup,
            "https://sdo.i-spo.ru/mod/quiz/attempt.php?attempt=100&cmid=42&page=2",
            project_content,
        )
        self.assertEqual(len(forms), 1)
        group = forms[0]["groups"][0]
        self.assertEqual([w["label"] for w in group["widgets"]], ["Пропуск 1", "Пропуск 2"])
        text = json.dumps(group["content"], ensure_ascii=False)
        self.assertIn("Первый термин:", text)
        self.assertIn("[Пропуск 1]", text)
        self.assertIn("[Пропуск 2]", text)
        self.assertNotIn("{$a}", text)
        self.assertNotIn("Текст вопроса", text)


class DdwtosQuestionTests(unittest.TestCase):
    def test_ddwtos_converts_drag_groups_to_selects_and_submits_choice_index(self):
        from sdo_reborn.activity_forms import ActivityForms
        from sdo_reborn.sections import project_content

        html = """<main id="region-main"><form id="responseform" method="post" action="https://sdo.i-spo.ru/mod/quiz/processattempt.php?cmid=55">
        <input type="hidden" name="attempt" value="200"/>
        <input type="hidden" name="sesskey" value="tok"/>
        <div id="question-200-1" class="que ddwtos deferredfeedback notyetanswered">
          <div class="content"><div class="formulation clearfix">
            <h4 class="accesshide">Текст вопроса</h4>
            <div class="qtext">
              <p>Расположите события по порядку.</p>
              <p><span class="place1 drop active group1">&nbsp;<span class="accesshide">Blank 1 Вопрос 1</span></span></p>
              <p><span class="place2 drop active group1">&nbsp;<span class="accesshide">Blank 2 Вопрос 1</span></span></p>
              <p><span class="place3 drop active group2">&nbsp;<span class="accesshide">Blank 3 Вопрос 1</span></span></p>
            </div>
            <div class="answercontainer">
              <div class="draggrouphomes1">
                <span class="draghome choice1 group1 dragplaceholder">Событие&nbsp;А</span>
                <span class="draghome user-select-none choice1 group1 unplaced">Событие&nbsp;А</span>
                <span class="draghome choice2 group1 dragplaceholder">Событие&nbsp;Б</span>
                <span class="draghome user-select-none choice2 group1 unplaced">Событие&nbsp;Б</span>
              </div>
              <div class="draggrouphomes2">
                <span class="draghome choice1 group2 dragplaceholder">Итог&nbsp;1</span>
                <span class="draghome user-select-none choice1 group2 unplaced">Итог&nbsp;1</span>
              </div>
            </div>
            <input type="hidden" class="placeinput place2 group1" name="q200:1_p2" value="0"/>
            <input type="hidden" class="placeinput place1 group1" name="q200:1_p1" value="0"/>
            <input type="hidden" class="placeinput place3 group2" name="q200:1_p3" value="1"/>
          </div></div>
        </div>
        <input type="submit" name="next" value="Следующая страница"/>
        </form></main>"""
        client = MagicMock()
        response = MagicMock(url="https://sdo.i-spo.ru/mod/quiz/attempt.php?attempt=200&cmid=55&page=1",
                             text='<main id="region-main"></main>')
        client._request.return_value = response
        handler = ActivityForms(client)
        forms = handler.describe(
            BeautifulSoup(html, "html.parser"),
            "https://sdo.i-spo.ru/mod/quiz/attempt.php?attempt=200&cmid=55",
            project_content,
        )
        self.assertEqual(len(forms), 1)
        group = forms[0]["groups"][0]
        widgets = group["widgets"]
        self.assertEqual([w["label"] for w in widgets], ["Пропуск 1", "Пропуск 2", "Пропуск 3"])
        self.assertEqual([w["kind"] for w in widgets], ["select", "select", "select"])
        self.assertEqual(widgets[0]["options"], [
            {"value": "0", "label": ""},
            {"value": "1", "label": "Событие А"},
            {"value": "2", "label": "Событие Б"},
        ])
        self.assertEqual(widgets[2]["options"], [
            {"value": "0", "label": ""},
            {"value": "1", "label": "Итог 1"},
        ])
        self.assertEqual(widgets[2]["value"], "1")
        text = json.dumps(group["content"], ensure_ascii=False)
        self.assertIn("[Пропуск 1]", text)
        self.assertIn("[Пропуск 3]", text)
        self.assertNotIn("Blank 1", text)
        handler.submit(forms[0]["token"], 0, {"q200:1_p1": "2", "q200:1_p2": "1", "q200:1_p3": "1"}, [])
        sent = client._request.call_args.kwargs["data"]
        self.assertEqual(sent["q200:1_p1"], "2")
        self.assertEqual(sent["q200:1_p2"], "1")
        self.assertEqual(sent["q200:1_p3"], "1")
