"""Trade-level replay of the daily Raschke screen on frozen US stock selections."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

from ..assets import sha256
from ..cache import CacheStore
from ..calendars import utc_timestamp
from ..config import ReportConfig
from ..ingestion import cached_instrument
from ..metrics import metric_definition
from ..paths import CONFIG_DIR, PROJECT_DIR, run_root
from ..screen_rules import evaluate_rule, load_screen
from ..storage import atomic_csv, atomic_parquet
from ..utils import atomic_json
from ..workflows import load_rows
from .config import Settings
from .history import Dataset


def replay(frame, rule, *, holding_limit=10, cost=0.001):
    """One position per symbol. Inputs include every scheduled session, even gaps."""
    signals = evaluate_rule(rule, frame).fillna(False).to_numpy(dtype=bool)
    records = []
    next_signal = 0
    for i in np.flatnonzero(signals):
        signal = frame.iloc[i]
        limit, stop, target = signal["daily.close"], signal["daily.raschke_stop"], signal["daily.raschke_target"]
        row = {"signal": frame.index[i], "limit": limit, "stop": stop, "target": target,
               "planned_r": (target - limit) / (limit - stop), "status": "censored_before_entry"}
        records.append(row)
        if i < next_signal:
            row["status"] = "overlapping"
            continue
        if i + 1 >= len(frame):
            continue
        entry = frame.Open.iloc[i + 1]
        if pd.isna(entry):
            row["status"] = "missing_entry_open"
            continue
        if entry > limit:
            row["status"] = "unfilled"
            continue
        row.update(entry=frame.index[i + 1], entry_price=entry, status="open_at_boundary")
        next_signal = len(frame)
        for day in range(i + 1, min(i + 1 + holding_limit, len(frame))):
            close = frame.Close.iloc[day]
            if pd.isna(close):
                row["status"] = "missing_held_close"
                break
            if day == i + 1 and entry <= stop:
                reason = "opened_below_stop"
            elif close <= stop:
                reason = "stop_close"
            elif close >= target:
                reason = "target_close"
            elif day == i + holding_limit:
                reason = "time"
            else:
                continue
            if day + 1 >= len(frame):
                break
            exit_price = frame.Open.iloc[day + 1]
            if pd.isna(exit_price):
                row["status"] = "missing_exit_open"
                break
            pnl = exit_price * (1 - cost) - entry * (1 + cost)
            row.update(status="closed", exit_reason=reason, exit=frame.index[day + 1],
                       exit_price=exit_price, nights=day - i, net_r=pnl / (limit - stop),
                       net_return=pnl / (entry * (1 + cost)))
            next_signal = day + 1  # A new decision may be taken at the exit day's close.
            break
    return records


def summarize(records):
    trades = pd.DataFrame([r for r in records if r["status"] == "closed"])
    out = {"signals": len(records), "statuses": dict(Counter(r["status"] for r in records)),
           "closed": len(trades)}
    if trades.empty:
        return out
    winners = trades.net_r[trades.net_r > 0]
    losers = trades.net_r[trades.net_r < 0]
    return dict(out, wins=len(winners), win_rate=len(winners) / len(trades),
                payoff_r=float(winners.mean() / -losers.mean()) if len(winners) and len(losers) else None,
                mean_net_r=float(trades.net_r.mean()), worst_return=float(trades.net_return.min()),
                losses_over_3pct=int(trades.net_return.lt(-0.03).sum()),
                median_nights=float(trades.nights.median()), exits=dict(Counter(trades.exit_reason)))


def run(comparison=False):
    screen_path = CONFIG_DIR / "screens/us_raschke_daily_pullback.toml"
    screen = load_screen(screen_path)
    watchlist = CONFIG_DIR / "watchlist.json"
    cache = CacheStore(ReportConfig(data_mode="cache_only"))
    selection = {}
    names = {r["symbol"] for r in load_rows(watchlist) if r.get("enabled", True)}
    inputs = {"watchlist_sha256": sha256(watchlist), "cohort": "watchlist"}
    if comparison:
        registry = PROJECT_DIR / "data/universe/registry/latest.json"
        source = registry.read_bytes()
        records = json.loads(source)["records"]
        pool = [t for t, r in records.items() if t not in names and r.get("selected") and
                r.get("market") == "US" and r.get("asset_type") in {"stock", "equity"}]
        names = sorted(pool, key=lambda t: hashlib.sha256(t.encode()).digest())[:1000]
        inputs.update(registry_sha256=hashlib.sha256(source).hexdigest(), cohort="comparison",
                      eligible_pool=len(pool), sample="first 1000 by SHA256(ticker), excluding the watchlist")
    for ticker in sorted(names):
        item = cached_instrument(ticker, cache)
        selection[ticker] = ("missing_identity" if item is None else
                             "included" if item.market == "US" and item.asset_type in {"equity", "stock"}
                             else "outside_screen_universe")
    now = utc_timestamp()
    start, split, end = map(pd.Timestamp, ["2016-01-01", "2021-01-01", "2025-12-31"])
    raw = {"symbols": sorted(t for t, status in selection.items() if status == "included"),
           "as_of": now.isoformat(), "price_basis": "adjusted", "close_delay_minutes": 60, "chart_after": 0}
    folder = run_root("backtests") / (now.strftime("%Y%m%dT%H%M%S%fZ") + "_raschke_daily_pullback_" + inputs["cohort"])
    records, periods, hashes, coverage = [], {}, {}, {}
    metrics = tuple(map(metric_definition, screen.metrics))
    for offset in range(0, len(raw["symbols"]), 100):
        batch = dict(raw, symbols=raw["symbols"][offset:offset + 100])
        data = Dataset(Settings("study", screen_path, batch, screen, metrics, start, end))
        coverage.update(data.coverage)
        for ticker, h in data.frames.items():
            frame = h.features.join(h.bars[["Open", "Close"]]).loc[start:end]
            filename = Path("inputs") / (ticker + ".parquet")
            atomic_parquet(frame, folder / filename)
            hashes[str(filename)] = sha256(folder / filename)
            for period, half in (("2016-2020", frame.loc[frame.index < split]),
                                 ("2021-2025", frame.loc[frame.index >= split])):
                for record in replay(half, screen.rule):
                    records.append(dict(symbol=ticker, period=period, **record))
    for period in ("2016-2020", "2021-2025"):
        periods[period] = summarize([r for r in records if r["period"] == period])
    atomic_csv(pd.DataFrame(records), folder / "signals.csv", index=False)
    atomic_json(folder / "run.json", dict(screen=screen.raw, settings=raw, start=start, split=split,
                end=end, **inputs, selection=selection, coverage=coverage,
                frozen_inputs=hashes, signals_sha256=sha256(folder / "signals.csv"), summary=periods,
                holding_limit=10, cost_each_side=0.001, signal_code_sha256=sha256(
                    Path(__file__).parents[1] / "raschke.py"), replay_code_sha256=sha256(Path(__file__))))
    print(folder)
    print(periods)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--comparison", action="store_true", help="Use a disjoint sample of 1,000 registry stocks")
    run(parser.parse_args().comparison)
