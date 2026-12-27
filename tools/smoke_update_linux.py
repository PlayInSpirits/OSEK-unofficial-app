"""Exercise the actual Rust installer in a temporary directory, using tiny ELF fixtures only."""
import argparse
import hashlib
import json
import os
import subprocess
import tarfile
import time
from pathlib import Path
from tempfile import TemporaryDirectory

BUNDLE = "OSEK-Linux"
SOURCE = """
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
int main(void) {
    const char *path = getenv("OSEK_UPDATE_READY");
    if (path && getenv("OSEK_TEST_FAIL")) return 5;
    if (!path) path = getenv("OSEK_TEST_OLD_RESTART");
    if (!path) return 7;
    FILE *file = fopen(path, "w");
    if (!file) return 8;
    fputs("fixture", file); fclose(file);
    if (getenv("OSEK_UPDATE_READY")) sleep(1);
    return 0;
}
"""


def smoke(core):
    for case in ("success", "failed-start", "bad-checksum"):
        with TemporaryDirectory(prefix="osek-linux-update-") as directory:
            tmp = Path(directory)
            src = tmp / "stand-in.c"
            src.write_text(SOURCE)
            executable = tmp / "fixture"
            subprocess.run(["cc", str(src), "-o", str(executable)], check=True)
            installed, candidate = tmp / "installed" / BUNDLE, tmp / "candidate" / BUNDLE
            for folder, version in ((installed, "1.65.0"), (candidate, "1.66.0")):
                version_dest = folder / "_internal/web/version.txt"
                version_dest.parent.mkdir(parents=True)
                version_dest.write_text(version)
                (folder / BUNDLE).write_bytes(executable.read_bytes())
                (folder / BUNDLE).chmod(0o700)
            cache = tmp / 'cache'
            cache.mkdir()
            archive = cache / "OSEK-Linux-v1.66.0-x86_64.tar.gz"
            with tarfile.open(archive, "w:gz") as package:
                package.add(candidate, arcname=BUNDLE)
            raw = archive.read_bytes()
            meta = {"version":"1.66.0", "url":"https://github.com/PlayInSpirits/OSEK-unofficial-app/releases/tag/OSEK-v1.66",
                    "tag":"OSEK-v1.66", "size":len(raw), "digest":("0"*64 if case=="bad-checksum" else hashlib.sha256(raw).hexdigest())}
            error = tmp / "error"
            restarted = tmp / "old-started"
            env = dict(os.environ, OSEK_TEST_OLD_RESTART=str(restarted))
            if case == "failed-start":
                env["OSEK_TEST_FAIL"] = "1"
            with subprocess.Popen(["sleep", "5"]) as fake_parent:
                with subprocess.Popen([core, "install-release", cache, installed / BUNDLE, str(fake_parent.pid), error],
                                      env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as worker:
                    worker.stdin.write(json.dumps(meta).encode()); worker.stdin.close()
                    line = worker.stdout.readline()
                    fake_parent.terminate(); fake_parent.wait(3)
                    result = worker.wait(10)
                    assert (line == b"ready\n") == (case != "bad-checksum"), (case, line, worker.stderr.read())
                    assert (result == 0) == (case != "bad-checksum"), (case, result, worker.stderr.read())
            observed = (installed / "_internal/web/version.txt").read_text()
            assert observed == ("1.66.0" if case == "success" else "1.65.0"), (case, observed)
            if case == "failed-start":
                deadline = time.monotonic() + 2
                while not restarted.exists() and time.monotonic() < deadline:
                    time.sleep(.025)
                assert restarted.exists() and error.exists()
            else:
                assert not restarted.exists() and not error.exists()
            print(f"{case}: OK, installed version {observed}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--core", type=Path, default=Path(__file__).resolve().parents[1] / "rust/target/release/osek-linux-core")
    smoke(parser.parse_args().core.resolve())
