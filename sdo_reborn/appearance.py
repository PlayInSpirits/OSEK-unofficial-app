"""Palette preferences. Retired IDs migrate to the default on first read."""
from pathlib import Path

DEFAULT_THEME = "graphite"
THEMES = (DEFAULT_THEME, "pearl", "night", "plum")


def read_theme(path: Path) -> str:
    try:
        theme = path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        return DEFAULT_THEME
    if theme in THEMES:
        return theme
    write_theme(path, DEFAULT_THEME)
    return DEFAULT_THEME


def write_theme(path: Path, theme: str) -> bool:
    if theme not in THEMES:
        return False
    try:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(theme, encoding="ascii")
        tmp.replace(path)
        return True
    except OSError:
        return False
