"""Convenience wrapper. Prefer `python -m kalshi_btc`."""

import sys
from pathlib import Path

SRC = Path(__file__).resolve().parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from kalshi_btc.cli import main

if __name__ == "__main__":
    main()
