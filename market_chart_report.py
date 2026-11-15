"""Regular-Python replacement for market_chart_report.ipynb.

Edit config/watchlist.json and config/report.toml, or pass CLI overrides.
Run: python asset_analytics_system/market_chart_report.py --help
"""
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))
    from market_analysis.cli import main

    raise SystemExit(main(["report", *sys.argv[1:]]))
