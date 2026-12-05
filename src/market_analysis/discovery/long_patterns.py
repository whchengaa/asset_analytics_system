"""Replay six long setups on a deterministic stock sample and project them onto the latest close."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from hashlib import sha256
import json

import numpy as np
import pandas as pd

from ..assets import sha256 as file_hash
from ..cache import CacheStore
from ..calendars import MarketClock, utc_timestamp
from ..config import ReportConfig
from ..instruments import Instrument
from ..metrics import MetricSeries, metric_definition
from ..paths import OUTPUT_DIR, find_run, run_root
from ..patterns import BREAKOUT_VOLUME_RATIO, PATTERN_HISTORY, breakouts_on_close
from ..prices import repair_split_prices
from ..storage import atomic_csv
from ..utils import atomic_json

NAMES = ("vcp", "cup_handle", "range_break", "ma_reclaim", "failed_break", "gap_hold")
HOLD = 10
SIDE_COST = 0.00125
MIN_DOLLAR_VOLUME = 10_000_000
START = pd.Timestamp("2017-01-01")
PERIODS = ("development", "validation", "holdout")
OHLC = ["Open", "High", "Low", "Close"]


def period(day):
    return PERIODS[0] if day.year < 2022 else PERIODS[1] if day.year < 2024 else PERIODS[2]


def digest(text):
    return sha256(text.encode()).hexdigest()


def latest_input(workflow, filename, cutoff, condition):
    current = run_root(workflow, OUTPUT_DIR.parent)
    legacy = OUTPUT_DIR / "research" / workflow.replace("-", "_")
    folders = {folder.name: folder for parent in (legacy, current) for folder in parent.glob("2*")}
    for folder in sorted(folders.values(), key=lambda p: p.name, reverse=True):
        path = folder / filename
        if path.is_file():
            meta = json.loads(path.read_bytes())
            if condition(meta) and utc_timestamp(meta["as_of"]) <= cutoff:
                return folder, meta
    raise ValueError(f"No eligible {workflow} input")


def frozen_stock(symbol, signature):
    item = Instrument(
        symbol=symbol, name=symbol, market="US", currency="USD", asset_type="stock", category="us_equities"
    )
    raw = CacheStore(ReportConfig(data_mode="cache_only")).load_revision(item, signature, "parquet")
    return repair_split_prices(raw)[0]


@dataclass
class History:
    prices: np.ndarray
    dividends: np.ndarray
    eligible: np.ndarray


def bracket_exit(bar, stop, target, timed_out):
    opening, high, low, close = bar
    if opening <= stop:
        return opening, "gap_stop"
    if opening >= target:
        return opening, "gap_target"
    if low <= stop:
        return stop, "stop"
    if high >= target:
        return target, "target"
    if timed_out:
        return close, "time"
    return None


def eligible_open(opening, trigger, stop, cap):
    return (np.isfinite(opening) and opening > 0 and trigger <= opening <= cap
            and 0.01 * opening <= opening - stop <= 0.08 * opening)


def filled_outcome(history, first, entry, risk, limit):
    """Long cash share, fixed bracket. Adverse ordering on ambiguous daily bars."""
    stop, target = entry - risk, entry + 2 * risk
    dividends = 0.0
    for i in range(first, limit + 1):
        opening, high, low, close = history.prices[i]
        if not np.isfinite((opening, high, low, close)).all() or min(opening, low) <= 0:
            return None
        if i > first:
            dividends += history.dividends[i]
        result = bracket_exit(history.prices[i], stop, target, i == limit)
        if result is None:
            continue
        exit_price, reason = result
        gross = (exit_price + dividends - entry) / entry
        net = gross - SIDE_COST * (1 + exit_price / entry)
        return net, net / (risk / entry), i, reason, gross
    raise AssertionError("No exit in complete window")


def series_inputs(raw, days):
    b = raw.reindex(days)
    prices = b[OHLC].to_numpy(dtype=float)
    valid = np.isfinite(prices).all(axis=1) & (prices > 0).all(axis=1) & b.Volume.gt(0).to_numpy()
    b.loc[~valid] = np.nan
    metrics = MetricSeries(b)

    def metric(name):
        return metrics.series(metric_definition("daily." + name))

    close, high, low = b.Close, b.High, b.Low
    sma20, sma50 = metrics.sma(20), metrics.sma(50)
    atr, vol = metric("atr_14"), metric("volume_ratio_50")
    ceiling, floor = metric("prior_high_20"), metric("prior_low_20")
    dollar_volume = (b.Volume * close).rolling(20).median()
    eligible = dollar_volume.ge(MIN_DOLLAR_VOLUME)
    strength = (close - low) / (high - low).where(high.gt(low))
    signals = {
        "range_break": (close.gt(ceiling) & vol.ge(BREAKOUT_VOLUME_RATIO), ceiling),
        "ma_reclaim": (
            low.le(sma20)
            & close.gt(sma20)
            & close.gt(high.shift())
            & sma20.gt(sma50)
            & sma50.gt(sma50.shift(5)),
            sma20,
        ),
        "failed_break": (low.lt(floor) & close.gt(floor) & strength.ge(0.75), floor),
        "gap_hold": (
            b.Open.ge(close.shift() * 1.04)
            & close.ge(b.Open)
            & strength.ge(0.75)
            & vol.ge(BREAKOUT_VOLUME_RATIO),
            b.Open,
        ),
    }
    return (
        b,
        History(b[OHLC].to_numpy(float), b.Dividends.fillna(0).to_numpy(float), eligible.to_numpy()),
        signals,
        atr,
        vol,
        dollar_volume,
    )


def collect(symbol, raw, days, benchmark, research, start=START, *, dated_signals=None, signal_family=None):
    b, history, signals, atr, vol, dollar_volume = series_inputs(raw, days)
    close = b.Close
    strong = (b["Adj Close"].pct_change(63, fill_method=None) > benchmark["relative"]) & benchmark["trend"]
    possible = history.eligible & (days >= start)
    observations = defaultdict(list)
    floor = b.Low.rolling(5).min() - 0.25 * atr
    for family, (flag, level) in signals.items():
        if signal_family and family != signal_family:
            continue
        hits = np.flatnonzero(possible & flag.to_numpy())
        if not research and not signal_family:
            hits = hits[hits == len(days) - 1]
        for i in hits:
            observations[family].append((i, float(level.iat[i]), float(floor.iat[i])))
    if (research and not signal_family) or signal_family in NAMES[:2]:
        values = b[["High", "Low", "Close", "Volume"]].to_numpy(float)
        last_missing = np.maximum.accumulate(np.where(b.Close.isna(), np.arange(len(b)), -1))
        # Every supported prior setup has at least three final closes at or below its pivot.
        potential = possible & vol.ge(BREAKOUT_VOLUME_RATIO) & close.gt(close.shift().rolling(3).max())
        for i in np.flatnonzero(potential):
            begin = max(last_missing[i] + 1, i - PATTERN_HISTORY + 1)
            if i - begin < 167:
                continue
            for match in breakouts_on_close(values[begin : i + 1], NAMES[:2]):
                if match.volume_confirmed and (signal_family is None or match.kind == signal_family):
                    support = values[begin + match.support_at, 1] - 0.25 * atr.iat[i]
                    observations[match.kind].append((i, match.pivot, support))
    events, live = [], []
    skips = Counter()
    for family, hits in observations.items():
        last = -HOLD
        for i, trigger, stop in sorted(hits, key=lambda hit: (hit[0], -hit[1])):
            if i - last < HOLD:
                continue
            last = i
            skips[family + "_distinct_signals"] += 1
            cap = close.iat[i] + 0.25 * atr.iat[i]
            if not np.isfinite([stop, trigger, cap]).all() or stop <= 0:
                continue
            row = dict(
                symbol=symbol,
                family=family,
                signal_date=str(days[i].date()),
                trigger=trigger,
                stop=stop,
                max_entry=cap,
                close=close.iat[i],
                strong=bool(strong.iat[i]),
                dollar_volume=dollar_volume.iat[i],
                atr=atr.iat[i],
                volume_ratio=vol.iat[i],
            )
            if i == len(days) - 1:
                live.append(row)
            if dated_signals is not None and period(days[i]) == "holdout":
                dated_signals.append(row)
            if not research:
                continue
            if i + HOLD >= len(days) or period(days[i]) != period(days[i + HOLD]):
                skips["incomplete_or_boundary"] += 1
                continue
            opening = history.prices[i + 1, 0]
            risk = opening - stop
            if not eligible_open(opening, trigger, stop, cap):
                skips["open_outside_entry_or_risk_window"] += 1
                continue
            trade = filled_outcome(history, i + 1, opening, risk, i + HOLD)
            if trade is None:
                skips["missing_outcome"] += 1
                continue
            net, r, exit_i, reason, gross = trade
            events.append(
                dict(
                    **row,
                    index=i,
                    entry=opening,
                    fraction_risk=risk / opening,
                    period=period(days[i]),
                    exit_date=str(days[exit_i].date()),
                    exit_reason=reason,
                    net=net,
                    net_r=r,
                    gross=gross,
                )
            )
    return history, events, live, skips


def controls(events, histories):
    symbols = np.array(sorted(histories))
    eligible = np.stack([histories[s].eligible for s in symbols])
    dates = {}
    for e in events:
        i = e["index"]
        if i not in dates:
            dates[i] = symbols[eligible[:, i]]
        choices = dates[i][dates[i] != e["symbol"]]
        if not len(choices):
            continue
        key = digest(e["symbol"] + e["signal_date"])
        symbol = choices[int(key[:12], 16) % len(choices)]
        h = histories[symbol]
        opening = h.prices[i + 1, 0]
        if not np.isfinite(opening) or opening <= 0:
            continue
        trade = filled_outcome(h, i + 1, opening, opening * e["fraction_risk"], i + HOLD)
        if trade:
            e.update(control=symbol, control_net=trade[0], advantage=e["net"] - trade[0])


def summarize(events):
    rows = []
    for family in NAMES:
        for filter_name in ("all", "market_and_rs"):
            for label in PERIODS:
                f = events[(events.family == family) & (events.period == label)]
                if filter_name != "all":
                    f = f[f.strong]
                paired = f.dropna(subset=["advantage"])
                quarters = pd.to_datetime(paired.signal_date).dt.to_period("Q")
                blocks = paired.groupby(quarters).advantage.agg(["sum", "count"]).to_numpy()
                lower = upper = None
                if len(blocks) >= 6:
                    indices = np.random.default_rng(1753).integers(len(blocks), size=(3000, len(blocks)))
                    boot = blocks[indices].sum(axis=1)
                    lower, upper = np.quantile(boot[:, 0] / boot[:, 1], [0.025, 0.975])
                rows.append(
                    dict(
                        family=family,
                        filter=filter_name,
                        period=label,
                        trades=len(f),
                        pairs=len(paired),
                        quarters=len(blocks),
                        tickers=f.symbol.nunique(),
                        win=f.net.gt(0).mean(),
                        net=f.net.mean(),
                        mean_r=f.net_r.mean(),
                        worst_r=f.net_r.min(),
                        mean_control=paired.control_net.mean(),
                        advantage=paired.advantage.mean(),
                        lower=lower,
                        upper=upper,
                        stress_net=(2 * f.net - f.gross).mean(),
                    )
                )
    return pd.DataFrame(rows)


def write_table(folder, name, rows, columns=None):
    frame = rows if isinstance(rows, pd.DataFrame) else pd.DataFrame(rows)
    if frame.empty and columns is not None:
        frame = pd.DataFrame(columns=columns)
    atomic_csv(frame, folder / name, index=False)


def run_long(folder, cutoff, sample_size, reference=None):
    screen, meta = latest_input(
        "screens", "run.json", cutoff, lambda m: m.get("screen", {}).get("name") == "us_base_patterns"
    )
    clock = MarketClock(cutoff, "2014-01-01")
    expected = clock.latest_completed("US")
    if meta["expected_date"] != str(expected.date()):
        raise ValueError(f"Refresh us_base_patterns for {expected.date()} first")
    for name in ("results.csv", "matches.csv"):
        if file_hash(screen / name) != meta["output_sha256"][name]:
            raise ValueError(f"Pattern screen checksum mismatch for {name}")
    rows = pd.read_csv(screen / "results.csv", keep_default_na=False)
    stocks = rows.loc[rows.asset_type.eq("stock")].set_index("symbol")
    sample = (
        reference["sample"]
        if reference
        else sorted(stocks.index, key=lambda s: digest("long-patterns-v1/" + s))[:sample_size]
    )
    days = clock.sessions("US", "2014-01-01", expected)
    spy_rows = rows.loc[rows.symbol.eq("SPY"), "source_sha256"]
    if len(spy_rows) != 1 or not spy_rows.iloc[0]:
        raise ValueError("Missing SPY benchmark in the frozen US screen")
    spy_key = spy_rows.iloc[0]
    spy = frozen_stock("SPY", spy_key).reindex(days)
    if pd.isna(spy.Close.iloc[-1]):
        raise ValueError("Missing SPY benchmark close")
    benchmark = {
        "trend": spy.Close.gt(spy.Close.rolling(200).mean()),
        "relative": spy["Adj Close"].pct_change(63, fill_method=None),
    }
    matches = pd.read_csv(screen / "matches.csv", keep_default_na=False)
    matches = matches[(matches.asset_type == "stock") & (matches.lag_sessions == 0)].copy()
    events, live, histories, unavailable = [], [], {}, {}
    dated_signals = []
    skipped = Counter()
    inputs = {}
    for symbol in sorted(set(sample) | set(matches.symbol)):
        key = stocks.at[symbol, "source_sha256"] if symbol in stocks.index else ""
        if not key:
            unavailable[symbol] = "missing screen price digest"
            continue
        raw = frozen_stock(symbol, key).loc[:expected]
        inputs[symbol] = key
        h, trades, signals, gaps = collect(symbol, raw, days, benchmark, symbol in sample,
                                          dated_signals=dated_signals if symbol in sample else None)
        if symbol in sample:
            histories[symbol] = h
            events.extend(trades)
            live.extend(signals)
            skipped.update(gaps)
        if symbol in matches.symbol.values:
            metrics = MetricSeries(raw.reindex(days))
            matches.loc[matches.symbol == symbol, "atr"] = metrics.series(
                metric_definition("daily.atr_14")
            ).iloc[-1]
            matches.loc[matches.symbol == symbol, "dollar_volume"] = (
                (raw.Volume * raw.Close).tail(20).median()
            )
    controls(events, histories)
    frame = pd.DataFrame(events)
    for key in ("advantage", "control_net"):
        if key not in frame:
            frame[key] = np.nan
    if frame.empty:
        raise ValueError("No historical fills; increase the research sample or check coverage.")
    stats = summarize(frame)
    dev = stats[(stats.period == "development") & (stats.pairs >= 60) & (stats.quarters >= 8)]
    winner = (
        None
        if dev.empty
        else dev.sort_values(["advantage", "family", "filter"], ascending=[False, True, True]).iloc[0]
    )
    selection = {} if winner is None else {"family": winner.family, "filter": winner["filter"]}
    if reference is not None:
        selection = reference["selection"]
    write_table(folder, "events.csv", frame.drop(columns="index"))
    write_table(folder, "evidence.csv", stats)
    write_table(
        folder, "signals.csv", live, ["symbol", "family", "signal_date", "trigger", "stop", "max_entry"]
    )
    write_table(folder, "formations.csv", matches)
    write_table(folder, "pilot_dated_signals.csv", dated_signals,
                ["symbol", "family", "signal_date", "strong", "trigger", "stop", "max_entry", "dollar_volume"])
    evidence = dict(
        as_of=cutoff.isoformat(),
        session=str(expected.date()),
        screen=screen.name,
        stocks=len(stocks),
        requested_sample=sample_size,
        sample=sample,
        source_sha256=inputs,
        benchmark_sha256=spy_key,
        unavailable=unavailable,
        exclusions=dict(skipped),
        selection=selection,
        screen_results=meta["results_by_asset_type"]["stock"],
        historical_start=str(START.date()),
        rule_version=1,
        portfolio_version=2,
        selection_frozen_at=reference.get("selection_frozen_at", reference["as_of"])
        if reference
        else cutoff.isoformat(),
        round_trip_cost_bps=25,
        pattern_version=meta["pattern_version"],
    )
    atomic_json(folder / "run.json", evidence)
    return evidence


def replicate(folder, cutoff, run):
    """Reserve the other tickers for cross-sectional replication with the chosen rule locked."""
    screen = find_run("screens", run["screen"], OUTPUT_DIR.parent)
    stocks = pd.read_csv(screen / "results.csv", keep_default_na=False).query("asset_type == 'stock'")
    cohort = stocks[~stocks.symbol.isin(run["sample"])]
    clock = MarketClock(cutoff, "2021-01-01")
    days = clock.sessions("US", "2021-01-01", run["session"])
    spy = frozen_stock("SPY", run["benchmark_sha256"]).reindex(days)
    benchmark = {
        "trend": spy.Close.gt(spy.Close.rolling(200).mean()),
        "relative": spy["Adj Close"].pct_change(63, fill_method=None),
    }
    events, live, histories, skipped = [], [], {}, Counter()
    dated_signals = []
    missing = []
    for row in cohort.itertuples():
        if not row.source_sha256:
            missing.append(row.symbol)
            continue
        raw = frozen_stock(row.symbol, row.source_sha256).loc[: days[-1]]
        h, trades, signals, gaps = collect(row.symbol, raw, days, benchmark, True, pd.Timestamp("2024-01-01"),
                                          dated_signals=dated_signals)
        events.extend(trades)
        live.extend(signals)
        histories[row.symbol] = h
        skipped.update(gaps)
    controls(events, histories)
    write_table(folder, "replication_dated_signals.csv", dated_signals,
                ["symbol", "family", "signal_date", "strong", "trigger", "stop", "max_entry", "dollar_volume"])
    f = pd.DataFrame(events)
    if not f.empty:
        for col in ("control_net", "advantage"):
            if col not in f:
                f[col] = np.nan
        write_table(folder, "replication_evidence.csv", summarize(f).query("period == 'holdout'"))
        write_table(folder, "replication_events.csv", f.drop(columns="index"))
    pilot = pd.read_csv(folder / "signals.csv")
    columns = [
        "symbol",
        "family",
        "signal_date",
        "trigger",
        "stop",
        "max_entry",
        "close",
        "strong",
        "dollar_volume",
        "atr",
        "volume_ratio",
    ]
    write_table(folder, "signals.csv", pd.concat([pilot, pd.DataFrame(live)], ignore_index=True), columns)
    atomic_json(
        folder / "replication.json",
        dict(
            tickers=len(cohort),
            priced=len(histories),
            missing=missing,
            exclusions=dict(skipped),
            selected=run["selection"],
            start="2024-01-01",
            market_close=float(spy.Close.iloc[-1]),
            market_sma200=float(spy.Close.rolling(200).mean().iloc[-1]),
            source_screen_sha256=file_hash(screen / "results.csv"),
        ),
    )


def publish_long_research(cutoff, reference_run=None):
    from pathlib import Path
    from tempfile import TemporaryDirectory
    from uuid import uuid4

    from .long_actions import build_actions, portfolio
    from .long_peers import peer_queue

    parent = run_root("long-patterns", OUTPUT_DIR.parent)
    parent.mkdir(parents=True, exist_ok=True)
    reference = None
    if reference_run is not None:
        manifest = json.loads((reference_run / "checksums.json").read_bytes())
        if file_hash(reference_run / "run.json") != manifest.get("run.json"):
            raise ValueError("Reference research checksum mismatch")
        reference = json.loads((reference_run / "run.json").read_bytes())
        if (
            utc_timestamp(reference["as_of"]) > cutoff
            or reference.get("rule_version") != 1
            or len(reference["sample"]) != 512
        ):
            raise ValueError("Reference research date, rules or cohort is incompatible")
    with TemporaryDirectory(dir=parent, prefix=".long-") as tmp:
        stage = Path(tmp) / "result"
        stage.mkdir()
        run = run_long(stage, cutoff, 512, reference)
        replicate(stage, cutoff, run)
        peer_queue(stage, cutoff, run)
        build_actions(stage, cutoff, run)
        portfolio(stage, cutoff, run, "pilot")
        portfolio(stage, cutoff, run, "replication")
        atomic_json(stage / "checksums.json", {p.name: file_hash(p) for p in sorted(stage.iterdir())})
        result = parent / f"{cutoff:%Y%m%dT%H%M%SZ}_{uuid4().hex[:8]}"
        stage.rename(result)
    return result
