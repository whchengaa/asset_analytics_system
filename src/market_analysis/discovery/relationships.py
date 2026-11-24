"""Return-based relationships, pairwise coverage and independent issuer clusters."""
from collections import defaultdict
from itertools import combinations
import hashlib
import heapq
import math

import numpy as np
import pandas as pd

from ..utils import atomic_json
from .inputs import date, fingerprint, read_json
from .technical import finite


def _rho(a, b):
    x, y = a - a.mean(), b - b.mean()
    denom = np.linalg.norm(x) * np.linalg.norm(y)
    return finite(np.clip(x @ y / denom, -1, 1)) if denom else None


def _residual(a, market):
    a, market = a - a.mean(), market - market.mean()
    if market @ market == 0:
        return a
    return a - market * (market @ a / (market @ market))


def _influence(a, b, rho, market=None):
    # Exact leave-one-out Pearson or partial correlation, re-fitting the market factor.
    a, b = a - a.mean(), b - b.mean()
    factor = len(a) / (len(a) - 1)
    xx = a @ a - factor * a * a
    yy = b @ b - factor * b * b
    xy = a @ b - factor * a * b
    if market is not None:
        m = market - market.mean()
        mm = m @ m - factor * m * m
        mm = np.where(mm > 0, mm, np.nan)
        xm, ym = a @ m - factor * a * m, b @ m - factor * b * m
        xx, yy, xy = xx - xm * xm / mm, yy - ym * ym / mm, xy - xm * ym / mm
    score = np.divide(xy, np.sqrt(np.maximum(0, xx * yy)), out=np.full_like(xy, np.nan),
                      where=(xx > 0) & (yy > 0))
    if not np.isfinite(score).any():
        return None, None
    pos = int(np.nanargmax(np.abs(score - rho)))
    return pos, float(np.clip(score[pos], -1, 1))


def measure(frame, window, coverage, *, offset=0):
    sample = frame.iloc[-(window + offset):len(frame) - offset]
    values = sample[["left", "right", "market"]].to_numpy(dtype=float)
    valid = np.isfinite(values)
    paired = np.flatnonzero(valid[:, :2].all(axis=1))
    adjusted = np.flatnonzero(valid.all(axis=1))
    row = {"window": window, "paired": len(paired), "coverage": len(paired) / window,
           "adjusted_paired": len(adjusted), "adjusted_coverage": len(adjusted) / window,
           "start": date(sample.index[0]) if len(sample) else None,
           "end": date(sample.index[-1]) if len(sample) else None,
           "pearson": None, "spearman": None, "market_adjusted": None,
           "pearson_without_influential": None, "influential_date": None,
           "adjusted_without_influential": None, "adjusted_influential_date": None,
           "reason": "insufficient_paired_coverage", "adjustment_reason": "insufficient_benchmark_coverage"}
    minimum = max(4, math.ceil(window * coverage))
    if len(paired) >= minimum:
        a, b = values[paired, :2].T
        value = _rho(a, b)
        if value is not None:
            pos, without = _influence(a, b, value)
            ranks = pd.Series(a).rank().to_numpy(), pd.Series(b).rank().to_numpy()
            row.update(pearson=value, spearman=_rho(*ranks), pearson_without_influential=without,
                       influential_date=date(sample.index[paired[pos]]) if pos is not None else None, reason=None)
        else:
            row["reason"] = "zero_variance"
    if len(adjusted) >= minimum:
        a, b, market = values[adjusted].T
        value = _rho(_residual(a, market), _residual(b, market)) if np.var(market) > 0 else None
        row["market_adjusted"] = value
        row["adjustment_reason"] = None if value is not None else "zero_variance"
        if value is not None:
            pos, without = _influence(a, b, value, market)
            row["adjusted_without_influential"] = without
            row["adjusted_influential_date"] = date(sample.index[adjusted[pos]]) if pos is not None else None
    return row


def stable_effect(recent, baseline, value, influence, threshold):
    a, b = recent[value], baseline[value]
    if a is None or b is None:
        return None, False
    delta = a - b
    after, before = recent[influence], baseline[influence]
    robust = (abs(delta) >= threshold and after is not None and before is not None
              and np.sign(delta) * (after - b) >= threshold and np.sign(delta) * (a - before) >= threshold)
    return delta, bool(robust)


def prominent_change(change, benchmark):
    return (change["kind"] == "group_pair" and change["adjusted_survives_influential_removal"]
            and benchmark["kind"] == "verified_cached_benchmark")


def pair_rows(settings, lhs, rhs, benchmark, *, category, market, left, right, scope="", membership_id=""):
    maximum = max(settings["correlation_windows"]) + 60
    aligned = pd.DataFrame({"left": lhs.iloc[-maximum:], "right": rhs.iloc[-maximum:], "market": benchmark.iloc[-maximum:]})
    digest = hashlib.sha256(np.ascontiguousarray(aligned.to_numpy(dtype="float64")).tobytes()).hexdigest()
    key = fingerprint(["correlation-2", digest, list(aligned.index.astype(str)), settings["coverage"],
                       settings["correlation_windows"], settings["correlation_change"],
                       category, market, left, right, scope, membership_id])
    cache = settings.root / "data/feature_cache/discovery_relationships" / key[:2] / f"{key}.json"
    if cache.exists():
        try:
            saved = read_json(cache)
            if fingerprint(saved["result"]) == saved["sha256"]:
                return saved["result"]
        except (OSError, ValueError, KeyError, TypeError):
            pass
    rows = [measure(aligned, window, settings["coverage"]) for window in settings["correlation_windows"]]
    props = {"market": market, "asset_type": ("crypto" if category == "crypto" else "etf" if category == "etf" else "stock"),
             "kind": category, "left": left, "right": right, "scope": scope, "membership_sha256": membership_id,
             "basis": "daily adjusted local returns"}
    for row in rows:
        row.update(props)
    recent = rows[0]
    changes = None
    if recent["pearson"] is not None:
        baseline = measure(aligned, 252, settings["coverage"], offset=60)
        if baseline["pearson"] is not None:
            threshold = settings["correlation_change"]
            delta, robust = stable_effect(recent, baseline, "pearson", "pearson_without_influential", threshold)
            adjusted, adjusted_robust = stable_effect(recent, baseline, "market_adjusted", "adjusted_without_influential", threshold)
            if abs(delta) >= threshold or (category == "group_pair" and adjusted is not None and abs(adjusted) >= threshold):
                changes = {**props, "window": 60, "delta": delta, "adjusted_delta": adjusted,
                           "sign_change": recent["pearson"] * baseline["pearson"] < 0,
                           "direction": "strengthening" if abs(recent["pearson"]) > abs(baseline["pearson"]) else "weakening",
                           "survives_influential_removal": robust, "recent": recent, "baseline": baseline,
                           "adjusted_survives_influential_removal": adjusted_robust,
                           "paired_coverage_delta": recent["coverage"] - baseline["coverage"],
                           "market_volatility_recent": finite(aligned["market"].tail(60).std()),
                           "market_volatility_baseline": finite(aligned["market"].iloc[-312:-60].std()),
                           "follow_through": "pending", "status": "exploratory_effect_size_only"}
    result = [rows, changes]
    atomic_json(cache, {"result": result, "sha256": fingerprint(result)}, compact=True)
    return result


def block_pearson(values_a, values_b, minimum):
    a_valid, b_valid = np.isfinite(values_a).astype(float), np.isfinite(values_b).astype(float)
    a, b = np.nan_to_num(values_a, nan=0.0), np.nan_to_num(values_b, nan=0.0)
    n = a_valid.T @ b_valid
    n_safe = np.maximum(n, 1)
    suma, sumb = a.T @ b_valid, a_valid.T @ b
    xx = (a * a).T @ b_valid - suma * suma / n_safe
    yy = a_valid.T @ (b * b) - sumb * sumb / n_safe
    xy = a.T @ b - suma * sumb / n_safe
    denominator = np.sqrt(np.maximum(xx * yy, 0))
    return np.clip(np.divide(xy, denominator, out=np.full_like(xy, np.nan),
                             where=(xx > 0) & (yy > 0) & (n >= minimum)), -1, 1)


def strongest_pairs(panel, settings, *, membership, per_issuer=False):
    names = list(panel)
    values = panel.to_numpy()
    issuers = np.array([membership[name]["issuer"] for name in names])
    block = settings["pair_block"]
    count = settings["relationships_per_side"]
    heaps = defaultdict(list)

    def retain(key, entry, capacity):
        heap = heaps[key]
        if len(heap) < capacity:
            heapq.heappush(heap, entry)
        elif entry > heap[0]:
            heapq.heapreplace(heap, entry)

    for window in settings["correlation_windows"]:
        minimum = math.ceil(window * settings["coverage"])
        for i in range(0, len(names), block):
            j0 = i + block
            for j in range(i, len(names), block):
                k0 = j + block
                correlations = block_pearson(values[-window:, i:j0], values[-window:, j:k0], minimum)
                if not correlations.size:
                    continue
                correlations[issuers[i:j0, None] == issuers[None, j:k0]] = np.nan
                if i == j:
                    correlations[np.tril_indices_from(correlations)] = np.nan
                for sign in (1, -1):
                    scores = np.where(np.isfinite(correlations), sign * correlations, -np.inf)
                    if per_issuer:
                        # Only local row/column maxima can enter the global per-issuer heaps.
                        for ordered, swapped in ((scores, False), (scores.T, True)):
                            winners = np.argsort(-ordered, axis=1, kind="stable")[:, :count]
                            for a, indices in enumerate(winners):
                                for b in indices[ordered[a, indices] > 0]:
                                    left, right = (i + b, j + a) if swapped else (i + a, j + b)
                                    endpoint = right if swapped else left
                                    retain((window, endpoint, sign), (ordered[a, b], names[left], names[right]), count)
                    else:
                        capacity = settings.rules.get("relationship_limit_per_side", 180)
                        flat = scores.ravel()
                        top = min(capacity, len(flat))
                        winners = np.argpartition(flat, len(flat) - top)[-top:]
                        for index in winners[flat[winners] > 0]:
                            a, b = divmod(index, scores.shape[1])
                            retain((window, None, sign), (scores[a, b], names[i + a], names[j + b]), capacity)
    return {(a, b) for heap in heaps.values() for _, a, b in heap}


def learned_groups(settings, relationship_rows, membership):
    by_pair = defaultdict(dict)
    for row in relationship_rows:
        if row["kind"] in {"stock_pair", "cross_sector"}:
            by_pair[row["market"], *sorted([row["left"], row["right"]])][row["window"]] = row
    edges, groups = defaultdict(dict), set()
    for (market, a, b), windows in by_pair.items():
        recent, mid = windows.get(60, {}), windows.get(126, {})
        if (membership[a]["issuer"] == membership[b]["issuer"] or
                any((row.get("pearson") or 0) < settings["group_pearson"] or (row.get("spearman") or 0) <= 0
                    for row in (recent, mid)) or (mid.get("market_adjusted") or 0) < settings["group_adjusted"]):
            continue
        edges[market, a][b] = edges[market, b][a] = mid["pearson"]
    for (market, seed), friends in sorted(edges.items()):
        group = [seed]
        issuers = {membership[seed]["issuer"]}
        for friend in sorted(friends, key=lambda symbol: (-friends[symbol], symbol)):
            issuer = membership[friend]["issuer"]
            if issuer not in issuers and all(friend in edges[market, member] for member in group):
                group.append(friend)
                issuers.add(issuer)
        if len(group) >= settings["group_min_issuers"]:
            groups.add((market, tuple(sorted(group))))
    return [{"id": fingerprint([market, members])[:20], "market": market, "asset_type": "stock",
             "members": list(members), "sectors": {s: membership[s]["sector"] for s in members},
             "industries": {s: membership[s]["industry"] for s in members},
             "pair_count": len(members) * (len(members) - 1) // 2, "status": "observed_price_group"}
            for market, members in sorted(groups)]


def all_relationships(settings, panels, group_series, group_meta, peers, definitions, membership, benchmarks,
                      benchmark_meta, shortlist, previous):
    old = {(r["kind"], r["left"], r["right"]): r for r in previous if r["window"] == 60}
    rows, changes = [], []

    def record(lhs, rhs, market, left, right, category, scope="", member_ids=""):
        result, changed = pair_rows(settings, lhs, rhs, benchmarks[market], market=market, left=left, right=right,
                                    category=category, scope=scope, membership_id=member_ids)
        for row in result:
            row["benchmark"] = benchmark_meta[market]["id"]
            if left in membership:
                row.update({key: membership[left][key] for key in ("sector", "industry", "cap_band")})
        rows.extend(result)
        if changed:
            before = old.get((category, left, right))
            changed["membership_changed"] = (before["membership_sha256"] != member_ids if before else None)
            changed["benchmark_changed"] = before.get("benchmark") != benchmark_meta[market]["id"] if before else None
            changed["prominent"] = prominent_change(changed, benchmark_meta[market])
            changes.append(changed)

    shortlisted = {c["symbol"] for c in shortlist}
    for market, panel in panels.items():
        classified = defaultdict(list)
        for symbol in panel:
            m = membership[symbol]
            kind, sector = m["asset_type"], m["sector"]
            if kind in {"etf", "crypto"} or (kind == "stock" and sector != "unknown"):
                classified[kind, sector].append(symbol)
        for (kind, sector), names in sorted(classified.items()):
            pairs = strongest_pairs(panel[names], settings, membership=membership, per_issuer=kind == "stock")
            if kind == "stock":
                industries = defaultdict(list)
                for symbol in names:
                    if membership[symbol]["industry"] != "unknown":
                        industries[membership[symbol]["industry"]].append(symbol)
                for symbols in industries.values():
                    pairs.update(strongest_pairs(panel[symbols], settings, membership=membership, per_issuer=True))
            for left, right in sorted(pairs):
                same_industry = membership[left]["industry"] == membership[right]["industry"] != "unknown"
                record(panel[left], panel[right], market, left, right, "stock_pair" if kind == "stock" else kind,
                       "industry" if kind == "stock" and same_industry else sector)
        for left, right in combinations(sorted(s for s in shortlisted if s in panel and
                                               membership[s]["asset_type"] == "stock"), 2):
            if (membership[left]["sector"] != membership[right]["sector"] and
                    "unknown" not in {membership[left]["sector"], membership[right]["sector"]}):
                record(panel[left], panel[right], market, left, right, "cross_sector")
        for symbol in peers.get(market, ()):
            info = definitions[symbol]
            record(panel[symbol], peers[market][symbol], market, symbol, f"{symbol}:leave_one_issuer_out",
                   "stock_vs_peers", info["scope"], info["sha256"])
        grouped = defaultdict(list)
        for group_id in group_series.get(market, ()):
            meta = group_meta[group_id]
            level = meta["level"]
            if level == "sector":
                grouped["sector", "", ""].append(group_id)
            elif level in {"sector_size", "industry_size"} and meta["cap_band"] != "unclassified":
                grouped[level, meta["sector"], meta["industry"]].append(group_id)
            elif level == "exposure":
                grouped["exposure", meta["asset_type"], ""].append(group_id)
        for (level, sector, industry), group_ids in grouped.items():
            for left, right in combinations(group_ids, 2):
                left_meta, right_meta = group_meta[left], group_meta[right]
                if len(left_meta["members"]) < settings["min_issuers"] or len(right_meta["members"]) < settings["min_issuers"]:
                    continue
                record(group_series[market][left], group_series[market][right], market, left, right,
                       left_meta["asset_type"] if level == "exposure" else "group_pair", sector or industry,
                       fingerprint([left_meta["membership_sha256"], right_meta["membership_sha256"]]))
    return rows, changes, learned_groups(settings, rows, membership)
