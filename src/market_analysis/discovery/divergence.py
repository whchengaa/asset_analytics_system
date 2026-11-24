"""Individual relative departures and independent same-industry clusters."""
from collections import defaultdict
import math

import numpy as np

from .groups import basket
from .events import tag_context
from .inputs import date, fingerprint
from .technical import finite


def robust_departure(spread, position, baseline, coverage):
    history = spread.iloc[max(position - baseline, 0):position].dropna().to_numpy()
    if len(history) < math.ceil(baseline * coverage):
        return None
    median = np.median(history)
    sigma = np.median(np.abs(history - median)) * 1.4826
    return finite((spread.iloc[position] - median) / sigma) if sigma > 0 else None


def opposite_direction(stock_return, peer_return, minimum_peer_move):
    return bool(stock_return * peer_return < 0 and abs(peer_return) >= minimum_peer_move)


def divergences(settings, panels, volumes, peers, definitions, membership, observations, groups, *, calendar=None):
    alerts, clusters, by_symbol = [], [], defaultdict(list)
    industry_alerts = defaultdict(list)
    market_volume = {}
    for (market, kind, level, _, _, _), issuers in groups.items():
        if kind == "stock" and level == "market" and len(issuers) >= settings["min_issuers"]:
            sample = volumes[market].reindex(columns=list(issuers.values())).tail(settings["cluster_sessions"])
            coverage = sample.count(axis=1) / len(issuers)
            market_volume[market] = sample.median(axis=1).where(coverage >= settings["coverage"])

    def context(market, idx, pos, symbol, volume):
        session, prior = date(idx[pos]), date(idx[pos - 1]) if pos else None
        daily = market_volume.get(market)
        level = finite(daily.get(idx[pos])) if daily is not None else None
        ratio = finite(volume / level) if level and volume is not None else None
        return {"market_relative_volume": level, "volume_vs_market_median": ratio,
                "volume_context_coverage": "available" if level is not None else "unknown",
                "event_context": tag_context(calendar, symbol, market, session, prior)}

    for market, frame in peers.items():
        for symbol in frame:
            lhs, rhs, volume = panels[market][symbol], frame[symbol], volumes[market][symbol]
            spread = lhs - rhs
            for pos in range(max(0, len(spread) - settings["cluster_sessions"]), len(spread)):
                z = robust_departure(spread, pos, settings["divergence_baseline"], settings["coverage"])
                if z is None or abs(z) < settings["divergence_deviations"]:
                    continue
                opposite = opposite_direction(lhs.iloc[pos], rhs.iloc[pos], settings["minimum_peer_move"])
                high = volume.iloc[pos] >= settings["relative_volume"]
                direction = "positive" if z > 0 else "negative"
                event = {"symbol": symbol, "market": market, "asset_type": "stock",
                         "sector": membership[symbol]["sector"], "industry": membership[symbol]["industry"],
                         "cap_band": membership[symbol]["cap_band"], "event_date": date(spread.index[pos]),
                         "kind": "opposite_direction" if opposite else "exceptional_relative_move",
                         "direction": direction, "relative_volume": finite(volume.iloc[pos]), "high_volume": bool(high),
                         "high_volume_divergence": bool(opposite and high), "robust_deviations": z,
                         "return": float(lhs.iloc[pos]), "peer_return": float(rhs.iloc[pos]),
                         "opposite_threshold_sensitivity": {str(floor): opposite_direction(lhs.iloc[pos], rhs.iloc[pos], floor)
                                                            for floor in settings["peer_move_sensitivity"]},
                         **context(market, spread.index, pos, symbol, finite(volume.iloc[pos])),
                         "comparison": definitions[symbol]}
                event["id"] = fingerprint([symbol, event["event_date"], event["kind"], direction])[:20]
                after = spread.iloc[pos + 1:]
                event["follow_through"] = (
                    "pending" if after.dropna().empty else
                    "incomplete" if after.isna().any() else
                    "persistent" if after.sum() * z > 0 else "reversal" if after.sum() * z < 0 else "flat")
                alerts.append(event)
                by_symbol[symbol].append(event)
                if event["industry"] != "unknown" and opposite and high:
                    industry_alerts[market, event["sector"], event["industry"], direction].append(event)
    for symbol, row in observations.items():
        daily = row.get("daily", {})
        if (row.get("relative_volume") or 0) < settings["relative_volume"] or not daily:
            continue
        for kind in ("breakout", "breakdown"):
            if daily.get(kind):
                m = membership[symbol]
                idx = panels[row["market"]].index
                alerts.append({**{k: m[k] for k in ("symbol", "market", "asset_type", "sector", "industry", "cap_band")},
                               "id": fingerprint([symbol, row["date"], kind])[:20], "event_date": row["date"],
                               "kind": f"high_volume_{kind}", "direction": "positive" if kind == "breakout" else "negative",
                               "relative_volume": row["relative_volume"], "follow_through": "pending",
                               **context(row["market"], idx, len(idx) - 1, symbol, row["relative_volume"])})
    for (market, sector, industry, direction), events in sorted(industry_alerts.items()):
        independent = {}
        for event in sorted(events, key=lambda e: (e["event_date"], abs(e["robust_deviations"])), reverse=True):
            independent.setdefault(membership[event["symbol"]]["issuer"], event)
        if len(independent) < settings["cluster_min_issuers"]:
            continue
        panel = panels[market]
        outsiders = [s for issuer, s in groups.get((market, "stock", "industry", sector, industry, ""), {}).items()
                     if issuer not in independent]
        members = sorted(e["symbol"] for e in independent.values())
        start, end = min(e["event_date"] for e in independent.values()), max(e["event_date"] for e in independent.values())
        # Keep directory members with missing prices in the coverage denominator.
        outside = basket(panel.reindex(columns=outsiders), settings["coverage"]).loc[start:end]
        inside = basket(panel[members], settings["coverage"]).loc[start:end]
        excess = inside - outside
        clusters.append({"id": fingerprint([market, sector, industry, direction, members, start])[:20],
                         "market": market, "asset_type": "stock", "sector": sector, "industry": industry,
                         "direction": direction, "members": members, "event_ids": [e["id"] for e in independent.values()],
                         "start": start, "end": end, "outsiders": outsiders,
                         "outside_status": "available" if len(outsiders) >= 2 and excess.notna().all() else "insufficient_outside_peers",
                         "spread": finite(excess.sum(min_count=len(excess))) if len(outsiders) >= 2 else None,
                         "follow_through": [e["follow_through"] for e in independent.values()]})
    return alerts, clusters, by_symbol
