"""Frozen weekly momentum signal inputs and candidate preparation."""
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re

import numpy as np
import pandas as pd

from ..calendars import MarketClock
from ..paths import run_root
from ..prices import repair_split_prices
from .portfolio import split_factors
from .ranking import ranked_candidates

PREVIOUS = run_root("backtests") / "2026-12-09_us-tenfold-entries"
SHARES = run_root("backtests") / "2026-12-10_us-spy-regime-historical-shares/inputs/validated-share-observations.parquet"
DAYS = MarketClock("2026-12-05T09:00:00Z", "2012-01-01", 15).sessions("US", "2012-01-01", "2026-12-04")
WEEKS = DAYS.to_series().groupby(DAYS.to_period("W-FRI")).last()
WIDX = DAYS.get_indexer(WEEKS)

def data_sources():
    roster = pd.read_csv(PREVIOUS / "inputs/roster.csv", keep_default_na=False)
    roster = roster[~roster.symbol.isin(["GOOGL"])]
    caps = {}
    companies = json.loads((PREVIOUS / "inputs/cmc.json").read_bytes())["companies"]
    for company in companies.values():
        symbol = company["ticker"] or (re.findall(r"\(([^()]+)\) - Market capitalization", company["name"]) or [""])[0]
        caps[symbol.replace(".", "-")] = company["yearend_marketcap_usd"]
    shares = pd.read_parquet(SHARES, columns=["symbol", "period", "shares"])
    return roster, caps, {symbol: group for symbol, group in shares.groupby("symbol", sort=False)}


YRCLOSES = DAYS.to_series().groupby(DAYS.year).last()


def frame(item):
    symbol, path, digest, cap_points, share_points = item
    raw = Path(path).read_bytes()
    if sha256(raw).hexdigest() != digest:
        raise ValueError(f"Price object changed for {symbol}")
    raw, _ = repair_split_prices(pd.read_parquet(BytesIO(raw), use_threads=False))
    if symbol == "CHRD":
        raw = raw.loc["2020-11-20":]
    bars = raw.reindex(DAYS)
    close = bars.Close
    # Delay dated observations one month and reject estimates with no price anchor.
    lagged_cap = pd.Series(np.nan, index=DAYS)
    for year, cap in cap_points.items():
        if int(year) not in YRCLOSES or int(year) > 2025 or cap<=0:
            continue
        through = YRCLOSES.at[int(year)]
        px = close.at[through]
        if np.isfinite(px) and px>0:
            level = close.loc[pd.Timestamp(int(year)+1, 2, 1):pd.Timestamp(int(year)+2,1,31)]
            lagged_cap.loc[level.index] = cap*level/px
    dated_cap = pd.Series(np.nan, index=DAYS)
    if share_points is not None and not share_points.empty:
        points = share_points.sort_values("period")
        splits = split_factors(raw).reindex(pd.DatetimeIndex(points.period), method="ffill")
        share_value = pd.Series(points.shares.to_numpy()*splits.to_numpy(), index=points.period + pd.Timedelta(days=30))
        share_value = share_value[~share_value.index.duplicated(keep=False)]
        dated_cap = close*share_value.reindex(DAYS, method="ffill", tolerance="150D")

    day_return = close.pct_change(fill_method=None)
    momentum = [close.pct_change(day, fill_method=None) for day in [21, 63, 126]]
    prior = close.shift(21)/close.shift(252)-1.
    average = [close.rolling(n).mean() for n in (20,50,200)]
    trend = (close > average[1]) & (average[1] > average[2]) & (average[2]>average[2].shift(20))
    near = close/close.rolling(252).max()
    liquid = (bars.Close*bars.Volume).rolling(20).mean() >= 1.e7
    vol = day_return.rolling(63).std()
    first63 = close.rolling(63).max().shift(1)
    reclaim = (close >= average[1]) & (close < average[2]*1.15) & (near < .90) & (near > .50)
    return (
        np.array(bars[["Open", "Low", "High", "Close"]], dtype="float32").T,
        np.stack([
            momentum[1].where(trend & near.ge(.90)),
            momentum[2].where(trend & near.ge(.90)),
            prior.where(trend & near.ge(.90)),
            (.25*momentum[0]+.45*momentum[1]+.30*momentum[2]).where(trend & near.ge(.90)),
            ((.45*momentum[1]+.55*momentum[2])/vol.clip(lower=.012)).where(trend & near.ge(.90)),
            momentum[2].where(trend & (close>=first63) & (close/average[1] < 1.18)),
            (momentum[0]-.6*momentum[2]).where(reclaim & momentum[0].gt(.12)),
            momentum[1].where((close>average[0]) & (close>average[1]) & near.ge(.80)),
        ]).astype("float32")[:,WIDX],
        np.stack([lagged_cap.where(liquid), dated_cap.where(liquid), pd.Series(2.e9,index=DAYS).where(liquid)]).astype("float32")[:,WIDX],
    )


def select_candidates(scores, caps, max_count=48):
    schedule = np.full((len(DAYS), max_count), -1, dtype="int32")
    schedule[WIDX] = ranked_candidates(scores, max_count, caps >= 1.e9)
    return schedule
