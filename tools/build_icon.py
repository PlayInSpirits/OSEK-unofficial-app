"""Package the shared application icon for Windows and the WebView."""

import sys
from pathlib import Path

from PIL import Image


WEB_ICON_SIZES = (32, 40, 48, 50, 60, 64, 80, 96, 120, 128, 192)


def main():
    root = Path(__file__).resolve().parents[1]
    arguments = sys.argv[1:]
    web_only = '--web-only' in arguments
    arguments = [argument for argument in arguments if argument != '--web-only']
    path = Path(arguments[0]) if arguments else root / 'assets/icon.png'
    with Image.open(path) as source:
        image = source.convert('RGBA')
        # The supplied landscape image has a complete centered emblem; remove only side margins.
        side = min(image.size)
        left, top = (image.width - side) // 2, (image.height - side) // 2
        square = image.crop((left, top, left + side, top + side))
        if not web_only:
            icon = square.resize((1024, 1024), Image.Resampling.LANCZOS)
            icon.save(root / 'assets/icon.png', optimize=True)
            icon.save(root / 'web/icon.png', optimize=True)
            icon.save(root / 'assets/icon.ico',
                      sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
        for size in WEB_ICON_SIZES:
            square.resize((size, size), Image.Resampling.LANCZOS).save(
                root / 'web' / f'icon-{size}.png', optimize=True)


if __name__ == '__main__':
    main()
