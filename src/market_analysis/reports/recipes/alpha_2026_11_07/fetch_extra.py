"""Refresh the extra research universe through the shared market-data engine."""
from market_analysis.storage import atomic_csv
from market_analysis import MarketReport, ReportConfig, resolve_watchlist
from market_analysis.utils import atomic_json

SYMBOLS = [
    "INDI",
    "AKAM",
    "RVTY",
    "SOI.PA",
    "JAKK",
    "AXTI",
    "AAOI",
    "VIAV",
    "OUST",
    "BKSY",
    "AEHR",
    "FSLR",
    "CRCL",
    "005930.KS",
    "INOD",
    "TE",
    "SPY",
    "QQQ",
]


from market_analysis.reports.recipe_replay import replay_job


@replay_job('alpha-2026-11-07', 'output/runs/investment-research/alpha_2026-11-07')
def main(work):
    config = ReportConfig(as_of="2026-11-07T06:00:00Z")
    report = MarketReport(
        config,
        resolve_watchlist([dict(symbol=s, category="Research", enabled=True) for s in SYMBOLS], config),
    )
    print(report.update().to_string(index=False))
    folder = work / "fresh"
    folder.mkdir(parents=True, exist_ok=True)
    for symbol, frame in report.frames.items():
        target = folder / f"{symbol}.csv"
        if target.is_symlink():
            target.unlink()
        atomic_csv(frame, target)
    # Preserve the original full-info captures using the provider's existing metadata adapter.
    for item in report.instruments:
        if item.symbol in ["INDI", "AKAM", "RVTY", "SOI.PA", "JAKK"] and not item.metadata_error:
            path = config.cache_dir / "yahoo/instrument_metadata" / f"{item.symbol}.json"
            import json

            atomic_json(folder / f"{item.symbol}_info.json", json.loads(path.read_text())["yahoo"])
    return int(any(r["Status"] == "failed" for r in report.records.values()))


if __name__ == "__main__":
    raise SystemExit(main())
