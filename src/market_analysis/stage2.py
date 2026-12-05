"""Evaluate the Minervini Trend Template and recent Stage 1-to-2 evidence."""

from dataclasses import dataclass, fields
from datetime import timedelta
import math

import numpy as np

from .patterns import _alternating, _confirmed_swings
from .prices import moving_average, weekly_bars

RS_LOOKBACKS = (63, 126, 189, 252)
PRICE_LOOKBACK = 252


@dataclass(frozen=True)
class Stage2Settings:
    min_above_52w_low: float = 0.30
    max_below_52w_high: float = 0.25
    min_rs: int = 70
    sma_rise_sessions: int = 21
    preferred_sma_rise_sessions: int = 84
    base_weeks: int = 8
    prior_decline_weeks: int = 12
    min_prior_decline: float = 0.10
    max_base_range: float = 0.30
    max_base_ma_change: float = 0.06
    max_median_base_ma_distance: float = 0.10
    max_base_to_prior_volume: float = 1.0
    min_advance_weeks: int = 4
    max_advance_weeks: int = 16
    volume_average_weeks: int = 10
    big_up_week_return: float = 0.03
    big_up_week_volume_ratio: float = 1.25
    min_pullback: float = 0.03
    max_recovery_sessions: int = 10
    max_recovery_distance: float = 0.02

    @classmethod
    def from_config(cls, values):
        definitions = {field.name: field.default for field in fields(cls)}
        if not isinstance(values, dict) or set(values) - definitions.keys():
            raise ValueError("Unknown or invalid [stage2] settings")
        for name, value in values.items():
            allowed = (int,) if type(definitions[name]) is int else (int, float)
            if type(value) not in allowed or not math.isfinite(value) or value <= 0:
                raise ValueError(f"stage2.{name} must be positive and finite")
            if type(definitions[name]) is float and name not in {
                "big_up_week_volume_ratio", "max_base_to_prior_volume",
            } and value >= 1:
                raise ValueError(f"stage2.{name} must be below one")
        result = cls(**values)
        if (result.min_rs > 99 or result.base_weeks < 2 or result.min_advance_weeks < 2
                or result.max_advance_weeks < result.min_advance_weeks
                or result.preferred_sma_rise_sessions < result.sma_rise_sessions):
            raise ValueError("Invalid Stage 2 rating, base, advance or SMA windows")
        return result


def relative_strength_score(close):
    """Weighted trailing price returns. Percentile ranking is done across listings."""
    return float(sum(weight * (close[-1] / close[-n - 1] - 1)
                     for n, weight in zip(RS_LOOKBACKS, (0.4, 0.2, 0.2, 0.2), strict=True)))


def _rising(series, sessions):
    samples = series.iloc[-1 - sessions:]
    if len(samples) != sessions + 1:
        return None
    return bool(np.all(np.diff([*samples.iloc[:-1:5], samples.iloc[-1]]) > 0))


def trend_template(bars, settings):
    close = bars["Close"]
    last = close.iloc[-1]
    sma50, sma150, sma200 = (moving_average(close, n) for n in (50, 150, 200))
    low = bars["Low"].iloc[-PRICE_LOOKBACK:].min()
    high = bars["High"].iloc[-PRICE_LOOKBACK:].max()
    result = {
        "close": last, "sma50": sma50.iloc[-1], "sma150": sma150.iloc[-1], "sma200": sma200.iloc[-1],
        "sma200_rise": _rising(sma200, settings.sma_rise_sessions),
        "preferred_sma200_rise": _rising(sma200.dropna(), settings.preferred_sma_rise_sessions),
        "above_52w_low": last / low - 1, "below_52w_high": 1 - last / high,
        "rs_score": relative_strength_score(close.to_numpy()),
    }
    result["trend_template_price"] = bool(
        last > result["sma50"] > result["sma150"] > result["sma200"]
        and result["sma200_rise"] and last >= low * (1 + settings.min_above_52w_low)
        and last >= high * (1 - settings.max_below_52w_high)
    )
    return result, sma150, sma200


def _stage1(week, start, end, settings):
    base = week.iloc[start:end]
    prior = week.iloc[start - settings.prior_decline_weeks:start]
    ma = base["SMA200"]
    if ma.isna().any():
        return None
    distance = base["Close"] / ma - 1
    base_volume = base["Volume"].sum() / base["Sessions"].sum()
    prior_volume = prior["Volume"].sum() / prior["Sessions"].sum()
    depth = 1 - prior["Close"].iloc[-1] / prior["High"].max()
    if not (depth >= settings.min_prior_decline and prior_volume > 0
            and distance.min() < 0 < distance.max()
            and distance.abs().median() <= settings.max_median_base_ma_distance
            and abs(ma.iloc[-1] / ma.iloc[0] - 1) <= settings.max_base_ma_change
            and base["High"].max() / base["Low"].min() - 1 <= settings.max_base_range
            and base_volume < prior_volume * settings.max_base_to_prior_volume):
        return None
    return depth, base_volume / prior_volume


def _recovery(bars, first_day, settings):
    high, low, close, volume = (bars[column].to_numpy() for column in ("High", "Low", "Close", "Volume"))
    first = bars.index.searchsorted(first_day)
    swings = _alternating([(i, peak) for i, peak in _confirmed_swings(high, low) if i >= first], high, low)
    # Require a recent H-L-H-L or L-H-L-H staircase using confirmed pivots.
    if len(swings) < 4:
        return "missing_staircase", {}
    tail = swings[-4:]
    highs = [i for i, peak in tail if peak]
    lows = [i for i, peak in tail if not peak]
    if (high[highs[1]] <= high[highs[0]] or low[lows[1]] <= low[lows[0]]
            or low[lows[1] + 1:].min() < low[lows[1]]):
        return "missing_staircase", {}
    for (top, peak), (bottom, _) in reversed(list(zip(swings, swings[1:]))):
        if not peak or low[bottom] > high[top] * (1 - settings.min_pullback):
            continue
        pullback = volume[top + 1:bottom + 1].mean()
        if not 0 < pullback < volume[max(0, top - 50):top].mean():
            continue
        recovery_end = min(len(close), bottom + settings.max_recovery_sessions + 1)
        for rebound in range(bottom + 1, recovery_end):
            if low[rebound] < low[bottom]:
                break
            recovery_volume = volume[bottom + 1:rebound + 1].mean()
            if close[rebound] >= high[top] * (1 - settings.max_recovery_distance) and recovery_volume > pullback:
                return "passed", {
                    "swing_high_1": high[highs[0]], "swing_high_2": high[highs[1]],
                    "swing_low_1": low[lows[0]], "swing_low_2": low[lows[1]],
                    "pullback_date": bars.index[bottom].date().isoformat(),
                    "recovery_date": bars.index[rebound].date().isoformat(),
                    "recovery_sessions": rebound - bottom, "recovery_volume_ratio": recovery_volume / pullback,
                }
    return "missing_supported_recovery", {}


def transition_evidence(bars, instrument, clock, settings, sma150, sma200):
    """Find the newest complete base followed by a supported advance."""
    week = weekly_bars(bars, instrument, clock, require_coverage=True)
    week["Sessions"] = clock.completed_weeks(instrument.market, "W-FRI")["sessions"]
    week["SMA150"] = sma150.reindex(week["Source Date"]).to_numpy()
    week["SMA200"] = sma200.reindex(week["Source Date"]).to_numpy()
    daily_volume = week["Volume"] / week["Sessions"]
    week["VolumeRatio"] = daily_volume / moving_average(daily_volume.shift(), settings.volume_average_weeks)
    week["Change"] = week["Close"].pct_change()
    week["TurnUp"] = week["SMA200"].diff().gt(0)
    reason, depth = "no_recent_stage1_base", 0
    history_limited = False
    for weeks_out in range(settings.min_advance_weeks, settings.max_advance_weeks + 1):
        end = len(week) - weeks_out
        start = end - settings.base_weeks
        if start < settings.prior_decline_weeks or week["SMA200"].iloc[start:end].isna().any():
            history_limited = True
            continue
        base = _stage1(week, start, end, settings)
        if base is None:
            continue
        advance = week.iloc[end:]
        start_signal = (advance["Close"].gt(advance["SMA150"]) & advance["Close"].gt(advance["SMA200"])
                        & advance["TurnUp"]).iloc[:settings.min_advance_weeks]
        if not start_signal.any():
            if depth < 1:
                reason, depth = "no_transition_from_base", 1
            continue
        heavy = advance["VolumeRatio"].gt(1)
        up = int((heavy & advance["Change"].gt(0)).sum())
        down = int((heavy & advance["Change"].lt(0)).sum())
        spike = advance["Change"].ge(settings.big_up_week_return) & advance["VolumeRatio"].ge(
            settings.big_up_week_volume_ratio)
        if up <= down or not spike.any():
            if depth < 2:
                reason, depth = "no_weekly_accumulation", 2
            continue
        base_end = week["Source Date"].iloc[end - 1]
        transition = advance.loc[start_signal.idxmax(), "Source Date"]
        first_day = max(base_end + timedelta(days=1), transition - timedelta(days=4))
        recovery, evidence = _recovery(bars, first_day, settings)
        if recovery == "passed":
            return recovery, {
                "base_start": week["Source Date"].iloc[start].date().isoformat(),
                "base_end": base_end.date().isoformat(), "prior_decline": base[0], "base_volume_ratio": base[1],
                "transition_date": transition.date().isoformat(),
                "heavy_up_weeks": up, "heavy_down_weeks": down, **evidence,
            }
        gate_depth = 3 + (recovery == "missing_supported_recovery")
        if depth < gate_depth:
            reason, depth = recovery, gate_depth
    return ("incomplete_transition_history" if history_limited else reason), {}
