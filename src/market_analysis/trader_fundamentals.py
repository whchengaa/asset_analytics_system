"""Reported EPS, revenue and equity evidence from the existing statement archive."""
import math

import pandas as pd

from .fundamentals.store import COLUMNS, Store, latest_facts, read_json
from .calendars import utc_timestamp

FIELDS = ("DilutedEPS", "TotalRevenue", "NetIncome", "StockholdersEquity")
PARTS = ("income.quarterly", "income.yearly", "balance.yearly")


def statement_inputs(cache_dir, symbols, cutoff):
    store = Store(cache_dir)
    commits = [
        path.stem for path in store.commits()
        if any(e["dataset"] == "statements" and e.get("market") == "US" and utc_timestamp(e["first_available"]) <= cutoff
               for e in read_json(path)["files"])
    ]
    batches = [frame.loc[frame["part"].isin(PARTS)] for frame in store.facts(
        {"statements"}, cutoff=cutoff, markets=["US"], symbols=symbols, fields=FIELDS, pinned=commits,
    )]
    facts = latest_facts([pd.concat(batches, ignore_index=True)]) if batches else pd.DataFrame(columns=COLUMNS)
    return facts, commits


def _previous(records, period, years):
    comparison = period - pd.DateOffset(years=years)
    return min((day for day in records if abs((day-comparison).days) <= 8),
               default=None, key=lambda day: (abs((day-comparison).days), -day.value))


def _ratio(now, old):
    if now is None or old is None or old.number <= 0 or now.currency != old.currency:
        return math.nan
    if (None if pd.isna(now.methodology) else now.methodology) != (None if pd.isna(old.methodology) else old.methodology):
        return math.nan
    return now.number/old.number - 1


def growth_fields(group):
    group = group.dropna(subset=["number", "period", "currency"]).copy()
    group["period"] = pd.to_datetime(group["period"], errors="coerce")
    group = group.dropna(subset=["period"])
    if group.empty or group["listing"].nunique() != 1 or group["source"].nunique() != 1:
        return {}
    records = {
        key: {row.period: row for row in rows.sort_values("available_at", kind="stable").itertuples()}
        for key, rows in group.groupby(["part", "field"])
    }
    eps = records.get(("income.quarterly", "DilutedEPS"), {})
    rev = records.get(("income.quarterly", "TotalRevenue"), {})
    yr = records.get(("income.yearly", "DilutedEPS"), {})
    earnings, equity = (records.get(key, {}) for key in
                        (("income.yearly", "NetIncome"), ("balance.yearly", "StockholdersEquity")))
    fields = {}
    if eps or rev:
        quarter = max(eps.keys() | rev.keys())
        prior = _previous(eps, quarter, 1)
        fields.update(quarter=quarter.date().isoformat(), eps_yoy=_ratio(eps.get(quarter), eps.get(prior)),
                      sales_yoy=_ratio(rev.get(quarter), rev.get(_previous(rev, quarter, 1))))
        prior_quarter = max((day for day in eps if 75 <= (quarter-day).days <= 105), default=None)
        if prior_quarter:
            fields["prior_eps_yoy"] = _ratio(eps[prior_quarter], eps.get(_previous(eps, prior_quarter, 1)))
        fields["eps_turnaround"] = bool(quarter in eps and prior in eps and eps[quarter].number > 0 >= eps[prior].number)
    if yr:
        year = max(yr)
        annual_periods = [year, *(_previous(yr, year, n) for n in (1, 2, 3, 4, 5))]
        for idx in range(3):
            fields[f"annual_eps_yoy_{idx+1}"] = _ratio(yr.get(annual_periods[idx]), yr.get(annual_periods[idx+1]))
        for span in (5, 3):
            growth = _ratio(yr[year], yr.get(annual_periods[span]))
            if math.isfinite(growth) and growth > -1 and all(annual_periods[:span+1]):
                fields.update(eps_cagr=(1+growth)**(1/span)-1, eps_cagr_years=span)
                break
        prior_year = _previous(equity, year, 1)
        if year in earnings and year in equity and prior_year in equity:
            income, current, previous = earnings[year], equity[year], equity[prior_year]
            if income.currency == current.currency == previous.currency and min(current.number, previous.number) > 0:
                fields["roe_proxy"] = income.number / ((current.number+previous.number)/2)
        fields["fiscal_year"] = year.date().isoformat()
    return fields
