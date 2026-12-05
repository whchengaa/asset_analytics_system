"""Rolling SPY/QQQ entry cohorts with monthly rebalancing and lagged Treasury bill accrual."""

from functools import lru_cache
import json
from pathlib import Path
import tomllib

from filelock import FileLock
import numpy as np
import pandas as pd

from ..assets import sha256
from ..cache import CacheStore
from ..calendars import MarketClock
from ..config import ReportConfig
from ..feature_cache import stable_hash
from ..instruments import Instrument
from ..paths import CONFIG_DIR, PROJECT_DIR, project_output, run_root
from ..prices import price_frame, repair_split_prices
from ..utils import atomic_json, package_versions


def cash_accrual(sessions, rates):
    """Compound DTB3 bank-discount quotes, lagged one calendar day, on an actual/360 basis."""
    quoted = rates.sort_index().dropna()
    lagged = (
        quoted.reindex(
            sessions - pd.Timedelta(days=1), method="ffill", tolerance=pd.Timedelta(days=7)
        ).to_numpy()[:-1]
        / 100
    )
    intervals = (sessions[1:] - sessions[:-1]).days.to_numpy()
    returns = lagged / (1 - lagged * 91 / 360) * intervals / 360
    if not np.isfinite(returns).all():
        raise ValueError("Missing Treasury bill quotes for an accrual interval")
    return np.r_[1.0, np.cumprod(1 + returns)]


def monthly_mix(assets, weights, month_starts):
    """Let weights drift between rebalances at the first session close of each month."""
    if min(weights) < -1e-12 or not np.isclose(sum(weights), 1.0):
        raise ValueError("The allocation weights must be nonnegative and sum to one")
    index = np.ones(len(assets))
    for start, end in zip(np.r_[0, month_starts], np.r_[month_starts, len(assets) - 1]):
        index[start : end + 1] = index[start] * ((assets[start : end + 1] / assets[start]) @ weights)
    return index


def stats(path, dates):
    dd = path / np.maximum.accumulate(path) - 1
    low = dd.argmin()
    high = np.argmax(path[: low + 1])
    years = (dates[-1] - dates[0]).days / 365.2425
    regained = np.flatnonzero(path[low + 1 :] >= path[high])
    return dict(
        end=float(path[-1] / path[0]),
        cagr=float((path[-1] / path[0]) ** (1 / years) - 1),
        dd=float(dd[low]),
        peak=str(dates[high].date()),
        trough=str(dates[low].date()),
        recovery=str(dates[low + 1 + regained[0]].date()) if len(regained) else None,
    )


def calculations(sessions, close, adjusted, rates):
    cash_index = cash_accrual(sessions, rates)
    spy = adjusted["SPY"].to_numpy()
    qqq = adjusted["QQQ"].to_numpy()
    prior_dip = (1 - close["SPY"] / close["SPY"].cummax()).shift(1).loc[sessions].to_numpy()
    periods = sessions.to_period("M")
    months = np.flatnonzero(np.r_[False, periods[1:] != periods[:-1]])
    # March 1999 is partial, so the cohort study starts with April.
    rules = ["Now", "Monthly", "Dips", "Dips without deadline"]
    signal_positions = [np.flatnonzero(prior_dip >= threshold - 1e-12) for threshold in (0.1, 0.2, 0.3)]

    @lru_cache(None)
    def mixture(spy_weight, qqq_weight, zero_yield=False):
        cash = np.ones(len(sessions)) if zero_yield else cash_index
        assets = np.stack([spy, qqq, cash], axis=1)
        weights = np.array([spy_weight, qqq_weight, 1 - spy_weight - qqq_weight])
        return assets, weights, monthly_mix(assets, weights, months)

    def buys(k, rule):
        start = months[k]
        if rule == "Now":
            return [start]
        if rule == "Monthly":
            return list(months[k : k + 12])
        events = []
        for signals in signal_positions:
            n = np.searchsorted(signals, start)
            event = signals[n] if n < len(signals) else len(sessions)
            if rule == "Dips":
                event = min(event, months[k + 12])
            events.append(event)
        return events

    def account(a, b, events, sw, qw):
        assets, weights, core = mixture(sw, qw)
        dates = np.arange(a, b + 1)
        result = np.zeros(len(dates))
        # Each lot starts as the same dollar amount. Its accrued interest follows
        # it into the portfolio. All lots rebalance on the same monthly schedule.
        for trade in events:
            path = cash_index[a : b + 1] / cash_index[a]
            if trade <= b:
                assert trade >= a
                next_month = months.searchsorted(trade, side="right")
                turn = min(b, months[next_month]) if next_month < len(months) else b
                i, j = trade - a, turn - a
                path[i : j + 1] = (cash_index[trade] / cash_index[a]) * (
                    (assets[trade : turn + 1] / assets[trade]) @ weights
                )
                path[j:] = path[j] * core[turn : b + 1] / core[turn]
            result += path / len(events)
        assert abs(result[0] - 1) < 1e-10
        return result

    full, crisis = {}, {}
    blocks = {
        "Dot-com": ["1999-03-10", "2002-12-31"],
        "Financial crisis": ["2007-01-01", "2009-12-31"],
        "COVID": ["2020-01-01", "2020-12-31"],
        "2022 selloff": ["2021-10-01", "2022-12-31"],
    }
    allocations = {
        "SPY": (1, 0),
        "QQQ": (0, 1),
        **{str(x): (0.8 * x / 100, 0.2 * x / 100) for x in (20, 25, 30, 35, 40, 50, 100)},
    }
    for name, (sw, qw) in allocations.items():
        index = mixture(sw, qw)[2]
        full[name] = stats(index, sessions)
        full[name]["zero_cash_dd"] = stats(mixture(sw, qw, True)[2], sessions)["dd"]
        for crisis_name, (begin, end) in blocks.items():
            mask = (sessions >= begin) & (sessions <= end)
            if mask.sum() > 1:
                crisis.setdefault(crisis_name, {})[name] = stats(index[mask], sessions[mask])
    rolling = []
    for horizon in [1, 10]:
        for k in range(len(months) - 12 * horizon):
            a, b = months[k], months[k + 12 * horizon]
            for equity in (25, 30, 100):
                sw, qw = 0.8 * equity / 100, 0.2 * equity / 100
                for rule in rules:
                    events = buys(k, rule)
                    path = account(a, b, events, sw, qw)
                    if rule == "Now":
                        benchmark = mixture(sw, qw)[2][a : b + 1]
                        assert np.allclose(path, benchmark / benchmark[0], rtol=1e-11)
                    rolling.append(
                        dict(
                            start=str(sessions[a].date()),
                            years=horizon,
                            equity=equity,
                            rule=rule,
                            dd=float((path / np.maximum.accumulate(path) - 1).min()),
                            end=float(path[-1]),
                            filled=int(sum(t <= b for t in events)),
                        )
                    )
    rows = pd.DataFrame(rolling)
    summary = []
    for (horizon, equity), group in rows.groupby(["years", "equity"]):
        paired = group.pivot(index="start", columns="rule", values="end")
        for rule in rules:
            test = group[group.rule == rule]
            delta = paired["Now"] - paired[rule]
            summary.append(
                dict(
                    years=int(horizon),
                    equity=int(equity),
                    rule=rule,
                    starts=len(test),
                    first=test.start.min(),
                    last=test.start.max(),
                    median_end=float(test.end.median() * 10000),
                    worst_dd=float(test.dd.min()),
                    median_dd=float(test.dd.median()),
                    breaches=int((test.dd < -0.2 - 1e-12).sum()),
                    now_wins=int((delta > 1e-10).sum()),
                    ties=int((abs(delta) <= 1e-10).sum()),
                    all_filled=int(
                        (test.filled == (12 if rule == "Monthly" else 1 if rule == "Now" else 3)).sum()
                    ),
                    none_filled=int((test.filled == 0).sum()),
                )
            )
    quotes = {
        s: {
            "last": float(raw.iloc[-1]),
            "high": float(raw.max()),
            "high_date": str(raw.idxmax().date()),
            "off_high": float(raw.iloc[-1] / raw.max() - 1),
        }
        for s, raw in close.items()
    }
    # Illustrate entries from the first trading day of two crisis months through their market lows.
    starts = [("2000-03-01", "2002-10-09"), ("2007-10-01", "2009-03-09")]
    examples = []
    for begin, last in starts:
        if pd.Timestamp(begin) not in sessions or pd.Timestamp(last) not in sessions:
            continue
        a, b = sessions.get_loc(begin), sessions.get_loc(last)
        k = int(np.flatnonzero(months == a)[0])
        for rule in rules[:3]:
            for equity in (25, 30, 100):
                path = account(a, b, buys(k, rule), 0.8 * equity / 100, 0.2 * equity / 100)
                examples.append(
                    dict(
                        start=begin,
                        end_date=last,
                        rule=rule,
                        equity=equity,
                        **stats(path, sessions[a : b + 1]),
                    )
                )
    return dict(
        start=str(sessions[0].date()),
        end=str(sessions[-1].date()),
        sessions=len(sessions),
        quotes=quotes,
        full=full,
        crisis=crisis,
        rolling=summary,
        examples=examples,
    ), rolling


def run_cohorts(config=None):
    config = project_output(config or CONFIG_DIR / "cohorts/spy_qqq_entry.toml")
    with config.open("rb") as file:
        spec = tomllib.load(file)
    start, end = spec["start"], spec["end"]
    sessions = MarketClock(spec["as_of"], start).sessions("US", start, end)
    if len(sessions.to_period("M").unique()) < 14:
        raise ValueError("Entry cohorts require at least 14 observed months")
    rates_file = project_output(PROJECT_DIR / spec["rates"])
    pins = spec["revisions"]
    if sha256(rates_file) != pins["DTB3"]:
        raise ValueError("Treasury bill input failed its pinned checksum")
    rates = pd.read_csv(rates_file, index_col=0, parse_dates=True)["DTB3"]
    cache = CacheStore(ReportConfig(data_mode="cache_only"))
    close, adjusted = {}, {}
    for ticker in ("SPY", "QQQ"):
        item = Instrument(ticker, ticker, "US", "USD", "etf")
        raw = cache.load_revision(item, pins[ticker], "parquet")
        frame, _ = repair_split_prices(raw)
        frame = frame.loc[:end]
        if not frame.loc[start:].index.equals(sessions):
            raise ValueError(f"Incomplete {ticker} coverage")
        close[ticker] = frame.Close
        adjusted[ticker] = price_frame(frame, "adjusted").Close.loc[sessions]
    result, cohorts = calculations(sessions, close, adjusted, rates)
    result["revisions"] = pins
    key = {
        "start": start,
        "end": end,
        "as_of": spec["as_of"],
        "revisions": pins,
        "code": sha256(Path(__file__)),
        "versions": package_versions(),
    }
    folder = run_root("backtests") / ("spy-qqq-entry-" + stable_hash(key)[:14])
    folder.mkdir(parents=True, exist_ok=True)
    with FileLock(str(folder / ".run.lock")):
        atomic_json(folder / "cohorts.json", cohorts, compact=True)
        atomic_json(folder / "results.json", result)
        atomic_json(
            folder / "manifest.json",
            {
                **key,
                "method": "monthly close rebalance, actual/360 lagged DTB3",
                "session_count": len(sessions),
                "cohort_count": len(cohorts),
                "artifacts": {name: sha256(folder / name) for name in ("results.json", "cohorts.json")},
            },
        )
    return folder
