"""Daily long Holy Grail pullbacks, computed from one contiguous price history."""

import numpy as np
import pandas as pd


def _wilder(values, period):
    """Wilder mean with a full arithmetic seed, starting at the first input."""
    observed = values.dropna()
    result = pd.Series(np.nan, index=values.index)
    if len(observed) >= period:
        tail = observed.iloc[period - 1:].copy()
        tail.iloc[0] = observed.iloc[:period].mean()
        result.loc[tail.index] = tail.ewm(alpha=1 / period, adjust=False).mean()
    return result


def directional_strength(bars, period=14):
    up = bars.High.diff()
    down = -bars.Low.diff()
    plus = _wilder(up.where((up > down) & (up > 0), 0.).where(up.notna()), period)
    minus = _wilder(down.where((down > up) & (down > 0), 0.).where(down.notna()), period)
    # Wilder's common smoothed true-range denominator cancels in DX and in DI ordering.
    total = plus + minus
    dx = (100 * (plus - minus).abs() / total).mask(total.eq(0), 0.)
    return _wilder(dx, period), plus.gt(minus)


def pullback_levels(bars):
    adx, positive = directional_strength(bars)
    ema = bars.Close.ewm(span=20, min_periods=20, adjust=False).mean()
    impulse = (adx.gt(30) & adx.shift().le(30) & positive & ema.gt(ema.shift()) & bars.Low.gt(ema))
    highs, lows, closes, averages = (s.to_numpy() for s in (bars.High, bars.Low, bars.Close, ema))
    stop = np.full(len(bars), np.nan)
    target = np.full(len(bars), np.nan)
    # Each new qualifying crossover replaces any unfinished setup. The impulse
    # high stops moving before the first EMA touch, so the target is known then.
    pulses = np.flatnonzero(impulse.to_numpy())
    for start, end in zip(pulses, [*pulses[1:], len(bars)]):
        peak = highs[start]
        for touch in range(start + 1, min(start + 21, end)):
            if lows[touch] > averages[touch]:
                peak = max(peak, highs[touch])
                continue
            if highs[touch] < averages[touch]:
                break
            floor = lows[touch]
            for day in range(touch, min(touch + 4, end)):
                floor = min(floor, lows[day])
                if highs[day] >= peak:
                    break
                if day > touch and closes[day] > max(highs[day - 1], averages[day]):
                    stop[day], target[day] = floor, peak
                    break
            break
    levels = pd.DataFrame({"raschke_stop": stop, "raschke_target": target}, index=bars.index)
    levels["raschke_confirmed"] = levels.raschke_stop.notna().astype(float).where(adx.shift().notna())
    risk = bars.Close - levels.raschke_stop
    levels["raschke_reward_risk"] = (levels.raschke_target - bars.Close) / risk.where(risk.gt(0))
    return levels
