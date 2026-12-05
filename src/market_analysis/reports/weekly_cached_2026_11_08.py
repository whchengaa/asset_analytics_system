"""Read-only cache snapshot for the 8 November weekly source review.

No network/provider/chart-renderer calls. Existing chart artwork is reused.
"""
from __future__ import annotations

import hashlib
import io
import json
import re

import pandas as pd

from market_analysis.paths import PROJECT_DIR, REPOSITORY_DIR
from market_analysis.prices import price_frame
from market_analysis.utils import atomic_json

ORDER = ["Macro", "Commodity", "Crypto", "BigTech", "Memory", "Optic", "CPU/GPU", "AI Server", "NeoCloud", "Packaging", "Power Semi", "Semi Equipment", "Semi Material", "SaaS", "Power Equipment", "Cell", "Power Plant", "RoboticC", "Robotic Data", "Robotic", "Space", "Other AI", "Other"]
ROOTS = ["tech_investment_tweets", "tech_investment_2_tweets", "macro_investment_tweets", "general_substack", "Citrini_substack", "Gaetano_substack", "feedly", "lok_patreon", "SemiAnalysis_substack", "reddit"]


def frame_from_bytes(path):
    raw = path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    frame = pd.read_parquet(io.BytesIO(raw)) if path.suffix == ".parquet" else pd.read_csv(io.BytesIO(raw), index_col=0, parse_dates=True)
    frame.index = pd.to_datetime(frame.index).tz_localize(None).normalize()
    return frame.sort_index(), sha


from market_analysis.reports.recipe_replay import replay_job


@replay_job('weekly-cached-2026-11-08', 'output/runs/weekly/2026-11-08')
def snapshot(WORK):
    WORK.mkdir(parents=True, exist_ok=True)
    watch = [x for x in json.loads((PROJECT_DIR / "config/watchlist.json").read_text()) if x["enabled"]]
    records = []
    for item in watch:
        symbol = item["symbol"]
        path = PROJECT_DIR / "data/market_cache/yahoo/daily/parquet" / f"{symbol}.parquet"
        raw, sha = frame_from_bytes(path)
        metadata = json.loads(path.with_suffix(".json").read_text())
        if sha != metadata.get("sha256"):
            txn = path.with_suffix(".txn.json")
            pending = json.loads(txn.read_text()) if txn.exists() else {}
            if pending.get("sha256") == sha:
                metadata = pending
            else:
                raise RuntimeError(f"Concurrent cache change: retry snapshot for {symbol}")
        candidates = [(raw, path, sha, False)]
        fresh = PROJECT_DIR / "output/runs/investment-research/alpha_2026-11-07/fresh" / f"{symbol}.csv"
        if fresh.exists():
            f, digest = frame_from_bytes(fresh)
            candidates.append((f, fresh, digest, False))
        chart_csv = PROJECT_DIR / "output/runs/market-report/market_report_20261108_115135/chart_data" / f"{symbol}_daily.csv"
        if chart_csv.exists():
            f, digest = frame_from_bytes(chart_csv)
            candidates.append((f, chart_csv, digest, True))
        f, chosen, digest, already_adjusted = max(candidates, key=lambda x: (x[0].index.max(), len(x[0])))
        f = f.loc[:"2026-11-07"]
        adjusted = f if already_adjusted else price_frame(f, "adjusted")
        base = adjusted.loc[:"2026-10-30"].iloc[-1]
        common = adjusted.loc[:"2026-11-05"].iloc[-1]
        last = adjusted.iloc[-1]
        week = adjusted.loc["2026-11-02":"2026-11-06"]
        records.append({**item, "name": metadata.get("name",symbol), "currency":metadata.get("currency"), "market":metadata.get("market"), "source":str(chosen.relative_to(REPOSITORY_DIR)), "sha256":digest,
            "date":str(last.name.date()), "base_date":str(base.name.date()), "base":float(base.Close), "close":float(last.Close), "common_date":str(common.name.date()), "common_return":float((common.Close/base.Close-1)*100), "latest_return":float((last.Close/base.Close-1)*100), "high":float(week.High.max()), "low":float(week.Low.min()), "session_change":float(adjusted.Close.pct_change().iloc[-1]*100), "above_ma50":bool(last.Close>adjusted.Close.rolling(50).mean().iloc[-1])})
    atomic_json(WORK / "metrics.json", records)
    for category in ORDER:
        rows = [r for r in records if r["category"]==category]
        vals = pd.Series([r["common_return"] for r in rows])
        ranked = sorted(rows,key=lambda r:r["common_return"])
        print(category, "median",round(vals.median(),2),"up",int((vals>0).sum()),"/",len(rows),"range",[(x["symbol"],round(x["common_return"],2),round(x["latest_return"],2),x["date"]) for x in [ranked[0],ranked[-1]]])
    print("Dates",pd.Series([r["date"] for r in records]).value_counts().to_dict())


@replay_job("weekly-cached-2026-11-08", "output/runs/weekly/2026-11-08")
def index_sources(WORK):
    files = []
    chunks = []
    for root in ROOTS:
        for p in sorted((REPOSITORY_DIR/root).glob("*.md")):
            dates = re.findall(r"2026-\d{2}-\d{2}",p.name)
            if not dates or max(dates)<"2026-11-01":
                continue
            text = p.read_text(errors="replace")
            # Reconstructed PDF text duplicates the detailed publisher summary.
            if root=="Gaetano_substack":
                text = re.sub(r"## PDF extracted text[^\n]*\n.*?(?=\n## Article|\Z)","",text,flags=re.S)
            blocks = re.split(r"(?m)(?=^## (?:#\d+|\d+\.|Article|美股|Post|\[))",text)
            files.append({"path":str(p.relative_to(REPOSITORY_DIR)),"sha256":hashlib.sha256(p.read_bytes()).hexdigest(),"chars":len(text),"blocks":len(blocks)})
            for b in blocks:
                urls = re.findall(r"https?://[^\s)<>\]\"`]+",b)
                if len(b)<100 or not urls:
                    continue
                chunks.append({"id":len(chunks),"file":str(p.relative_to(REPOSITORY_DIR)),"urls":list(dict.fromkeys(urls)),"text":b})
    atomic_json(WORK / "source_files.json",files)
    atomic_json(WORK / "source_chunks.json",chunks)
    print("Source files",len(files),"blocks",len(chunks),"chars",sum(x["chars"] for x in files))


if __name__=="__main__":
    snapshot()
    index_sources()
