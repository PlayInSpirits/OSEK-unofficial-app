import importlib.util
import sys
import tempfile
import types
import unittest
from contextlib import chdir
from pathlib import Path
from unittest.mock import Mock, patch
from zipfile import ZipFile

from PIL import Image

from sdo_reborn.platforms import native
from tools import py2exe_entry

ROOT = Path(__file__).resolve().parents[1]


class PackagingAssetsTests(unittest.TestCase):
    def test_icon_assets_match_and_windows_icon_has_all_sizes(self):
        self.assertEqual((ROOT / 'assets/icon.png').read_bytes(), (ROOT / 'web/icon.png').read_bytes())
        with Image.open(ROOT / 'assets/icon.png') as image:
            self.assertEqual(image.size, (1024, 1024))
        with Image.open(ROOT / 'assets/icon.ico') as icon:
            self.assertTrue({(16, 16), (32, 32), (48, 48), (128, 128), (256, 256)} <= icon.ico.sizes())

    def test_windows_packager_keeps_runtime_web_files_and_drops_only_temporary_artifacts(self):
        with tempfile.TemporaryDirectory() as temporary, chdir(temporary):
            root = Path(temporary)
            web = root / 'web'
            web.mkdir()
            runtime = ('index.html', 'app.js', 'contacts.js', 'style.css', 'icon.png', 'version.txt', 'study-banner.png')
            for name in (*runtime, 'app.js.map', 'scratch.tmp', 'old.bak'):
                (web / name).write_bytes(b'fixture')
            (web / '__pycache__').mkdir()
            (web / '__pycache__/cached.pyc').write_bytes(b'cache')
            for name in ('assets/icon.png', 'assets/icon.ico', 'sdo_reborn/install_update.ps1',
                         'rust/target/release/osek-linux-core.exe'):
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b'fixture')
            modules = {}
            for name, files in {
                'webview': ('lib/Microsoft.Web.WebView2.Core.dll', 'lib/Microsoft.Web.WebView2.WinForms.dll',
                            'lib/runtimes/win-x64/native/WebView2Loader.dll', 'js/api.js', 'js/finish.js'),
                'pythonnet': ('runtime/Python.Runtime.dll',),
                'clr_loader': ('ffi/dlls/amd64/ClrLoader.dll',),
                'pypdfium2_raw': ('pdfium.dll', 'version.json'), 'pypdfium2': ('version.json',),
                'clr': (),
            }.items():
                origin = root / 'sources' / name / '__init__.py'
                origin.parent.mkdir(parents=True)
                origin.write_text('')
                for name_in_package in files:
                    file = origin.parent / name_in_package
                    file.parent.mkdir(parents=True, exist_ok=True)
                    file.write_bytes(b'fixture')
                modules[name] = types.SimpleNamespace(origin=str(origin))
            captured = {}

            def freeze(**options):
                captured.update(options)
                internal = Path(options['options']['py2exe']['dist_dir'])
                internal.mkdir(parents=True, exist_ok=True)
                with ZipFile(internal / 'library.zip', 'w') as archive:
                    archive.writestr('pypdfium2_raw/__init__.py', '')
                    archive.writestr('pypdfium2/__init__.py', '')

            with patch.dict(sys.modules, {'py2exe': types.SimpleNamespace(freeze=freeze)}):
                spec = importlib.util.spec_from_file_location('packager_fixture', ROOT / 'tools/build_py2exe.py')
                packager = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(packager)
            bundle = root / 'bundle'
            fixed_runtime = root / 'webview2-fixed'
            fixed_runtime.mkdir()
            (fixed_runtime / 'msedgewebview2.exe').write_bytes(b'runtime')
            (root / 'vcruntime140.dll').write_bytes(b'runtime')
            (root / 'vcruntime140_1.dll').write_bytes(b'extension')
            with (
                patch.object(sys, 'argv', ['build_py2exe.py', str(bundle), str(fixed_runtime), '1.51']),
                patch.object(sys, 'base_prefix', str(root)),
                patch.object(sys, 'path', sys.path.copy()),
                patch.object(packager, 'find_spec', side_effect=modules.get),
                patch.object(packager.subprocess, 'run'),
                patch.dict('os.environ', {'WINDIR': 'C:/Windows'}),
            ):
                packager.main()
            options = captured['options']['py2exe']
            self.assertEqual(options['optimize'], 2)
            self.assertTrue({'unittest', 'test', 'pydoc', 'pdb', 'doctest', 'distutils'} <= set(options['excludes']))
            self.assertTrue((bundle / '_internal/webview2/msedgewebview2.exe').is_file())
            internal = bundle / '_internal'
            for dll in py2exe_entry.RUNTIME_FILES:
                self.assertFalse((internal / dll).exists())
            py2exe_entry.prepare_runtime(internal)
            for dll in py2exe_entry.RUNTIME_FILES:
                self.assertEqual((internal / dll).read_bytes(), b'fixture')
            self.assertEqual((internal / 'web/version.txt').read_text().strip(), '1.51.0')
            self.assertEqual((web / 'version.txt').read_bytes(), b'fixture')
            copied = bundle / '_internal/web'
            self.assertEqual({file.name for file in copied.iterdir()}, set(runtime))
            self.assertTrue((bundle / '_internal/osek-linux-core.exe').is_file())
            for filename in ('api.js', 'finish.js'):
                self.assertTrue((bundle / '_internal/packages/webview/js' / filename).is_file())
            self.assertEqual((bundle / '_internal/vcruntime140.dll').read_bytes(), b'runtime')
            self.assertEqual((bundle / '_internal/vcruntime140_1.dll').read_bytes(), b'extension')

    def test_windows_packaging_check_still_rejects_missing_resources_under_optimize_2(self):
        keyring_windows = types.ModuleType('keyring.backends.Windows')
        keyring_windows.WinVaultKeyring = type('WinVaultKeyring', (), {'priority': 1})
        platforms = types.ModuleType('webview.platforms')
        platforms.winforms = types.SimpleNamespace(BrowserView=type('BrowserView', (), {}), renderer='edgechromium')
        platforms.edgechromium = types.SimpleNamespace(EdgeChrome=type('EdgeChrome', (), {}))
        fake_app = types.ModuleType('sdo_reborn.app')
        fake_app.main = Mock()
        with tempfile.TemporaryDirectory() as temporary:
            fake_app.resource_path = lambda name: Path(temporary) / name
            code = compile((ROOT / 'tools/py2exe_entry.py').read_text(), 'py2exe_entry.py', 'exec', optimize=2)
            with (
                patch.dict(sys.modules, {'keyring.backends.Windows': keyring_windows,
                                        'webview.platforms': platforms, 'sdo_reborn.app': fake_app,
                                        'clr': types.SimpleNamespace(AddReference=Mock())}),
                patch('keyring.set_keyring'),
                patch.object(native, 'run', return_value=b'[]'),
                patch.object(sys, 'argv', ['OSEK-App.exe', '--packaging-check']),
                patch.object(sys, 'path', sys.path.copy()),
            ):
                main_code = next(item for item in code.co_consts if isinstance(item, types.CodeType) and item.co_name == 'main')
                namespace = dict(vars(py2exe_entry), prepare_runtime=Mock(),
                                 load_windows_runtime=Mock(), check_webview_runtime=Mock())
                entry = types.FunctionType(main_code, namespace)
                with self.assertRaisesRegex(RuntimeError, 'web/index.html'):
                    entry()


class WebIconTests(unittest.TestCase):
    def test_logo_sources_match_physical_sizes(self):
        from bs4 import BeautifulSoup
        web = ROOT / 'web'
        page = BeautifulSoup((web / 'index.html').read_text(encoding='utf-8'), 'html.parser')
        for selector, size in [('.app-icon', 64), ('.brand-icon', 32)]:
            image = page.select_one(selector)
            for source in image['srcset'].split(','):
                name, descriptor = source.split()
                pixels = float(descriptor[:-1]) * (size if descriptor.endswith('x') else 1)
                with Image.open(web / name) as icon:
                    self.assertEqual(icon.size, (pixels, pixels))
