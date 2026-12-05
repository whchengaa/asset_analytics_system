"""Deterministic category selection, provenance and offline coverage preview."""

from collections import Counter
import hashlib
import json
from pathlib import Path

from .listing_sources import load_listings
from .paths import PROJECT_DIR
from .utils import atomic_json


def select_universe(config, *, root=None, refresh=False, fetch=None):
    root = Path(root or PROJECT_DIR / "data/universe")
    selected, listings, provenance, unresolved = {}, {}, [], []
    review_path = root / "classification_reviews.json"
    reviews = json.loads(review_path.read_text()).get("records", {}) if review_path.exists() else {}
    reviewed_kinds = {}

    def effective_kind(row):
        """Apply reviewed types only while current Yahoo identity confirms them."""
        symbol = row["symbol"]
        if symbol in reviewed_kinds:
            return reviewed_kinds[symbol]
        kind = row["kind"]
        review = reviews.get(symbol, {})
        reviewed_type = review.get("asset_type")
        if (reviewed_type in {"etf", "equity"} and review.get("market") == row["market"]
                and kind in {"equity", "adr", "reit", "etf", "unresolved"}
                and row.get("unresolved_reason") != "symbol_mapping"):
            from .calendars import utc_timestamp
            from .instruments import instrument_from_yahoo
            cache = root.parent / "market_cache/yahoo/instrument_metadata" / (symbol + ".json")
            try:
                identity = json.loads(cache.read_text())
                item = instrument_from_yahoo(symbol, "", identity["yahoo"])
                age = utc_timestamp() - utc_timestamp(identity["fetched_at"])
                actual = {"stock": "equity"}.get(item.asset_type, item.asset_type)
                if (identity["symbol"] == symbol and item.market == row["market"]
                        and actual == reviewed_type and 0 <= age.total_seconds() <= 30 * 86400):
                    kind = reviewed_type
            except (OSError, ValueError, KeyError, TypeError):
                pass
        reviewed_kinds[symbol] = kind
        return kind

    def add(symbol, name, market, asset_type, source, group, mode):
        row = selected.setdefault(
            symbol,
            dict(
                symbol=symbol,
                name=name,
                market=market,
                asset_type=asset_type,
                groups=[],
                sources=[],
                explicit=False,
                validation="candidate",
            ),
        )
        if row["market"] and market and (row["market"], row["asset_type"]) != (market, asset_type):
            # Yield indices are intentionally a distinct semantic asset type.
            raise ValueError(f"Conflicting market/asset definitions for {symbol}")
        if group not in row["groups"]:
            row["groups"].append(group)
        if source not in row["sources"]:
            row["sources"].append(source)
        row["explicit"] |= mode == "list"

    for name, group in config.groups.items():
        if not group.enabled:
            continue
        if group.mode == "list":
            for symbol in group.symbols:
                add(symbol, symbol, group.market, group.asset_type, "config", name, "list")
            continue
        if group.market not in listings:
            kwargs = dict(fetch=fetch) if fetch else {}
            asset_types = {g.asset_type for g in config.groups.values()
                           if g.enabled and g.mode == "all_listed" and g.market == group.market}
            listings[group.market], sources = load_listings(
                group.market, root, config.discovery, refresh=refresh, asset_types=asset_types, **kwargs
            )
            provenance.extend(sources)
        kinds = {"etf"} if group.asset_type == "etf" else {"equity"}
        if group.asset_type == "equity":
            for kind, flag in (
                ("adr", group.include_adrs),
                ("reit", group.include_reits),
                ("preferred", group.include_preferred),
            ):
                if flag:
                    kinds.add(kind)
        for row in listings[group.market]:
            if row["kind"] == "unresolved":
                unresolved.append(row)
            kind = effective_kind(row)
            candidate = (
                group.market == "US" and group.asset_type == "equity"
                and kind == "unresolved"
                and row.get("unresolved_reason") == "classification"
            )
            if kind in kinds or candidate:
                add(
                    row["symbol"],
                    row["name"],
                    row["market"],
                    group.asset_type,
                    row["source"],
                    name,
                    "all_listed",
                )
                details = selected[row["symbol"]].setdefault("source_records", [])
                if kind != row["kind"]:
                    selected[row["symbol"]]["classification_review"] = reviews[row["symbol"]]
                if candidate:
                    selected[row["symbol"]]["classification_note"] = (
                        "Official non-ETF listing lacks a security-class label; equity eligibility requires Yahoo validation"
                    )
                if row not in details:
                    details.append(row)
    for symbol in config.selection.include_symbols:
        if symbol in selected:
            selected[symbol]["explicit"] = True
            selected[symbol]["groups"].append("explicit_additions")
        else:
            add(symbol, symbol, "", "", "config", "explicit_additions", "list")
    excluded = set(config.selection.exclude_symbols)
    rows = [row for symbol, row in sorted(selected.items()) if symbol not in excluded]
    unique_unresolved = {json.dumps(row, sort_keys=True): row for row in unresolved}
    return {
        "selection": rows,
        "sources": provenance,
        "unresolved_listings": list(unique_unresolved.values()),
        "config": config.snapshot(),
    }


def config_hash(config):
    return hashlib.sha256(json.dumps(config.snapshot(), sort_keys=True).encode()).hexdigest()


def preview(payload, *, cache_dir=None):
    from .config import ReportConfig
    from .cache import CacheStore

    cache = CacheStore(ReportConfig(cache_dir=cache_dir)) if cache_dir else CacheStore(ReportConfig())
    rows = []
    for source in payload["selection"]:
        row = dict(source)
        path, meta = cache.paths(row["symbol"])
        row["cached"] = path.exists() and meta.exists()
        if row["cached"]:
            saved = json.loads(meta.read_text())
            row.update(first_date=saved.get("first_date"), last_date=saved.get("last_date"))
        rows.append(row)
    return {
        **payload,
        "selection": rows,
        "summary": {
            "unique_symbols": len(rows),
            "by_group": dict(Counter(g for r in rows for g in r["groups"])),
            "cached": sum(r["cached"] for r in rows),
            "uncached": sum(not r["cached"] for r in rows),
            "unresolved_listings": len(payload["unresolved_listings"]),
        },
    }


def save_selection(payload, folder):
    from .calendars import utc_timestamp

    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / ("selection_" + utc_timestamp().strftime("%Y%m%dT%H%M%S%fZ") + ".json")
    atomic_json(target, payload)
    return target
