"""Select application-owned media decoders before WebKit creates subprocesses."""

import os
import sys
from pathlib import Path


def configure_media():
    if os.name == 'nt':
        return
    if getattr(sys, 'frozen', False):
        directory = Path(sys._MEIPASS) / 'gstreamer-1.0'
    else:
        directory = Path(__file__).resolve().parents[2] / 'build/media'
    if not (directory / 'libgstlibav.so').is_file():
        return
    if getattr(sys, 'frozen', False):
        os.environ['GST_PLUGIN_SYSTEM_PATH_1_0'] = ''
    previous = os.environ.get('GST_PLUGIN_PATH_1_0', '')
    paths = [str(directory)] + [path for path in previous.split(os.pathsep) if path and path != str(directory)]
    os.environ['GST_PLUGIN_PATH_1_0'] = os.pathsep.join(paths)
    scanner = directory / 'gst-plugin-scanner'
    if scanner.is_file():
        os.environ['GST_PLUGIN_SCANNER_1_0'] = str(scanner)
