import io
import logging
import sys
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from sdo_reborn import app, diagnostic_log
from sdo_reborn.platforms import windows_window


class DiagnosticsTests(unittest.TestCase):
    def test_sounds_are_off_until_enabled(self):
        bridge = app.Bridge()
        self.addCleanup(bridge.client.close)
        with TemporaryDirectory() as directory, patch.object(app, "ENABLED_SOUNDS", Path(directory) / "sounds"):
            self.assertFalse(bridge.settings()["sounds"])
            self.assertTrue(bridge.set_notification_sounds(True)["ok"])
            self.assertTrue(bridge.settings()["sounds"])
            self.assertTrue(bridge.set_notification_sounds(False)["ok"])
            self.assertFalse(bridge.settings()["sounds"])

    def test_windows_size_fits_without_changing_proportions(self):
        self.assertEqual(windows_window.initial_window_size(1180, 840, 96, 1920, 1040), (1180, 840))
        self.assertEqual(windows_window.initial_window_size(1180, 840, 144, 1920, 1040), (1461, 1040))
        self.assertEqual(windows_window.initial_window_size(1180, 840, 96, 1024, 560), (787, 560))

    def test_maximized_windows_ignore_drag_requests(self):
        states = SimpleNamespace(Normal=0, Maximized=1, Minimized=2)
        forms = SimpleNamespace(FormWindowState=states, MethodInvoker=lambda callback: callback)
        form = SimpleNamespace(WindowState=states.Maximized, IsHandleCreated=True, IsDisposed=False,
                               Invoke=lambda callback: callback())
        move = Mock()
        window = SimpleNamespace(native=form, move=move)
        with patch.dict(sys.modules, {"System.Windows.Forms": forms}):
            windows_window.guard_window_move(window)
            window.move(30, 40)
            form.WindowState = states.Minimized
            window.move(30, 40)
            move.assert_not_called()
            form.WindowState = states.Normal
            window.move(30, 40)
            move.assert_called_once_with(30, 40)

    @unittest.skipIf(sys.platform == "win32", "Linux does not use the Windows tray backend")
    def test_linux_startup_does_not_attempt_to_load_the_windows_tray(self):
        with TemporaryDirectory() as directory, patch.object(app, "LOG_DIR", Path(directory)):
            bridge = app.Bridge()
            self.addCleanup(bridge.client.close)
            with patch.dict(sys.modules, {"pystray": None}), patch.object(app, "logger") as logger:
                bridge._start_tray()
                logger.exception.assert_not_called()

    def test_close_hides_only_when_tray_is_available_and_quit_was_not_requested(self):
        bridge = app.Bridge()
        self.addCleanup(bridge.client.close)
        bridge.window = Mock()
        bridge._tray = Mock(visible=True)

        self.assertFalse(bridge._closing())
        bridge.window.hide.assert_called_once()

        bridge.window.hide.reset_mock()
        bridge._tray.visible = False
        self.assertTrue(bridge._closing())
        bridge._tray.visible = True
        bridge._quitting = True
        self.assertTrue(bridge._closing())
        bridge.window.hide.assert_not_called()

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
            patch.object(threading, "excepthook"),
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

    def test_early_log_links_failures_and_sanitizes_ui_and_worker_errors(self):
        logger = logging.getLogger("diag-isolated")
        with (
            TemporaryDirectory() as temp,
            patch.object(diagnostic_log, "LOG_FILE", Path(temp) / "Журнал.log"),
            patch.object(diagnostic_log, "logger", logger),
            patch.object(app, "logger", logger),
            patch.object(sys, "excepthook"),
            patch.object(threading, "excepthook"),
        ):
            try:
                diagnostic_log.setup_logging()
                diagnostic_log.setup_logging()
                bridge = app.Bridge()
                self.addCleanup(bridge.client.close)
                bridge.log_event("startup", "frame_ready")
                self.assertTrue(bridge._frame_ready.is_set())
                bridge.log_event("ui_error", "script:340:12")
                for event in ("course", "message_open", "tab", "button", "ui_error"):
                    bridge.log_event(event, "private-key")
                try:
                    try:
                        raise PermissionError(13, "private-key", "private-user")
                    except PermissionError as error:
                        raise RuntimeError("private-key") from error
                except RuntimeError as error:
                    threading.excepthook(SimpleNamespace(exc_type=type(error), exc_value=error,
                                                         exc_traceback=error.__traceback__))
                webview = diagnostic_log.WebViewEvents()
                webview.emit(logging.LogRecord("pywebview", logging.ERROR, "ui.py", 8,
                             "WebView2 initialization failed with exception: private-key (0x80004001)", (), None))
                log = Path(bridge.get_log_path()).read_text(encoding="utf-8")
                self.assertEqual(log.count("python_start"), 1)
                for marker in (diagnostic_log.RUN_ID, "frame_ready", "340:12", "uncaught_thread_error",
                               "0x80004001", "RuntimeError", "PermissionError errno=13"):
                    self.assertIn(marker, log)
                self.assertNotIn("private-", log)
            finally:
                for handler in logger.handlers[:]:
                    handler.close()
                    logger.removeHandler(handler)

    def test_log_rotates_and_keeps_only_two_backups(self):
        logger = logging.getLogger("diag-rotation")
        with (
            TemporaryDirectory() as temp,
            patch.object(diagnostic_log, "LOG_FILE", Path(temp) / "events.txt"),
            patch.object(diagnostic_log, "MAX_BYTES", 400),
            patch.object(diagnostic_log, "logger", logger),
            patch.object(sys, "excepthook"),
            patch.object(threading, "excepthook"),
        ):
            try:
                diagnostic_log.setup_logging()
                for index in range(50):
                    logger.info("test_event %d", index)
                self.assertEqual(len(list(Path(temp).glob("events.txt*"))), 3)
                self.assertIn("test_event 49", diagnostic_log.log_path().read_text())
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
            bridge.client.username = "test-student"  # reads require a current signed-in owner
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
                self.assertEqual(logger.warning.call_count, 3)
                self.assertNotIn("private-token", str(logger.method_calls))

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
