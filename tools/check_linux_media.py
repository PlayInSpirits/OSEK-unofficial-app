"""Verify the bundled AAC decoder rather than an installed copy."""

import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


def main():
    internal = Path(sys.argv[1]).resolve() / '_internal'
    plugins = internal / 'gstreamer-1.0'
    with TemporaryDirectory() as temporary:
        env = {**os.environ, 'GST_PLUGIN_PATH_1_0': str(plugins),
               'GST_PLUGIN_SCANNER_1_0': str(plugins / 'gst-plugin-scanner'),
               'GST_PLUGIN_SYSTEM_PATH_1_0': '',
               'GST_REGISTRY_1_0': str(Path(temporary) / 'registry.bin'),
               'LD_LIBRARY_PATH': str(internal)}
        description = subprocess.check_output(['gst-inspect-1.0', 'avdec_aac'], env=env, text=True, timeout=30)
        if str(plugins / 'libgstlibav.so') not in description:
            raise RuntimeError('AAC decoder was not loaded from the application bundle')
        sample = Path(temporary) / 'sound.m4a'
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'sine=frequency=440:duration=1',
                        '-c:a', 'aac', str(sample)], check=True, timeout=15)
        subprocess.run(['gst-launch-1.0', '-q', 'filesrc', f'location={sample}', '!', 'qtdemux', '!',
                        'avdec_aac', '!', 'audioconvert', '!', 'fakesink'],
                       env=env, check=True, timeout=30)
        for sound in (internal / 'web/sounds').glob('*.wav'):
            subprocess.run(['gst-launch-1.0', '-q', 'filesrc', f'location={sound}', '!', 'decodebin', '!',
                            'audioconvert', '!', 'fakesink'], env=env, check=True, timeout=15)
    print('Bundled AAC decoder: file verified and audio decoded successfully')


if __name__ == '__main__':
    main()
