"""Coverage-aware cohorts and same-market, leave-one-issuer-out comparisons."""
from collections import defaultdict
import math

import numpy as np
import pandas as pd

from ..metrics import MARKET_CAP_USD
from .inputs import fingerprint
from .settings import TRADE_ASSETS


def basket(frame, coverage):
    if frame.shape[1] == 0:
        return pd.Series(np.nan, index=frame.index)
    return frame.mean(axis=1).where(frame.count(axis=1) >= math.ceil(frame.shape[1] * coverage))


def cohorts(membership, observations):
    groups, candidates = defaultdict(dict), defaultdict(list)
    for symbol, row in membership.items():
        market, kind = row["market"], row["asset_type"]
        if kind in TRADE_ASSETS:
            candidates[market, kind, row["issuer"]].append(symbol)
    for (market, kind, issuer), listings in candidates.items():
        symbol = min(listings, key=lambda s: (
            observations[s]["status"] != "fresh", membership[s]["sector"] == "unknown",
            membership[s]["cap_band"] == "unclassified", -observations[s].get("usable_bars", 0), s))
        row = membership[symbol]
        groups[market, kind, "market", "", "", ""][issuer] = symbol
        if kind == "stock":
            sector, industry = row["sector"], row["industry"]
            cap = row.get("analysis_cap_band", row["cap_band"])
            if sector != "unknown":
                groups[market, kind, "sector", sector, "", ""][issuer] = symbol
                groups[market, kind, "sector_size", sector, "", cap][issuer] = symbol
                if industry != "unknown":
                    groups[market, kind, "industry", sector, industry, ""][issuer] = symbol
                    groups[market, kind, "industry_size", sector, industry, cap][issuer] = symbol
        else:
            category = (row["crypto_category"] if kind == "crypto" else
                        " / ".join(row[k] for k in ("exposure_asset_class", "geography", "exposure")))
            if category != "unknown" and category != "unknown / unknown / unknown":
                groups[market, kind, "exposure", category, "", ""][issuer] = symbol
    return {key: dict(sorted(issuers.items())) for key, issuers in sorted(groups.items())}


def make_benchmarks(settings, panels, membership, observations, groups):
    benchmarks, metadata = {}, {}
    for market, panel in panels.items():
        symbol = settings["benchmarks"].get(market)
        kind = "crypto" if market == "CRYPTO" else "stock"
        fallback = groups.get((market, kind, "market", "", "", ""), {})
        benchmark = membership.get(symbol, {})
        if (symbol in panel and benchmark.get("market") == market and benchmark.get("asset_type") in {"index", "crypto"}
                and observations[symbol]["status"] == "fresh"):
            benchmarks[market] = panel[symbol]
            metadata[market] = {"id": symbol, "kind": "verified_cached_benchmark", "market": market,
                                "currency": benchmark["currency"], "returns": observations[symbol]["returns"],
                                "session": observations[symbol]["date"]}
        else:
            comparison = basket(panel.reindex(columns=list(fallback.values())), settings["coverage"])
            benchmarks[market] = comparison
            metadata[market] = {"id": f"{market}:{kind}:equal_weight", "kind": "equal_weight_local_comparison",
                                "market": market, "currency": "local returns", "members": fallback, "returns": {}}
            if len(fallback) >= settings["min_issuers"] and not comparison.empty:
                names = settings["crypto_windows"] if kind == "crypto" else settings["stock_windows"]
                for n in names:
                    tail = comparison.iloc[-n:]
                    if len(tail) == n and tail.notna().all():
                        metadata[market]["returns"][str(n)] = float((tail + 1).prod() - 1)
    return benchmarks, metadata


def coverage_state(count, usable, settings):
    if usable < settings["coverage"] * count:
        return "incomplete"
    return "small_cohort" if count < settings["min_issuers"] else "normal"


def compare_groups(settings, membership, observations, groups, panels, benchmarks, previous):
    past = {(row["id"], row["window"]): row for row in previous}
    output, series, metadata = [], defaultdict(dict), {}
    for key, issuers in groups.items():
        market, kind, level, sector, industry, cap = key
        group_id = "|".join(key)
        symbols = list(issuers.values())
        count = len(symbols)
        panel = panels[market].reindex(columns=symbols)
        series[market][group_id] = basket(panel, settings["coverage"])
        metadata[group_id] = {"market": market, "asset_type": kind, "level": level, "sector": sector,
                              "industry": industry, "cap_band": cap, "members": issuers, "id": group_id,
                              "membership_sha256": fingerprint(issuers)}
        known = sum(membership[s]["sector"] != "unknown" for s in symbols)
        industry_known = sum(membership[s]["industry"] != "unknown" for s in symbols)
        cap_known = sum(membership[s]["cap_band"] != "unclassified" for s in symbols)
        windows = settings["crypto_windows"] if kind == "crypto" else settings["stock_windows"]
        fresh = [s for s in symbols if observations[s]["status"] == "fresh"]
        event_rows = [observations[s]["daily"] for s in fresh if "daily" in observations[s]]
        for name, n in zip(("day", "week", "month", "quarter", "six_months", "year"), windows):
            w = str(n)
            values = {s: observations[s]["returns"][w] for s in fresh if observations[s]["returns"].get(w) is not None}
            covered = len(values)
            r = np.array(list(values.values()))
            benchmark = benchmarks[market]["returns"].get(w)
            weights = {s: membership[s].get("capitalization", {}).get(MARKET_CAP_USD)
                       for s in values if membership[s]["cap_band"] != "unclassified"}
            valid_weights = {s: w for s, w in weights.items() if w and w > 0}
            weight_available = bool(valid_weights) and len(valid_weights) / count >= settings["coverage"]
            volume = {s: observations[s]["relative_volume"] for s in values
                      if observations[s]["relative_volume"] is not None}
            contributions = np.abs(r)
            row = {**metadata[group_id], "window": n, "horizon": name, "count": count, "usable": covered,
                   "coverage": covered / count, "status": coverage_state(count, covered, settings),
                   "sector_coverage": known / count if kind == "stock" else None,
                   "industry_coverage": industry_known / count if kind == "stock" else None,
                   "cap_coverage": cap_known / count if kind == "stock" else None,
                   "event_coverage": len(event_rows) / count, "weight_coverage": len(valid_weights) / count,
                   "volume_coverage": len(volume) / count,
                   "median_return": float(np.median(r)) if covered else None,
                   "equal_weight_return": float(r.mean()) if covered else None,
                   "cap_weight_return": (sum(values[s] * w for s, w in valid_weights.items()) / sum(valid_weights.values())
                                         if weight_available else None),
                   "advancing": float((r > 0).mean()) if covered else None,
                   "outperforming": float((r > benchmark).mean()) if covered and benchmark is not None else None,
                   "median_relative_volume": float(np.median(list(volume.values()))) if volume else None,
                   "high_volume_advancing": (sum(values[s] > 0 and v >= settings["relative_volume"] for s, v in volume.items())
                                             / len(volume) if volume else None),
                   "high_volume_declining": (sum(values[s] < 0 and v >= settings["relative_volume"] for s, v in volume.items())
                                             / len(volume) if volume else None),
                   "top_three_absolute_contribution": float(np.sort(contributions)[-3:].sum() / contributions.sum())
                   if covered and contributions.sum() else None,
                   "benchmark": benchmarks[market]["id"]}
            for event in ("breakout", "breakdown", "reclaim"):
                row[event] = sum(e[event] for e in event_rows) / len(event_rows) if event_rows else None
            before = past.get((group_id, n))
            if before:
                previous_issuers = before["members"]
                additions = sorted(set(issuers) - previous_issuers.keys())
                removals = sorted(set(previous_issuers) - issuers.keys())
                shared = set(issuers) & previous_issuers.keys()
                listing_changes = sorted(i for i in shared if previous_issuers[i] != issuers[i])
                matched = sorted(i for i in shared if i in before["returns_by_issuer"] and issuers[i] in values
                                 and i not in listing_changes)
                row["changes"] = {"additions": additions, "removals": removals, "listing_changes": listing_changes,
                                  "matched_issuers": len(matched),
                                  "matched_return_change": (float(np.mean([values[issuers[i]] - before["returns_by_issuer"][i]
                                                                          for i in matched])) if matched else None),
                                  "advance_breadth_change": (row["advancing"] - before["advancing"]
                                                             if row["advancing"] is not None and before["advancing"] is not None
                                                             and not (additions or removals or listing_changes) else None)}
            row["returns_by_issuer"] = {i: values[s] for i, s in issuers.items() if s in values}
            output.append(row)
    return output, {m: pd.DataFrame(x) for m, x in series.items()}, metadata


def peer_context(settings, membership, panels, groups):
    peers, definitions = defaultdict(dict), {}
    for symbol, row in membership.items():
        market, kind, sector, industry = (row[k] for k in ("market", "asset_type", "sector", "industry"))
        panel = panels.get(market)
        if kind != "stock" or sector == "unknown" or panel is None or symbol not in panel:
            continue
        group = groups.get((market, kind, "industry", sector, industry, ""), {})
        scope = "industry"
        if len(group) < 3:
            group = groups.get((market, kind, "sector", sector, "", ""), {})
            scope = "sector"
        neighbors = [listing for issuer, listing in group.items() if issuer != row["issuer"]]
        if len(neighbors) < 2:
            continue
        peers[market][symbol] = basket(panel.reindex(columns=neighbors), settings["coverage"])
        definitions[symbol] = {"scope": scope, "members": neighbors, "sha256": fingerprint(neighbors)}
    return {m: pd.DataFrame(x) for m, x in peers.items()}, definitions
