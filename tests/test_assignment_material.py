"""Offline material and draft tests. No real login, accounts, Google request, or submission."""
import base64
import io
import json
import threading
import unittest
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from zipfile import ZipFile

from bs4 import BeautifulSoup
from reportlab.pdfgen.canvas import Canvas
from sdo_reborn import app
from sdo_reborn.assignment_material import MAX_TEXT, lesson_parts
from sdo_reborn.client import SDOClient, SDOError
from sdo_reborn.sections import NoBookPages, StudentSections
from sdo_reborn.study_ai import StudyAI

ORIGIN = "https://sdo.i-spo.ru"
TOPIC = ORIGIN + "/mod/page/view.php?id=17"
FILES = ORIGIN + "/pluginfile.php/100/mod_resource/content/7/"
TASK = ORIGIN + "/mod/assign/view.php?id=9"
PROFILE = {"name":"Fixture Name", "group":"PRIVATE_GROUP", "specialty":"PRIVATE_SPECIALTY"}


def html(content):
    return ('<html><meta charset="utf-8"><header><a href="/login/logout.php?sesskey=PRIVATE_KEY">PRIVATE_USER</a></header>'
            '<main id="region-main"><div role="main">' + content + '</div></main></html>').encode()


def word():
    data = io.BytesIO()
    with ZipFile(data, "w") as archive:
        archive.writestr("word/document.xml", b'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            b'<w:body><w:p><w:r><w:t>Use the past perfect.</w:t></w:r></w:p><w:tbl><w:tr><w:tc><w:p><w:r><w:t>had written</w:t>'
            b'</w:r><w:r><w:rPr><w:vanish/></w:rPr><w:t>PRIVATE_HIDDEN</w:t></w:r></w:p></w:tc></w:tr></w:tbl></w:body></w:document>')
        archive.writestr("docProps/core.xml", b'PRIVATE_AUTHOR')
    return data.getvalue()


def pdf():
    data = io.BytesIO()
    canvas = Canvas(data)
    canvas.drawString(10, 100, 'English material')
    canvas.save()
    return data.getvalue()


class Response:
    def __init__(self, url, mime, body):
        self.url = url
        self.headers = {"Content-Type": mime}
        self.body = body
    def __enter__(self):
        return self
    def __exit__(self, *_):
        return False
    def iter_content(self, size):
        for i in range(0, len(self.body), size):
            yield self.body[i:i+size]


class MaterialsTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.client = SDOClient()
        self.addCleanup(self.client.close)
        self.client.username = "PRIVATE_LOGIN"
        self.sections = StudentSections(self.client)
        self.fixtures = {}
        self.reads = []

        def get(method, url, *, stream):
            self.assertEqual((method, stream), ("GET", True))
            self.reads.append(url)
            self.assertIn(url, self.fixtures)
            response = self.fixtures[url]
            if isinstance(response, Exception):
                raise response
            return Response(*response)
        fake = patch.object(self.client, "_request", side_effect=get)
        fake.start()
        self.addCleanup(fake.stop)
        self.bridge = SimpleNamespace(_update_gate=threading.Lock(), _restarting=False, _update_work=0, client=self.client, student_sections=self.sections,
            _study_config=lambda:{"key": "fixture"}, _lock=SimpleNamespace(hold=lambda **_:nullcontext()),
            _study_ai=StudyAI(self.root/"ai.db"), window=MagicMock(), _assignment_student=lambda _:PROFILE)
        self.bridge.window.create_file_dialog.return_value = str(self.root / "draft.docx")
        success = MagicMock(status_code=200)
        success.json.return_value = {"candidates":[{"finishReason":"STOP","content":{"parts":[{"text": json.dumps(
            [{"heading":"Draft","paragraphs":["Example answer"]}])}]}}]}
        transport = patch("sdo_reborn.study_ai.requests.post", return_value=success)
        self.transport = transport.start()
        self.addCleanup(transport.stop)
        cache = patch.object(app.content_cache, "LOG_DIR", self.root)
        cache.start()
        self.addCleanup(cache.stop)

    def put(self, url, mime, data, final=None):
        self.fixtures[url] = (final or url, mime, data)
        return url

    def draft(self, url=TOPIC):
        with patch.object(app.subprocess,"Popen"):
            return app.Bridge.study_assignment_doc(self.bridge, "English", "2", "Conditionals", "Topic 2",
                url, "Write two English sentences.", PROFILE)

    def body(self):
        self.transport.assert_called_once()
        parts = self.transport.call_args.kwargs["json"]["contents"][0]["parts"]
        serialized = json.dumps(parts)
        for value in ("PRIVATE_", "https://", "sesskey", "form widgets", "Fixture Name"):
            self.assertNotIn(value, serialized)
        return parts

    def test_scoped_html_includes_word_and_pdf_not_metadata(self):
        word_url = self.put(FILES+"lesson.docx", "application/octet-stream", word())
        data = pdf()
        pdf_url = self.put(FILES+"lecture.pdf", "application/pdf", data)
        self.put(TOPIC, "text/html", html('<div class="generalbox mod_page_content"><p>Use <a href="https://invalid.test/">conditionals</a> in English.</p>'
            '<form>form widgets<input value="PRIVATE_KEY"></form><p hidden>PRIVATE_HIDDEN</p>'
            '<a href="' + word_url + '">Word</a><a href="' + pdf_url + '">PDF</a></div>'))
        self.assertTrue(self.draft().get("saved"))
        self.assertEqual(self.reads, [TOPIC, word_url, pdf_url])
        parts = self.body()
        self.assertIn("Use conditionals in English.", str(parts))
        self.assertIn("Use the past perfect.", str(parts))
        self.assertIn("had written", str(parts))
        self.assertEqual([p["inlineData"] for p in parts if "inlineData" in p],
                         [{"mimeType":"application/pdf", "data":base64.b64encode(data).decode()}])
        with ZipFile(self.root/"draft.docx") as doc:
            self.assertIn(b"Fixture Name", doc.read("word/document.xml"))

    def test_iframe_docx_of_nwresource(self):
        topic = ORIGIN + "/mod/nwresource/view.php?id=17&pid=10"
        file = self.put(FILES+"grammar.docx", "application/octet-stream", word())
        self.put(topic, "text/html", html('<iframe src="'+ file +'"></iframe>'))
        self.assertTrue(self.draft(topic).get("saved"))
        self.assertIn("had written", str(self.body()))

    def test_resource_redirects_to_plain_txt(self):
        source = ORIGIN + "/mod/resource/view.php?id=21"
        self.put(source, "text/plain; charset=UTF-8", b"How to ask questions.", FILES+"lesson.txt")
        self.assertTrue(self.draft(source).get("saved"))
        self.assertIn("How to ask questions.", str(self.body()))

    def test_failed_or_unreadable_material_never_contacts_gemini(self):
        for mime, blob, final in (
            ("text/html", html('<h2>Topic 2</h2>'), TOPIC),
            ("text/html", html('<a href="https://elsewhere.test/lesson.docx">Download</a>'), TOPIC),
            ("text/html", html('<form>form widgets</form>'), TOPIC),
            ("text/html", html('PRIVATE_LOGIN'), ORIGIN+"/user/profile.php"),
            ("text/html", html('PRIVATE_KEY'), ORIGIN+"/login/index.php"),
            ("text/plain", b"x"*(MAX_TEXT+1), FILES+"large.txt"),
            ("application/msword", b"old Word", FILES+"lesson.doc"),
            ("application/octet-stream", b"broken Word", FILES+"lesson.docx")):
            with self.subTest(mime=mime, final=final):
                self.put(TOPIC, mime, blob, final)
                self.assertFalse(self.draft()["ok"])
                self.transport.assert_not_called()
        self.fixtures[TOPIC] = SDOError("Не удалось связаться с СДО")
        self.assertIn("СДО", self.draft()["error"])
        self.transport.assert_not_called()

    def test_forbidden_source_before_network(self):
        for value in [ORIGIN+"/message/index.php", "https://elsewhere.test/topic.docx", TOPIC+"&sesskey=PRIVATE_KEY",
                      ORIGIN+"/pluginfile.php/21/user/private/essay.docx"]:
            with self.subTest(value=value), self.assertRaises(SDOError):
                lesson_parts(self.sections, value)
        self.assertEqual(self.reads, [])

    def test_original_pdf_book_uses_existing_cache_path(self):
        book = ORIGIN+"/mod/gbooks/view.php?id=17"
        with patch.object(self.sections, "lesson_pdf", return_value=pdf()) as old:
            self.assertTrue(self.draft(book).get("saved"))
            old.assert_called_once_with(book)
        self.assertEqual(self.body()[-1]["inlineData"]["mimeType"], "application/pdf")

    def test_book_falls_back_only_for_missing_pages(self):
        book = ORIGIN+"/mod/gbooks/view.php?id=17"
        with patch.object(self.sections, "lesson_pdf", side_effect=SDOError("СДО недоступна")):
            self.assertIn("СДО недоступна", self.draft(book)["error"])
            self.assertFalse(self.reads)
        with patch.object(self.sections, "lesson_pdf", side_effect=NoBookPages("No pages")):
            self.put(book, "text/html", html("<p>English course handout</p>"))
            self.assertTrue(self.draft(book).get("saved"))
            self.assertIn("English course handout", str(self.body()))

    def test_assignment_instructions_come_from_intro_not_submission(self):
        page = html('<div id="intro"><p>Choose the verb.</p></div><div class="submissionstatustable">PRIVATE_PRIOR_ANSWER</div>')
        result = self.sections._material(TASK, BeautifulSoup(page, "html.parser"))
        self.assertEqual(result["assignmentInstructions"], "Choose the verb.")

    def test_legacy_assignment_without_intro_keeps_exercise_but_not_status(self):
        for mod in ("assignauto", "assignpractice"):
            page = html('<p>Задание 1. Переведите слова.</p><ul><li>one</li><li>two</li></ul>'
                        '<div class="submissionstatustable"><p>PRIVATE_ANSWER</p></div><p>Статус ответа: черновик</p><p>PRIVATE_EMAIL</p>')
            result = self.sections._material(TASK.replace("assign/", mod+"/"), BeautifulSoup(page, "html.parser"))
            self.assertEqual(result["assignmentInstructions"], "Задание 1. Переведите слова.\none\ntwo")
