import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from sdo_reborn.platforms import media


class MediaRuntimeTests(unittest.TestCase):
    def test_frozen_runtime_uses_private_plugins_and_scanner_without_global_plugins(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugins = root / 'gstreamer-1.0'
            plugins.mkdir()
            (plugins / 'libgstlibav.so').write_bytes(b'ELF fixture')
            (plugins / 'gst-plugin-scanner').touch()
            env = {'GST_PLUGIN_PATH_1_0': '/existing'}
            fake_os = SimpleNamespace(name='posix', environ=env, pathsep=os.pathsep)
            with (
                patch.object(media, 'os', fake_os),
                patch.object(media.sys, 'frozen', True, create=True),
                patch.object(media.sys, '_MEIPASS', str(root), create=True),
            ):
                media.configure_media()
                media.configure_media()
            self.assertEqual(env['GST_PLUGIN_SYSTEM_PATH_1_0'], '')
            self.assertEqual(env['GST_PLUGIN_PATH_1_0'], str(plugins) + os.pathsep + '/existing')
            self.assertEqual(env['GST_PLUGIN_SCANNER_1_0'], str(plugins / 'gst-plugin-scanner'))

    def test_windows_does_not_load_linux_decoders(self):
        with patch.object(media, 'os', SimpleNamespace(name='nt')):
            media.configure_media()
