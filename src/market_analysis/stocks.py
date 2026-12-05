"""Refresh prices and valuation snapshots for the full saved stock selection."""
from collections import Counter
from dataclasses import replace
import json
from pathlib import Path

import pandas as pd

from .assets import audit_assets, consolidate_assets
from .cache import CacheStore
from .calendars import MarketClock, utc_timestamp
from .ingestion import report_config, run_ingestion
from .instruments import Instrument
from .market_caps import USD_FX_SYMBOLS, market_cap_frame
from .metrics import MARKET_CAP_USD
from .network import DownloadPaused, NetworkGuard
from .paths import PROJECT_DIR, run_root
from .provider import YahooProvider
from .storage import atomic_csv
from .utils import atomic_json
from .valuations import RATIOS, load_valuations, valuation_table


def _price_coverage(items, settings, now):
    cache = CacheStore(settings)
    clock = MarketClock(now, settings.history_start(now), settings.close_delay_minutes)
    expected = {market: clock.latest_completed(market).date().isoformat()
                for market in {item.market for item in items}}
    for item in items:
        path, meta_path = cache.paths(item.symbol)
        latest = None
        if path.exists():
            try:
                meta = json.loads(meta_path.read_text())
                if meta["symbol"] == item.symbol and meta["market"] == item.market:
                    latest = meta["last_date"]
            except (OSError, KeyError, ValueError, TypeError):
                pass
        date = expected[item.market]
        status = "missing" if latest is None else "fresh" if latest == date else "stale"
        yield {"Price Date": latest, "Expected Price Date": date, "Price Status": status}


def _selection(registry):
    fields = {"name", "market", "asset_type", "groups", "sources", "explicit",
              "source_records", "classification_note", "classification_review"}
    rows, items = [], []
    for symbol, record in sorted(registry["records"].items()):
        if not record.get("selected"):
            continue
        row = {key: value for key, value in record.items() if key in fields}
        row["symbol"] = symbol
        rows.append(row)
        if row.get("asset_type") in {"stock", "equity"} and row.get("market"):
            row["asset_type"] = "equity"
            items.append(Instrument(symbol, row["name"], row["market"], record.get("currency") or ""))
    return rows, items


def update_stocks(config, *, root=PROJECT_DIR, provider_factory=YahooProvider, progress=print,
                  refresh_stock_prices=True):
    root = Path(root).resolve()
    now = utc_timestamp()
    folder = run_root("market-coverage", root) / (now.strftime("%Y%m%dT%H%M%S%fZ") + "_stocks")
    settings = report_config(config, root, now)
    guard = NetworkGuard(config.rate_limit, root / "data/ingestion")
    registry_path = config.registry_path(root)
    if not registry_path.exists():
        raise ValueError("No saved universe registry. Run the configured prices backfill first.")
    registry = json.loads(registry_path.read_text())
    rows, items = _selection(registry)
    if not items:
        raise ValueError("No stocks in the saved universe selection.")
    snapshots, price_run = {}, {}
    stop = None
    try:
        with guard.job():
            if json.loads(registry_path.read_text()) != registry:
                raise DownloadPaused("The saved universe changed before the refresh started. Rerun stocks update.")
            price_symbols = {item.symbol for item in items} if refresh_stock_prices else set()
            currencies = {item.currency for item in items}
            if any(item.market == "HK" for item in items):
                currencies.update(("HKD", "CNY"))
            if any(item.market in {"SH", "SZ"} for item in items):
                currencies.add("CNY")
            if any(item.market == "SZ" for item in items):
                currencies.add("HKD")
            fx_symbols = {USD_FX_SYMBOLS[currency] for currency in currencies & USD_FX_SYMBOLS.keys()}
            selected = {row["symbol"] for row in rows}
            for symbol in sorted(fx_symbols - selected):
                rows.append({"symbol": symbol, "name": symbol, "market": "FX", "asset_type": "fx",
                             "groups": ["market_cap_fx"], "sources": ["config"], "explicit": True})
            print(f"Updating {len(items):,} stocks from the saved universe", flush=True)
            price_run = run_ingestion(
                config, "update", root=root, provider_factory=provider_factory, as_of=now,
                selection_payload={"selection": rows, "registry_updated_at": registry.get("updated_at")},
                skip_symbols=selected - price_symbols - fx_symbols, consolidate=False,
                budget_per_batch=True, fill_missing_history=True, guard=guard, pause_on_stale=False,
                progress=progress,
            )
            guard.check()
            if price_run["stop_reason"] == "interrupted":
                raise KeyboardInterrupt
            if price_run.get("stop_detail"):
                print(f"Price pass ended early: {price_run['stop_detail']}. Checking valuations.", flush=True)
            provider = provider_factory(settings, guard=guard)
            batch_size = config.download.batch_size
            for start in range(0, len(items), batch_size):
                guard.begin_batch()
                batch = load_valuations(items[start:start + batch_size], settings, provider, progress=None,
                                        require_market_cap=True)
                snapshots.update(batch)
                if start == 0 or (start // batch_size + 1) % 10 == 0:
                    print(f"Valuation cache checked for {len(snapshots):,}/{len(items):,} stocks", flush=True)
                guard.check()
                if all(row["status"] in {"failed", "stale"} for row in batch.values()):
                    raise DownloadPaused("A full valuation batch failed. See valuation notes for the provider errors.")
    except (DownloadPaused, KeyboardInterrupt) as exc:
        stop = str(exc) or "Interrupted; progress saved"
        print(stop, flush=True)

    finished = utc_timestamp()
    offline = replace(settings, data_mode="cache_only")
    cached = load_valuations(items, offline, progress=None, now=finished)
    # Keep per-attempt errors in the export while checking all unattempted cache entries.
    cached.update({symbol: row for symbol, row in snapshots.items() if row["status"] in {"failed", "stale"}})
    table = valuation_table(items, cached)
    caps = market_cap_frame([item.symbol for item in items], offline, now=finished, snapshots=cached)
    table = table.join(caps.drop(columns=["fundamental.market_cap", "fundamental.currency"]).reset_index(drop=True))
    table = table.join(pd.DataFrame(_price_coverage(items, offline, now)))
    atomic_csv(table, folder / "coverage.csv", index=False)
    report = {
        "started_at": now.isoformat(), "finished_at": finished.isoformat(), "output": str(folder),
        "registry": str(registry_path),
        "stocks": len(items), "valuation_symbols_checked": len(snapshots), "stop_detail": stop,
        "valuation_symbols_refreshed": int(pd.to_datetime(table["Snapshot (UTC)"], utc=True, format="ISO8601",
                                                          errors="coerce").ge(now).sum()),
        "price_run": price_run.get("run_id"), "price_stop_detail": price_run.get("stop_detail"),
        "prices": dict(Counter(table["Price Status"])),
        "valuations": dict(Counter(table["Status"])),
        "valuation_availability": {label: int(table[label].notna().sum()) for label in RATIOS},
        "market_caps": dict(Counter(caps["fundamental.status"])),
        "market_cap_availability": dict(Counter(caps["fundamental.reason"])),
        "locally_cached_usd_caps": int(caps[MARKET_CAP_USD].notna().sum()),
        "network": {"requests": guard.requests, "state": guard.state()},
    }
    atomic_json(folder / "run.json", report)
    report["asset_consolidation"] = consolidate_assets(root)
    assets = json.loads((root / "migration/assets.json").read_text())["records"]
    cache_dir = settings.cache_dir.relative_to(root)
    cache_paths = [root / name for name in assets if Path(name).is_relative_to(cache_dir)]
    report["asset_audit"] = audit_assets(root, paths=cache_paths)
    atomic_json(folder / "run.json", report)
    print(json.dumps({k: v for k, v in report.items() if k != "asset_audit"}, indent=2))
    return int(bool(stop or price_run.get("stop_detail") or report["prices"].get("fresh") != len(items)
                    or report["market_caps"].get("fresh") != len(items) or report["asset_audit"]["errors"]))
