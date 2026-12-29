import unittest
from unittest.mock import Mock, patch

import requests

from sdo_reborn.client import SDOClient, SDOError, safe_url


def response(status=200, url='https://sdo.i-spo.ru/my/', body='logout.php', location=None):
    value = requests.Response()
    value.status_code = status
    value.url = url
    value._content = body.encode()
    value._content_consumed = True
    if location:
        value.headers['Location'] = location
    value.close = Mock(wraps=value.close)
    return value


class URLAndSessionTests(unittest.TestCase):
    def setUp(self):
        self.client = SDOClient()
        self.addCleanup(self.client.close)
        self.enterContext(patch('sdo_reborn.client.time.sleep'))

    def credentials(self):
        self.client.username = 'student'
        self.client._password = 'secret'

    def test_strict_urls_reject_credentials_ports_other_schemes_and_invalid_input(self):
        values = (None, 42, b'/my/', '', ' \t\n', 'http://sdo.i-spo.ru/', 'javascript:alert(1)',
                  '//evil.example/my/', 'https://sub.sdo.i-spo.ru/', 'https://sdo.i-spo.ru.evil.example/',
                  'https://user@sdo.i-spo.ru/', 'https://:password@sdo.i-spo.ru/',
                  'https://user:password@sdo.i-spo.ru/', 'https://sdo.i-spo.ru:443/',
                  'https://sdo.i-spo.ru:8443/', 'https://sdo.i-spo.ru:/', 'https://sdo.i-spo.ru:wrong/',
                  'https://sdo.i-spo.ru:99999/', 'https://[broken/', 'https://sdo.i-spo.ru./',
                  '/my/\x00', '/my/\nnext')
        for value in values:
            with self.subTest(value=value), self.assertRaises(SDOError):
                safe_url(value)

    def test_valid_relative_absolute_query_and_fragment_urls_are_preserved(self):
        for source, expected in (
            ('  /my/  ', 'https://sdo.i-spo.ru/my/'),
            ('?pid=12', 'https://sdo.i-spo.ru/?pid=12'),
            ('/mod/book/view.php?id=3#chapter', 'https://sdo.i-spo.ru/mod/book/view.php?id=3#chapter'),
            ('https://sdo.i-spo.ru/my/', 'https://sdo.i-spo.ru/my/'),
        ):
            with self.subTest(source=source):
                self.assertEqual(safe_url(source), expected)

    def test_401_and_403_reauthenticate_once_and_keep_original_headers_and_path(self):
        self.credentials()
        for status in (401, 403):
            denied, accepted = response(status, body='denied'), response()
            with (
                self.subTest(status=status),
                patch.object(self.client.session, 'request', side_effect=[denied, accepted]) as request,
                patch.object(self.client, 'login') as login,
            ):
                self.assertIs(self.client._authenticated_response('/my/', headers={'X-Test': 'value'}), accepted)
                login.assert_called_once_with('student', 'secret')
                self.assertEqual(request.call_count, 2)
                for call in request.call_args_list:
                    self.assertEqual(call.args, ('GET', 'https://sdo.i-spo.ru/my/'))
                    self.assertEqual(call.kwargs['headers'], {'X-Test': 'value'})
                denied.close.assert_called_once_with()

    def test_redirect_to_login_and_logged_out_html_close_response_before_recovery(self):
        self.credentials()
        for url in ('https://sdo.i-spo.ru/login/index.php', 'https://sdo.i-spo.ru/my/'):
            expired, accepted = response(url=url, body='login form'), response()
            with (
                self.subTest(url=url),
                patch.object(self.client.session, 'request', side_effect=[expired, accepted]),
                patch.object(self.client, 'login') as login,
            ):
                self.assertIs(self.client._authenticated_response('/my/'), accepted)
                expired.close.assert_called_once_with()
                login.assert_called_once_with('student', 'secret')

    def test_no_credentials_or_non_authentication_errors_do_not_start_login(self):
        for status in (401, 403, 404, 500):
            with (
                self.subTest(status=status),
                patch.object(self.client.session, 'request', return_value=response(status)),
                patch.object(self.client, 'login') as login,
                self.assertRaises(SDOError),
            ):
                self.client._authenticated_response('/my/')
            login.assert_not_called()
        self.credentials()
        with (
            patch.object(self.client.session, 'request', return_value=response(500)),
            patch.object(self.client, 'login') as login,
            self.assertRaises(SDOError),
        ):
            self.client._authenticated_response('/my/')
        login.assert_not_called()

    def test_second_denial_or_expired_response_does_not_loop_and_is_closed(self):
        self.credentials()
        for last in (response(403), response(url='https://sdo.i-spo.ru/login/index.php', body='login form')):
            with (
                self.subTest(status=last.status_code),
                patch.object(self.client.session, 'request', side_effect=[response(401), last]) as request,
                patch.object(self.client, 'login') as login,
                self.assertRaises(SDOError),
            ):
                self.client._authenticated_response('/my/')
            login.assert_called_once_with('student', 'secret')
            self.assertEqual(request.call_count, 2)
            last.close.assert_called_once_with()

    def test_post_requests_never_automatically_reauthenticate_or_replay(self):
        self.credentials()
        with (
            patch.object(self.client.session, 'request', return_value=response(401)) as request,
            patch.object(self.client, 'login') as login,
            self.assertRaises(SDOError),
        ):
            self.client._request('POST', '/local/edu/signmodal/signajax.php', data={'action': 'save_sign_esb_user'})
        self.assertEqual(request.call_count, 1)
        login.assert_not_called()

    def test_bad_saved_password_does_not_retry_original_request(self):
        self.credentials()
        with (
            patch.object(self.client.session, 'request', return_value=response(401)) as request,
            patch.object(self.client, 'login', side_effect=SDOError('Вход не удался')),
            self.assertRaisesRegex(SDOError, 'Вход не удался'),
        ):
            self.client._authenticated_response('/my/')
        self.assertEqual(request.call_count, 1)

    def test_authenticated_binary_file_response_does_not_relogin(self):
        self.credentials()
        pdf_resp = response(url='https://sdo.i-spo.ru/pluginfile.php/1/mod_resource/content/0/file.pdf', body='%PDF-1.4')
        pdf_resp.headers = {'Content-Type': 'application/pdf'}
        with (
            patch.object(self.client.session, 'request', return_value=pdf_resp) as request,
            patch.object(self.client, 'login') as login,
        ):
            self.assertIs(self.client._authenticated_response('/mod/resource/view.php?id=1'), pdf_resp)
        login.assert_not_called()
        self.assertEqual(request.call_count, 1)


class CourseIntervalTests(unittest.TestCase):
    def test_course_read_counts_wait_time_but_other_requests_keep_pause(self):
        for method, path, duration, pause in [
            ('GET', '/course/view.php?id=1', 1.5, 0),
            ('GET', '/course/view.php?id=1', 0.125, 0.375),
            ('POST', '/course/view.php?id=1', 1.5, 0.5),
            ('GET', '/my/', 1.5, 0.5),
        ]:
            client = SDOClient()
            self.addCleanup(client.close)
            clock = [10.0]

            def request(*args, **kwargs):
                clock[0] += duration
                return response()

            with (self.subTest(method=method, path=path, duration=duration),
                  patch.object(client.session, 'request', side_effect=request),
                  patch('sdo_reborn.client.time.monotonic', side_effect=lambda: clock[0]),
                  patch('sdo_reborn.client.time.sleep') as sleep):
                client._request(method, path)
                client._request('GET', '/course/view.php?id=2')
                if pause:
                    sleep.assert_called_once_with(pause)
                else:
                    sleep.assert_not_called()
