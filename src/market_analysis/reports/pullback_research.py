"""Annotate a saved chart book and create an evidence-ranked subset.

Keeps the source charts as PDF vector content. Reads saved screen metrics and
checksummed prices through the original cutoff; performs no network fetching.
Editorial evidence is supplied separately, rather than inferred from ticker hits.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
from pathlib import Path

from ..cache import CacheStore
from ..config import ReportConfig
from ..instruments import Instrument
from ..market_caps import USD_FX_SYMBOLS, convert_to_usd
from ..paths import PROJECT_DIR
from ..prices import average_volume, price_frame, repair_split_prices, simple_atr
from ..utils import atomic_json


def _run_fx_quotes(matches):
    """Index the rates pinned to this screen run by their own currency route."""
    rates = {}
    for row in matches:
        currency = row.get("fundamental.currency")
        symbol = row.get("fundamental.fx_symbol")
        if not symbol or symbol != USD_FX_SYMBOLS.get(currency):
            continue
        rate = row.get("fundamental.fx_rate")
        if _numeric(rate) and float(rate) > 0 and row.get("fundamental.fx_date"):
            rates.setdefault(currency, set()).add((symbol, float(rate), row["fundamental.fx_date"]))
    return rates


def turnover_usd(local, currency, rates, expected):
    observations = rates.get(currency, set()) if currency != "USD" else set()
    current = {quote for quote in observations if quote[2] == expected}
    candidates = current or observations
    symbol, rate, date = next(iter(candidates)) if len(candidates) == 1 else (None, None, None)
    usd, status = convert_to_usd(local, currency, fx_currency=currency, fx_symbol=symbol, units_per_usd=rate,
                                 observed_on=date, expected_on=expected)
    if len(candidates) > 1:
        status = "ambiguous_fx"
    return (usd if status in {"fresh", "not_required"} else None), {
        "status": status, "currency": currency, "symbol": symbol, "units_per_usd": rate,
        "observed_on": date, "expected_on": expected,
    }


def prepare_records(manifest_path: Path):
    manifest = json.loads(manifest_path.read_text())
    rows = {}
    for folder in manifest["source_runs"].values():
        run = json.loads((Path(folder) / "run.json").read_text())
        content = (Path(folder) / "matches.csv").read_bytes()
        expected = run.get("output_sha256", {}).get("matches.csv")
        if expected and hashlib.sha256(content).hexdigest() != expected:
            raise ValueError("Saved screen checksum mismatch")
        fx_dates = run.get("snapshot", {}).get("expected_dates", {}).get("FX", [])
        matches = list(csv.DictReader(io.StringIO(content.decode())))
        rates = _run_fx_quotes(matches)
        for row in matches:
            row["expected_fx_date"] = fx_dates[0] if fx_dates else None
            rows[row["symbol"]] = row, rates
    store = CacheStore(ReportConfig(data_mode="cache_only"))
    records = []
    for group in manifest["groups"]:
        for s in group["stocks"]:
            row, rates = rows[s["symbol"]]
            metrics = {
                k.split(".", 1)[1]: float(v)
                for k, v in row.items()
                if k.startswith("daily.") and v and _numeric(v)
            }
            record = dict(s, topic=group["topic"], group_start=group["start_page"], metrics=metrics)
            try:
                item = Instrument(s["symbol"], s["company"], s["market"], s["currency"])
                if row.get("source_sha256") != s["source_sha256"]:
                    raise ValueError("Chart and screen price revisions differ")
                raw = store.load_revision(item, s["source_sha256"])
                raw = raw.loc[: s["price_date"]]
                repaired, _ = repair_split_prices(raw)
                bars = price_frame(repaired, "adjusted")
                close = float(bars.Close.iloc[-1])
                if abs(close - metrics["close"]) > 1e-6:
                    raise ValueError("Adjusted close differs from saved screen")
                if str(bars.index[-1].date()) != s["price_date"]:
                    raise ValueError("Last price date mismatch")
                local_turnover = (bars.Close * bars.Volume).rolling(20).mean().iloc[-1]
                usd_turnover, record["turnover_fx"] = turnover_usd(local_turnover, s["currency"], rates,
                                                                  row["expected_fx_date"])
                if usd_turnover is not None:
                    metrics["turnover_usd_20"] = usd_turnover
                record["metrics"].update(
                    return_5=100 * (close / float(bars.Close.iloc[-6]) - 1),
                    high_5=float(bars.High.iloc[-5:].max()),
                    low_5=float(bars.Low.iloc[-5:].min()),
                    high_20=float(bars.High.iloc[-20:].max()),
                    atr14=float(simple_atr(bars, 14).iloc[-1]),
                    volume_ratio=float(bars.Volume.iloc[-1] / average_volume(bars.Volume, 50, include_current=True, min_periods=1).iloc[-1]),
                    week_rsi=float(row.get("weekly.rsi_14") or "nan"),
                    week_sma_10=float(row.get("weekly.sma_10") or "nan"),
                    week_sma_20=float(row.get("weekly.sma_20") or "nan"),
                )
                record["price_verification"] = "exact source SHA256, date and adjusted close"
            except (ValueError, KeyError, OSError) as error:
                record["price_verification"] = str(error)
            record["metrics"] = {k: v for k, v in record["metrics"].items() if math.isfinite(v)}
            records.append(record)
    return {"manifest": str(manifest_path), "turnover_method_version": 2, "records": records}


def prepare(manifest_path: Path, destination: Path):
    data = prepare_records(manifest_path)
    atomic_json(destination, data)
    records = data["records"]
    print(json.dumps({"records": len(records), "verified": sum("high_5" in s["metrics"] for s in records)}))


def _numeric(value):
    try:
        return math.isfinite(float(value))
    except (ValueError, TypeError):
        return False


def theme_key(topic):
    """Map source categories without changing their displayed names or order."""
    t = topic.lower()
    if any(x in t for x in ("pharma", "medical", "healthcare")):
        return "health"
    if any(x in t for x in ("payments", "financial data")):
        return "data"
    if any(x in t for x in ("banks", "financial services")):
        return "banks"
    if any(x in t for x in ("asset managers", "investment funds")):
        return "funds"
    if "food" in t:
        return "staples"
    if any(x in t for x in ("retail", "consumer durables", "appliances")):
        return "consumer"
    if any(x in t for x in ("aerospace", "defense")):
        return "defense"
    if "travel" in t and "transport" not in t:
        return "leisure"
    if any(x in t for x in ("property", "reit")):
        return "property"
    if "semiconductor" in t or "electronics & communications" in t:
        return "semis"
    if any(x in t for x in ("power", "water", "environmental", "utilities")):
        return "utilities"
    if "autos" in t:
        return "autos"
    if any(x in t for x in ("transport", "logistics")):
        return "transport"
    if any(x in t for x in ("software", "technology & digital")):
        return "software"
    if any(x in t for x in ("construction", "building products")):
        return "construction"
    if any(x in t for x in ("chemicals", "metals", "materials", "packaging")):
        return "materials"
    if "media" in t:
        return "media"
    if any(x in t for x in ("equipment", "machinery", "manufacturing", "automation")):
        return "industry"
    return "other"


def score_records(data, editorial, *, manifest_path=None):
    records = data["records"]
    if any(s.get("currency") not in {None, "USD"} and "turnover_usd_20" in s["metrics"]
           and "turnover_fx" not in s for s in records):
        # Older prepared inputs multiplied by local units per USD. Rebuild from
        # original bytes before assigning new scores. Saved issued ranks can
        # still be read directly to reproduce an earlier edition.
        source = manifest_path or data.get("manifest")
        path = Path(source) if source else None
        if path is not None and not path.is_absolute() and not path.is_file():
            path = next((base / path for base in (PROJECT_DIR, PROJECT_DIR.parent) if (base / path).is_file()), None)
        if path is None or not path.is_file():
            raise ValueError("Legacy turnover requires the original chart manifest to prepare corrected metrics")
        prepared = {s["symbol"]: s for s in prepare_records(path)["records"]}
        if any(s["symbol"] not in prepared or s.get("source_sha256") != prepared[s["symbol"]].get("source_sha256")
               for s in records):
            raise ValueError("Legacy records do not match the price revisions in the chart manifest")
        for s in records:
            corrected = prepared[s["symbol"]]
            s["metrics"].pop("turnover_usd_20", None)
            s["turnover_fx"] = corrected.get("turnover_fx", {"status": "unavailable"})
            if "turnover_usd_20" in corrected["metrics"]:
                s["metrics"]["turnover_usd_20"] = corrected["metrics"]["turnover_usd_20"]
    for s in records:
        m = s["metrics"]
        required = ("close", "rsi_14", "return_5", "sma_10", "sma_20", "atr14", "volume_ratio", "turnover_usd_20")
        missing = [field for field in required if not _numeric(m.get(field))]
        if missing:
            s.update(score=None, grade="Unrated", rank=None, ranking_status="unavailable",
                     ranking_reason="Missing " + ", ".join(missing))
            continue
        s["ranking_status"] = "ranked"
        c = m["close"]
        r = m["rsi_14"]
        ret = m["return_5"]
        theme = editorial["themes"][theme_key(s["topic"])]
        n = editorial["notes"].get(s["symbol"])
        trend = (
            6 * (c > m.get("sma_50", float("inf")))
            + 6 * (c > m.get("sma_200", float("inf")))
            + 6 * (m["sma_20"] > m.get("sma_50", float("inf")))
            + 4 * (m.get("sma_50", 0) > m.get("sma_200", float("inf")))
            + 3 * (c > m.get("week_sma_20", float("inf")))
        )
        gap = abs(s["gap_10ma_pct"])
        pullback = 6 if gap <= 1 else 4 if gap <= 2 else 2
        pullback += 9 if 50 <= r <= 68 else 6 if 45 <= r <= 72 else 3 if r <= 78 else 0
        momentum = 6 if 0 <= ret <= 5 else 3 if -2 <= ret <= 10 else 0
        momentum += 4 if s["green_candles"] >= 13 else 2
        turnover = m["turnover_usd_20"]
        vr = m["volume_ratio"]
        liquidity = 6 if turnover >= 25e6 else 4 if turnover >= 5e6 else 2 if turnover >= 1e6 else 0
        liquidity += 4 if 0.7 <= vr <= 1.8 else 2 if 0.4 <= vr <= 2.5 else 0
        evidence = n["evidence"] if n else 2
        fit = theme["fit"] if s["market"] == "US" else max(2, theme["fit"] - 4)
        penalty = n.get("penalty", 0) if n else 0
        atrpct = 100 * m["atr14"] / c
        penalty += 8 if atrpct > 8 else 5 if atrpct > 6 else 2 if atrpct > 5 else 0
        penalty += 4 if turnover < 1e6 else 0
        if s["topic"].startswith("Asset Managers"):
            penalty += 5
        uncapped = trend + pullback + momentum + liquidity + evidence + fit - penalty
        score = max(0, min(100, uncapped))
        if evidence <= 8:
            score = min(score, 69)
        s["score"] = score
        s["components"] = dict(
            trend=trend,
            pullback=pullback,
            momentum=momentum,
            liquidity=liquidity,
            evidence=evidence,
            theme=fit,
            penalty=penalty,
            evidence_cap=evidence <= 8,
        )
        s["grade"] = (
            "A"
            if score >= 85
            else "A-"
            if score >= 80
            else "B+"
            if score >= 75
            else "B"
            if score >= 68
            else "C+"
            if score >= 60
            else "C"
            if score >= 50
            else "D"
        )
        s["confidence"] = (
            "Issuer-checked"
            if evidence >= 19
            else "Archive thesis"
            if evidence >= 12
            else "Limited / thematic"
        )
        s["why"] = n["why"] if n else theme["short"]
        s["risk"] = (
            n["risk"]
            if n
            else (
                "Local announcements and market breadth need confirmation."
                if s["market"] != "US"
                else "No issuer event-calendar clearance is implied."
            )
        )
        s["refs"] = n["refs"] if n else [k for k in theme["refs"] if k != "L1"][:2]
        s["theme_key"] = theme_key(s["topic"])
        s["bias"] = (
            "Low-conviction / range bias"
            if score < 60
            else "Pause / consolidation risk"
            if r >= 72
            else "Reclaim needed"
            if c < m["sma_10"]
            else "Recovery, overhead resistance"
            if c < m.get("sma_200", 0)
            else "Conditional upward bias"
        )
    ordered = sorted(
        (s for s in records if s["ranking_status"] == "ranked"),
        key=lambda s: (
            -s["score"],
            -s["components"]["evidence"],
            -s["metrics"]["turnover_usd_20"],
            s["symbol"],
        ),
    )
    for i, s in enumerate(ordered, 1):
        s["rank"] = i
    return records, ordered[:20]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["prepare", "score"])
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--editorial", type=Path)
    args = parser.parse_args()
    if args.command == "prepare":
        prepare(args.manifest, args.data)
    else:
        records, top = score_records(
            json.loads(args.data.read_text()), json.loads(args.editorial.read_text()), manifest_path=args.manifest
        )
        atomic_json(
            args.data.with_name("ranked.json"), {"records": records, "top20": [s["symbol"] for s in top]}
        )
        print(
            "\n".join(
                f"{s['rank']:02} {s['symbol']:7} {s['grade']:2} {s['score']:3} {s['components']}" for s in top
            )
        )
