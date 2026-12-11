#!/usr/bin/env python3
"""Entry point: ``./musicdwn.py download <url>`` (or ``python -m musicdwn``)."""

import sys
from pathlib import Path

# Make the package importable when the script is invoked from anywhere.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from musicdwn.cli import main  # noqa: E402

if __name__ == "__main__":
    main()
