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

    def test_ungraded_completed_attempt_shows_pending_status(self):
        html = (
            '<main id="region-main">'
            '<p>Проходная оценка: 10,00 из 32,00</p>'
            '<p>Итоговая оценка: 0,00 из 32,00</p>'
            '<p>Разрешено попыток: 7</p>'
            '<table><tr><th>Попытка</th><th>Состояние</th><th>Оценка</th></tr>'
            '<tr><td>4</td><td>Завершен</td><td>Еще не оценено</td></tr></table>'
            '</main>'
        )
        soup = BeautifulSoup(html, "html.parser")
        lines = [item["children"][0] for item in quiz_result_details(soup, soup.table)]
        self.assertIn("Статус: на оценивании", lines)
        self.assertNotIn("Тест: не сдан", lines)
        self.assertIn("Попыток: 1 из 7", lines)

    def test_gapselect_quiz_form_supported(self):
        from sdo_reborn.activity_forms import ActivityForms
        html = (
            '<div id="region-main">'
            '<form method="post" action="https://sdo.i-spo.ru/mod/quiz/processattempt.php?cmid=1">'
            '<input type="hidden" name="sesskey" value="abc">'
            '<input type="hidden" name="attempt" value="1">'
            '<div class="que gapselect deferredfeedback notyetanswered">'
            '<div class="qtext">Choose <select name="q1:1_p1"><option value="0"></option><option value="1">Hello</option></select> and '
            '<select name="q1:1_p2"><option value="0"></option><option value="1">Bye</option></select></div>'
            '</div>'
            '<input type="submit" name="next" value="Следующая страница">'
            '</form></div>'
        )
        soup = BeautifulSoup(html, "html.parser")
        forms = ActivityForms(MagicMock()).describe(soup, "https://sdo.i-spo.ru/mod/quiz/attempt.php?attempt=1&cmid=1", lambda node, _u: node.get_text(" ", strip=True) if node else "")
        self.assertEqual(len(forms), 1)
        widgets = forms[0]["groups"][0]["widgets"]
        self.assertEqual([w["label"] for w in widgets], ["Пропуск 1", "Пропуск 2"])
        self.assertEqual([w["kind"] for w in widgets], ["select", "select"])
