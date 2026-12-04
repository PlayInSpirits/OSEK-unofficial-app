import io
import logging
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from sdo_reborn import app, diagnostic_log


class DiagnosticsTests(unittest.TestCase):
    @unittest.skipIf(sys.platform == "win32", "Linux does not use the Windows tray backend")
    def test_linux_startup_does_not_attempt_to_load_the_windows_tray(self):
        with TemporaryDirectory() as directory, patch.object(app, "LOG_DIR", Path(directory)):
            bridge = app.Bridge()
            self.addCleanup(bridge.client.close)
            with patch.dict(sys.modules, {"pystray": None}), patch.object(app, "logger") as logger:
                bridge._start_tray()
                logger.exception.assert_not_called()

    def test_trace_keeps_error_location_without_exception_values_or_locals(self):
        output = io.StringIO()
        logger = logging.getLogger("diagnostics-test")
        handler = logging.StreamHandler(output)
        handler.setFormatter(diagnostic_log.DiagnosticFormatter("%(message)s"))
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)
        self.enterContext(patch.object(logger, "propagate", False))
        secret = "private-password https://sdo.i-spo.ru/?sesskey=private-token"
        try:
            raise RuntimeError(secret)
        except RuntimeError:
            logger.exception("request_failed")
        text = output.getvalue()
        self.assertIn("request_failed", text)
        self.assertIn("RuntimeError", text)
        self.assertIn("test_diagnostics.py:", text)
        self.assertIn("test_trace_keeps_error_location", text)
        self.assertNotIn(secret, text)
        self.assertNotIn("private-token", text)

    def test_logging_setup_prevents_parent_handlers_from_exposing_raw_errors(self):
        logger = logging.getLogger("osek-diagnostics-test")
        with (
            TemporaryDirectory() as directory,
            patch.object(diagnostic_log, "LOG_DIR", Path(directory)),
            patch.object(diagnostic_log, "LOG_FILE", Path(directory) / "events.txt"),
            patch.object(diagnostic_log, "logger", logger),
            patch.object(sys, "excepthook"),
            patch.object(logging.root, "handle") as root_handle,
        ):
            try:
                diagnostic_log.setup_logging()
                try:
                    raise RuntimeError("private-key")
                except RuntimeError:
                    logger.exception("key_store_failed")
                root_handle.assert_not_called()
                text = (Path(directory) / "events.txt").read_text()
                self.assertIn("RuntimeError", text)
                self.assertNotIn("private-key", text)
            finally:
                for handler in logger.handlers[:]:
                    handler.close()
                    logger.removeHandler(handler)

    def test_credential_failures_keep_ui_fallbacks_and_log_locations(self):
        with TemporaryDirectory() as directory, patch.object(app, "LOG_DIR", Path(directory)):
            bridge = app.Bridge()
            self.addCleanup(bridge.client.close)
            bridge.client.username = "student"
            output = io.StringIO()
            logger = logging.getLogger("bridge-test")
            handler = logging.StreamHandler(output)
            handler.setFormatter(diagnostic_log.DiagnosticFormatter("%(message)s"))
            logger.addHandler(handler)
            self.addCleanup(logger.removeHandler, handler)
            self.enterContext(patch.object(logger, "propagate", False))
            with (
                patch.object(app, "logger", logger),
                patch.object(app.credential_store, "get_password", side_effect=RuntimeError("private-key")),
            ):
                self.assertEqual(bridge.bootstrap(), {"ok": False, "username": ""})
                self.assertFalse(bridge.resume()["ok"])
                self.assertEqual(bridge._study_config(), {"mode": "gemini"})
                self.assertFalse(bridge.save_study_ai_settings("key", "Gemini")["ok"])
                self.assertFalse(bridge.manage_study_ai_keys("clear")["ok"])
            with (
                patch.object(app, "logger", logger),
                patch.object(bridge.client, "login"),
                patch.object(app.credential_store, "set_password", side_effect=RuntimeError("private-password")),
            ):
                self.assertFalse(bridge.login("student", "private-password")["ok"])
            text = output.getvalue()
            self.assertIn("credential_bootstrap_failed", text)
            self.assertIn("study_keys_manage_failed", text)
            self.assertIn("auth_login_failed", text)
            self.assertIn("app.py:", text)
            self.assertNotIn("private-key", text)
            self.assertNotIn("private-password", text)

    def test_message_errors_preserve_safe_responses_and_allow_retry(self):
        with TemporaryDirectory() as directory, patch.object(app, "LOG_DIR", Path(directory)):
            bridge = app.Bridge()
            self.addCleanup(bridge.client.close)
            with patch.object(app, "logger") as logger:
                cases = (
                    ("conversations", (), bridge.conversations, ()),
                    ("conversation_messages", (12,), bridge.conversation_messages, (12,)),
                    ("send_message", (12, "hello"), bridge.send_message, (12, "hello")),
                )
                for method, expected, operation, arguments in cases:
                    with self.subTest(method=method), patch.object(
                        bridge.client, method, side_effect=[RuntimeError("private-token"), []],
                    ) as call:
                        result = operation(*arguments)
                        self.assertFalse(result["ok"])
                        self.assertNotIn("private-token", result["error"])
                        self.assertTrue(operation(*arguments)["ok"])
                        call.assert_called_with(*expected)
                self.assertEqual(logger.exception.call_count, 3)

    def test_autostart_uses_launcher_for_py2exe_and_current_binary_otherwise(self):
        cases = (
            (None, "/opt/venv/bin/python", "/opt/venv/bin/python"),
            (True, "/opt/osek/OSEK-Linux", "/opt/osek/OSEK-Linux"),
            ("windows_exe", "/opt/osek/_internal/OSEK-App.exe", "/opt/osek/ОСЭК-Remastered.exe"),
        )
        for frozen, executable, expected in cases:
            with (
                self.subTest(frozen=frozen),
                patch.object(sys, "frozen", frozen, create=True),
                patch.object(sys, "executable", executable),
            ):
                self.assertEqual(app.application_executable(), Path(expected))
