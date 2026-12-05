"""Chart evidence for the cache-only Brandt, O'Neil and Ryan screens."""
from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR

import numpy as np

from .patterns import _alternating, _confirmed_swings, setups_on_close
from .prices import simple_atr


@dataclass(frozen=True)
class Base:
    kind: str
    start: int
    anchor: int
    ceiling: float
    floor: float
    depth: float
    handle_floor: float | None = None


def _dollars(value, *, up):
    return float(Decimal(str(round(float(value), 5))).quantize(
        Decimal("0.01"), rounding=ROUND_CEILING if up else ROUND_FLOOR,
    ))


def _growth_bases(values, days, *, double_bottom):
    high, low, close, _ = values.T
    last = len(values) - 1
    swings = list(_confirmed_swings(high, low))
    for p in setups_on_close(values, ("cup_handle",)):
        yield Base(p.kind, p.peaks[0], p.pivot_at, p.pivot, low[p.troughs[0]], p.depths[0], low[p.support_at])

    for start, peak in reversed(swings):
        age = days[last] - days[start]
        if age > 105:
            break
        if not peak or age < 35 or start < 126:
            continue
        ceiling = high[start]
        floor = low[start:].min()
        depth = 1 - floor / ceiling
        if (ceiling >= 1.30 * low[start-126:start].min() and high[start:].max() <= ceiling
                and 0 < depth <= 0.15):
            yield Base("flat_base", start, start, ceiling, floor, depth)

    if not double_bottom:
        return
    turns = _alternating(swings, high, low)
    for quartet in zip(turns, turns[1:], turns[2:], turns[3:]):
        (left, peak), (low1, _), (middle, _), (low2, _) = quartet
        age = days[last] - days[left]
        if (not peak or not 49 <= age <= 280 or min(low1-left, middle-low1, low2-middle) < 2
                or last-low2 < 3):
            continue
        top, ceiling, floor = high[left], high[middle], low[low2]
        depth = 1 - floor / top
        undercut = 1 - floor / low[low1]
        rebound = (ceiling - low[low1]) / (top - low[low1]) if top > low[low1] else 0
        if (0 < undercut <= 0.10 and 0.25 <= rebound < 1 and 0 < depth <= 0.40
                and low[low2:].min() >= floor and close[low2:].max() <= ceiling):
            yield Base("double_bottom", left, middle, ceiling, floor, depth)


def growth_signals(bars, settings):
    values = bars[["High", "Low", "Close", "Volume"]].to_numpy(dtype=float)
    dates = bars.index
    days = dates.to_numpy(dtype="datetime64[D]").astype("int64")
    high, low, close, volume = values.T
    if close[-1] < settings.min_price:
        return
    baseline = volume[-51:-1].mean()
    ratio = volume[-1] / baseline if baseline > 0 else np.nan
    ryan = settings.method == "ryan"
    prior_high = high[-253:-1].max() if ryan else 0
    for offset in (1, 0):
        end = len(values) - offset
        prior_volume, recent = volume[end-60:end-10], volume[end-10:end]
        denominator = np.median(prior_volume)
        dry = np.median(recent) / denominator if denominator > 0 else np.nan
        tight = close[end-5:end].max() / close[end-5:end].min() - 1
        if ryan and not (tight <= settings.max_tightness and dry <= settings.max_dry_volume):
            continue
        reference_high = prior_high if offset else high[-252:].max()
        for base in _growth_bases(values[:end], days[:end], double_bottom=not ryan):
            ceiling = _dollars(base.ceiling, up=True)
            if ryan:
                if ceiling < (1 - settings.near_entry) * reference_high:
                    continue
                trigger = round(max(ceiling, _dollars(reference_high, up=True)) + 0.01, 2)
                cap = ceiling * (1 + settings.max_extension)
            else:
                trigger = round(ceiling + 0.10, 2)
                cap = trigger * (1 + settings.max_extension)
            if cap < trigger:
                continue
            if offset and high[-1] >= trigger and close[-2] < trigger:
                if close[-1] > cap:
                    stage = "extended"
                elif close[-1] < trigger:
                    stage = "intraday_only"
                elif np.isfinite(ratio) and ratio >= settings.min_volume_ratio:
                    stage = "confirmed_breakout"
                else:
                    stage = "price_only"
            elif not offset and (1 - settings.near_entry) * ceiling <= close[-1] < trigger:
                stage = "setup"
            else:
                continue
            yield_row = {
                "pattern": base.kind, "stage": stage, "side": "long", "base_start": dates[base.start].date().isoformat(),
                "base_end": dates[end-1].date().isoformat(), "anchor_date": dates[base.anchor].date().isoformat(),
                "boundary": ceiling, "base_floor": base.floor, "base_depth": base.depth,
                "handle_floor": base.handle_floor, "entry": trigger, "max_entry": round(cap, 5),
                "stop_if_filled_at_entry": _dollars(trigger * (1 - settings.initial_stop_fraction), up=True),
                "volume_ratio": ratio if offset else np.nan, "tightness": tight, "quiet_volume_ratio": dry,
                "failure_below": ceiling if ryan else None, "prior_252_high": reference_high if ryan else None,
                "target_1": _dollars(trigger * 1.20, up=True) if not ryan else None,
                "target_2": _dollars(trigger * 1.25, up=True) if not ryan else None,
            }
            # The caller sorts all formations before choosing the representative row.
            yield yield_row


def brandt_signals(bars, week_starts, settings, *, round_price=_dollars):
    """Find Brandt setups using the caller's price-level convention."""
    high, low, close = bars[["High", "Low", "Close"]].to_numpy(dtype=float).T
    atr = simple_atr(bars, 30).to_numpy()
    dates = bars.index
    hits = {}
    for end in (len(bars)-1, len(bars)):
        # Each window ends with a full week known by the decision bar.
        blocks = [(start, stop) for start, stop in week_starts if stop <= dates[end-1]]
        if len(blocks) < 8:
            continue
        swings = list(_confirmed_swings(high[:end], low[:end]))
        anchor_end = dates.searchsorted(blocks[-1][1], side="right")
        for weeks in range(8, min(26, len(blocks)) + 1):
            if blocks[-weeks][0] < dates[0]:
                break
            start = dates.searchsorted(blocks[-weeks][0])
            top, bottom = high[start:anchor_end].max(), low[start:anchor_end].min()
            if not 0 < (top-bottom)/top <= settings.max_base_depth:
                continue
            inside = np.flatnonzero((high[start:end] <= top) & (low[start:end] >= bottom))
            if not len(inside):
                continue
            last_in = start + inside[-1]
            tolerance = 0.5 * atr[last_in]
            if not np.isfinite(tolerance) or tolerance <= 0:
                continue
            turns = [(i, peak) for i, peak in swings if start <= i < anchor_end]
            if not turns:
                continue
            up_touches = _touches(turns, high, top, tolerance, True)
            down_touches = _touches(turns, low, bottom, tolerance, False)
            rectangle = len(_alternating(sorted(up_touches + down_touches), high, low)) >= 4
            frac = next(f for w, f in ((10,.25), (15,.45), (20,.65), (25,.85), (26,1.0)) if weeks <= w)
            for side, boundary, touches, opposite, level, counter in (
                (1, top, up_touches, down_touches, high, low),
                (-1, bottom, down_touches, up_touches, low, high),
            ):
                opposite_turns = [i for i, is_peak in turns if is_peak != (side == 1)]
                section = (anchor_end-start)//3
                compresses = (high[anchor_end-section:anchor_end].max()-low[anchor_end-section:anchor_end].min()
                               < high[start:start+section].max()-low[start:start+section].min())
                triangle = (len(touches) >= 2 and len(opposite_turns) >= 2 and compresses
                            and touches[0][0] < opposite_turns[-1] and opposite_turns[-2] < touches[-1][0]
                            and side*(counter[opposite_turns[-1]]-counter[opposite_turns[-2]]) >= tolerance)
                if not (rectangle or triangle):
                    continue
                entry = round_price(boundary + side*frac*atr[last_in], up=side == 1)
                stop = round_price(counter[last_in], up=side == -1)
                target = round_price(boundary+side*(top-bottom), up=side == -1)
                risk, reward = side*(entry-stop), side*(target-entry)
                if stop <= 0 or entry <= 0 or target <= 0 or risk <= 0 or reward/risk < settings.min_reward_risk:
                    continue
                # An earlier trigger after the completed window would make this a stale setup.
                if np.any(side*(level[anchor_end:end]-entry) >= 0):
                    continue
                if end == len(bars)-1 and side*(level[-1]-entry) >= 0:
                    stage = "trigger_touched"
                elif end == len(bars) and bottom <= close[-1] <= top and 0 < side*(entry-close[-1])/entry <= settings.near_entry:
                    stage = "setup"
                else:
                    continue
                key = (side, entry)
                score = (stage == "trigger_touched", 10 <= weeks <= 16, len(touches)+len(opposite), reward/risk)
                row = {
                    "pattern": "rectangle" if rectangle else ("ascending_triangle" if side == 1 else "descending_triangle"),
                    "stage": stage, "side": "long" if side == 1 else "short", "base_start": dates[start].date().isoformat(),
                    "base_end": dates[anchor_end-1].date().isoformat(), "base_weeks": weeks, "boundary": boundary,
                    "base_floor": bottom, "base_ceiling": top,
                    "base_depth": (top-bottom)/top, "entry": entry, "initial_stop": stop, "target_1": target,
                    "reward_risk": reward/risk, "atr30": atr[last_in], "atr_fraction": frac,
                    "atr_date": dates[last_in].date().isoformat(),
                    "boundary_touch_dates": ",".join(dates[i].date().isoformat() for i, _ in touches),
                    "opposite_touch_dates": ",".join(dates[i].date().isoformat() for i, _ in opposite),
                    "shares_per_100k_before_costs": int(100000*settings.risk_fraction/risk),
                }
                if key not in hits or score > hits[key][0]:
                    hits[key] = score, row
    return [row for _, row in hits.values()]


def _touches(turns, prices, boundary, tolerance, peaks):
    found = []
    for idx, is_peak in turns:
        if is_peak == peaks and abs(prices[idx]-boundary) <= tolerance and (not found or idx-found[-1][0] >= 5):
            found.append((idx, peaks))
    return found
