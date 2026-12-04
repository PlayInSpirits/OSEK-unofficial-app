"""Package the shared application icon for Windows and the WebView."""

import sys
from pathlib import Path

from PIL import Image


def main():
    root = Path(__file__).resolve().parents[1]
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else root / 'assets/icon.png'
    with Image.open(path) as source:
        image = source.convert('RGBA')
        # The supplied landscape image has a complete centered emblem; remove only side margins.
        side = min(image.size)
        left, top = (image.width - side) // 2, (image.height - side) // 2
        icon = image.crop((left, top, left + side, top + side)).resize((1024, 1024), Image.Resampling.LANCZOS)
        icon.save(root / 'assets/icon.png', optimize=True)
        icon.save(root / 'web/icon.png', optimize=True)
        icon.save(root / 'assets/icon.ico',
                  sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])


if __name__ == '__main__':
    main()
