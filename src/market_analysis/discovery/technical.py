"""Shared price metrics, confirmed structure and price-led setup observations."""
from dataclasses import asdict
import json
import math
import os
from pathlib import Path
import tempfile

import numpy as np
import pandas as pd

from ..levels import LevelSettings, scan_levels
from ..metrics import METRIC_VERSION, MetricSeries, metric_definition
from ..prices import covered_price_bars, repair_split_prices
from .inputs import date, decode_price, fingerprint
from .settings import HORIZONS, RULE_VERSION, TRADE_ASSETS

FEATURE_VERSION = 1
SETUP_SOURCES = {
    "continuation_breakout": "Trade Like a Stock Market Wizard",
    "constructive_pullback": "AhJu trading course",
    "contracting_base": "Trade Like a Stock Market Wizard",
    "support_reclaim": "AhJu trading course",
    "spring_test": "Wyckoff accumulation phases",
    "strength_retest": "Wyckoff accumulation phases",
    "divergent_leader": "Peer-relative price and volume",
    "potential_follower": "Local leadership hypothesis",
}


def finite(value):
    return float(value) if value is not None and math.isfinite(value) else None


def metric(series, timeframe, name):
    return series.series(metric_definition(f"{timeframe}.{name}"))


def technical_frame(settings, item, raw, clock, expected, timeframe):
    raw = raw.loc[:expected]
    if raw.empty:
        return raw, pd.DatetimeIndex([])
    raw, _ = repair_split_prices(raw)
    return covered_price_bars(raw, item, clock, "adjusted", timeframe)


def structure(settings, bars, timeframe, decision_at):
    series = MetricSeries(bars)
    lookbacks = settings["breakout_windows"]
    atr = finite(metric(series, timeframe, f"atr_{settings['atr_window']}").iloc[-1])
    high = {str(n): finite(metric(series, timeframe, f"prior_high_{n}").iloc[-1]) for n in lookbacks}
    low = {str(n): finite(metric(series, timeframe, f"prior_low_{n}").iloc[-1]) for n in lookbacks}
    close = float(series.close.iloc[-1])
    previous = float(series.close.iloc[-2]) if len(bars) > 1 else None
    base = lookbacks[0]
    levels = []
    if atr and len(bars) >= lookbacks[0]:
        level_settings = LevelSettings(sma_windows=(), atr_window=settings["atr_window"],
                                       lookback_sessions=lookbacks[-1] * 2, min_move_fraction=0.03)
        found, _, _ = scan_levels(bars, level_settings)
        levels = [asdict(level) for level in found if level.price is not None]
    swings = {}
    for side in ("support", "resistance"):
        swings[side] = sorted((level for level in levels if level["side"] == side),
                              key=lambda level: level["swing_date"])[-2:]
    higher_lows = len(swings["support"]) == 2 and swings["support"][1]["price"] > swings["support"][0]["price"]
    higher_highs = len(swings["resistance"]) == 2 and swings["resistance"][1]["price"] > swings["resistance"][0]["price"]
    lower_lows = len(swings["support"]) == 2 and swings["support"][1]["price"] < swings["support"][0]["price"]
    lower_highs = len(swings["resistance"]) == 2 and swings["resistance"][1]["price"] < swings["resistance"][0]["price"]
    supports = [level["price"] for level in levels if level["side"] == "support" and level["status"] == "intact"
                and level["price"] < close]
    resistances = [level["price"] for level in levels if level["side"] == "resistance" and level["price"] > close]
    support = max(supports, default=low[str(base)])
    resistance = min(resistances, default=None)
    prior_resistance = [level["price"] for level in levels if level["side"] == "resistance"
                        and level["confirmed_date"] < date(bars.index[-1])]
    prior_support = [level["price"] for level in levels if level["side"] == "support"
                     and level["confirmed_date"] < date(bars.index[-1])]
    break_level = max((value for value in [*high.values(), *prior_resistance]
                       if value is not None and previous is not None and previous <= value < close), default=None)
    broken = max((value for value in low.values() if value is not None and close < value), default=None)
    reclaimed = max((value for value in [*low.values(), *prior_support] if value is not None and
                     previous is not None and previous <= value < close and previous < close), default=None)
    recent = bars.tail(5)
    daily_range = finite(metric(series, timeframe, f"range_ratio_{settings['contraction_window']}").iloc[-1])
    quiet = finite(metric(series, timeframe, f"quiet_volume_{settings['contraction_window']}").iloc[-1])
    setups = []

    def emit(family, trigger, invalidation, confirmed, reason):
        if trigger is not None and invalidation is not None and trigger > invalidation > 0:
            setups.append({"setup": family, "state": "confirmed" if confirmed else "watch",
                           "reason": reason, "trigger_adjusted": trigger, "invalidation_adjusted": invalidation,
                           "event_date": date(bars["Source Date"].iloc[-1]), "period": date(bars.index[-1]),
                           "confirmed_at": decision_at if confirmed else None, "available_at": decision_at,
                           "interpretation_source": SETUP_SOURCES[family]})

    if break_level is not None:
        emit("continuation_breakout", max(float(bars["High"].iloc[-1]), close), support, True,
             "Close crossed a prior range high or confirmed resistance")
    if atr and support and higher_lows and higher_highs and recent["Low"].min() <= support + settings["pullback_atr"] * atr:
        reversal = previous is not None and close > previous and close > float(bars["High"].iloc[-2])
        emit("constructive_pullback", float(recent["High"].max()), support, reversal,
             "Rising confirmed swings and a retracement toward support")
    if daily_range is not None and quiet is not None and daily_range <= settings["range_contraction"] and quiet <= settings["volume_contraction"]:
        emit("contracting_base", high[str(base)], max(float(recent["Low"].min()), support or 0), False,
             "Recent average range and volume contracted versus the preceding window")
    if reclaimed is not None:
        low_recent = float(recent["Low"].min())
        emit("support_reclaim", max(float(bars["High"].iloc[-1]), close), low_recent, True,
             "Close reclaimed prior support after a decline below it")
    if atr and len(bars) >= base + 5:
        range_slice = bars.iloc[-base-4:-4]
        floor, ceiling = float(range_slice["Low"].min()), float(range_slice["High"].max())
        transition, test = bars.iloc[-4:-1], bars.iloc[-1]
        spring = transition["Low"].min() < floor and transition["Close"].iloc[-1] > floor
        if spring and floor <= test["Low"] <= floor + atr and test["Close"] > transition["Close"].iloc[-1]:
            emit("spring_test", max(float(test["High"]), close), float(transition["Low"].min()), True,
                 "Failed range breakdown followed by a higher test and stronger close; chart review required")
        breakout = transition["Close"].gt(ceiling).any()
        if breakout and ceiling - atr * .25 <= test["Low"] <= ceiling + atr and test["Close"] > ceiling:
            emit("strength_retest", max(float(test["High"]), close), float(test["Low"]), True,
                 "Departure above a range followed by a retest and close above the range; chart review required")

    return {"close_adjusted": close, "atr_adjusted": atr, "prior_highs": high, "prior_lows": low,
            "support_adjusted": support, "overhead_adjusted": resistance, "breakout": break_level is not None,
            "breakdown": broken is not None, "reclaim": reclaimed is not None,
            "higher_highs": higher_highs, "higher_lows": higher_lows, "lower_highs": lower_highs, "lower_lows": lower_lows,
            "swings": swings, "support_distance_atr": (close - support) / atr if support and atr else None,
            "overhead_distance_atr": (resistance - close) / atr if resistance and atr else None,
            "range_ratio": daily_range, "quiet_volume_ratio": quiet, "setups": setups,
            "latest_high_adjusted": float(bars["High"].iloc[-1])}


def price_features(settings, item, record, clock, market_schedule, expected, expected_week):
    names = settings["crypto_windows"] if item.market == "CRYPTO" else settings["stock_windows"]
    session_index = market_schedule.index
    empty = np.full(len(session_index), np.nan)
    row = {"symbol": item.symbol, "status": "missing", "expected_date": date(expected),
           "expected_week": date(expected_week), "history_gaps": 0, "usable_bars": 0, "returns": {},
           "return_windows": names}
    raw = decode_price(settings, item, record)
    raw = raw.loc[session_index[0]:expected]
    if raw.empty:
        row["reason"] = "No completed sessions in the analytical window"
        return row, empty, empty
    raw, split_repairs = repair_split_prices(raw)
    daily, gaps = covered_price_bars(raw, item, clock, "adjusted", "daily")
    if daily.empty:
        row["reason"] = "Cached dates do not match the exchange calendar"
        return row, empty, empty
    latest = daily.index[-1]
    contiguous = daily.loc[gaps[-1] + pd.Timedelta(days=1):] if len(gaps) else daily
    aligned = daily.reindex(session_index)
    series = MetricSeries(aligned)
    daily_return = metric(series, "daily", "return_1")
    relative_volume = metric(series, "daily", f"volume_ratio_{settings['volume_window']}")
    stamp = market_schedule.at[latest, "close"] + pd.Timedelta(minutes=settings["close_delay_minutes"])
    row.update({"status": "fresh" if latest == expected else "stale", "date": date(latest),
                "available_at": stamp.isoformat(), "history_gaps": len(gaps), "usable_bars": len(contiguous),
                "split_repairs": len(split_repairs), "close": float(raw.at[latest, "Close"]),
                "adjustment_factor": float(daily.at[latest, "Close"] / raw.at[latest, "Close"]),
                "returns": {str(n): (finite(metric(series, "daily", f"return_{n}").at[latest])
                                     if len(contiguous) > n else None) for n in names},
                "relative_volume": finite(relative_volume.at[latest])})
    if asset_type_for_features(item) and row["status"] == "fresh":
        for key, period in (("drawdown", names[-1]), ("recovery", names[-1]), ("volatility", names[2]),
                            ("up_days", names[2]), ("sma", 20), ("rsi", 14)):
            row[key] = finite(metric(MetricSeries(contiguous), "daily", f"{key}_{period}").iloc[-1])
        row["daily"] = structure(settings, contiguous, "daily", stamp.isoformat())
        if row["usable_bars"] >= 75:
            weekly, weekly_gaps = covered_price_bars(raw, item, clock, "adjusted", "weekly")
            if not weekly.empty:
                row["weekly_date"] = date(weekly["Source Date"].iloc[-1])
                row["weekly_status"] = "fresh" if weekly["Source Date"].iloc[-1] == expected_week else "stale"
                row["weekly_gaps"] = len(weekly_gaps)
                if row["weekly_status"] == "fresh":
                    wbars = weekly.loc[weekly_gaps[-1] + pd.Timedelta(days=1):] if len(weekly_gaps) else weekly
                    week_stamp = clock.schedule(item.market).at[expected_week, "close"] + pd.Timedelta(
                        minutes=settings["close_delay_minutes"])
                    row["weekly"] = structure(settings, wbars, "weekly", week_stamp.isoformat())
    return row, daily_return.to_numpy(), relative_volume.to_numpy()


def asset_type_for_features(item):
    return item.asset_type in TRADE_ASSETS or item.asset_type == "equity"


def cached_features(settings, item, record, clock, schedule, expected, expected_week, schedule_digest):
    technical_rules = {key: settings[key] for key in ("close_delay_minutes", "stock_windows", "crypto_windows",
                       "breakout_windows", "volume_window", "atr_window", "contraction_window",
                       "range_contraction", "volume_contraction", "pullback_atr")}
    key = fingerprint([RULE_VERSION, METRIC_VERSION, FEATURE_VERSION, technical_rules,
                       record["sha256"], item.symbol, item.market, item.asset_type,
                       date(expected), date(expected_week), schedule_digest])
    path = settings.root / "data/feature_cache/discovery" / key[:2] / f"{key}.npz"
    if path.exists():
        try:
            with np.load(path, allow_pickle=False) as saved:
                row, returns, volume = json.loads(saved["row"].item()), saved["returns"], saved["volume"]
                if len(returns) == len(volume) == len(schedule):
                    return row, returns, volume, True
        except (ValueError, OSError, KeyError):
            pass
    row, returns, volume = price_features(settings, item, record, clock, schedule, expected, expected_week)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(dir=path.parent, suffix=".npz")
    os.close(handle)
    try:
        np.savez_compressed(name, row=json.dumps(row, allow_nan=False), returns=returns, volume=volume)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)
    return row, returns, volume, False


def instrument_candidates(settings, row, membership, benchmark_returns, peer_alerts, leadership=None):
    daily = row.get("daily", {})
    if not daily or not row["close"] or not daily["atr_adjusted"]:
        return []
    if membership["fund_structure"] in {"leveraged", "inverse", "leveraged_inverse"}:
        return []
    candidates = []
    for horizon, index in zip(HORIZONS, (1, 2, 4, 5)):
        timeframe = "daily" if horizon in {"week", "month"} else "weekly"
        setup_data = row.get(timeframe) or {}
        if not setup_data.get("atr_adjusted"):
            continue
        window = str(row["return_windows"][index])
        change, broad = row["returns"].get(window), benchmark_returns.get(window)
        if change is None:
            continue
        relative = change - broad if broad is not None else None
        setups = list(setup_data["setups"])
        leaders = (leadership or {}).get(horizon, [])
        if (leaders and change > 0 and setup_data["higher_lows"] and setup_data["support_adjusted"]
                and setup_data["latest_high_adjusted"] > setup_data["support_adjusted"]):
            observed = setup_data.get("setups", [])
            event_date = (observed[0]["event_date"] if observed else
                          row["date"] if timeframe == "daily" else row["weekly_date"])
            period = (observed[0]["period"] if observed else event_date)
            if timeframe == "weekly":
                period = date(pd.Timestamp(event_date).to_period("W-FRI").end_time)
            setups.append({"setup": "potential_follower", "state": "watch",
                           "reason": "Rising own-price structure alongside a stronger peer capitalization band",
                           "trigger_adjusted": setup_data["latest_high_adjusted"],
                           "invalidation_adjusted": setup_data["support_adjusted"], "event_date": event_date,
                           "period": period, "confirmed_at": None, "available_at": row["available_at"],
                           "interpretation_source": SETUP_SOURCES["potential_follower"],
                           "leadership_hypotheses": leaders})
        if timeframe == "daily" and setup_data["support_adjusted"] and row["returns"].get(str(row["return_windows"][1]), 0):
            support = setup_data["support_adjusted"]
            stronger = [a for a in peer_alerts if a["kind"] == "opposite_direction" and a["direction"] == "positive"]
            if len(stronger) >= 2 and support < row["close"] * row["adjustment_factor"]:
                setups.append({"setup": "divergent_leader", "state": "confirmed", "reason": "Repeated positive divergence",
                               "trigger_adjusted": daily["latest_high_adjusted"], "invalidation_adjusted": support,
                               "event_date": row["date"], "period": row["date"], "confirmed_at": row["available_at"],
                               "available_at": row["available_at"], "interpretation_source": SETUP_SOURCES["divergent_leader"]})
        fx = row["adjustment_factor"]
        for setup in setups:
            invalidation = setup["invalidation_adjusted"] / fx
            atr = setup_data["atr_adjusted"] / fx
            trigger = setup["trigger_adjusted"] / fx
            overhead = setup_data["overhead_adjusted"]
            candidate = {**{k: membership[k] for k in ("symbol", "market", "currency", "asset_type", "sector", "industry", "cap_band")},
                         **setup, "horizon": horizon, "timeframe": timeframe, "evidence_status": "pending",
                         "return": change, "relative_return": relative, "relative_volume": row["relative_volume"],
                         "persistence": row.get("up_days"), "reclaim_quality_atr": (row["close"] - invalidation) / atr,
                         "liquidity_status": "venue liquidity unverified" if membership["asset_type"] == "crypto" else "execution liquidity unverified",
                         "close": row["close"], "close_date": row["date"], "atr": atr,
                         "entry_trigger": trigger, "structural_invalidation": invalidation,
                         "protective_stop": invalidation - settings["stop_buffer_atr"] * atr,
                         "max_chase": trigger + settings["chase_atr"] * atr,
                         "overhead_supply": overhead / fx if overhead else None,
                         "price_basis": "provider_close",
                         "structure_availability": setup_data["swings"]}
            candidate["id"] = fingerprint([row["symbol"], horizon, setup["setup"], setup["event_date"]])[:20]
            candidates.append(candidate)
    return candidates
