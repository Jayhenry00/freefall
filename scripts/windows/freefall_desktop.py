"""Entry point of the windowed Freefall.exe: the desktop app, no console.

`freefall desktop` (cli.py) is the same call; this file exists because a
PyInstaller build needs a top-level script, and cli.py uses relative imports.
"""

import sys

from freefall.desktop import main

if __name__ == "__main__":
    sys.exit(main())
