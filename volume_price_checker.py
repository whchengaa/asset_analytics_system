"""Regular-Python replacement for volume_price_checker.ipynb.

Edit config/volume_watchlist.json. CSV history/rankings replace notebook tables.
"""
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))
    from market_analysis.cli import main

    raise SystemExit(main(["volume", *sys.argv[1:]]))
