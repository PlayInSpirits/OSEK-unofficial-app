#!/usr/bin/env bash
set -euo pipefail

version=$(<web/version.txt)
version=${version%$'\r'}
if [[ ! $version =~ ^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ ]]; then
    echo 'Invalid app version' >&2
    exit 1
fi
tag="OSEK-v${version%.0}"
archive="OSEK-Linux-v$version-x86_64.tar.gz"
if [[ ${GITHUB_REF_TYPE:-} == tag && ${GITHUB_REF_NAME:-} != "$tag" ]]; then
    echo 'Release tag must match web/version.txt' >&2
    exit 1
fi

python tools/prepare_linux_media.py
cargo build --locked --release --manifest-path rust/Cargo.toml
python -m PyInstaller --noconfirm tools/osek_linux.spec
dist/OSEK-Linux/OSEK-Linux --packaging-check
python tools/check_linux_media.py dist/OSEK-Linux
# Fail if a future hook starts copying optional libraries or desktop theme collections again.
python - <<'PY'
from pathlib import Path
internal = Path('dist/OSEK-Linux/_internal')
for relative in ('numpy', 'share/icons', 'share/themes'):
    if (internal / relative).exists():
        raise SystemExit(f'Unexpected bundled resource: {relative}')
PY
tar --dereference --hard-dereference -C dist -czf "dist/$archive" OSEK-Linux
