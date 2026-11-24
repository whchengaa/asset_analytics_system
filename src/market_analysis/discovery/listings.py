"""Exchange-directory scope and listing-level cache reconciliation."""
from collections import defaultdict
from dataclasses import replace

from ..listing_sources import load_listings
from ..universe_config import load_universe_config
from .inputs import available


STOCK_KINDS = {"equity", "adr", "reit", "preferred"}


def us_listings(settings, cutoff):
    policy = load_universe_config(settings.root / "config/universe.toml").discovery
    rows, sources = load_listings("US", settings.root / "data/universe",
                                  replace(policy, allow_stale_sources=True), now=cutoff)
    if any(not available(s["captured_at"], cutoff) for s in sources):
        raise ValueError("The saved US directory revision postdates the analysis cutoff")
    eligible, unknown = defaultdict(list), []
    for row in rows:
        if row["kind"] in STOCK_KINDS | {"etf"} or (row["kind"] == "unresolved" and
                                                   row.get("unresolved_reason") == "classification"):
            eligible[row["symbol"]].append(row)
        elif row["kind"] == "unresolved":
            kind = row.get("directory_kind")
            if kind != "excluded":
                unknown.append(row)
                if kind in STOCK_KINDS | {"etf"}:
                    eligible[row["symbol"]].append({**row, "kind": kind})
    return dict(eligible), sources, unknown


def listing_asset(records, cached_kind=None):
    known = {"stock" if r["kind"] in STOCK_KINDS else "etf"
             for r in records if r["kind"] != "unresolved"}
    if len(known) == 1:
        return known.pop()
    if not known and cached_kind in {"stock", "etf"}:
        return cached_kind
    return None
