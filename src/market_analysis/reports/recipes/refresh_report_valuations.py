"""Refresh valuation snapshots for an existing chart export."""
import json
from pathlib import Path
import argparse

from market_analysis.assets import audit_assets, consolidate_assets
from market_analysis.instruments import Instrument
from market_analysis.network import DownloadPaused, NetworkGuard, RequestBudgetExceeded
from market_analysis.provider import YahooProvider
from market_analysis.storage import atomic_csv
from market_analysis.universe_config import load_universe_config
from market_analysis.utils import atomic_json
from market_analysis.valuations import load_valuations, valuation_table
from market_analysis.workflows import load_config


def main(folder=None):
    from market_analysis.paths import project_output

    if folder is None:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("folder", type=Path)
        folder = parser.parse_args().folder
    folder = project_output(folder)
    manifest = json.loads((folder / "manifest.json").read_text())
    items = [Instrument(**row) for row in manifest["instruments"]]
    settings = load_universe_config()
    config = load_config(download_threads=settings.download.workers, max_attempts=1)
    snapshots, network = {}, []
    guard = NetworkGuard(settings.rate_limit)
    provider = YahooProvider(config, guard=guard)
    for start in range(0, len(items), 50):
        guard.requests, guard.peak_active, guard.events = 0, 0, []
        with guard.job():
            snapshots.update(load_valuations(items[start:start + 50], config, provider=provider))
        network.append(guard.summary())
        print(f"Valuations checked for {len(snapshots)} of {len(items)} symbols", flush=True)
        if guard.halted:
            break
    table = valuation_table(items, snapshots)
    atomic_csv(table, folder / "valuations.csv", index=False, encoding="utf-8-sig")
    atomic_json(folder / "valuation_refresh.json", {
        "counts": table.Status.value_counts().to_dict(), "network": network,
    })
    print(table.Status.value_counts().to_dict(), flush=True)
    try:
        guard.check()
    except RequestBudgetExceeded:
        return 3
    except DownloadPaused:
        return 2
    consolidate_assets()
    audit = audit_assets()
    atomic_json(folder / "asset_audit.json", audit)
    return int(bool(audit["errors"]))


if __name__ == "__main__":
    raise SystemExit(main())
