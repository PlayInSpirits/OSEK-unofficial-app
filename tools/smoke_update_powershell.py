"""Unix-only fixture to execute the *unchanged* Windows updater PS script under pwsh.

Checks its real PowerShell control flow and file/rollback operations, *not*
Windows NTFS locks, PowerShell 5.1, the PE launcher or the native WebView.
Example: python tools/smoke_update_powershell.py --pwsh /opt/pwsh/pwsh
"""
import argparse
import os
import subprocess
import time
from pathlib import Path
from tempfile import TemporaryDirectory

SCRIPT = Path(__file__).resolve().parents[1] / "sdo_reborn/install_update.ps1"
BUNDLE = "ОСЭК-Remastered"


def fake_bundle(base, tag, body):
    exe = base / (BUNDLE + ".exe")
    web = base / "_internal/web"
    web.mkdir(parents=True)
    (web / "version.txt").write_text(tag)
    exe.write_text("#!/bin/sh\n" + body)
    exe.chmod(0o700)
    return exe


def smoke(pwsh):
    if os.name == "nt":
        raise RuntimeError("The Unix stand-in executables are not intended for Windows.")
    for case in ("success", "failed-start", "missing-staged-runtime", "wrong-stage"):
        with TemporaryDirectory(prefix="osek-ps-fixture-") as tmp:
            directory = Path(tmp) / "Установка ОСЭК"
            stage = directory / (".osek-update-test" if case != "wrong-stage" else "unexpected")
            error = Path(tmp) / "error.txt"
            executable = fake_bundle(directory, "1.65.0",
                                     'printf restored > "$OSEK_FIXTURE_OLD_RESTART"\n')
            fake_bundle(stage / BUNDLE, "1.66.0",
                        ('printf new > "$OSEK_FIXTURE_NEW_START"\n'
                         'test "$(cat "$(dirname "$OSEK_UPDATE_READY")/previous-internal/web/version.txt")" = 1.65.0 || exit 8\n'
                         'touch "$OSEK_UPDATE_READY"\nsleep 1\n') if case == "success" else "exit 3\n")
            if case == "missing-staged-runtime":
                (stage / BUNDLE / "_internal").rename(stage / BUNDLE / "missing")
            old = Path(tmp) / "old-started"
            new = Path(tmp) / "new-started"
            env = {**os.environ, "OSEK_UPDATE_EXE": str(executable), "OSEK_UPDATE_STAGE": str(stage),
                   "OSEK_UPDATE_ERROR": str(error), "OSEK_UPDATE_PID": "2147483647",
                   "OSEK_FIXTURE_OLD_RESTART": str(old), "OSEK_FIXTURE_NEW_START": str(new)}
            run = subprocess.run([pwsh, "-NoLogo", "-NoProfile", "-NonInteractive", "-File", str(SCRIPT)],
                                 env=env, text=True, capture_output=True, timeout=16)
            if (case == "wrong-stage" and run.returncode != 1) or (case != "wrong-stage" and run.returncode != 0):
                raise AssertionError((case, run.returncode, run.stdout, run.stderr))
            observed = (directory / "_internal/web/version.txt").read_text().strip()
            if observed != ("1.66.0" if case == "success" else "1.65.0"):
                raise AssertionError((case, observed))
            if case == "success":
                assert new.exists() and not old.exists() and not error.exists() and not stage.exists()
            elif case == "failed-start":
                until = time.monotonic() + 2
                while not old.exists() and time.monotonic() < until:
                    time.sleep(.025)
                assert old.exists() and not stage.exists() and "Прежняя версия сохранена" in error.read_text()
            elif case == "wrong-stage":
                assert stage.is_dir() and not old.exists() and not error.exists()
            else:
                assert error.is_file() and not old.exists()
            print(f"{case}: OK, installed version {observed}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pwsh", default="pwsh")
    smoke(parser.parse_args().pwsh)
