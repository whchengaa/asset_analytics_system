"""Process already-captured live responses through validated quarantine logic.

No Yahoo calls are made. This uses the existing MarketReport provider seam to
avoid refetching the identical raw observations just collected for diagnosis.
"""

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

import pandas as pd


def main(argv=None):
    from market_analysis.calendars import utc_timestamp
    from market_analysis.ingestion import run_ingestion
    from market_analysis.paths import PROJECT_DIR
    from market_analysis.universe_config import load_universe_config
    from market_analysis.utils import atomic_json

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-review", type=Path, required=True)
    args = parser.parse_args(argv)
    source = json.loads(args.source_review.read_text())
    registry_path = PROJECT_DIR / "data/universe/registry/latest.json"
    registry = json.loads(registry_path.read_text())
    config = load_universe_config()
    groups = defaultdict(list)
    for symbol, details in source.items():
        if symbol == "network":
            continue
        for group in registry["records"].get(symbol, {}).get("groups", []):
            if group in config.groups and config.groups[group].enabled:
                groups[group].append(symbol)
    output = (
        PROJECT_DIR
        / "output/research/market_coverage"
        / ("quality_recovery_" + utc_timestamp().strftime("%Y%m%dT%H%M%S%fZ"))
    )
    output.mkdir(parents=True)
    provenance = {
        "source_review": str(args.source_review.resolve()),
        "source_adapter": "YahooProvider live capture, replayed without further HTTP requests",
        "capture_job_started_at": datetime.strptime(args.source_review.parent.name, "%Y%m%dT%H%M%SZ")
        .replace(tzinfo=timezone.utc)
        .isoformat(),
    }

    class CapturedResponses:
        def __init__(self, settings, guard):
            self.config, self.guard = settings, guard
            self.provenance = provenance

        def describe(self, symbol):
            return json.loads(
                (self.config.cache_dir / "yahoo/instrument_metadata" / (symbol + ".json")).read_text()
            )["yahoo"]

        def fetch(self, symbols, start, end):
            output = {}
            for symbol in symbols:
                if symbol not in source:
                    raise ValueError(f"No captured response for {symbol}; refusing any network fallback")
                frame = pd.read_csv(
                    source[symbol]["raw_csv"],
                    index_col="Date",
                    parse_dates=["Date"],
                    float_precision="round_trip",
                )
                output[symbol] = frame.loc[(frame.index >= start) & (frame.index < end)]
            return output

        def input_provenance(self, symbol):
            path = Path(source[symbol]["raw_csv"])
            return {
                **provenance,
                "input_file": str(path),
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            }

    summary = {"started_at": utc_timestamp().isoformat(), "provenance": provenance, "jobs": []}
    for group, symbols in groups.items():
        # Only reset the symbol-level retry delay after a tested policy fix;
        # server-wide pacing/cooldown state is never modified or bypassed.
        registry = json.loads(registry_path.read_text())
        for symbol in symbols:
            record = registry["records"][symbol]
            record.update(
                retry_after=None,
                last_attempt_at="",
                retry_reset_reason="Validated quarantine/classification fix; replay of retained live response",
            )
        atomic_json(registry_path, registry)
        selected = load_universe_config(groups=[group])
        print(f"Recovering {group}: {symbols}", flush=True)
        result = run_ingestion(
            selected, "backfill", limit=len(symbols), provider_factory=CapturedResponses, progress=None
        )
        summary["jobs"].append(
            {
                "group": group,
                "run_id": result["run_id"],
                "summary": result["summary"],
                "requests": result["network"]["requests"],
                "results": result["results"],
                "stop_detail": result.get("stop_detail"),
                "asset_audit": result.get("asset_audit"),
            }
        )
        atomic_json(output / "summary.json", summary)
        print(group, result["summary"], "new HTTP sends", result["network"]["requests"], flush=True)
    summary["finished_at"] = utc_timestamp().isoformat()
    atomic_json(output / "summary.json", summary)
    print(output, flush=True)
    return int(
        any(
            job["stop_detail"] or any(r["Status"] != "fresh" for r in job["results"])
            for job in summary["jobs"]
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
