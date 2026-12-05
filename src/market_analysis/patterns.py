"""Daily chart patterns from programmatic_vcp_and_cup_with_handle.md."""

from dataclasses import dataclass, replace

import numpy as np

PATTERN_VERSION = 3
PATTERN_LABELS = {"vcp": "VCP", "cup_handle": "Cup with handle"}
PATTERN_ASSET_LABELS = {"stock": "Stocks", "etf": "ETFs"}
STAGE_ORDER = {"breakout": 0, "setup": 1}
BREAKOUT_VOLUME_RATIO = 1.40
VCP_TIGHTNESS_THRESHOLD_PCT = 2.5
PATTERN_MEASUREMENT_FIELDS = (
    "vcp_close_range_5_pct", "vcp_tight", "handle_retracement_pct",
    "handle_low_age_sessions", "handle_low_confirmed",
)
# 325 cup intervals, 20 handle intervals, 126 prior bars, and one breakout bar.
PATTERN_HISTORY = 473
MIN_PATTERN_BARS = {"vcp": 226, "cup_handle": 167}


def pattern_asset_type(asset_type):
    return "stock" if asset_type == "equity" else asset_type


@dataclass(frozen=True)
class PatternSettings:
    types: tuple[str, ...] = tuple(PATTERN_LABELS)
    max_lag_sessions: int = 1

    @classmethod
    def from_config(cls, raw):
        if not isinstance(raw, dict) or set(raw) - {"types", "max_lag_sessions"}:
            raise ValueError("Use only types and max_lag_sessions in [patterns]")
        types = raw.get("types", list(PATTERN_LABELS))
        lag = raw.get("max_lag_sessions", 1)
        if (not isinstance(types, list) or not types
                or any(not isinstance(kind, str) or kind not in PATTERN_LABELS for kind in types)
                or len(set(types)) != len(types)):
            raise ValueError("Choose vcp, cup_handle, or both without duplicates")
        if type(lag) is not int or not 0 <= lag <= 10:
            raise ValueError("patterns.max_lag_sessions must be an integer between zero and ten")
        return cls(tuple(types), lag)


@dataclass(frozen=True)
class Pattern:
    kind: str
    peaks: tuple[int, ...]
    troughs: tuple[int, ...]
    depths: tuple[float, ...]
    pivot_at: int
    pivot: float
    support_at: int
    quiet_ratio: float
    setup_at: int
    breakout_at: int | None = None
    breakout_volume: float | None = None
    volume_confirmed: bool | None = None
    vcp_close_range_5_pct: float | None = None
    vcp_tight: bool | None = None
    handle_retracement_pct: float | None = None
    handle_low_age_sessions: int | None = None
    handle_low_confirmed: bool | None = None

    @property
    def stage(self):
        return "setup" if self.breakout_at is None else "breakout"


def _confirmed_swings(high, low):
    """A swing uses two completed bars per side. Ties favor the final extreme."""
    start = max(2, len(high) - 346)
    stop = len(high) - 2
    if start >= stop:
        return
    h = high[start:stop]
    lows = low[start:stop]
    tops = ((h >= high[start-2:stop-2]) & (h >= high[start-1:stop-1])
            & (h > high[start+1:stop+1]) & (h > high[start+2:stop+2]))
    bottoms = ((lows <= low[start-2:stop-2]) & (lows <= low[start-1:stop-1])
               & (lows < low[start+1:stop+1]) & (lows < low[start+2:stop+2]))
    for index in np.flatnonzero(tops ^ bottoms):
        yield start + int(index), bool(tops[index])


def _alternating(swings, high, low):
    turns = []
    for index, peak in swings:
        if not turns or turns[-1][1] != peak:
            turns.append((index, peak))
            continue
        earlier = turns[-1][0]
        if (peak and high[index] >= high[earlier]) or (not peak and low[index] <= low[earlier]):
            turns[-1] = index, peak
    return turns


def _vcp_setups(high, low, close, volume, swings):
    end = len(close) - 1
    turns = _alternating([(i, peak) for i, peak in swings if i >= end - 119], high, low)
    if turns and turns[-1][1]:
        turns.pop()
    for count in range(min(6, len(turns) // 2), 1, -1):
        tail = turns[-2*count:]
        peaks = tuple(i for i, peak in tail if peak)
        troughs = tuple(i for i, peak in tail if not peak)
        start, pivot_at, last_trough = peaks[0], peaks[-1], troughs[-1]
        if start < 219 or end - last_trough > 10:
            continue
        fast = close[start-49:start+1].mean()
        slow = close[start-199:start+1].mean()
        prior_slow = close[start-219:start-19].mean()
        if not close[start] > fast > slow > prior_slow:
            continue
        depth = tuple(float((high[p] - low[q]) / high[p]) for p, q in zip(peaks, troughs, strict=True))
        if depth[0] < 0.08 or depth[-1] > 0.08:
            continue
        if any(later > 0.75 * earlier for earlier, later in zip(depth, depth[1:])):
            continue
        if high[start:last_trough+1].max() > high[start] or min(high[p] for p in peaks) < 0.92 * high[start]:
            continue
        if any(low[later] <= low[earlier] for earlier, later in zip(troughs, troughs[1:])):
            continue
        typical = np.median(volume[pivot_at-50:pivot_at])
        dry = np.median(volume[pivot_at:last_trough+1])
        if typical <= 0 or dry > 0.80 * typical:
            continue
        pivot = high[pivot_at]
        if low[last_trough:].min() < low[last_trough] or close[pivot_at:].max() > pivot or close[end] < 0.95 * pivot:
            continue
        last_five = close[-5:]
        close_range = float(100 * np.ptp(last_five) / close[end])
        yield Pattern(
            "vcp", peaks, troughs, depth, pivot_at, float(pivot), last_trough, float(dry / typical), end,
            vcp_close_range_5_pct=close_range, vcp_tight=close_range < VCP_TIGHTNESS_THRESHOLD_PCT,
        )
        return


def _rounded_leg(close, bottom, rim, floor, rim_price):
    length = abs(rim - bottom)
    step = 1 if rim > bottom else -1
    offsets = np.arange((2 * length + 4) // 5, (3 * length) // 5 + 1)
    return bool(len(offsets)) and np.median(close[bottom + step * offsets]) <= floor + 0.40 * (rim_price - floor)


def _cup_setups(high, low, close, volume, swings):
    end = len(close) - 1
    rims = [i for i, peak in swings if peak]
    for right in (i for i in rims if 5 <= end - i <= 20):
        rim = high[right]
        handle_low_at = right + 1 + int(np.argmin(low[right+1:]))
        handle_low = low[handle_low_at]
        if handle_low >= low[right] or handle_low < 0.88 * rim or high[right+1:].max() > rim:
            continue
        typical = np.median(volume[right-50:right]) if right >= 50 else 0
        handle_volume = np.median(volume[right+1:])
        if handle_volume >= typical:
            continue
        for left in (i for i in rims if i >= 126 and 35 <= right - i <= 325):
            left_high = high[left]
            if left_high < 1.30 * low[left-126:left].min() or close[left] <= close[left-49:left+1].mean():
                continue
            bottom = left + int(np.argmin(low[left:right+1]))
            height = left_high - low[bottom]
            depth = height / left_high
            if not 0.20 * (right - left) <= bottom - left <= 0.80 * (right - left):
                continue
            if not 0.12 <= depth <= 0.33 or not 0 <= left_high - rim <= 0.20 * height:
                continue
            if left_high < high[left:right+1].max() or rim < high[bottom+1:right+1].max():
                continue
            if handle_low < low[bottom] + 0.50 * height:
                continue
            if not all(_rounded_leg(close, bottom, i, low[bottom], high[i]) for i in (left, right)):
                continue
            yield Pattern(
                "cup_handle", (left, right), (bottom,), (float(depth),), right, float(rim),
                handle_low_at, float(handle_volume / typical), end,
                handle_retracement_pct=float(100 * (rim - handle_low) / (rim - low[bottom])),
                handle_low_age_sessions=end - handle_low_at,
                handle_low_confirmed=(handle_low_at, False) in swings,
            )


def setups_on_close(values, types=tuple(PATTERN_LABELS)):
    """Yield formations visible through the last completed OHLCV input bar."""
    high, low, close, volume = values.T
    swings = list(_confirmed_swings(high, low))
    for kind, detect in (("vcp", _vcp_setups), ("cup_handle", _cup_setups)):
        if kind in types and len(values) >= MIN_PATTERN_BARS[kind]:
            yield from detect(high, low, close, volume, swings)


def scan_patterns(bars, settings):
    """Return setups on the last bar and price breaks of prior-close setups."""
    values = bars[["High", "Low", "Close", "Volume"]].to_numpy(dtype=float)
    matches = list(setups_on_close(values, settings.types))
    matches.extend(breakouts_on_close(values, settings.types))
    return matches


def breakouts_on_close(values, types):
    """Evaluate the final bar against formations known at the prior close."""
    if len(values) < 51:
        return
    baseline = values[-51:-1, 3].mean()
    if baseline <= 0:
        return
    close, volume = values[-1, 2:]
    ratio = float(volume / baseline)
    for setup in setups_on_close(values[:-1], types):
        if close > setup.pivot:
            yield replace(setup, breakout_at=len(values) - 1, breakout_volume=ratio,
                          volume_confirmed=ratio >= BREAKOUT_VOLUME_RATIO)
