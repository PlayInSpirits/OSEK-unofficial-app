"""Desktop launcher registration for packaged Linux builds."""

import os
import tempfile
from pathlib import Path


def register_launcher(executable, icon):
    directory = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "applications"
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / "osek-launcher.desktop"

    def escape(value):
        return str(value).replace("\\", "\\\\").replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t")

    command = str(executable).replace("%", "%%")
    for character in '\\"$`':
        command = command.replace(character, "\\" + character)
    data = (
        '[Desktop Entry]\nType=Application\nName=OSEK Launcher\n'
        f'Exec="{escape(command)}"\nIcon={escape(icon)}\n'
        'Terminal=false\nCategories=Education;\n'
    )
    try:
        if target.read_text(encoding="utf-8") == data:
            return
    except (FileNotFoundError, UnicodeError):
        pass
    with tempfile.NamedTemporaryFile(dir=directory, mode="w", encoding="utf-8", delete=False) as handle:
        temp = Path(handle.name)
        handle.write(data)
    try:
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)
