"""Render saved structural plans with the shared market chart implementation."""
from market_analysis.reports.trade_charts import make_charts


def main():
    import argparse
    from pathlib import Path

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--symbols", nargs="+")
    args = parser.parse_args()
    return make_charts(args.work, args.symbols)


if __name__ == "__main__":
    main()
