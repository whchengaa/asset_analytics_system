"""Cluster separate confirmed reactions into bounded, time-aware price zones."""
from collections import defaultdict
from dataclasses import dataclass, replace

from .levels import _observed, swing_inputs, swing_turns

ZONE_VERSION = 1


@dataclass(frozen=True)
class ZoneTouch:
    date: str
    price: float
    confirmed_date: str
    reaction_pct: float
    major_confirmed_date: str | None


@dataclass(frozen=True)
class PriceZone:
    side: str
    kind: str
    status: str
    lower: float
    upper: float
    price: float  # Near edge, for compatibility with the shortlist.
    width_fraction: float
    confirmed_date: str
    updated_date: str
    break_date: str | None
    touch_count: int
    major_touch_count: int
    last_touch_date: str
    touches: tuple[ZoneTouch, ...]
    price_relation: str
    distance_fraction: float | None
    distance_atr: float | None
    matches: bool


def _bounds(touches):
    return min(t.price for t in touches), max(t.price for t in touches)


def _independent(touches, closes, direction, separation):
    low, high = _bounds(touches)
    edge = high if direction == 1 else low
    for first, second in zip(touches, touches[1:]):
        if second.position - first.position < separation or first.moved >= second.position:
            return False
        departure = closes[first.moved:second.position]
        if not (direction * (departure - edge) > 0).any():
            return False
    return True


def _replay_window(touches, major, closes, atr, direction, settings):
    """Advance bounds only on confirmation dates, checking the old band before a widening."""
    by_day = defaultdict(list)
    for touch in touches:
        by_day[touch.confirmed].append(touch)
    visits = []
    confirmed = updated = None
    after_break = -1
    violation_count = 0
    for day in range(min(by_day), len(closes)):
        if confirmed is not None:
            low, high = _bounds(visits)
            edge = low if direction == 1 else high
            buffer = settings.break_atr * atr[day] if settings.break_atr else 0
            violation = direction * (closes[day] - edge) < -buffer
            violation_count = violation_count + 1 if violation else 0
            if violation_count == settings.break_closes:
                yield tuple(visits), confirmed, updated, day
                visits = []
                confirmed = updated = None
                after_break = day
                violation_count = 0

        for touch in by_day.get(day, ()):
            if touch.position <= after_break:
                continue
            proposed = sorted([*visits, touch], key=lambda entry: entry.position)
            if _independent(proposed, closes, direction, settings.zone.separation_sessions):
                visits = proposed
                updated = day

        if (confirmed is None and len(visits) >= settings.zone.min_touches
                and any(major.get(touch.position, len(closes)) <= day for touch in visits)):
            confirmed = updated = day
    if confirmed is not None:
        yield tuple(visits), confirmed, updated, None


def _zone_evidence(side, visits, major, confirmed, updated, broken, dates, closes, atr, settings):
    low, high = _bounds(visits)
    close = float(closes[-1])
    direction = 1 if side == "support" else -1
    edge = high if direction == 1 else low
    difference = direction * (close - edge)
    if low <= close <= high:
        relation, gap = "inside", 0.0
    elif difference > 0:
        relation, gap = ("above" if direction == 1 else "below"), difference
    else:
        relation, gap = "crossed", None
    cutoff = len(closes) - 1 if broken is None else broken - 1
    evidence = tuple(
        ZoneTouch(dates[t.position], t.price, dates[t.confirmed],
                  float(100 * direction * (closes[t.moved] - t.price) / t.price),
                  dates[major[t.position]] if major.get(t.position, len(closes)) <= cutoff else None)
        for t in visits
    )
    limit = edge * (1 + direction * settings.proximity_fraction)
    within_distance = relation == "inside" or (gap is not None and direction * (close - limit) <= 0)
    return PriceZone(
        side, "zone", "intact" if broken is None else "broken", low, high, edge, (high - low) / low,
        dates[confirmed], dates[updated], dates[broken] if broken is not None else None,
        len(evidence), sum(t.major_confirmed_date is not None for t in evidence), evidence[-1].date,
        evidence, relation, gap / edge if gap is not None else None,
        gap / atr if gap is not None and atr else None,
        bool(broken is None and settings.mode in (side, "either") and within_distance),
    )


def _distinct(zones):
    """Keep the strongest version of overlapping hypotheses that share a visit."""
    ordered = sorted(zones, key=lambda z: (-z.touch_count, -int(z.last_touch_date.replace("-", "")),
                                          z.width_fraction, -z.major_touch_count, z.lower))
    retained = []
    for zone in ordered:
        touch_dates = {touch.date for touch in zone.touches}
        if any(zone.side == other.side and zone.status == other.status
               and zone.lower <= other.upper and other.lower <= zone.upper
               and touch_dates & other_touches for other, other_touches in retained):
            continue
        retained.append((zone, touch_dates))
    return [zone for zone, _ in retained]


def scan_zones(bars, settings):
    """Return support and resistance zones using completed history only."""
    bars, atr, start = swing_inputs(bars, settings)
    major_turns = list(swing_turns(bars, atr, settings, start))
    retest = replace(settings, min_move_fraction=settings.zone.retest_move_fraction,
                     min_move_atr=settings.zone.retest_move_atr)
    turns = {(t.side, t.position): t for t in swing_turns(bars, atr, retest, start, atr_lag=1)}
    for t in major_turns:
        key = t.side, t.position
        if key not in turns or t.confirmed < turns[key].confirmed:
            turns[key] = t
    dates = bars.index.strftime("%Y-%m-%d")
    closes = bars["Close"].to_numpy(dtype=float)
    latest_atr = _observed(atr[-1])
    zones = []
    for side, direction in (("support", 1), ("resistance", -1)):
        major = {t.position: t.confirmed for t in major_turns if t.side == side}
        pivots = sorted((t for t in turns.values() if t.side == side), key=lambda t: (t.price, t.position))
        for i, first in enumerate(pivots):
            if i and first.price == pivots[i - 1].price:
                continue
            bound = first.price * (1 + settings.zone.width_fraction)
            window = [t for t in pivots[i:] if t.price <= bound]
            if len(window) < settings.zone.min_touches or not any(t.position in major for t in window):
                continue
            for visits, confirmed, updated, broken in _replay_window(window, major, closes, atr, direction, settings):
                zones.append(_zone_evidence(side, visits, major, confirmed, updated, broken,
                                            dates, closes, latest_atr, settings))
    return _distinct(zones), max(0, len(bars) - start), latest_atr
