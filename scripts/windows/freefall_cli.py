"""Entry point of the console freefall.exe: the CLI, same as `python -m freefall`."""

import sys

from freefall.cli import main

if __name__ == "__main__":
    sys.exit(main())
