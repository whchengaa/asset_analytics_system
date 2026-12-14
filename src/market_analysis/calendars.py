"""Completed daily sessions, weekly bars and US extended-hours windows."""
from __future__ import annotations

from threading import Lock

import pandas as pd
from .constants import MARKETS

_CALENDAR_FACTORY_LOCK = Lock()
REGIONAL_SESSION_CLOSURES = {
    "KR": ("2026-06-03", "2026-07-17"),
    "TW": ("2026-07-10",),
}


def utc_timestamp(value=None):
    stamp = pd.Timestamp(value) if value is not None else pd.Timestamp.now(tz="UTC")
    if stamp.tzinfo is None:
        raise ValueError("as_of must include a timezone, e.g. 2026-10-24T08:00:00+08:00.")
    return stamp.tz_convert("UTC")


class MarketClock:
    """Local exchange session dates with UTC closes, including early closes/holidays."""

    def __init__(self, now, history_start, close_delay_minutes=60):
        self.now = utc_timestamp(now)
        self.cutoff = self.now - pd.Timedelta(minutes=close_delay_minutes)
        self.start = pd.Timestamp(history_start).normalize() - pd.Timedelta(days=15)
        self.end = self.now.tz_localize(None).normalize() + pd.Timedelta(days=14)
        self._schedules = {}
        self._earliest_calendar_dates = {}
        self._completed_weeks = {}

    def schedule(self, market, start=None, end=None):
        if market in {"CRYPTO", "FX"}:
            dates = pd.date_range(
                start if start is not None else self.start, end if end is not None else self.end,
                freq="D" if market == "CRYPTO" else "B"
            )
            return pd.DataFrame({"close": (dates + pd.Timedelta(days=1)).tz_localize("UTC")}, index=dates)
        lower = min(self.start, pd.Timestamp(start)) if start is not None else self.start
        upper = max(self.end, pd.Timestamp(end)) if end is not None else self.end
        cached = self._schedules.get(market)
        if cached is None or lower < cached[0] or upper > cached[1]:
            import exchange_calendars as xcals

            name = MARKETS[market][0]
            # XSHE is not exposed by all versions. Mainland stock exchanges share
            # the same holiday/session-close schedule; use XSHG for Shenzhen then.
            if name == "XSHE" and name not in xcals.get_calendar_names():
                name = "XSHG"
            # Calendar construction uses shared holiday state. In particular,
            # building XKRX in parallel can misalign the dates and session closes.
            with _CALENDAR_FACTORY_LOCK:
                default = xcals.get_calendar(name)
                first, final = default.bound_min(), default.bound_max()
                if first is not None:
                    lower = max(first, lower)
                if final is not None:
                    today = self.now.tz_convert(MARKETS[market][1]).tz_localize(None).normalize()
                    if today > final:
                        raise ValueError(f"{market} calendar is only supported through {final.date()}")
                    upper = min(final, upper)
                cal = xcals.get_calendar(name, start=lower, end=upper)
            self._earliest_calendar_dates[market] = cal.bound_min()
            schedule = cal.schedule.copy()
            schedule.index = pd.DatetimeIndex(schedule.index).tz_localize(None).normalize()
            if "close" not in schedule:
                schedule = schedule.rename(columns={"market_close": "close"})
            schedule["close"] = pd.to_datetime(schedule["close"], utc=True)
            self._schedules[market] = (lower, upper, schedule)
        return self._schedules[market][2]

    def session_coverage_start(self, market, start):
        if market in {"CRYPTO", "FX"}:
            return start
        if market not in self._earliest_calendar_dates:
            self.schedule(market)
        earliest = self._earliest_calendar_dates.get(market)
        return start if earliest is None else max(start, earliest)

    def latest_completed(self, market):
        schedule = self.schedule(market)
        completed = schedule.loc[schedule["close"] <= self.cutoff]
        if completed.empty:
            raise ValueError(f"No completed sessions in calendar {market}.")
        return completed.index[-1]

    def us_extended_window(self):
        """Return the relevant extended session and its UTC boundaries."""
        schedule = self.schedule("US")
        timezone = MARKETS["US"][1]
        day = self.now.tz_convert(timezone).tz_localize(None).normalize()
        if day in schedule.index:
            session = schedule.loc[day]
            opening = pd.to_datetime(session["open" if "open" in schedule else "market_open"], utc=True)
            if opening <= self.now < session["close"]:
                return None
            pre_open = (day + pd.Timedelta(hours=4)).tz_localize(timezone)
            if pre_open <= self.now < opening:
                return "Pre", pre_open.tz_convert("UTC"), opening
        closed = schedule.loc[schedule["close"] <= self.now]
        if closed.empty:
            return None
        post_end = (closed.index[-1] + pd.Timedelta(hours=20)).tz_localize(timezone).tz_convert("UTC")
        if post_end <= self.now - pd.Timedelta(days=4):
            return None
        return "Post", closed["close"].iloc[-1], post_end

    def sessions(self, market, start, end):
        if pd.Timestamp(start) > pd.Timestamp(end):
            return pd.DatetimeIndex([])
        return self.schedule(market, start, end).loc[start:end].index

    def completed_weeks(self, market, rule, first_week=None):
        start = first_week - pd.Timedelta(days=6) if first_week is not None else self.start
        start = min(self.start, start)
        key = market, rule
        previous = self._completed_weeks.get(key)
        if previous is None or previous[0] > start:
            schedule = self.schedule(market, start)
            grouped = schedule.assign(session=schedule.index).resample(rule)
            weeks = grouped.agg(close=("close", "last"), session=("session", "last"), sessions=("session", "count"))
            previous = start, weeks.loc[weeks["close"].le(self.cutoff)]
            self._completed_weeks[key] = previous
        return previous[1]

    def week_complete(self, market, week_end):
        schedule = self.schedule(market, week_end - pd.Timedelta(days=6), week_end)
        week = schedule.loc[week_end - pd.Timedelta(days=6) : week_end]
        return not week.empty and week["close"].iloc[-1] <= self.cutoff
