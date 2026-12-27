import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile

from tools.py2exe_entry import RUNTIME_FILES, load_windows_runtime, prepare_runtime


class WindowsRuntimeTests(unittest.TestCase):
    def test_non_ascii_retry_only_inside_bundle(self):
        calls = []

        class FakeRuntime:
            def _get_callable(self, path, typename, function):
                calls.append(path)
                if not str(path).isascii():
                    raise RuntimeError("unresolved")
                return function

        with TemporaryDirectory() as temp:
            resources = Path(temp) / "Пользователь с пробелами" / "ОСЭК-Remastered" / "_internal"
            relative = Path("packages/pythonnet/runtime/Python.Runtime.dll")
            dll = resources / relative
            dll.parent.mkdir(parents=True)
            dll.touch()
            instances = []
            modules = {"pythonnet": SimpleNamespace(load=instances.append),
                       "clr_loader.netfx": SimpleNamespace(NetFx=FakeRuntime)}
            with patch.dict(sys.modules, modules), patch.dict(os.environ, {"PYTHONNET_RUNTIME": ""}):
                load_windows_runtime(resources)
            runtime, = instances
            with patch.object(Path, "cwd", return_value=resources):
                self.assertEqual(runtime._get_callable(dll, "Loader", "Initialize"), "Initialize")
                self.assertEqual(calls, [dll, relative])
            with self.assertRaises(RuntimeError):
                runtime._get_callable(dll, "Loader", "Shutdown")
            self.assertEqual(calls, [dll, relative, dll])

    def test_repairs_missing_or_corrupt_libraries_and_reuses_good_files(self):
        with TemporaryDirectory() as temp:
            root = Path(temp) / "Раздел с пробелами"
            root.mkdir()
            with ZipFile(root / 'library.zip', 'w') as archive:
                for name in RUNTIME_FILES:
                    archive.writestr('osek-runtime/' + name, b'good')
                archive.writestr('osek-runtime/other.dll', b'unrelated')
            prepare_runtime(root)
            damaged = root / 'packages/pythonnet/runtime/Python.Runtime.dll'
            damaged.write_bytes(b'fake')
            (root / 'WebView2Loader.dll').unlink()
            prepare_runtime(root)
            for name in RUNTIME_FILES:
                self.assertEqual((root / name).read_bytes(), b'good')
            self.assertFalse((root / 'other.dll').exists())
            with patch('tools.py2exe_entry.tempfile.NamedTemporaryFile', side_effect=AssertionError):
                prepare_runtime(root)

    @unittest.skipIf(os.name == "nt", "Creating junctions needs special permissions on Windows")
    def test_never_writes_to_linked_directories_outside_bundle(self):
        with TemporaryDirectory() as temp:
            root = Path(temp) / 'bundle'
            root.mkdir()
            (root / 'packages').symlink_to(temp, target_is_directory=True)
            with ZipFile(root / 'library.zip', 'w') as archive:
                for name in RUNTIME_FILES:
                    archive.writestr('osek-runtime/' + name, b'good')
            with self.assertRaises(OSError):
                prepare_runtime(root)
            self.assertFalse((Path(temp) / 'clr_loader').exists())
