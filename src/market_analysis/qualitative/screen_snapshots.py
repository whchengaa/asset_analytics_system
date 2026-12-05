"""Persist and query reproducible screen intersections and dated ranking snapshots."""

from datetime import date, datetime, timezone
import json
from math import isfinite

from .store import canonical, digest, transaction

SCHEMA = """
CREATE TABLE IF NOT EXISTS screen_snapshots (
    id TEXT PRIMARY KEY, report_date TEXT NOT NULL, research_cutoff TEXT NOT NULL,
    payload TEXT NOT NULL, digest TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS screen_runs (
    snapshot_id TEXT NOT NULL REFERENCES screen_snapshots(id), id TEXT NOT NULL,
    effective_date TEXT NOT NULL, source TEXT NOT NULL, excludes TEXT,
    PRIMARY KEY(snapshot_id,id),
    FOREIGN KEY(snapshot_id,excludes) REFERENCES screen_runs(snapshot_id,id) DEFERRABLE INITIALLY DEFERRED
);
CREATE TABLE IF NOT EXISTS screen_listings (
    snapshot_id TEXT NOT NULL REFERENCES screen_snapshots(id), listing_id TEXT NOT NULL,
    symbol TEXT NOT NULL, exchange TEXT NOT NULL, issuer_id TEXT, name TEXT NOT NULL,
    PRIMARY KEY(snapshot_id,listing_id), UNIQUE(snapshot_id,exchange,symbol)
);
CREATE TABLE IF NOT EXISTS screen_members (
    snapshot_id TEXT NOT NULL, screen_id TEXT NOT NULL, listing_id TEXT NOT NULL, chart TEXT,
    PRIMARY KEY(snapshot_id,screen_id,listing_id),
    FOREIGN KEY(snapshot_id,screen_id) REFERENCES screen_runs(snapshot_id,id),
    FOREIGN KEY(snapshot_id,listing_id) REFERENCES screen_listings(snapshot_id,listing_id)
);
CREATE INDEX IF NOT EXISTS screen_members_listing ON screen_members(snapshot_id,listing_id,screen_id);
CREATE TABLE IF NOT EXISTS screen_ranking_snapshots (
    snapshot_id TEXT NOT NULL, selection TEXT NOT NULL, listing_id TEXT NOT NULL, sector TEXT NOT NULL,
    market_cap_usd REAL, cap_source TEXT NOT NULL, rank_tiebreak INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(snapshot_id,selection,listing_id),
    FOREIGN KEY(snapshot_id,listing_id) REFERENCES screen_listings(snapshot_id,listing_id)
);
"""


def open_screen_schema(conn):
    conn.executescript(SCHEMA)


def utc_stamp(value):
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError("Research cutoff needs an explicit timezone")
    return stamp.astimezone(timezone.utc).isoformat(timespec="microseconds")


def listing_key(exchange, symbol):
    return f"{exchange}:{symbol}"


def _unique(rows, key, label):
    indexed = {row[key]: row for row in rows}
    if len(indexed) != len(rows):
        raise ValueError(f"Duplicate {label}")
    return indexed


def capture_snapshot(conn, snapshot):
    """Import a frozen manifest and reject same-ID revisions."""
    open_screen_schema(conn)
    saved = canonical(snapshot)
    checksum = digest(saved)
    day = date.fromisoformat(snapshot["report_date"]).isoformat()
    cutoff = utc_stamp(snapshot["research_cutoff"])
    run_by_id = _unique(snapshot["screens"], "id", "screen")
    listing_by_id = _unique(snapshot["listings"], "listing_id", "listing")
    for identity, listing in listing_by_id.items():
        if identity != listing_key(listing["exchange"], listing["symbol"]):
            raise ValueError(f"Invalid listing identity {identity}")
    membership = {}
    for name, run in run_by_id.items():
        date.fromisoformat(run["effective_date"])
        rows = _unique(run["members"], "listing_id", "screen member")
        if set(rows).difference(listing_by_id):
            raise ValueError(f"Unrecognized listing in {name}")
        membership[name] = rows
    for name, run in run_by_id.items():
        omitted = run.get("excludes")
        if omitted and (omitted not in membership or membership[name].keys() & membership[omitted].keys()):
            raise ValueError(f"Exclusion violated by {name}")
    rankings, selections = [], set()
    for item in snapshot["ranking_snapshots"]:
        names = item.get("screens", [])
        signature = ",".join(sorted(set(names)))
        if len(names) != len(set(names)) or not set(names).issubset(run_by_id):
            raise ValueError("Invalid ranked screen selection")
        if signature in selections:
            raise ValueError("Duplicate ranking snapshot selection")
        selections.add(signature)
        members = set(listing_by_id).intersection(*(set(membership[name]) for name in names))
        cards = _unique(item["rows"], "listing_id", "ranked listing")
        if set(cards) != members:
            raise ValueError(f"Ranking snapshot does not cover the full intersection {signature}")
        for row in cards.values():
            amount = row.get("market_cap_usd")
            if amount is not None and (not isfinite(amount) or amount <= 0):
                raise ValueError(f"Invalid market cap for {row['listing_id']}")
            rankings.append((snapshot["id"], signature, row["listing_id"], row["sector"],
                             amount, row["cap_source"], row.get("rank_tiebreak", 0)))
    if "" not in selections:
        raise ValueError("A baseline ranking snapshot is required")
    with transaction(conn):
        prior = conn.execute("SELECT digest FROM screen_snapshots WHERE id=?", (snapshot["id"],)).fetchone()
        if prior:
            if prior[0] != checksum:
                raise ValueError(f"Screen snapshot {snapshot['id']} is immutable")
            return False
        conn.execute("INSERT INTO screen_snapshots VALUES (?,?,?,?,?)", (snapshot["id"], day, cutoff, saved, checksum))
        conn.executemany("INSERT INTO screen_runs VALUES (?,?,?,?,?)",
                         ((snapshot["id"], name, run["effective_date"], canonical(run["source"]), run.get("excludes"))
                          for name, run in run_by_id.items()))
        conn.executemany("INSERT INTO screen_listings VALUES (?,?,?,?,?,?)",
                         ((snapshot["id"], r["listing_id"], r["symbol"], r["exchange"], r.get("issuer_id"), r["name"])
                          for r in listing_by_id.values()))
        conn.executemany("INSERT INTO screen_members VALUES (?,?,?,?)",
                         ((snapshot["id"], name, lid, canonical(row["chart"]) if row.get("chart") else None)
                          for name, rows in membership.items() for lid, row in rows.items()))
        conn.executemany("INSERT INTO screen_ranking_snapshots VALUES (?,?,?,?,?,?,?)", rankings)
    return True


def select_screen(conn, snapshot_id, names):
    """Return listing intersection ordered by sector and the saved USD market cap."""
    selected = sorted(set(names))
    if not selected or len(selected) != len(names):
        raise ValueError("Select at least one distinct screen")
    runs = list(conn.execute("SELECT * FROM screen_runs WHERE snapshot_id=? ORDER BY id", (snapshot_id,)))
    if set(selected).difference(row["id"] for row in runs):
        raise ValueError(f"Unknown screen in snapshot {snapshot_id}")
    record = conn.execute("SELECT * FROM screen_snapshots WHERE id=?", (snapshot_id,)).fetchone()
    signature = ",".join(selected)
    entries = conn.execute("""
        WITH selected AS (
            SELECT listing_id FROM screen_members
            WHERE snapshot_id=? AND screen_id IN (SELECT value FROM json_each(?))
            GROUP BY listing_id HAVING count(*)=?
        )
        SELECT l.listing_id,l.symbol,l.exchange,l.name,l.issuer_id,r.sector,r.market_cap_usd,r.cap_source,
               (SELECT json_group_object(m.screen_id,json(m.chart)) FROM screen_members m
                WHERE m.snapshot_id=l.snapshot_id AND m.listing_id=l.listing_id) AS charts
        FROM selected s JOIN screen_listings l ON l.snapshot_id=? AND l.listing_id=s.listing_id
        LEFT JOIN screen_ranking_snapshots exact ON exact.snapshot_id=l.snapshot_id AND exact.listing_id=l.listing_id
                AND exact.selection=?
        JOIN screen_ranking_snapshots r ON r.snapshot_id=l.snapshot_id AND r.listing_id=l.listing_id
                AND r.selection=coalesce(exact.selection,'')
        ORDER BY CASE r.sector WHEN 'Unclassified' THEN 1 WHEN 'Blank-check Companies' THEN 1 ELSE 0 END,
                 r.sector,r.market_cap_usd DESC NULLS LAST,r.rank_tiebreak,l.symbol,l.exchange
    """, (snapshot_id, canonical(selected), len(selected), snapshot_id, signature)).fetchall()
    return {
        "snapshot_id": snapshot_id, "report_date": record["report_date"], "research_cutoff": record["research_cutoff"],
        "screens": [{**dict(row), "source": json.loads(row["source"])} for row in runs if row["id"] in selected],
        "listings": [{**dict(row), "charts": json.loads(row["charts"])} for row in entries],
    }
