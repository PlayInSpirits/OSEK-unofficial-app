import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import requests

from sdo_reborn.platforms import windows_updates as updates


def release(tag, name, **extra):
    return {'tag_name': tag, 'draft': False, 'prerelease': False, 'assets': [
        {'name': name, 'state': 'uploaded', 'size': 100, 'digest': 'sha256:' + 'a' * 64},
    ], **extra}


def bundle(path, version='0.80.0', bad_path=None):
    with ZipFile(path, 'w') as archive:
        prefix = updates.BUNDLE_NAME
        archive.writestr(prefix + '/' + prefix + '.exe', b'MZ-test')
        archive.writestr(prefix + '/_internal/web/version.txt', version)
        archive.writestr(prefix + '/_internal/web/index.html', '<html>OSEK</html>')
        if bad_path:
            archive.writestr(bad_path, b'blocked')


class WindowsUpdatesTests(unittest.TestCase):
    def test_selects_only_stable_windows_channel_with_matching_asset_and_digest(self):
        rows = [
            release('OSEK-Linux-v9.0.0', 'OSEK-Linux-v9.0.0-x86_64.tar.gz'),
            release('OSEK-v0.99', 'OSEK-Windows-v0.99.zip', prerelease=True),
            release('OSEK-v0.98', 'OSEK-Windows-v0.98.zip', draft=True),
            release('OSEK-v0.97', 'OSEK-Remastered-Windows.zip'),
            release('OSEK-v0.80', 'OSEK-Windows-v0.80.zip'),
            release('OSEK-v0.81', 'OSEK-Windows-v0.81.zip'),
        ]
        with patch.object(updates.requests, 'get') as get:
            get.return_value.__enter__.return_value.iter_content.return_value = [json.dumps(rows).encode()]
            result = updates.check_release('0.79.0')
        self.assertEqual(result['version'], '0.81.0')
        self.assertTrue(result['asset'].endswith('/OSEK-v0.81/OSEK-Windows-v0.81.zip'))

    def test_missing_digest_cannot_enable_update(self):
        row = release('OSEK-v0.80', 'OSEK-Windows-v0.80.zip')
        row['assets'][0]['digest'] = None
        with patch.object(updates.requests, 'get') as get:
            get.return_value.__enter__.return_value.iter_content.return_value = [json.dumps([row]).encode()]
            self.assertNotIn('version', updates.check_release('0.79.0'))

    def test_failed_background_download_can_retry_without_starting_installer(self):
        content = b'archive'
        item = {'tag': 'OSEK-v0.80', 'version': '0.80.0', 'size': len(content),
                'sha256': hashlib.sha256(content).hexdigest()}
        calls = []

        def download(release, path, progress):
            calls.append(path)
            if len(calls) == 1:
                raise requests.Timeout()
            path.write_bytes(content)

        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(updates, 'LOG_DIR', Path(directory)),
            patch.object(updates, 'download_bundle', side_effect=download),
            patch.object(updates, 'start_installer') as installer,
        ):
            self.assertFalse(updates.download_release(item)['ok'])
            self.assertTrue(updates.download_release(item)['ready'])
            self.assertTrue(updates.download_release(item)['ready'])
            self.assertEqual(len(calls), 2)
            installer.assert_not_called()

    def test_archive_rejects_traversal_and_version_mismatch(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for version, bad in [('0.80.0', '../escape.exe'), ('0.81.0', None)]:
                with self.subTest(version=version, bad=bad):
                    archive = root / 'update.zip'
                    bundle(archive, version, bad)
                    stage = Path(tempfile.mkdtemp(dir=root))
                    with self.assertRaises(updates.UpdateError):
                        updates.unpack_bundle(archive, stage, '0.80.0')
            self.assertFalse((root.parent / 'escape.exe').exists())

    def test_explicit_install_uses_verified_cache_and_same_install_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            executable = root / 'application' / (updates.BUNDLE_NAME + '.exe')
            executable.parent.mkdir()
            executable.write_bytes(b'MZ-original')
            archive = root / 'updates' / 'OSEK-v0.80.zip'
            archive.parent.mkdir()
            bundle(archive)
            content = archive.read_bytes()
            item = {'tag': 'OSEK-v0.80', 'version': '0.80.0', 'size': len(content),
                    'sha256': hashlib.sha256(content).hexdigest()}
            with (
                patch.object(updates, 'LOG_DIR', root),
                patch.object(updates.sys, 'frozen', 'windows_exe', create=True),
                patch.object(updates, 'application_executable', return_value=executable),
                patch.object(updates, 'start_installer') as start,
                patch.object(updates.requests, 'get') as get,
            ):
                self.assertTrue(updates.install_release(item)['ok'])
                stage = start.call_args.args[2]
                self.assertEqual(stage.parent, executable.parent.resolve())
                self.assertEqual(executable.read_bytes(), b'MZ-original')
                get.assert_not_called()
