"""Translate frozen evidence into paper alerts and a capital-constrained historical illustration."""

import json
from math import ceil, floor

import numpy as np
import pandas as pd

from ..backtesting.ledger import CashLedger
from ..calendars import MarketClock
from ..utils import atomic_json
from .long_patterns import HOLD, MIN_DOLLAR_VOLUME, OHLC, SIDE_COST, bracket_exit, eligible_open, frozen_stock, write_table


def execution_window(trigger, stop, chase):
    # Shares above one dollar in this stock workflow; round bounds inward for the example quotes.
    lower = ceil(100 * max(trigger, stop / 0.99) - 1e-8) / 100
    upper = floor(100 * min(chase, stop / 0.92) + 1e-8) / 100
    return lower, upper


def build_actions(folder, cutoff, run):
    chosen = run["selection"]
    pilot = pd.read_csv(folder / "evidence.csv")
    rep_file = folder / "replication_evidence.csv"
    rep = pd.read_csv(rep_file) if rep_file.is_file() else pilot.iloc[:0]

    def selected(frame):
        return frame[(frame.family == chosen.get("family")) & (frame["filter"] == chosen.get("filter"))]

    evaluation = pd.concat(
        [selected(pilot).query("period != 'development'"), selected(rep)], ignore_index=True
    )
    # A forward trial can advance only after the previously selected rule survives each check.
    passed = (
        len(evaluation) == 3
        and (
            evaluation.pairs.ge(30)
            & evaluation.net.gt(0)
            & evaluation.advantage.gt(0)
            & evaluation.stress_net.gt(0)
        ).all()
        and evaluation.iloc[1:].lower.gt(0).all()
    )
    dates = (
        pd.read_csv(folder / "upcoming_earnings.csv", dtype=str, keep_default_na=False)
        .set_index("symbol")
        .next_provider_date
    )
    clock = MarketClock(cutoff, run["session"])
    schedule = clock.sessions("US", run["session"], pd.Timestamp(run["session"]) + pd.Timedelta(days=45))
    next_open = str(schedule[1].date())
    exit_day = str(schedule[HOLD].date())
    expiry = str(schedule[5].date())
    alerts = []
    formations = pd.read_csv(folder / "formations.csv", keep_default_na=False)
    for key in ("atr", "dollar_volume"):
        formations[key] = pd.to_numeric(formations.get(key, np.nan), errors="coerce")
    for row in formations.itertuples():
        stop = row.floor - 0.25 * row.atr
        event = dates.get(row.symbol)
        if not np.isfinite([row.atr, row.dollar_volume, stop]).all():
            action = "data incomplete, review required"
        elif row.stage == "breakout" and str(row.volume_confirmed).lower() != "true":
            action = "skip weak-volume breakout and wait for a fresh setup"
        elif row.dollar_volume < MIN_DOLLAR_VOLUME:
            action = "below liquidity floor"
        elif (row.pivot - stop) / row.pivot > 0.08:
            action = "structural stop exceeds 8% at pivot"
        elif pd.isna(event) or event <= exit_day:
            action = "check earnings exposure before considering entry"
        elif row.stage == "breakout":
            action = "confirmed chart for paper observation"
        else:
            action = "alert on close above pivot with volume >=1.40x prior 50-day mean"
        alerts.append(
            dict(
                symbol=row.symbol,
                family=row.kind,
                stage=row.stage,
                action=action,
                trigger=row.pivot,
                close=row.close,
                stop=stop,
                expiry=next_open if row.stage == "breakout" else expiry,
                next_earnings=event,
                max_entry=row.close + 0.25 * row.atr if row.stage == "breakout" else None,
                price_basis="formation levels; refresh on confirmation",
            )
        )
    for row in pd.read_csv(folder / "signals.csv").itertuples():
        if row.family != chosen.get("family") or (chosen.get("filter") == "market_and_rs" and not row.strong):
            continue
        low, high = execution_window(row.trigger, row.stop, row.max_entry)
        event = dates.get(row.symbol)
        if low > high:
            action = "skip; empty entry window"
        elif pd.isna(event):
            action = "watch; next earnings unverified"
        elif event <= exit_day:
            action = "skip; earnings in holding window"
        else:
            action = "forward paper trial" if passed else "paper observation; historical edge unconfirmed"
        alerts.append(
            dict(
                symbol=row.symbol,
                family=row.family,
                stage="confirmed",
                action=action,
                trigger=low,
                max_entry=high,
                stop=row.stop,
                close=row.close,
                expiry=next_open,
                next_earnings=event,
                price_basis="next open only",
            )
        )
    write_table(
        folder,
        "action_watchlist.csv",
        alerts,
        ["symbol", "family", "stage", "action", "trigger", "stop", "expiry"],
    )
    atomic_json(
        folder / "decision.json",
        dict(
            selected=chosen,
            historical_gate_passed=bool(passed),
            decision="forward paper trial" if passed else "no new funded trade",
            selected_matches=sum(r["price_basis"] == "next open only" for r in alerts),
            next_session=next_open,
            max_holding_exit=exit_day,
            formation_expiry=expiry,
            equity_risk_fraction=0.0025,
            max_single_position=0.10,
            aggregate_risk_cap=0.0075,
        ),
    )


def replay_brackets(signals, days, quotes, schedule):
    """One decision per close, one attempt at the following open, and daily cash valuations."""
    ordered = signals.sort_values(["signal_date", "dollar_volume", "symbol"], ascending=[True, False, True])
    by_day = {day: list(rows.itertuples()) for day, rows in ordered.groupby("signal_date")}
    ledger = CashLedger(100_000)
    equity = ledger.cash
    daily, holdings, attempts = [], [], []
    uncertain = set()
    def close_position(symbol, position, price, reason, stamp, phase):
        order = {"symbol": symbol, "side": "sell", "reason": reason,
                 "signal_date": position.entry["signal_date"], "had_missing_bar": symbol in uncertain}
        ledger.transact(order, session, stamp, units=position.units, price=price, effective=price,
                        rate=1., multiplier=1., fee_rate=SIDE_COST, currency="USD", phase=phase)
        uncertain.discard(symbol)

    for i, session in enumerate(days):
        opening_at, closing_at = schedule.at[session, "open"], schedule.at[session, "close"]
        prior = str(days[i - 1].date()) if i else None
        entered = 0
        for symbol, position in ledger.positions.items():
            dividend = quotes[symbol][i, 4]
            if np.isfinite(dividend) and dividend:
                ledger.credit(position, position.units * dividend)
        for symbol, position in list(ledger.positions.items()):
            opening = quotes[symbol][i, 0]
            if np.isfinite(opening) and opening > 0:
                if opening <= position.entry["stop"]:
                    close_position(symbol, position, opening, "gap_stop", opening_at, "open")
                elif opening >= position.entry["target"]:
                    close_position(symbol, position, opening, "gap_target", opening_at, "open")
        for row in by_day.get(prior, []):
            symbol = row.symbol
            opening = quotes[symbol][i, 0]
            order = {"symbol": symbol, "side": "buy", "signal_date": prior, "submitted_at": schedule.at[days[i-1], "close"],
                     "session": session}
            if not eligible_open(opening, row.trigger, row.stop, row.max_entry):
                order["status"] = "opening_price_unavailable_or_outside_window"
            elif symbol in ledger.positions or len(ledger.positions) >= 3:
                order["status"] = "position_limit"
            else:
                unit_risk = opening - row.stop + SIDE_COST * (opening + row.stop)
                used = sum(pos.entry["initial_risk"] for pos in ledger.positions.values())
                budget = min(0.0025 * equity, max(0, 0.0075 * equity - used))
                quantity = min(budget / unit_risk, 0.10 * equity / opening,
                               ledger.cash / (opening * (1 + SIDE_COST)))
                if quantity <= 0:
                    order["status"] = "cash_or_risk_limit"
                else:
                    order.update(status="filled", stop=row.stop, target=opening + 2 * (opening - row.stop),
                                 expiry_index=i + HOLD - 1, initial_risk=quantity * unit_risk)
                    ledger.transact(order, session, opening_at, units=quantity, price=opening, effective=opening,
                                    rate=1., multiplier=1., fee_rate=SIDE_COST, currency="USD")
                    entered += 1
            attempts.append(order)
        stale = 0
        for symbol, position in list(ledger.positions.items()):
            values = quotes[symbol][i, :4]
            entry = position.entry
            if not np.isfinite(values).all() or min(values) <= 0:
                # The prior mark is retained; a stop/target inside an unobserved bar is unknowable.
                uncertain.add(symbol)
                stale += 1
                continue
            result = bracket_exit(values, entry["stop"], entry["target"], i >= entry["expiry_index"])
            if result is None:
                ledger.marks[symbol] = session, values[3]
            else:
                price, reason = result
                # Intraday sequence/time is not identified by OHLC. Book the observation at close.
                phase = "close" if reason == "time" else "intraday_bracket"
                close_position(symbol, position, price, reason, closing_at, phase)
        equity = ledger.cash
        for symbol, position in ledger.positions.items():
            mark_day, mark, value = ledger.marked_value(symbol, position, 1.)
            equity += value
            holdings.append(dict(session=session, symbol=symbol, units=position.units, mark=mark,
                                 mark_session=mark_day, market_value=value, had_missing_bar=symbol in uncertain))
        daily.append(dict(session=session, equity=equity, positions=len(ledger.positions), cash=ledger.cash,
                          entries=entered, stale_positions=stale, uncertain_positions=len(uncertain)))
    return daily, ledger.fills, holdings, attempts


def portfolio(folder, cutoff, run, label):
    from ..paths import find_run

    signals = pd.read_csv(folder / f"{label}_dated_signals.csv", dtype={"symbol": str}, keep_default_na=False)
    chosen = run["selection"]
    signals = signals.loc[signals.family.eq(chosen.get("family"))]
    if chosen.get("filter") == "market_and_rs":
        signals = signals.loc[signals.strong.eq(True)]
    clock = MarketClock(cutoff, "2023-12-01")
    days = clock.sessions("US", "2024-01-01", run["session"])
    stocks = pd.read_csv(find_run("screens", run["screen"]) / "results.csv",
                         dtype={"symbol": str}, keep_default_na=False).set_index("symbol")
    quotes = {symbol: frozen_stock(symbol, stocks.at[symbol, "source_sha256"]).reindex(days)[
                  [*OHLC, "Dividends"]].to_numpy(float) for symbol in signals.symbol.unique()}
    daily, fills, holdings, attempts = replay_brackets(signals, days, quotes, clock.schedule("US").loc[days])
    write_table(folder, f"{label}_portfolio.csv", daily)
    write_table(folder, f"{label}_fills.csv", fills, ["session", "symbol", "side", "cash_flow"])
    write_table(folder, f"{label}_holdings.csv", holdings, ["session", "symbol", "units", "market_value"])
    write_table(folder, f"{label}_entry_attempts.csv", attempts, ["session", "symbol", "status"])


def replay_archived(reference_id, cohort):
    """Rebuild an archived cohort's selected signals from its pinned price objects."""
    from pathlib import Path
    from tempfile import TemporaryDirectory

    from filelock import FileLock

    from ..assets import sha256
    from ..feature_cache import stable_hash
    from ..paths import find_run, run_root
    from .long_patterns import START, collect

    archive = find_run("long-patterns", reference_id)
    hashes = json.loads((archive / "checksums.json").read_bytes())
    if sha256(archive / "run.json") != hashes["run.json"]:
        raise ValueError("Archived research manifest checksum mismatch")
    run = json.loads((archive / "run.json").read_bytes())
    screen = find_run("screens", run["screen"])
    screen_meta = json.loads((screen / "run.json").read_bytes())
    if sha256(screen / "results.csv") != screen_meta["output_sha256"]["results.csv"]:
        raise ValueError("Archived screen results checksum mismatch")
    stocks = pd.read_csv(screen / "results.csv", keep_default_na=False).query("asset_type == 'stock'")
    pins = {row.symbol:row.source_sha256 for row in stocks.itertuples()
            if (row.symbol in run["sample"]) == (cohort == "pilot")}
    if cohort == "pilot":
        for symbol in run["sample"]:
            if run["source_sha256"].get(symbol, "") != pins.get(symbol, ""):
                raise ValueError(f"Pilot price revision changed for {symbol}")
    cutoff = pd.Timestamp(run["as_of"])
    begin = "2014-01-01" if cohort == "pilot" else "2021-01-01"
    clock = MarketClock(cutoff, begin)
    days = clock.sessions("US", begin, run["session"])
    spy = frozen_stock("SPY", run["benchmark_sha256"]).reindex(days)
    market = {"trend": spy.Close.gt(spy.Close.rolling(200).mean()),
              "relative": spy["Adj Close"].pct_change(63, fill_method=None)}
    code = {p.name: sha256(p) for p in (Path(__file__), Path(__file__).with_name("long_patterns.py"),
            Path(__file__).parents[1] / "backtesting/ledger.py", Path(__file__).parents[1] / "metrics.py",
            Path(__file__).parents[1] / "prices.py")}
    key = {"parent": reference_id, "cohort": cohort, "selection": run["selection"], "source_sha256": pins,
           "parent_digest": hashes["run.json"], "screen_digest": screen_meta["output_sha256"]["results.csv"],
           "portfolio_version": 2, "code": code}
    target = run_root("long-patterns") / f"{reference_id}-{cohort}-replay-{stable_hash(key)[:12]}"
    target.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(str(target) + ".lock"):
        if target.exists():
            receipts = json.loads((target / "checksums.json").read_bytes())
            if any(sha256(target/name) != digest for name,digest in receipts.items()):
                raise ValueError("Saved portfolio replay checksum mismatch")
            return target
        with TemporaryDirectory(dir=target.parent) as temp:
            stage = Path(temp) / "run"
            stage.mkdir()
            signals = []
            for ticker, digest in sorted(pins.items()):
                if digest:
                    raw = frozen_stock(ticker, digest)
                    collect(ticker, raw, days, market, False, START if cohort == "pilot" else pd.Timestamp("2024-01-01"),
                            dated_signals=signals, signal_family=run["selection"]["family"])
            write_table(stage, f"{cohort}_dated_signals.csv", signals,
                        ["symbol", "family", "signal_date", "strong", "trigger", "stop", "max_entry", "dollar_volume"])
            portfolio(stage, cutoff, run, cohort)
            old_name = f"{cohort}_portfolio.csv"
            if sha256(archive / old_name) != hashes[old_name]:
                raise ValueError("Historical portfolio checksum mismatch")
            before = pd.read_csv(archive / old_name)
            after = pd.read_csv(stage / old_name)
            merged = before.merge(after, on="session", suffixes=("_prior", "_causal"), validate="one_to_one")
            merged["equity_change"] = merged.equity_causal - merged.equity_prior
            merged["entries_change"] = merged.entries_causal - merged.entries_prior
            write_table(stage, "methodology_comparison.csv", merged)
            atomic_json(stage / "manifest.json", {**key, "as_of": run["as_of"], "historical_session": run["session"],
                        "prior_ending_nav": before.equity.iat[-1], "ending_nav": after.equity.iat[-1],
                        "prior_entries": int(before.entries.sum()), "entries": int(after.entries.sum())})
            atomic_json(stage / "checksums.json", {p.name:sha256(p) for p in stage.iterdir()})
            stage.rename(target)
    return target
