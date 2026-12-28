# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
from PyInstaller.utils.hooks import collect_all

root = Path(SPECPATH).parent
gst_dir = next(
    (p for p in (Path('/usr/lib/gstreamer-1.0'), Path('/usr/lib/x86_64-linux-gnu/gstreamer-1.0')) if p.is_dir()),
    Path('/usr/lib/gstreamer-1.0'),
)
gst_scanner = next(
    (p for p in (
        Path('/usr/lib/gstreamer-1.0/gst-plugin-scanner'),
        Path('/usr/lib/x86_64-linux-gnu/gstreamer1.0/gstreamer-1.0/gst-plugin-scanner'),
        Path('/usr/lib/gstreamer1.0/gstreamer-1.0/gst-plugin-scanner'),
    ) if p.is_file()),
    Path('/usr/lib/gstreamer-1.0/gst-plugin-scanner'),
)

datas = [(str(root / 'web'), 'web'), (str(root / 'assets/icon.png'), 'assets')]
binaries = [(str(root / 'rust/target/release/osek-linux-core'), '.')]
binaries += [(str(root / 'build/media/libgstlibav.so'), 'gstreamer-1.0'),
             (str(gst_scanner), 'gstreamer-1.0')]
datas += [(str(root / 'build/media/SOURCE.txt'), 'gstreamer-1.0')]
# Bundle the playback graph too: a relocated GStreamer library cannot find host plugins reliably.
media_plugins = ('coreelements', 'playback', 'typefindfunctions', 'isomp4', 'audioconvert',
                 'audioresample', 'audioparsers', 'wavparse', 'autodetect', 'pulseaudio', 'volume',
                 'videoconvertscale', 'app', 'matroska', 'ogg', 'vorbis', 'opus', 'vpx')
binaries += [(str(gst_dir / f'libgst{name}.so'), 'gstreamer-1.0') for name in media_plugins]

hiddenimports = ['webview.platforms.gtk', 'keyring.backends.SecretService', 'gi.repository.Gtk', 'gi.repository.WebKit2',
                 'gi.repository.AyatanaAppIndicator3']
tmp_ret = collect_all('pypdfium2')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('pypdfium2_raw')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]


a = Analysis(
    [str(root / 'run.py')],
    pathex=[str(root)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    # Use the desktop's native icons/themes instead of copying every installed theme.
    hooksconfig={"gi": {"icons": [], "themes": [], "languages": ["ru"]}},
    runtime_hooks=[],
    # PDF rendering uses Pillow, never the optional NumPy conversion helpers.
    excludes=["numpy", "tkinter"],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='OSEK-Linux',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='OSEK-Linux',
)
