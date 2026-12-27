import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from bs4 import BeautifulSoup

from sdo_reborn import app
from sdo_reborn.client import SDOClient
from sdo_reborn.sections import StudentSections, quiz_result_details


class CoursePresentationTests(unittest.TestCase):
    def test_completion_conditions(self):
        conditions = ["Выполнено: Получить оценку Не удалось выполнить: Получить проходной балл",
                      "Надо сделать: Завершить", "Выполнено: Завершить", "Done: read To do: pass", ""]
        rows = "".join(f'<li class="activity"><a href="/mod/quiz/view.php?id={i}">Тест</a>'
                       f'<div class="automatic-completion-conditions">{text}</div></li>'
                       for i, text in enumerate(conditions))
        html = f'<main id="region-main"><div class="course-content">{rows}</div></main>'
        topics = SDOClient().topics("/course/view.php?id=1", html)
        self.assertEqual([item["completed"] for item in topics], [False, False, True, False, None])

    def test_filter_is_persistent_and_private(self):
        def session(username):
            bridge = app.Bridge.__new__(app.Bridge)
            bridge.client = SimpleNamespace(username=username)
            bridge._home_cache_lock = threading.Lock()
            return bridge
        with TemporaryDirectory() as tmp, patch.object(app, "LOG_DIR", Path(tmp)):
            self.assertTrue(session("first").course_filter(17, True))
            self.assertTrue(session("first").course_filter("17"))
            self.assertFalse(session("second").course_filter(17))
            self.assertFalse(session("first").course_filter(18))
            self.assertFalse(session("first").course_filter(17, False))
            self.assertFalse(session("first").course_filter(17))

    def test_readonly_attachment_and_unknown_form(self):
        section = StudentSections(MagicMock())
        url = "https://sdo.i-spo.ru/mod/assignauto/view.php?id=3"
        for cell, warning in [('<a href="/pluginfile.php/3/file.docx">file.docx</a>', False), ("", True)]:
            soup = BeautifulSoup(f'<div id="region-main"><div role="main"><table><tr><th>Ответ на задание</th>'
                                 f'<td>{cell}</td></tr></table></div></div>', "html.parser")
            data = section._material(url, soup)
            self.assertEqual(bool(data["notice"]), warning)
            if cell:
                self.assertIn("file.docx", str(data["blocks"]))

    def test_result_without_grade(self):
        for label, value, expected in [("Баллы /30", "25,50", "Баллы: 25,50 из 30,00"),
                                       ("Оценка", "Незачёт", "Незачёт")]:
            soup = BeautifulSoup(f'<main id="region-main"><table><tr><th>{label}</th></tr>'
                                 f'<tr><td>{value}</td></tr></table></main>', "html.parser")
            self.assertEqual(quiz_result_details(soup, soup.table)[0]["children"], [expected])
