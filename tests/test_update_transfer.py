"""Actual transfer, bridge polling, cache reuse, digest failure and retry; no live downloads."""
import hashlib
import threading
import unittest
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from sdo_reborn import app, release_catalog, release_transfer
from sdo_reborn.platforms import linux_updates, windows_updates


class Response:
    is_redirect = False
    status_code = 200
    def __init__(self, chunks):
        self.chunks = chunks
    def __enter__(self):
        return self
    def __exit__(self, *_):
        return False
    def raise_for_status(self):
        pass
    def iter_content(self, _):
        return iter(self.chunks)


def sample(platform, data):
    tag = 'OSEK-v1.70'
    digest = hashlib.sha256(data).hexdigest()
    item = {'ok': True, 'tag': tag, 'version': '1.70.0', 'size': len(data),
            'url': f'{release_catalog.BASE}/tag/{tag}'}
    if platform == 'linux':
        item['digest'] = digest
    else:
        item.update(sha256=digest, asset=f'{release_catalog.BASE}/download/{tag}/OSEK-Windows-v1.70.zip')
    return item


class TransferTests(unittest.TestCase):
    def test_both_platforms_expose_partial_real_bytes_and_verify_before_atomic_ready(self):
        for platform, mod in (('linux', linux_updates), ('windows', windows_updates)):
            with self.subTest(platform=platform), TemporaryDirectory() as tmp, ExitStack() as stack:
                root = Path(tmp)
                item = sample(platform, b'12345678')
                stack.enter_context(patch.object(app, 'LOG_DIR', root))
                stack.enter_context(patch.object(app, 'application_executable', return_value=root / 'installed'))
                stack.enter_context(patch.object(app, 'update_error', return_value=''))
                stack.enter_context(patch.object(linux_updates, '_cache_dir', return_value=root / 'linux'))
                stack.enter_context(patch.object(windows_updates, 'LOG_DIR', root / 'win'))
                stack.enter_context(patch.object(app, 'check_release', return_value=item))
                stack.enter_context(patch.object(app, 'download_release', mod.download_release))
                stall, resume = threading.Event(), threading.Event()
                def stream():
                    yield b'123'
                    stall.set()
                    if not resume.wait(3):
                        raise RuntimeError('test did not release stream')
                    yield b''
                    yield b'45678'
                get = stack.enter_context(patch.object(release_transfer.requests, 'get', return_value=Response(stream())))
                bridge = app.Bridge()
                stack.callback(bridge.client.close)
                bridge._update_supported = True
                bridge._installed_version = '1.69.0'
                bridge._update_platform = platform
                worker = threading.Thread(target=lambda: bridge.refresh_update(background=True))
                worker.start()
                try:
                    self.assertTrue(stall.wait(2))
                    snapshot = bridge.check_for_update()
                    self.assertEqual((snapshot['phase'], snapshot['received'], snapshot['total']), ('download', 3, 8))
                    self.assertFalse(snapshot.get('ready'))
                    self.assertIsNone(bridge._update_journal.ready('1.69.0'))
                finally:
                    resume.set()
                    worker.join(3)
                self.assertFalse(worker.is_alive())
                self.assertTrue(bridge.check_for_update()['ready'])
                self.assertTrue(mod.verified_cached(item))
                self.assertTrue(bridge._update_journal.ready('1.69.0'))
                self.assertEqual(get.call_count, 1)
                events = []
                self.assertTrue(mod.download_release(item, lambda *e: events.append(e))['ready'])
                self.assertEqual(events, [('verify', None, None)])
                self.assertEqual(get.call_count, 1, 'cached packages must not show simulated downloads')

    def test_bad_digest_short_long_transfer_and_untrusted_redirect_never_publish(self):
        for platform, mod in (('linux', linux_updates), ('windows', windows_updates)):
            for kind in ('digest', 'short', 'long', 'redirect'):
                with self.subTest(platform=platform, kind=kind), TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    item = sample(platform, b'correct')
                    response = Response({'digest':[b'CORRECT'], 'short':[b'cor'], 'long':[b'correct!'], 'redirect':[]}[kind])
                    if kind == 'redirect':
                        response.is_redirect = True
                        response.headers = {'Location':'http://example.invalid/release'}
                    events = []
                    with (patch.object(linux_updates, '_cache_dir', return_value=root),
                          patch.object(windows_updates, 'LOG_DIR', root),
                          patch.object(release_transfer.requests, 'get', return_value=response) as get):
                        self.assertFalse(mod.download_release(item, lambda *e: events.append(e))['ok'])
                        self.assertFalse(mod.verified_cached(item))
                    self.assertEqual(get.call_count, 1)
                    self.assertFalse(any(f.is_file() for f in root.rglob('*')))
                    self.assertEqual(events[0], ('download', 0, 7))
                    if kind == 'digest':
                        self.assertEqual(events[-1], ('verify', 7, 7))

    def test_source_has_no_unverified_done_during_hash_check(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            item = sample('linux', b'abc')
            seen = []
            def record(*event):
                seen.append(event)
                self.assertFalse((root / 'OSEK-Linux-v1.70.0-x86_64.tar.gz').exists())
            with (patch.object(linux_updates, '_cache_dir', return_value=root),
                  patch.object(release_transfer.requests, 'get', return_value=Response([b'a', b'bc']))):
                self.assertTrue(linux_updates.download_release(item, record)['ready'])
            self.assertEqual(seen, [('download',0,3), ('download',1,3), ('download',3,3), ('verify',3,3)])
