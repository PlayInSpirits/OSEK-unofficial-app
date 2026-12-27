"""Call native Linux components while the desktop bridge is being migrated."""

import os
import subprocess
import sys
from pathlib import Path


def executable_path():
    root = Path(__file__).resolve().parents[2]
    root = Path(getattr(sys, "_MEIPASS", root))
    filename = 'osek-linux-core.exe' if os.name == 'nt' else 'osek-linux-core'
    if getattr(sys, 'frozen', None) == 'windows_exe':
        root = Path(sys.executable).parent
    executable = root / filename
    if not getattr(sys, 'frozen', False):
        executable = root / 'rust/target/release' / filename
        gnu = root / 'rust/target/x86_64-pc-windows-gnu/release' / filename
        if os.name == 'nt' and not executable.is_file() and gnu.is_file():
            executable = gnu
    return executable


def application_executable() -> Path:
    executable = Path(sys.executable)
    if getattr(sys, "frozen", None) == "windows_exe" and executable.parent.name == "_internal":
        return executable.parent.parent / "ОСЭК-Remastered.exe"
    return executable


def run(command, *arguments, data=None, timeout=15):
    return subprocess.run([str(executable_path()), command, *map(str, arguments)], input=data,
                          capture_output=True, check=True, timeout=timeout,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0).stdout
