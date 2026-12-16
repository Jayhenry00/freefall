"""Write scripts/windows/freefall.ico from the macOS app icon (build_win.ps1 calls it).

The .icns holds 1024 px art; Windows wants a multi-size .ico. Pillow reads the
.icns, so no other tool is needed.
"""

import sys
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent.parent
SRC = ROOT / "app" / "Resources" / "AppIcon.icns"
OUT = ROOT / "scripts" / "windows" / "freefall.ico"
SIZES = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]


def main() -> int:
    if not SRC.is_file():
        print(f"error: no {SRC}", file=sys.stderr)
        return 1
    icon = Image.open(SRC).convert("RGBA")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    icon.save(OUT, sizes=SIZES)
    print(f"{OUT.relative_to(ROOT)} ({OUT.stat().st_size} bytes, {len(SIZES)} sizes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
