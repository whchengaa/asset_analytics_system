"""Build a weekly trade-plan CSV through the shared chart engine."""
from market_analysis.reports.charts import build_report_charts
from pathlib import Path
import argparse


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", type=Path, required=True)
    parser.add_argument("--cache-only", action="store_true")
    args = parser.parse_args()
    audit = build_report_charts(
        args.csv.resolve().parent,
        watchlist=args.csv,
        chart_mode="entry_plan",
        data_mode="cache_only" if args.cache_only else "update",
    )
    print("Published", len(audit["charts"]), "charts")


if __name__ == "__main__":
    main()
