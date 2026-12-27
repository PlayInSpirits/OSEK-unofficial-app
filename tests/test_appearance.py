"""Four supported palettes, first run, persistence and retired IDs."""
import tempfile
import unittest
from pathlib import Path
from sdo_reborn.appearance import DEFAULT_THEME, THEMES, read_theme, write_theme


class ThemeTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.file = Path(directory.name) / "appearance.txt"

    def test_roundtrip(self):
        self.assertEqual(THEMES, ("graphite", "pearl", "night", "plum"))
        for theme in THEMES:
            self.assertTrue(write_theme(self.file, theme))
            self.assertEqual(read_theme(self.file), theme)

    def test_first_run(self):
        self.assertEqual(read_theme(self.file), DEFAULT_THEME)
        self.assertFalse(self.file.exists())

    def test_legacy_and_invalid(self):
        for theme in ("pine", "cobalt", "cream", "unsupported"):
            self.file.write_text(theme, encoding="ascii")
            self.assertEqual(read_theme(self.file), DEFAULT_THEME)
            self.assertEqual(self.file.read_text(), DEFAULT_THEME)
            self.assertFalse(write_theme(self.file, theme))
            self.assertEqual(read_theme(self.file), DEFAULT_THEME)

    def test_failure_does_not_replace_preference(self):
        self.assertTrue(write_theme(self.file, "plum"))
        self.file.with_suffix(".tmp").mkdir()
        self.assertFalse(write_theme(self.file, "night"))
        self.assertEqual(read_theme(self.file), "plum")
