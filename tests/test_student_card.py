import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from bs4 import BeautifulSoup

from sdo_reborn.client import SDOClient, SDOError, student_card_notice
from sdo_reborn.sections import StudentSections

# Anonymous fixture retaining the markup observed on the real program page.
PROMPT = '''<div class="modal EduModal" data-open="1">
<h5 class="modal-title">Подписать электронный студенческий билет</h5>
<div class="modal-body">Информация о формировании студенческого билета.</div>
<button class="close" hidden>Закрыть</button>
<button class="buttonYes" okevent="local_edu/signmodal-signmodalESB">Подписать</button>
</div>'''


class StudentCardTests(unittest.TestCase):
    def setUp(self):
        self.client = SDOClient()
        self.addCleanup(self.client.close)

    def test_notice_uses_real_active_modal_without_exposing_html_or_actions(self):
        notice = student_card_notice(BeautifulSoup(PROMPT, "html.parser"), "12")
        self.assertEqual(notice["program"], "12")
        self.assertEqual(notice["title"], "Подписать электронный студенческий билет")
        self.assertNotIn("okevent", str(notice))
        self.assertNotIn("<", str(notice))

    def test_closed_disabled_or_different_modal_does_not_request_signature(self):
        for html in (
            PROMPT.replace('data-open="1"', 'data-open="0"'),
            PROMPT.replace('class="buttonYes"', 'class="buttonYes" disabled'),
            PROMPT.replace('signmodalESB', 'signmodal2'),
        ):
            with self.subTest(html=html):
                self.assertIsNone(student_card_notice(BeautifulSoup(html, "html.parser"), "12"))

    def test_loading_curriculum_only_reads_prompt_and_keeps_start_training(self):
        with (
            patch.object(self.client, "_get", return_value=PROMPT + '<a href="/?start=1">Начать обучение</a>'),
            patch.object(self.client, "_request") as request,
        ):
            items = self.client.curriculum("12")
            self.assertEqual(items[0]["student_card"]["program"], "12")
            self.assertEqual(items[1]["start_program"], "12")
            request.assert_not_called()

    def test_explicit_signature_sends_exact_site_payload_then_verifies_program_page(self):
        response = Mock()
        with (
            patch.object(self.client, "_get", side_effect=[PROMPT, "<main>План</main>"]) as get,
            patch.object(self.client, "_request", return_value=response) as request,
        ):
            self.client.sign_student_card("12")
            request.assert_called_once_with("POST", "/local/edu/signmodal/signajax.php",
                                            data={"action": "save_sign_esb_user"})
            self.assertEqual(get.call_count, 2)
            response.close.assert_called_once_with()

    def test_still_present_prompt_does_not_claim_success_or_automatically_repost(self):
        with (
            patch.object(self.client, "_get", return_value=PROMPT),
            patch.object(self.client, "_request") as request,
        ):
            with self.assertRaisesRegex(SDOError, "не подтвердила"):
                self.client.sign_student_card("12")
            self.assertEqual(request.call_count, 1)

    def test_retry_after_uncertain_result_reads_status_before_any_new_post(self):
        with (
            patch.object(self.client, "_get", side_effect=[PROMPT, "<main>План</main>"]),
            patch.object(self.client, "_request", side_effect=SDOError("Связь потеряна")) as request,
        ):
            with self.assertRaises(SDOError):
                self.client.sign_student_card("12")
            self.client.sign_student_card("12")
            self.assertEqual(request.call_count, 1)

    def test_only_account_programs_can_be_signed(self):
        client = SimpleNamespace(sign_student_card=Mock())
        sections = StudentSections(client)
        with patch.object(sections, "programs", return_value=[{"id": "12"}]):
            with self.assertRaises(SDOError):
                sections.sign_student_card("99")
            client.sign_student_card.assert_not_called()
            sections.sign_student_card("12")
            client.sign_student_card.assert_called_once_with("12")

    def test_invalid_program_cannot_trigger_network(self):
        with patch.object(self.client, "_get") as get:
            for value in ("", "../12", None, 12):
                with self.subTest(value=value), self.assertRaises(SDOError):
                    self.client.sign_student_card(value)
            get.assert_not_called()
