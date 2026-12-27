"""One real action, then read-only confirmation. No calls to the live college."""
import unittest
from unittest.mock import patch

from bs4 import BeautifulSoup
from requests import Response

from sdo_reborn.client import SDOClient, SDOError
from sdo_reborn.sections import StudentSections, project_content


ROOT = 'https://sdo.i-spo.ru'
ATTEMPT = ROOT + '/mod/quiz/attempt.php?attempt=42&cmid=51'
SUMMARY = ROOT + '/mod/quiz/summary.php?attempt=42&cmid=51'
VIEW = ROOT + '/mod/quiz/view.php?id=51'
REVIEW = ROOT + '/mod/quiz/review.php?attempt=42'
ACTION = ROOT + '/mod/quiz/processattempt.php'


def html(body):
    return '<a href="/login/logout.php">Выйти</a><main id="region-main"><div role="main">' + body + '</div></main>'


def response(url, code=200, body='', location=''):
    r = Response()
    r.url, r.status_code = url, code
    r._content, r._content_consumed, r.encoding = body.encode(), True, 'utf-8'
    if location:
        r.headers['Location'] = location
    return r


def history(attempt='42', state='Завершена'):
    return html(f'<table class="quizattemptsummary"><tr><th>Попытка</th><th>Состояние</th></tr><tr>'
                f'<td><a href="/mod/quiz/review.php?attempt={attempt}">Просмотр</a></td><td>{state}</td></tr></table>')


def review(state='Завершено'):
    return html(f'<table class="quizreviewsummary"><tr><th>Состояние</th><td>{state}</td></tr></table>')


class FinishTests(unittest.TestCase):
    def setUp(self):
        self.client = SDOClient()
        self.addCleanup(self.client.close)
        self.section = StudentSections(self.client)
        self.enterContext(patch('sdo_reborn.client.time.sleep'))
        self.calls = self.enterContext(patch.object(self.client.session, 'request'))

    def token(self, url=ATTEMPT, label='Закончить попытку...', confirm=False):
        hidden = '<input type="hidden" name="finishattempt" value="1">' if confirm else ''
        source = html(f'<form method="post" action="/mod/quiz/processattempt.php">{hidden}'
                      '<input type="hidden" name="sesskey" value="fixture">'
                      f'<input type="hidden" name="attempt" value="42"><button>{label}</button></form>')
        form, = self.section.forms.describe(BeautifulSoup(source,'html.parser'),url,project_content)
        return form['token']

    def test_post_redirect_404_get_redirect_same_finished_review(self):
        self.calls.side_effect = [response(ACTION, 303, location='/removed-page'),
                                  response(ROOT+'/removed-page', 404), response(ATTEMPT,303,location=REVIEW),
                                  response(REVIEW,body=review())]
        result = self.section.submit_activity(self.token(),0,{},[])
        self.assertTrue(result['attemptCompleted'])
        self.assertEqual(result['notice'], 'Попытка завершена.')
        self.assertEqual([x.args[0] for x in self.calls.call_args_list],['POST','GET','GET','GET'])

    def test_history_exact_attempt_confirmed(self):
        self.calls.side_effect = [response(ACTION,404),response(SUMMARY,404),response(VIEW,body=history())]
        token = self.token(SUMMARY, 'Отправить всё и завершить тест', True)
        result = self.section.submit_activity(token,0,{},[])
        self.assertTrue(result['attemptCompleted'])
        with self.assertRaisesRegex(SDOError, 'устарела'):
            self.section.submit_activity(token,0,{},[])
        self.assertEqual([x.args[0] for x in self.calls.call_args_list],['POST','GET','GET'])

    def test_same_authenticated_review_when_form_has_no_module(self):
        origin=ATTEMPT.split('&cmid=')[0]
        self.calls.side_effect=[response(ACTION,404),response(origin,404),response(REVIEW,body=review('Finished'))]
        result=self.section.submit_activity(self.token(origin),0,{},[])
        self.assertTrue(result['attemptCompleted'])
        self.assertEqual(self.calls.call_args_list[-1].args, ('GET', REVIEW))

    def test_unrelated_or_open_history_rejected(self):
        for attempt, state in [('40','Завершена'),('42','В процессе'),('42','Не завершена')]:
            with self.subTest(attempt=attempt,state=state):
                self.calls.reset_mock()
                self.calls.side_effect=[response(ACTION,404),response(ATTEMPT,404),response(VIEW,body=history(attempt,state))]
                with self.assertRaisesRegex(SDOError, 'Статус этой попытки подтвердить не удалось'):
                    self.section.submit_activity(self.token(),0,{},[])
                self.assertEqual([x.args[0] for x in self.calls.call_args_list],['POST','GET','GET'])

    def test_review_wrong_id_or_open_not_success(self):
        for url, state in [(REVIEW.replace('42','43'),'Finished'),(REVIEW,'In progress')]:
            with self.subTest(url=url,state=state):
                self.calls.side_effect=[response(ACTION,404),response(url,body=review(state)),response(VIEW,404)]
                with self.assertRaisesRegex(SDOError, 'Статус этой попытки подтвердить не удалось'):
                    self.section.submit_activity(self.token(),0,{},[])

    def test_nonfinal_action_not_reinterpreted(self):
        self.calls.side_effect=[response(ACTION,404)]
        with self.assertRaisesRegex(SDOError,'HTTP 404'):
            self.section.submit_activity(self.token(label='Следующая страница'),0,{},[])
        self.assertEqual([x.args[0] for x in self.calls.call_args_list],['POST'])

    def test_attachment_check_404_after_positive_review_does_not_repeat_upload(self):
        token=self.token()
        record=list(self.section.forms.pending[token])
        record[3]={'maxfiles':1}
        self.section.forms.pending[token]=tuple(record)
        self.calls.side_effect=[response(REVIEW,body=review()),response(ATTEMPT,404)]
        with patch.object(self.section.forms,'_upload') as upload:
            result=self.section.submit_activity(token,0,{},['example.pdf'])
            upload.assert_called_once()
        self.assertTrue(result['attemptCompleted'])
        self.assertIn('сохранение файла отдельно не подтверждено',result['notice'])
        self.assertEqual([x.args[0] for x in self.calls.call_args_list],['POST','GET'])

    def test_ordinary_success_no_recovery_reads(self):
        self.calls.side_effect=[response(REVIEW,body=review())]
        result=self.section.submit_activity(self.token(),0,{},[])
        self.assertEqual(result['url'],REVIEW)
        self.assertEqual(self.calls.call_count,1)

    def test_summary_return_link_from_form_and_fallback(self):
        with_form = html('<form method="get" action="/mod/quiz/attempt.php">'
                         '<input type="hidden" name="attempt" value="42"><input type="hidden" name="cmid" value="51">'
                         '<button type="submit">Вернуться к попытке</button></form>'
                         '<form method="post" action="/mod/quiz/processattempt.php">'
                         '<input type="hidden" name="sesskey" value="k"><input type="hidden" name="attempt" value="42">'
                         '<input type="hidden" name="finishattempt" value="1"><button type="submit">Отправить всё</button></form>')
        res = self.section._material(SUMMARY, BeautifulSoup(with_form, "html.parser"))
        links = [b["attrs"]["href"] for b in res["blocks"] if isinstance(b, dict) and b.get("tag") == "a"]
        self.assertTrue(any("/mod/quiz/attempt.php" in h and "attempt=42" in h for h in links))

        without_return = html('<form method="post" action="/mod/quiz/processattempt.php">'
                              '<input type="hidden" name="sesskey" value="k"><input type="hidden" name="attempt" value="42">'
                              '<input type="hidden" name="finishattempt" value="1"><button type="submit">Отправить всё</button></form>')
        res2 = self.section._material(SUMMARY, BeautifulSoup(without_return, "html.parser"))
        links2 = [b["attrs"]["href"] for b in res2["blocks"] if isinstance(b, dict) and b.get("tag") == "a"]
        self.assertIn(ATTEMPT, links2)

    def test_quiz_nav_map_and_jump_page_validation(self):
        from sdo_reborn.activity_forms.quiz_pages import nav_map
        page_html = html(
            '<div class="qn_buttons">'
            '<a id="quiznavbutton1" class="qnbutton thispage answersaved" href="?attempt=42&cmid=51&page=0"><span class="accesshide">Вопрос </span>1</a>'
            '<a id="quiznavbutton2" class="qnbutton flagged" href="?attempt=42&cmid=51&page=1"><span class="accesshide">Вопрос </span>2</a>'
            '<span id="quiznavbutton3" class="qnbutton notyetanswered">3</span>'
            '</div>'
            '<form method="post" action="/mod/quiz/processattempt.php">'
            '<input type="hidden" name="sesskey" value="k"><input type="hidden" name="attempt" value="42">'
            '<input type="hidden" name="thispage" value="0"><input type="hidden" name="nextpage" value="1">'
            '<div class="que multichoice"><div class="qtext">Q1</div>'
            '<input type="radio" name="q42:1_answer" value="0"></div>'
            '<input type="submit" name="next" value="Следующая страница"></form>'
        )
        soup = BeautifulSoup(page_html, "html.parser")
        nav = nav_map(soup, ATTEMPT + "&page=0", "42")
        self.assertEqual(nav["currentPage"], 0)
        self.assertEqual([i["label"] for i in nav["items"]], ["1", "2", "3"])
        self.assertTrue(nav["items"][0]["onPage"] and nav["items"][0]["answered"])
        self.assertTrue(nav["items"][1]["flagged"] and not nav["items"][1]["blocked"])
        self.assertTrue(nav["items"][2]["blocked"])
        form, = self.section.forms.describe(soup, ATTEMPT + "&page=0", project_content)
        self.assertIn("quizNav", form)
        token = form["token"]
        # Blocked / arbitrary page is rejected without hitting network.
        with self.assertRaises(SDOError):
            self.section.forms.jump_quiz_page(token, 2, {})
        self.assertEqual(self.calls.call_count, 0)
        # Allowed page sends POST with nextpage=1, saves value, omits finishattempt, and consumes token.
        self.calls.return_value = response(ATTEMPT + "&page=1", body=html('<p>Page 2</p>'))
        dest, _ = self.section.forms.jump_quiz_page(token, 1, {"q42:1_answer": "0"})
        self.assertEqual(dest, ATTEMPT + "&page=1")
        posted = self.calls.call_args.kwargs["data"]
        self.assertEqual(posted["nextpage"], "1")
        self.assertEqual(posted["q42:1_answer"], "0")
        self.assertNotIn("finishattempt", posted)
        with self.assertRaisesRegex(SDOError, "устарела"):
            self.section.forms.jump_quiz_page(token, 1, {})

    def test_quiz_time_left_parsed_from_script_and_dom(self):
        from sdo_reborn.sections import quiz_time_left
        script_html = html('<p>Тест</p><script>M.mod_quiz.timer.init(Y, 2700, false);</script>')
        self.assertEqual(quiz_time_left(BeautifulSoup(script_html, "html.parser")), 2700)
        dom_html = html('<span id="quiz-time-left">00:45:00</span>')
        self.assertEqual(quiz_time_left(BeautifulSoup(dom_html, "html.parser")), 2700)
        res = self.section._material(ATTEMPT, BeautifulSoup(script_html, "html.parser"))
        self.assertEqual(res["quizTimeLeft"], 2700)
