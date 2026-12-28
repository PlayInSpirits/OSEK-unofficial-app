"""Fetch the pinned official GStreamer decoder without installing host packages."""

import hashlib
import subprocess
from pathlib import Path

import requests

PACKAGE_URL = 'https://stable-mirror.omarchy.org/extra/os/x86_64/gst-libav-1.28.8-1-x86_64.pkg.tar.zst'
PACKAGE_SHA256 = '92b440cc9cdbcd89523c6b86af75256cbe4c8fcf5257f86bbff0a38dce31b7b0'


def main():
    directory = Path(__file__).resolve().parent.parent / 'build/media'
    directory.mkdir(parents=True, exist_ok=True)
    for host_plugin in (
        Path('/usr/lib/x86_64-linux-gnu/gstreamer-1.0/libgstlibav.so'),
        Path('/usr/lib/gstreamer-1.0/libgstlibav.so'),
    ):
        if host_plugin.is_file():
            data = host_plugin.read_bytes()
            if data.startswith(b'\x7fELF'):
                (directory / 'libgstlibav.so').write_bytes(data)
                (directory / 'SOURCE.txt').write_text(f'gst-libav (host system)\n{host_plugin}\n')
                return
    package = directory / 'gst-libav.pkg.tar.zst'
    if not package.exists() or hashlib.sha256(package.read_bytes()).hexdigest() != PACKAGE_SHA256:
        with requests.get(PACKAGE_URL, timeout=30, stream=True) as response:
            response.raise_for_status()
            content = bytearray()
            for block in response.iter_content(65536):
                content.extend(block)
                if len(content) > 1024 * 1024:
                    raise ValueError('GStreamer decoder package exceeds expected size')
        if hashlib.sha256(content).hexdigest() != PACKAGE_SHA256:
            raise ValueError('GStreamer decoder package checksum mismatch')
        package.write_bytes(content)
    # Extract only this member; never unpack archive-controlled paths into the project.
    plugin = subprocess.check_output(['tar', '-xOf', str(package), 'usr/lib/gstreamer-1.0/libgstlibav.so'])
    if not plugin.startswith(b'\x7fELF'):
        raise ValueError('GStreamer decoder is not an ELF library')
    (directory / 'libgstlibav.so').write_bytes(plugin)
    (directory / 'SOURCE.txt').write_text(
        f'gst-libav 1.28.8-1 (Arch Linux), LGPL-2.1-or-later\n{PACKAGE_URL}\nSHA-256 {PACKAGE_SHA256}\n'
        'Source: https://gstreamer.freedesktop.org/src/gst-libav/gst-libav-1.28.8.tar.xz\n',
    )


if __name__ == '__main__':
    main()
