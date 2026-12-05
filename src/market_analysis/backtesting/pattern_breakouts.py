"""Replay the first qualifying close of each base on frozen daily screen inputs."""

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

from ..cache import CacheStore
from ..calendars import MarketClock, utc_timestamp
from ..instruments import Instrument
from ..paths import PROJECT_DIR, project_output
from ..patterns import (
    BREAKOUT_VOLUME_RATIO, MIN_PATTERN_BARS, PATTERN_HISTORY, PATTERN_LABELS,
    PATTERN_MEASUREMENT_FIELDS, PATTERN_VERSION, VCP_TIGHTNESS_THRESHOLD_PCT, setups_on_close,
)
from ..prices import price_frame, repair_split_prices
from ..storage import atomic_csv
from ..utils import atomic_json

HORIZON = 10
HOLDOUT_START = "2026-01-01"
MIN_BARS = min(MIN_PATTERN_BARS.values())
EVENT_COLUMNS = (
    "market", "symbol", "kind", "setup_date", "pivot_date", "pivot", "support_date", "support",
    "peak_dates", "trough_dates", *PATTERN_MEASUREMENT_FIELDS,
    "outcome", "outcome_date", "breakout_volume_ratio",
)


def _outcome(values, mean_volume, index, pivot, support):
    for future in range(index + 1, index + HORIZON + 1):
        _, low, close, volume = values[future]
        if low < support:
            return "support_broken", future, None
        if close > pivot:
            baseline = mean_volume[future]
            ratio = float(volume / baseline) if baseline > 0 else None
            confirmed = ratio is not None and ratio >= BREAKOUT_VOLUME_RATIO
            return ("confirmed" if confirmed else "price_only"), future, ratio
    return "expired", index + HORIZON, None


def replay(bars, start, market, symbol):
    """Use exchange-session-indexed bars, with absent sessions represented by NaNs."""
    values = bars[["High", "Low", "Close", "Volume"]].to_numpy(dtype=float)
    valid = np.isfinite(values).all(axis=1) & (values[:, :3] > 0).all(axis=1) & (values[:, 3] >= 0)
    indexes = np.arange(len(values))
    last_invalid = np.maximum.accumulate(np.where(valid, -1, indexes))
    mean_volume = bars.Volume.shift().rolling(50).mean().to_numpy()
    dates = bars.index.strftime("%Y-%m-%d").tolist()
    first = bars.index.searchsorted(start)
    full_window = pd.Series(valid).rolling(HORIZON).sum().eq(HORIZON).to_numpy()
    seen = set()
    events = []
    exclusions = Counter()
    for end in range(max(first - 20, MIN_BARS - 1), len(values)):
        begin = max(last_invalid[end] + 1, end + 1 - PATTERN_HISTORY)
        if end - begin + 1 < MIN_BARS:
            continue
        for pattern in setups_on_close(values[begin : end + 1]):
            pivot_at = begin + pattern.pivot_at
            support_at = begin + pattern.support_at
            peaks = tuple(begin + peak for peak in pattern.peaks)
            troughs = tuple(begin + trough for trough in pattern.troughs)
            if pattern.kind == "vcp":
                key = (pattern.kind, pivot_at, support_at)
            else:
                key = (pattern.kind, peaks, troughs)
            if key in seen:
                continue
            seen.add(key)
            if end < first:
                continue
            if end + HORIZON >= len(values) or not full_window[end + HORIZON]:
                exclusions[pattern.kind + "_incomplete_followup"] += 1
                continue
            support = float(values[support_at, 1])
            outcome, outcome_at, ratio = _outcome(values, mean_volume, end, pattern.pivot, support)
            events.append({
                "market": market, "symbol": symbol, "kind": pattern.kind, "setup_date": dates[end],
                "pivot_date": dates[pivot_at], "pivot": pattern.pivot,
                "support_date": dates[support_at], "support": support,
                "peak_dates": json.dumps([dates[i] for i in peaks]),
                "trough_dates": json.dumps([dates[i] for i in troughs]),
                **{field: getattr(pattern, field) for field in PATTERN_MEASUREMENT_FIELDS},
                "outcome": outcome, "outcome_date": dates[outcome_at], "breakout_volume_ratio": ratio,
            })
    return events, exclusions


def _read_and_replay(task):
    market, end, dates, start, symbol, digest = task
    if not digest:
        return [], {"no_pinned_price": 1}
    if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
        raise ValueError(f"Invalid price hash for {symbol}")
    source = PROJECT_DIR / "data/objects" / digest[:2] / (digest + ".parquet")
    if not source.is_file():
        return [], {"missing_price_object": 1}
    contents = source.read_bytes()
    if sha256(contents).hexdigest() != digest:
        raise ValueError(f"Price object checksum failed for {symbol}")
    item = Instrument(symbol, symbol, market, "USD" if market == "US" else "HKD")
    raw = CacheStore.decode(contents, item, "parquet").loc[:end]
    if raw.empty or raw.index[-1] < start:
        return [], {"no_replay_period_prices": 1}
    bars = price_frame(repair_split_prices(raw)[0], "provider_close").reindex(dates)
    events, exclusions = replay(bars, start, market, symbol)
    exclusions["replayed"] += 1
    return events, exclusions


def summarize(events, markets):
    """Compare pre-specified strata. Each stratum keeps its own denominator."""
    rows = []
    for market in markets:
        for period in ("2024–25", "2026"):
            period_mask = events.setup_date.ge(HOLDOUT_START)
            subset = events.loc[events.market.eq(market) & (period_mask == (period == "2026"))]
            for kind in PATTERN_LABELS:
                family = subset.loc[subset.kind.eq(kind)]
                groups = {"all": family}
                if kind == "vcp":
                    threshold = VCP_TIGHTNESS_THRESHOLD_PCT
                    groups.update({
                        f"range <{threshold:g}%": family[family.vcp_tight.eq(True)],
                        f"range ≥{threshold:g}%": family[family.vcp_tight.eq(False)],
                    })
                else:
                    depth = family.handle_retracement_pct
                    age = family.handle_low_age_sessions
                    groups.update({
                        "retrace <12%": family[depth.lt(12)],
                        "retrace 12–<25%": family[depth.ge(12) & depth.lt(25)],
                        "retrace ≥25%": family[depth.ge(25)],
                        "low unconfirmed": family[family.handle_low_confirmed.eq(False)],
                        "low confirmed": family[family.handle_low_confirmed.eq(True)],
                        "low age 0–1": family[age.lt(2)],
                        "low age 2–4": family[age.ge(2) & age.lt(5)],
                        "low age 5–9": family[age.ge(5) & age.lt(10)],
                        "low age 10+": family[age.ge(10)],
                    })
                for group, selected in groups.items():
                    count = len(selected)
                    confirmed = int(selected.outcome.eq("confirmed").sum())
                    rows.append({
                        "market": market, "period": period, "kind": kind, "group": group,
                        "setups": count, "confirmed": confirmed,
                        "rate": confirmed / count if count else None,
                    })
    return pd.DataFrame(rows)


def _input(run):
    manifest = json.loads((run / "run.json").read_bytes())
    results = (run / "results.csv").read_bytes()
    digest = sha256(results).hexdigest()
    if digest != manifest["output_sha256"]["results.csv"] or manifest["cache_format"] != "parquet":
        raise ValueError(f"Incompatible or changed screen inputs in {run}")
    rows = pd.read_csv(BytesIO(results), keep_default_na=False)
    if "asset_type" in rows:
        rows = rows.loc[rows.asset_type.isin(("stock", "equity"))]
    elif manifest["screen"]["asset_types"] != ["stock"]:
        raise ValueError(f"Expected stock-only inputs in {run}")
    return manifest, rows, digest


def run_study(runs, destination, workers):
    destination = project_output(destination)
    if destination.exists():
        raise FileExistsError(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    start = pd.Timestamp("2024-01-01")
    events, coverage = [], {}
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for run in runs:
            manifest, rows, digest = _input(run)
            market = manifest["market"]
            if market not in ("US", "HK") or market in coverage:
                raise ValueError("Supply at most one saved stock screen per market, US or HK")
            end = pd.Timestamp(manifest["expected_date"])
            clock = MarketClock(utc_timestamp(manifest["as_of"]), "2000-01-01", manifest["close_delay_minutes"])
            dates = clock.sessions(market, start - pd.Timedelta(days=780), end)
            tasks = ((market, end, dates, start, row.symbol, row.source_sha256) for row in rows.itertuples())
            counts = Counter()
            for i, (found, skipped) in enumerate(pool.map(_read_and_replay, tasks, chunksize=12), 1):
                events.extend(found)
                counts.update(skipped)
                if i % 500 == 0 or i == len(rows):
                    print(f"{market}: {i:,}/{len(rows):,} stocks, {len(events):,} study setups", flush=True)
            coverage[market] = {
                "source_screen": run.name, "source_results_sha256": digest,
                "last_input_session": end.date().isoformat(), "stocks": len(rows), **counts,
            }
    frame = pd.DataFrame(events, columns=EVENT_COLUMNS).sort_values(
        ["market", "setup_date", "symbol", "kind", "pivot_date"],
    )
    with TemporaryDirectory(dir=destination.parent, prefix=".pattern-study-") as temp:
        stage = Path(temp) / "study"
        stage.mkdir()
        atomic_csv(frame, stage / "setups.csv", index=False)
        atomic_csv(summarize(frame, coverage), stage / "summary.csv", index=False)
        atomic_json(stage / "run.json", {
            "pattern_version": PATTERN_VERSION, "start": start.date().isoformat(),
            "holdout_start": HOLDOUT_START, "horizon_sessions": HORIZON,
            "breakout_volume_ratio": BREAKOUT_VOLUME_RATIO,
            "coverage": coverage,
            "output_sha256": {path.name: sha256(path.read_bytes()).hexdigest() for path in stage.iterdir()},
        })
        stage.rename(destination)
    print(destination, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", type=Path, nargs="+", help="Saved stock screen input directories")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    run_study(args.runs, args.output, args.workers)
