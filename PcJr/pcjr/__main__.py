"""Allow running the CLI with `python -m pcjr`."""

import sys

from pcjr.cli import main

if __name__ == "__main__":
    sys.exit(main())
