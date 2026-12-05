"""Run the Stage 1-to-2 profile on a dated US listing and price snapshot."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

from .assets import sha256
from .cache import CacheStore
from .calendars import MarketClock, utc_timestamp
from .discovery.inputs import classifications
from .discovery.settings import load_settings
from .paths import PROJECT_DIR, run_root
from .patterns import pattern_asset_type
from .prices import price_frame
from .stage2 import PRICE_LOOKBACK, RS_LOOKBACKS, transition_evidence, trend_template
from .storage import atomic_csv
from .utils import atomic_json
from .valuations import positive_number

from .screen_history import (
    OHLCV as OHLCV, TV_SECTORS, UNKNOWN, _add_quote_bars as _add_quote_bars,
    listing_snapshot as listing_snapshot, load_quotes, sector_order, verified_us_history,
)


def history_window(config, settings):
    now = utc_timestamp(config.as_of)
    days = max(630, 370 + 7 * (settings.base_weeks + settings.max_advance_weeks + settings.prior_decline_weeks),
               (settings.preferred_sma_rise_sessions + 200) * 2)
    return MarketClock(now, now.tz_localize(None).normalize() - pd.Timedelta(days=days), config.close_delay_minutes)


def _scan_history(row, store, sessions, quotes, settings):
    outcome, history = verified_us_history(row, store, sessions, quotes, identity_reason="unverified_stock_identity")
    if history is None:
        return outcome, None
    item, raw, quote = history
    if len(raw) < max(PRICE_LOOKBACK, max(RS_LOOKBACKS) + 1, 200 + settings.sma_rise_sessions):
        return {**outcome, "reason": "insufficient_consecutive_history"}, None
    bars = price_frame(raw, store.config.price_basis)
    trend, sma150, sma200 = trend_template(bars, settings)
    return {**outcome, **trend}, (item, quote, bars, sma150, sma200) if trend["trend_template_price"] else None


def _official_rs(path, expected):
    if path is None:
        return None
    table = pd.read_csv(path, keep_default_na=False, dtype={"symbol": str, "session": str})
    if not {"symbol", "session", "rs_rating"}.issubset(table.columns):
        raise ValueError("RS CSV needs symbol, session and rs_rating columns")
    table["symbol"] = table["symbol"].str.strip().str.upper()
    ratings = pd.to_numeric(table["rs_rating"], errors="coerce")
    if (table.empty or table["symbol"].duplicated().any() or table["symbol"].eq("").any()
            or not table["session"].eq(expected.date().isoformat()).all()
            or not (ratings.between(1, 99) & ratings.mod(1).eq(0)).all()):
        raise ValueError("RS CSV needs distinct symbols, integral rs_rating 1–99 and the exact screen session")
    return dict(zip(table["symbol"], ratings.astype(int), strict=True))


def run_stage2_screen(screen, rows, config, *, workers=4, snapshot=None, quote_path=None, rs_path=None, symbol=None):
    settings = screen.stage2
    config = replace(config, price_basis="provider_close")
    clock = history_window(config, settings)
    expected = clock.latest_completed("US")
    sessions = clock.sessions("US", clock.start, expected)
    quotes, quote_capture = load_quotes(quote_path, expected, clock.now, clock=clock) if quote_path is not None else ({}, None)
    official = _official_rs(rs_path, expected)
    rs_label = "IBD RS Rating" if official is not None else "RS percentile proxy"
    targets = {row["symbol"]: row for row in rows if row.get("market") == "US"
               and pattern_asset_type(row.get("asset_type")) == "stock"}
    if not targets or (symbol is not None and symbol not in targets):
        raise ValueError("The US stock universe is empty or the requested symbol is outside it")
    if any(not re.fullmatch(r"[A-Z0-9][A-Z0-9.\-]*", ticker) for ticker in targets):
        raise ValueError("Invalid ticker in the listing universe")
    store = CacheStore(config)
    print(f"Reading {len(targets):,} US listings through {expected:%Y-%m-%d}", flush=True)
    candidates, history = {}, {}
    with ThreadPoolExecutor(max_workers=workers) as executor:
        inputs = executor.map(lambda row: _scan_history(row, store, sessions, quotes, settings), targets.values())
        for n, (row, details) in enumerate(inputs, 1):
            history[row["symbol"]] = row
            if details is not None:
                candidates[row["symbol"]] = details
            if n % 1000 == 0:
                print(f"Read {n:,}/{len(targets):,} listings", flush=True)
    scores = pd.Series({ticker: row["rs_score"] for ticker, row in history.items() if "rs_score" in row}, dtype=float)
    proxy = scores.rank(method="average", pct=True).mul(100).apply(np.ceil).clip(1, 99).astype(int)
    ratings = official if official is not None else proxy.to_dict()
    discovery = load_settings()
    matches = []
    for ticker, row in history.items():
        row["rs_rating"] = ratings.get(ticker)
        row["rs_basis"] = rs_label
        if "rs_score" not in row:
            continue
        if not row["trend_template_price"]:
            row.update(result="failed", reason="trend_template_price")
            continue
        if row["rs_rating"] is None:
            row["reason"] = "missing_official_rs"
            continue
        if row["rs_rating"] < settings.min_rs:
            row.update(result="failed", reason="relative_strength")
            continue
        item, quote, bars, sma150, sma200 = candidates[ticker]
        reason, evidence = transition_evidence(bars, item, clock, settings, sma150, sma200)
        if reason != "passed":
            row.update(result="unresolved" if reason == "incomplete_transition_history" else "failed", reason=reason)
            continue
        profile, _, cap = classifications(discovery, item, clock.now)
        sector = profile["sector"]
        source = profile["classification_source"]
        if sector == "unknown":
            reit = any(entry.get("directory_kind") == "reit" for entry in targets[ticker].get("source_records", []))
            sector = "Real Estate" if reit else TV_SECTORS.get(quote.get("sector"), UNKNOWN)
            source = "Nasdaq Trader REIT" if reit else "TradingView" if sector != UNKNOWN else None
        quote_cap = quote.get("cap") if expected in quote.get("bars", {}) else None
        yahoo_cap = positive_number(cap.get("market_cap")) if cap.get("market_cap_currency") == "USD" else None
        row.update(result="passed", reason="qualified", sector=sector, sector_source=source,
                   market_cap=quote_cap or yahoo_cap,
                   market_cap_source="TradingView" if quote_cap else "Yahoo Finance" if yahoo_cap else None,
                   **evidence)
        matches.append(dict(row))
    if symbol is not None:
        print(json.dumps(history[symbol], indent=2, default=str))
        return
    results = pd.DataFrame(history.values())
    hits = pd.DataFrame(matches) if matches else pd.DataFrame(columns=[*results.columns, "sector", "market_cap"])
    ordered = sector_order(hits)
    if len(hits):
        ranks = {sector: n for n, (sector, _) in enumerate(ordered, 1)}
        hits["sector_rank"] = hits["sector"].map(ranks)
        hits = hits.sort_values(["sector_rank", "market_cap", "symbol"], ascending=[True, False, True])
    summary = {"screen": screen.raw, "settings": asdict(settings), "as_of": clock.now.isoformat(),
               "expected_date": expected.date().isoformat(), "universe": len(targets),
               "outcomes": dict(Counter(results["result"])), "reasons": dict(Counter(results["reason"])),
               "sectors": dict(ordered), "sector_order": [sector for sector, _ in ordered],
               "ranked_universe": len(scores), "rs_basis": rs_label,
               "rs_file": {"file": str(rs_path.resolve()), "sha256": sha256(rs_path)} if rs_path else None,
               "listing_snapshot": snapshot, "quote_snapshot": quote_capture,
               "price_sources": dict(Counter(results["price_source"].dropna())) if "price_source" in results else {},
               "cache_format": config.cache_format, "price_basis": config.price_basis}
    parent = run_root("screens", PROJECT_DIR)
    parent.mkdir(parents=True, exist_ok=True)
    folder = parent / f"{utc_timestamp():%Y%m%dT%H%M%S%fZ}_{screen.name}"
    with TemporaryDirectory(dir=parent, prefix=".stage2-") as temporary:
        staging = Path(temporary) / "complete"
        atomic_csv(results, staging / "results.csv", index=False)
        atomic_csv(hits, staging / "matches.csv", index=False)
        summary["output_sha256"] = {name: sha256(staging / name) for name in ("matches.csv", "results.csv")}
        atomic_json(staging / "run.json", summary)
        staging.rename(folder)
    print(json.dumps({"output": str(folder), **summary["outcomes"], "sectors": summary["sectors"],
                      "reasons": summary["reasons"]}, indent=2), flush=True)
    return folder
