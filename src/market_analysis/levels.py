"""Detect and evaluate support and resistance on completed daily bars."""
from dataclasses import dataclass, fields
import math

import numpy as np

from .metrics import MetricSeries, metric_definition

LEVEL_VERSION = 1


@dataclass(frozen=True)
class ZoneSettings:
    width_fraction: float = 0.05
    min_touches: int = 2
    separation_sessions: int = 5
    retest_move_fraction: float = 0.03
    retest_move_atr: float = 1.0

    @classmethod
    def from_config(cls, values):
        if not isinstance(values, dict) or set(values) - {field.name for field in fields(cls)}:
            raise ValueError("Unknown or invalid [levels.zone] settings")
        result = cls(**values)
        for name in ("width_fraction", "retest_move_fraction", "retest_move_atr"):
            value = getattr(result, name)
            if (type(value) not in (int, float) or not 0 < value < math.inf
                    or (name.endswith("_fraction") and value >= 1)):
                raise ValueError(f"levels.zone.{name} must be positive (fractions must be below 1)")
        for name, minimum in (("min_touches", 2), ("separation_sessions", 1)):
            if type(getattr(result, name)) is not int or not minimum <= getattr(result, name) <= 1000:
                raise ValueError(f"levels.zone.{name} must be an integer from {minimum} to 1000")
        return result


@dataclass(frozen=True)
class LevelSettings:
    mode: str = "either"
    lookback_sessions: int = 252
    sma_windows: tuple[int, ...] = (50, 150, 200)
    swing_before: int = 5
    swing_after: int = 3
    confirmation_sessions: int = 20
    min_move_fraction: float = 0.08
    atr_window: int = 14
    min_move_atr: float = 2.0
    proximity_fraction: float = 0.03
    break_atr: float = 0.5
    break_closes: int = 2
    zone: ZoneSettings | None = None

    @classmethod
    def from_config(cls, values):
        if not isinstance(values, dict) or set(values) - {field.name for field in fields(cls)}:
            raise ValueError("Unknown or invalid [levels] settings")
        settings = cls(**values)
        if settings.mode not in ("either", "support", "resistance"):
            raise ValueError("levels.mode must be either, support, or resistance")
        for name in ("lookback_sessions", "swing_before", "swing_after", "confirmation_sessions",
                     "atr_window", "break_closes"):
            value = getattr(settings, name)
            if type(value) is not int or not 1 <= value <= 1000:
                raise ValueError(f"levels.{name} must be an integer from 1 to 1000")
        if settings.confirmation_sessions < settings.swing_after:
            raise ValueError("levels.confirmation_sessions must cover levels.swing_after")
        if settings.lookback_sessions <= settings.swing_after:
            raise ValueError("levels.lookback_sessions must exceed levels.swing_after")
        for name in ("min_move_fraction", "proximity_fraction", "min_move_atr", "break_atr"):
            value = getattr(settings, name)
            if (type(value) not in (int, float) or not 0 <= value < math.inf
                    or (name.endswith("_fraction") and value >= 1)):
                raise ValueError(f"levels.{name} must be finite and nonnegative (fractions must be below 1)")
        if settings.min_move_fraction == settings.min_move_atr == 0:
            raise ValueError("Specify a positive minimum confirmation move")
        windows = settings.sma_windows
        if (not isinstance(windows, (list, tuple))
                or any(type(n) is not int or not 1 <= n <= 1000 for n in windows)
                or len(set(windows)) != len(windows)):
            raise ValueError("levels.sma_windows must be distinct integers from 1 to 1000")
        zone = ZoneSettings.from_config(settings.zone) if settings.zone is not None else None
        return cls(**{**values, "sma_windows": tuple(windows), "zone": zone})

    @property
    def swing_warmup(self):
        if self.zone is not None:
            return max(self.swing_before, self.atr_window + 1)
        return max(self.swing_before, self.atr_window if self.min_move_atr or self.break_atr else 0)

    @property
    def history_sessions(self):
        return max(self.lookback_sessions + max(self.swing_warmup, self.atr_window),
                   max(self.sma_windows, default=0) + 1)


@dataclass(frozen=True)
class PriceLevel:
    side: str
    kind: str
    status: str
    price: float | None = None
    swing_date: str | None = None
    confirmed_date: str | None = None
    move_date: str | None = None
    move_close: float | None = None
    move_fraction: float | None = None
    required_move_fraction: float | None = None
    swing_atr: float | None = None
    break_date: str | None = None
    sma_change_fraction: float | None = None
    distance_fraction: float | None = None
    distance_atr: float | None = None
    matches: bool = False


def _observed(value):
    return float(value) if math.isfinite(value) else None


def _distance(side, level, close, latest_atr, settings):
    difference = close - level if side == "support" else level - close
    distance = difference / level
    lower, upper = ((level, level * (1 + settings.proximity_fraction)) if side == "support"
                    else (level * (1 - settings.proximity_fraction), level))
    return {"distance_fraction": float(distance),
            "distance_atr": float(difference / latest_atr) if latest_atr else None,
            "matches": settings.mode in (side, "either") and bool(lower <= close <= upper)}


def _first_break(position, price, direction, closes, atr, settings):
    consecutive = 0
    for index in range(position + 1, len(closes)):
        buffer = settings.break_atr * atr[index] if settings.break_atr else 0
        if direction * (closes[index] - price) < -buffer:
            consecutive += 1
            if consecutive == settings.break_closes:
                return index
        else:
            consecutive = 0
    return None


@dataclass(frozen=True)
class Swing:
    side: str
    position: int
    price: float
    confirmed: int
    moved: int
    required: float
    atr: float | None


def swing_turns(bars, atr, settings, start, *, atr_lag=0):
    """Find local extremes with a confirming close before a new extreme."""
    closes = bars["Close"].to_numpy(dtype=float)
    for side, column, direction in (("support", "Low", 1), ("resistance", "High", -1)):
        extremes = bars[column].to_numpy(dtype=float) * direction
        for position in range(start, len(bars) - settings.swing_after):
            extreme = extremes[position]
            ready = position + settings.swing_after
            if (extreme > extremes[position - settings.swing_before:position].min()
                    or extreme >= extremes[position + 1:ready + 1].min()):
                continue
            price = extreme * direction
            if not math.isfinite(price) or price <= 0:
                continue
            swing_atr = _observed(atr[position - atr_lag])
            if settings.min_move_atr and swing_atr is None:
                continue
            required = max(price * settings.min_move_fraction, (swing_atr or 0) * settings.min_move_atr)
            target = price + direction * required
            deadline = min(len(bars) - 1, position + settings.confirmation_sessions)
            for index in range(position + 1, deadline + 1):
                if extremes[index] < extreme:
                    break
                if direction * closes[index] < direction * target:
                    continue
                yield Swing(side, position, float(price), max(ready, index), index, float(required), swing_atr)
                break


def _historical_levels(bars, atr, settings, start):
    closes = bars["Close"].to_numpy(dtype=float)
    dates = bars.index.strftime("%Y-%m-%d")
    for swing in swing_turns(bars, atr, settings, start):
        price = swing.price
        direction = 1 if swing.side == "support" else -1
        broken = _first_break(swing.confirmed, price, direction, closes, atr, settings)
        distance = _distance(swing.side, price, closes[-1], _observed(atr[-1]), settings)
        distance["matches"] = distance["matches"] and broken is None
        yield PriceLevel(
            side=swing.side, kind="swing_low" if direction == 1 else "swing_high",
            status="intact" if broken is None else "broken", price=price,
            swing_date=dates[swing.position], confirmed_date=dates[swing.confirmed],
            move_date=dates[swing.moved], move_close=float(closes[swing.moved]),
            move_fraction=float(direction * (closes[swing.moved] - price) / price),
            required_move_fraction=swing.required / price, swing_atr=swing.atr,
            break_date=dates[broken] if broken is not None else None, **distance,
        )


def swing_inputs(bars, settings):
    bars = bars.tail(settings.history_sessions)
    prices = bars[["High", "Low", "Close"]].to_numpy(dtype=float)
    unavailable = np.flatnonzero(~(np.isfinite(prices) & (prices > 0)).all(axis=1))
    first = int(unavailable[-1]) + 1 if unavailable.size else 0
    start = max(first + settings.swing_warmup, len(bars) - settings.lookback_sessions)
    atr = np.full(len(bars), np.nan)
    if first < len(bars):
        atr[first:] = MetricSeries(bars.iloc[first:]).series(metric_definition(f"daily.atr_{settings.atr_window}"))
    return bars, atr, start


def scan_levels(bars, settings):
    """Return levels and coverage using only the supplied contiguous, as-of bars."""
    bars, atr, start = swing_inputs(bars, settings)
    series = MetricSeries(bars)
    close = float(series.close.iloc[-1])
    latest_atr = _observed(atr[-1])
    levels = list(_historical_levels(bars, atr, settings, start))
    for window in settings.sma_windows:
        averages = series.sma(window)
        average = _observed(averages.iloc[-1])
        if average is None or average <= 0:
            status = "insufficient_history" if len(bars) < window else "missing_input"
            levels.append(PriceLevel("support", f"sma_{window}", status))
            continue
        previous = _observed(averages.iloc[-2]) if len(averages) >= 2 else None
        levels.append(PriceLevel(
            "support", f"sma_{window}", "available", price=average,
            sma_change_fraction=average / previous - 1 if previous else None,
            **_distance("support", average, close, latest_atr, settings),
        ))
    return levels, max(0, len(bars) - start), latest_atr
