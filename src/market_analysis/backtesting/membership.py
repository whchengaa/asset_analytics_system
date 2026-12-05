"""Dated listing-identity records supplied by a historical universe provider."""
from collections import defaultdict

import pandas as pd

from ..calendars import utc_timestamp
from .config import day, symbol


def load_membership(path, cutoff):
    frame = pd.read_csv(path, dtype=str, keep_default_na=False)
    required = {"listing_id", "symbol", "effective_from", "available_at", "status"}
    if not required.issubset(frame):
        raise ValueError(f"Historical membership requires {sorted(required)}")
    records = []
    for row in frame.itertuples(index=False):
        available = utc_timestamp(row.available_at)
        if not row.listing_id or row.status not in {"active", "inactive", "delisted"}:
            raise ValueError("Membership requires a listing_id and active, inactive or delisted status")
        if available <= cutoff:
            records.append(dict(listing_id=row.listing_id, symbol=symbol(row.symbol),
                                effective_from=day(row.effective_from).date().isoformat(),
                                available_at=available.isoformat(), status=row.status))
    records.sort(key=lambda row: (row["listing_id"], row["effective_from"], row["available_at"]))
    unique = {(r["listing_id"], r["effective_from"], r["available_at"]) for r in records}
    if len(unique) != len(records):
        raise ValueError("Ambiguous membership revisions at the same effective and availability times")
    return records


class Membership:
    def __init__(self, records):
        self.by_listing = defaultdict(list)
        self.ids = defaultdict(set)
        for row in records:
            self.by_listing[row["listing_id"]].append(
                (pd.Timestamp(row["effective_from"]), pd.Timestamp(row["available_at"]), row))
            self.ids[row["symbol"]].add(row["listing_id"])

    def eligible(self, ticker, session, stamp):
        active = []
        for listing in sorted(self.ids[ticker]):
            rows = [(day, time, row) for day, time, row in self.by_listing[listing]
                    if day <= session and time <= stamp]
            if rows:
                _, _, latest = max(rows, key=lambda entry: entry[:2])
                if latest["symbol"] == ticker and latest["status"] == "active":
                    active.append(listing)
        if len(active) > 1:
            raise ValueError(f"Multiple active listings use {ticker} on {session}")
        return active[0] if active else None
