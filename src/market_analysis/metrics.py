"""Registered technical metrics and their reusable series calculations."""
from dataclasses import dataclass
import math
import re

import numpy as np
import pandas as pd

from .prices import average_volume, bollinger_bands, moving_average, relative_strength_index, simple_atr
from .relative_strength import RS_LOOKBACKS

TIMEFRAMES = ("daily", "weekly")
RS_RATING_METRICS = frozenset(f"{timeframe}.rs_rating" for timeframe in TIMEFRAMES)
MA_WINDOWS = (10, 20, 50, 150, 200)
METRIC_VERSION = 5
MARKET_CAP_USD = "fundamental.market_cap_usd"
EPS_REVISION_30D = "fundamental.eps_revision_30d"
FUNDAMENTAL_METRICS = {
    EPS_REVISION_30D: ("per_share", "estimates"),
    "fundamental.forward_pe": ("ratio", "valuations"),
    "fundamental.operating_margin": ("fraction", "statements"),
    "fundamental.fund_expense_ratio": ("fraction", "funds"),
}
BASE_METRICS = tuple(
    f"{timeframe}.{metric}"
    for timeframe in TIMEFRAMES
    for metric in (
        "close", *(f"sma_{window}" for window in MA_WINDOWS), "rsi_14", "rs_rating",
        "bb_20_2_middle", "bb_20_2_upper", "bb_20_2_lower",
    )
)


@dataclass(frozen=True)
class Metric:
    name: str
    timeframe: str
    kind: str
    periods: tuple[int, ...]
    unit: str
    minimum_bars: int
    deviations: float = 0
    band: str = ""


def metric_definition(name):
    if not isinstance(name, str):
        raise ValueError("Metric name must be a string")
    if name == MARKET_CAP_USD:
        return Metric(name, "fundamental", "market_cap", (), "usd", 0)
    if name in FUNDAMENTAL_METRICS:
        unit, dataset = FUNDAMENTAL_METRICS[name]
        return Metric(name, "fundamental", dataset, (), unit, 0)
    timeframe, _, expression = name.partition(".")
    if timeframe not in TIMEFRAMES:
        raise ValueError(f"Use daily.* or weekly.* for metric {name!r}")
    if name in RS_RATING_METRICS:
        return Metric(name, timeframe, "rs_rating", RS_LOOKBACKS, "rating", RS_LOOKBACKS[0] + 1)
    grail_units = {"raschke_confirmed": "count", "raschke_stop": "price",
                   "raschke_target": "price", "raschke_reward_risk": "ratio"}
    if timeframe == "daily" and expression in grail_units:
        return Metric(name, timeframe, expression, (), grail_units[expression], 29)
    if name == "daily.median_traded_value_20":
        return Metric(name, timeframe, "median_traded_value", (20,), "quote_value", 20)
    if expression in {"open", "high", "low", "close", "volume"}:
        unit = "volume" if expression == "volume" else "price"
        return Metric(name, timeframe, expression, (), unit, 1)
    match = re.fullmatch(
        r"(sma|rsi|atr|return|up_days|green_candles|volume_ratio|prior_high|prior_low|drawdown|recovery|volatility|range_ratio|quiet_volume)_(\d{1,4})",
        expression,
    )
    if match:
        kind, number = match.groups()
        window = int(number)
        if 1 <= window <= 1000 and (kind != "rsi" or window >= 2):
            unit = {
                "sma": "price", "rsi": "rsi", "atr": "price", "return": "fraction",
                "up_days": "fraction", "green_candles": "count", "volume_ratio": "ratio", "prior_high": "price",
                "prior_low": "price", "drawdown": "fraction", "recovery": "fraction", "volatility": "fraction",
                "range_ratio": "ratio", "quiet_volume": "ratio",
            }[kind]
            bars = window if kind in {"sma", "green_candles", "drawdown", "recovery"} else window + 1
            return Metric(name, timeframe, kind, (window,), unit,
                          2 * window if kind in {"range_ratio", "quiet_volume"} else bars)
    match = re.fullmatch(r"bb_(\d{1,4})_(\d{1,3}(?:p\d{1,4})?)_(middle|upper|lower)", expression)
    if match:
        window, deviations, band = match.groups()
        window, deviations = int(window), float(deviations.replace("p", "."))
        if 2 <= window <= 1000 and 0 < deviations <= 100:
            return Metric(name, timeframe, "bb", (window,), "price", window, deviations, band)
    match = re.fullmatch(r"sma_(\d{1,4})_change_(\d{1,4})", expression)
    if match:
        window, lag = map(int, match.groups())
        if 1 <= window <= 1000 and 1 <= lag <= 1000:
            return Metric(name, timeframe, "slope", (window, lag), "fraction", window + lag)
    match = re.fullmatch(r"sma_cross_(\d{1,4})_above_(\d{1,4})", expression)
    if match:
        fast, slow = map(int, match.groups())
        if 1 <= fast < slow <= 1000:
            return Metric(name, timeframe, "cross", (fast, slow), "bars", slow + 1)
    match = re.fullmatch(r"close_above_sma_(\d{1,4})_(\d{1,4})", expression)
    if match:
        window, count = map(int, match.groups())
        if 1 <= window <= 1000 and 1 <= count <= 1000:
            return Metric(name, timeframe, "above_count", (window, count), "count", window + count - 1)
    raise ValueError(f"Unknown or invalid metric {name!r}; see 'metrics list'")


class MetricSeries:
    """Calculate shared dependencies once for a single instrument and timeframe."""

    def __init__(self, bars):
        self.bars = bars
        self.close = bars["Close"]
        self.smas = {}
        self.bands = {}
        self.raschke = None

    def sma(self, window):
        if window not in self.smas:
            self.smas[window] = moving_average(self.close, window)
        return self.smas[window]

    def series(self, metric):
        kind = metric.kind
        if kind == "rs_rating":
            raise ValueError("RS Rating requires the published Fred6724 session history")
        if kind.startswith("raschke_"):
            from .raschke import pullback_levels

            if self.raschke is None:
                self.raschke = pullback_levels(self.bars)
            return self.raschke[kind]
        if kind == "median_traded_value":
            return (self.close * self.bars.Volume).rolling(metric.periods[0]).median()
        if kind in {"open", "high", "low", "close", "volume"}:
            return self.bars[kind.title()].astype(float)
        window, *extra = metric.periods
        if kind == "sma":
            return self.sma(window)
        if kind == "rsi":
            return relative_strength_index(self.close, window)
        if kind == "bb":
            key = window, metric.deviations
            if key not in self.bands:
                self.bands[key] = bollinger_bands(self.close, *key, middle=self.sma(window))
            return self.bands[key][metric.band]
        if kind == "slope":
            average = self.sma(window)
            previous = average.shift(extra[0])
            return average / previous.where(previous.ne(0)) - 1
        if kind == "cross":
            difference = self.sma(window) - self.sma(extra[0])
            crosses = (difference > 0) & (difference.shift() <= 0)
            position = pd.Series(np.arange(len(difference)), index=difference.index, dtype=float)
            result = (position - position.where(crosses).ffill()).fillna(math.inf)
            result.iloc[:metric.minimum_bars - 1] = np.nan
            return result
        if kind == "above_count":
            return (self.close > self.sma(window)).rolling(extra[0]).sum().where(
                self.sma(window).shift(extra[0] - 1).notna()
            )
        if kind == "return":
            previous = self.close.shift(window)
            return self.close / previous.where(previous.ne(0)) - 1
        if kind == "up_days":
            return self.close.diff().gt(0).rolling(window).mean().where(self.close.shift(window).notna())
        if kind == "green_candles":
            opening = self.bars["Open"]
            observed = np.isfinite(self.close) & np.isfinite(opening)
            return self.close.gt(opening).where(observed).rolling(window).sum()
        if kind in {"prior_high", "prior_low"}:
            return (self.bars["High"].shift().rolling(window).max() if kind == "prior_high"
                    else self.bars["Low"].shift().rolling(window).min())
        if kind in {"drawdown", "recovery"}:
            rolling = self.close.rolling(window)
            return self.close / (rolling.max() if kind == "drawdown" else rolling.min()) - 1
        if kind == "volatility":
            return self.close.pct_change(fill_method=None).rolling(window).std(ddof=0)
        if kind in {"range_ratio", "quiet_volume"}:
            values = ((self.bars["High"] - self.bars["Low"]) / self.close if kind == "range_ratio"
                      else self.bars["Volume"])
            average = values.rolling(window).mean()
            earlier = average.shift(window)
            return average / earlier.where(earlier.gt(0))
        if kind == "volume_ratio":
            volume = self.bars["Volume"]
            baseline = average_volume(volume, window, include_current=False)
            return volume / baseline.where(baseline.gt(0))
        return simple_atr(self.bars, window)

    def latest(self, metric):
        if len(self.bars) < metric.minimum_bars:
            return None
        value = self.series(metric).iloc[-1]
        if metric.kind == "cross" and value == math.inf:
            return math.inf
        return float(value) if pd.notna(value) and math.isfinite(value) else None
