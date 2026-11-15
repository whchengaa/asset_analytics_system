"""Reprocess retained HK live responses after correcting nominal-close validation.

Reuses MarketReport and CacheStore. Makes zero HTTP requests, never edits source
objects, and refuses to merge differently captured price bases.
"""

from dataclasses import replace
import hashlib
import json
from pathlib import Path

import pandas as pd

from market_analysis.assets import audit_assets, consolidate_assets
from market_analysis.calendars import utc_timestamp
from market_analysis.engine import MarketReport
from market_analysis.ingestion import report_config
from market_analysis.instruments import Instrument
from market_analysis.network import NetworkGuard
from market_analysis.paths import PROJECT_DIR
from market_analysis.universe_config import load_universe_config
from market_analysis.utils import atomic_json


def main():
    root = PROJECT_DIR
    config = load_universe_config()
    now = utc_timestamp()
    settings = replace(report_config(config, root, now), data_mode="full_refresh", max_attempts=1)
    output = root / "output/research/market_coverage" / ("hk_close_review_" + now.strftime("%Y%m%dT%H%M%S%fZ"))
    registry_path = root / "data/universe/registry/latest.json"
    summary = {"started_at": now.isoformat(), "HTTP_requests": 0, "reviews": [], "skipped": []}

    class CapturedResponse:
        def __init__(self, frame, source):
            self.frame, self.source = frame, source

        def fetch(self, symbols, start, end):
            return {symbol: self.frame.copy() for symbol in symbols}

        def input_provenance(self, symbol):
            return {"review": "HKEX nominal-close validation", "symbol": symbol,
                "raw_source": str(self.source), "sha256": hashlib.sha256(self.source.read_bytes()).hexdigest(),
                "new_HTTP_requests": 0, "raw_values_changed": False}

    with NetworkGuard(config.rate_limit, root / "data/ingestion").job():
        registry = json.loads(registry_path.read_text())
        for meta_path in sorted((settings.cache_dir / "yahoo/daily/parquet").glob("*.json")):
            if meta_path.name.endswith(".txn.json"):
                continue
            meta = json.loads(meta_path.read_text())
            symbol = meta.get("symbol")
            if (meta.get("market") != "HK" or not meta.get("quarantine_history")
                    or not registry["records"].get(symbol, {}).get("selected")):
                continue
            item = Instrument(**{key: meta[key] for key in Instrument.__dataclass_fields__ if key in meta})
            if item.asset_type not in {"stock", "equity", "etf"}:
                continue
            frame, source = None, None
            captures = sorted(meta["quarantine_history"], key=lambda row: row.get("captured_at", ""), reverse=True)
            for capture in captures:
                path = Path(capture["raw_source"])
                if not path.exists():
                    continue
                raw = pd.read_csv(path, index_col="Date", parse_dates=["Date"], float_precision="round_trip")
                dates = pd.DatetimeIndex(raw.index)
                if dates.tz is not None:
                    dates = dates.tz_convert(item.timezone).tz_localize(None)
                dates = dates.normalize()
                if (dates.min() <= pd.Timestamp(meta["first_date"])
                        and dates.max() >= pd.Timestamp(meta["last_date"])):
                    frame, source = raw, path
                    break
            if frame is None:
                summary["skipped"].append({"symbol": symbol, "reason": "No single retained response spans the cached range"})
                continue
            report = MarketReport(settings, [item], CapturedResponse(frame, source), progress=None)
            report.update()
            status = report.records[symbol]
            record = registry["records"][symbol]
            record.update(status=status["Status"], notes=status["Notes"], last_review_at=utc_timestamp().isoformat())
            if status["Status"] == "fresh":
                restored = report.frames[symbol]
                record.update(error=None, retry_after=None, rows=len(restored),
                    first_date=str(restored.index.min().date()), last_date=str(restored.index.max().date()),
                    last_success_at=now.isoformat())
            else:
                record["error"] = status["Notes"]
            summary["reviews"].append({"symbol": symbol, "source": str(source), **status})
            registry["updated_at"] = utc_timestamp().isoformat()
            atomic_json(registry_path, registry)
            atomic_json(output / "review.json", summary)
            print(symbol, status["Status"], "HK close flags", status.get("HK close outside traded range", 0),
                "still quarantined", status.get("Quarantined rows", 0), flush=True)
        summary["asset_consolidation"] = consolidate_assets(root)
        summary["asset_audit"] = audit_assets(root)
        summary["finished_at"] = utc_timestamp().isoformat()
        atomic_json(output / "review.json", summary)
    print(output, flush=True)
    return int(bool(summary["asset_audit"]["errors"] or summary["skipped"]
        or any(row["Status"] != "fresh" for row in summary["reviews"])))


if __name__ == "__main__":
    raise SystemExit(main())
