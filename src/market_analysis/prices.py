"""Authoritative OHLCV normalization, split repair, price basis and indicators."""

from __future__ import annotations

from typing import TYPE_CHECKING
import math
import numpy as np
import pandas as pd
from .constants import PRICE_COLUMNS, DATA_COLUMNS, RSI_PERIOD

if TYPE_CHECKING:
    from .instruments import Instrument


HK_CLOSE_RULE_SOURCE = "https://www.hkex.com.hk/Services/Trading/Securities/Overview/Trading-Mechanism?sc_lang=en"


def hk_close_range_dates(frame, instrument):
    """Flag nominal-close/traded-range differences; never modify source values.

    HKEX defines day high/low from trades, while a nominal closing price can
    depend on bid/ask quotes. The rule permits a difference; it does not prove
    that an individual Yahoo observation is correct.
    """
    if instrument.market != "HK" or instrument.asset_type not in {"stock", "equity", "etf"}:
        return []
    eps = frame["High"].abs() * 1e-6 + 1e-8
    outside = (frame["Close"] > frame["High"] + eps) | (frame["Close"] < frame["Low"] - eps)
    return [str(date.date()) for date in frame.index[outside]]


def normalise_daily(frame: pd.DataFrame, instrument: Instrument, *, quarantine=False):
    if frame is None or frame.empty:
        raise ValueError("Provider returned no daily prices.")
    frame = frame.copy()
    if isinstance(frame.columns, pd.MultiIndex):
        raise ValueError("Expected one symbol's flat OHLCV columns.")
    index = pd.DatetimeIndex(pd.to_datetime(frame.index))
    if index.tz is not None:
        index = index.tz_convert(instrument.timezone).tz_localize(None)
    frame.index = index.normalize()
    frame.index.name = "Date"
    macro = instrument.asset_type in {"fx", "sovereign_yield"}
    if macro:
        for col in ("Open", "High", "Low", "Volume"):
            if col not in frame:
                frame[col] = np.nan
    missing = set(["Open", "High", "Low", "Close", "Volume"]) - set(frame)
    if missing:
        raise ValueError(f"Missing OHLCV columns: {sorted(missing)}")
    # Batched Yahoo downloads use the union of calendars. Remove only this
    # symbol's empty rows; never forward-fill another market's dates.
    frame = frame.loc[frame["Close"].notna()]
    if "Adj Close" not in frame:
        if instrument.market != "CRYPTO" and not macro:
            raise ValueError("Adjusted close is missing; cannot establish the adjustment basis.")
        frame["Adj Close"] = frame["Close"]
    for col in ("Dividends", "Stock Splits"):
        if col not in frame:
            frame[col] = 0.0
    columns = DATA_COLUMNS + (["Capital Gains"] if "Capital Gains" in frame else [])
    frame = frame.reindex(columns=columns).apply(pd.to_numeric, errors="coerce").astype("float64")
    frame[["Dividends", "Stock Splits"]] = frame[["Dividends", "Stock Splits"]].fillna(0)
    frame = frame.loc[~frame.index.duplicated(keep="last")].sort_index()
    if frame.empty:
        raise ValueError("No valid closing-price rows.")
    values = frame[PRICE_COLUMNS]
    required = frame[["Close", "Adj Close"]] if macro else values
    invalid_price = ~np.isfinite(required).all(axis=1) | np.isinf(values).any(axis=1)
    if instrument.asset_type != "sovereign_yield":
        invalid_price |= values.le(0).any(axis=1)
    eps = frame["High"].abs() * 1e-6 + 1e-8
    nominal_close = instrument.market == "HK" and instrument.asset_type in {"stock", "equity", "etf"}
    upper_fields = ["Open", "Low"] if nominal_close else ["Open", "Close", "Low"]
    lower_fields = ["Open", "High"] if nominal_close else ["Open", "Close", "High"]
    invalid_ohlc = (frame["High"] + eps < frame[upper_fields].max(axis=1)) | (
        frame["Low"] - eps > frame[lower_fields].min(axis=1)
    )
    invalid_volume = frame["Volume"].lt(0)
    checks = (
        (invalid_price, "Missing, non-finite or non-positive price values."),
        (invalid_ohlc, "OHLC values are inconsistent."),
        (invalid_volume, "Negative volume values."),
    )
    if quarantine:
        reasons = pd.Series("", index=frame.index)
        for mask, message in checks:
            reasons.loc[mask] = reasons.loc[mask] + message + " "
        invalid = reasons.ne("")
        rejected = frame.loc[invalid].copy()
        rejected["Validation errors"] = reasons.loc[invalid].str.strip()
        return frame.loc[~invalid].copy(), rejected
    for mask, message in checks:
        if mask.any():
            raise ValueError(message)
    return frame


def split_price_block(opens, closes, position, ratio, previous, following):
    """Locate a block on the old share basis using the reported split ratio."""
    gaps = np.log(closes.shift() / opens).to_numpy()
    change = math.log(ratio)
    tolerance = min(math.log(1.15), abs(change) / 4)
    end = position
    if abs(gaps[end] - change) > tolerance:
        # Sometimes the split-day bar is still on the old basis.
        end += 1
        if end >= following or abs(gaps[end] - change) > tolerance:
            return None
    # A matching jump in the opposite direction marks the start of a
    # partially adjusted block. Otherwise the preceding history needs rebasing.
    first = max(previous + 1, 1)
    opposite = np.flatnonzero(np.abs(gaps[first:end] + change) <= tolerance)
    start = first + int(opposite[-1]) if opposite.size else 0
    return slice(start, end)


def repair_split_prices(frame):
    """Put split-affected prices and volume on a consistent share basis."""
    ratios = frame["Stock Splits"].to_numpy()
    events = np.flatnonzero(np.isfinite(ratios) & (ratios > 0) & (ratios != 1))
    repaired = []
    for previous, position, following in zip(
        [-1, *events[:-1]],
        events,
        [*events[1:], len(frame)],
    ):
        if position == 0:
            continue
        ratio = ratios[position]
        raw = split_price_block(frame["Open"], frame["Close"], position, ratio, previous, following)
        # Yahoo can adjust Close and Adj Close at different times. Check both
        # bases before changing either one.
        adjusted_open = frame["Open"] * (frame["Adj Close"] / frame["Close"])
        adjusted = split_price_block(adjusted_open, frame["Adj Close"], position, ratio, previous, following)
        if raw is None and adjusted is None:
            continue
        if not repaired:
            frame = frame.copy()
        if raw is not None:
            rows = frame.index[raw]
            columns = ["Open", "High", "Low", "Close", "Dividends"]
            if "Capital Gains" in frame:
                columns.append("Capital Gains")
            frame.loc[rows, columns] = frame.loc[rows, columns] / ratio
            frame.loc[rows, "Volume"] = frame.loc[rows, "Volume"] * ratio
        if adjusted is not None:
            rows = frame.index[adjusted]
            frame.loc[rows, "Adj Close"] = frame.loc[rows, "Adj Close"] / ratio
        repaired.append(str(frame.index[position].date()))
    return frame, repaired


def price_frame(raw, basis="adjusted"):
    result = raw.copy()
    if basis == "adjusted":
        factor = result["Adj Close"] / result["Close"]
        factor = factor.mask(result["Close"].eq(0) & result["Adj Close"].eq(0), 1.0)
        result[["Open", "High", "Low", "Close"]] = result[["Open", "High", "Low", "Close"]].mul(
            factor, axis=0
        )
    # Volume uses the cached share basis and is never dividend-adjusted.
    result["Source Date"] = result.index
    return result


def weekly_bars(daily, instrument, clock, *, require_coverage=False):
    rule = "W-SUN" if instrument.market == "CRYPTO" else "W-FRI"
    grouped = daily.resample(rule, label="right", closed="right")
    result = grouped.agg(
        {"Open": "first", "High": "max", "Low": "min", "Close": "last", "Source Date": "last"}
    )
    result.insert(4, "Volume", grouped["Volume"].sum(min_count=1))
    result = result.dropna(subset=["Close"])
    weeks = clock.completed_weeks(instrument.market, rule, result.index.min() if len(result) else None)
    result = result.loc[result.index.intersection(weeks.index)]
    if require_coverage:
        observed = grouped["Close"].count()
        result = result.loc[observed.reindex(result.index).eq(weeks["sessions"].reindex(result.index))]
    return result


def covered_price_bars(raw, instrument, clock, basis, timeframe):
    """Use exchange sessions and report holes in the observed date range."""
    sessions = clock.sessions(instrument.market, raw.index[0], raw.index[-1])
    daily = price_frame(raw.loc[raw.index.isin(sessions)], basis)
    if timeframe == "daily" or daily.empty:
        dates = sessions
        bars = daily
    else:
        bars = weekly_bars(daily, instrument, clock, require_coverage=True)
        rule = "W-SUN" if instrument.market == "CRYPTO" else "W-FRI"
        weeks = clock.completed_weeks(instrument.market, rule, daily.index[0])
        dates = weeks.index[weeks["session"].ge(daily.index[0])]
    if bars.empty:
        return bars, pd.DatetimeIndex([])
    observed_range = dates[dates <= bars.index[-1]]
    return bars, observed_range.difference(bars.index)


def true_range(bars, *, require_previous=True):
    """Gap-aware daily range. Registered ATR requires an observed previous close."""
    high, low, previous = bars["High"], bars["Low"], bars["Close"].shift()
    components = pd.concat([high - low, (high - previous).abs(), (low - previous).abs()], axis=1)
    ranges = components.max(axis=1, skipna=False)
    if not require_previous and len(ranges):
        ranges.iloc[0] = high.iloc[0] - low.iloc[0]
    return ranges


def simple_atr(bars, window, *, require_previous=True):
    return true_range(bars, require_previous=require_previous).rolling(window).mean()


def average_volume(volume, window, *, include_current, min_periods=None):
    observations = volume if include_current else volume.shift()
    return observations.rolling(window, min_periods=min_periods).mean()


def relative_strength_index(close, period=RSI_PERIOD):
    """Wilder RSI seeded from the first full window of close changes."""
    rsi = pd.Series(np.nan, index=close.index, dtype=float)
    if len(close) <= period:
        return rsi
    changes = close.diff().iloc[1:]
    gains = changes.clip(lower=0)
    losses = -changes.clip(upper=0)
    averages = pd.DataFrame({"gain": gains, "loss": losses})
    seed = averages.iloc[:period].mean()
    averages = averages.iloc[period - 1 :].copy()
    averages.iloc[0] = seed
    smoothed = averages.ewm(alpha=1 / period, adjust=False).mean()
    total = smoothed["gain"] + smoothed["loss"]
    rsi.loc[total.index] = (100 * smoothed["gain"] / total).where(total > 0, 50)
    return rsi


def moving_average(series, window):
    return series.rolling(window, min_periods=window).mean()


def bollinger_bands(close, window, deviations, ddof=0, *, middle=None):
    rolling = close.rolling(window, min_periods=window)
    middle = rolling.mean() if middle is None else middle
    spread = deviations * rolling.std(ddof=ddof)
    return {"middle": middle, "upper": middle + spread, "lower": middle - spread}


def add_indicators(frame, config):
    result = frame.copy()
    for window in config.ma_windows:
        result[f"SMA_{window}"] = moving_average(result["Close"], window)
    if config.show_bollinger:
        middle = result.get(f"SMA_{config.bb_window}")
        bands = bollinger_bands(result["Close"], config.bb_window, config.bb_std, config.bb_ddof, middle=middle)
        for name, values in bands.items():
            result[f"BB_{name}"] = values
    result[f"Volume_SMA_{config.volume_ma_window}"] = (
        average_volume(result["Volume"], config.volume_ma_window, include_current=True)
    )
    result[f"RSI_{RSI_PERIOD}"] = relative_strength_index(result["Close"])
    return result


def distance_percent(price, average):
    return float((price / average - 1) * 100) if pd.notna(average) and average != 0 else np.nan


def merge_daily(old, new):
    if "Capital Gains" in old:
        new = new.copy()
        gains = old["Capital Gains"].reindex(new.index)
        new["Capital Gains"] = new["Capital Gains"].combine_first(gains) if "Capital Gains" in new else gains
    merged = pd.concat([old, new])
    return merged.loc[~merged.index.duplicated(keep="last")].sort_index()


def adjustment_changed(old, new, instrument):
    overlap = old.index.intersection(new.index)
    if len(overlap):
        columns = PRICE_COLUMNS + ["Dividends", "Stock Splits"]
        if "Capital Gains" in old and "Capital Gains" in new:
            columns.append("Capital Gains")
        if not np.isclose(
            old.loc[overlap, columns], new.loc[overlap, columns], rtol=1e-7, atol=1e-8, equal_nan=True
        ).all():
            return True
    if instrument.market != "CRYPTO":
        actions = [name for name in ("Dividends", "Stock Splits", "Capital Gains") if name in new]
        later = new.loc[new.index > old.index.max(), actions]
        if later.fillna(0).ne(0).any().any():
            return True
    return False
