"""Preserved dated research/report recipe."""
from __future__ import annotations
from market_analysis.storage import atomic_csv


from market_analysis.reports.recipe_replay import replay_job


@replay_job('bounce-2026-11-06', 'output/runs/investment-research/bounce_2026-11-06')
def main(work):
    from market_analysis.paths import PROJECT_DIR
    import json, re, hashlib
    import pandas as pd
    import numpy as np

    BASE = PROJECT_DIR
    RUN = BASE / "output/runs/market-report/market_report_20261106_211428"
    OUT = work
    from market_analysis import relative_strength_index, price_frame

    report = (OUT / "report.txt").read_text()
    chart = {}
    for page in re.split(r"--- PAGE (\d+) ---", report)[1:][::2]:
        body = report.split(f"--- PAGE {page} ---")[1].split("--- PAGE")[0]
        prev = 0
        for m in re.finditer(r"RSIRSI14:([\d.]+|N/A)\n([^\n]+?) \|", body):
            sym = m[2].replace(" ", "")
            pre = re.findall(r"Pre ([\d,.]+)(\d{2}/\d{2} \d{2}:\d{2} ET)", body[prev : m.start()])
            chart[sym] = {
                "pdf_rsi": float(m[1]) if m[1] != "N/A" else None,
                "page": int(page),
                "pre": float(pre[-1][0].replace(",", "")) if pre else None,
                "pre_time": pre[-1][1] if pre else None,
            }
            prev = m.end()
    summary = pd.read_csv(RUN / "summary_daily.csv").set_index("Symbol")
    valuation = pd.read_csv(RUN / "valuations.csv").set_index("Symbol")
    rows = []
    for symbol, s in summary.iterrows():
        path = BASE / "data/market_cache/yahoo/daily/parquet" / f"{symbol}.parquet"
        if not path.exists():
            continue
        meta = json.loads(path.with_suffix(".json").read_text())
        raw = pd.read_parquet(path).sort_index()
        raw = raw[raw.index <= pd.Timestamp(s["Price date"])]
        df = price_frame(raw)
        c = df.Close
        rs = relative_strength_index(c)
        tr = pd.concat(
            [df.High - df.Low, (df.High - c.shift()).abs(), (df.Low - c.shift()).abs()], axis=1
        ).max(axis=1)
        atr = tr.iloc[-14:].mean()
        last = df.iloc[-1]
        close = last.Close
        last252 = df.tail(252)
        last63 = df.tail(63)
        peak = last252.High.idxmax()
        after = last252.loc[peak:]
        trough = after.Low.idxmin()
        val = valuation.loc[symbol].to_dict()
        d = {
            "symbol": symbol,
            "name": s["Name"],
            "category": s["Category"],
            "asset_type": meta["asset_type"],
            "market": s["Market"],
            "date": s["Price date"],
            "currency": s["Currency"],
            "close": close,
            "rsi": rs.iloc[-1],
            "rsi_prev": rs.iloc[-2],
            "day": (c.iloc[-1] / c.iloc[-2] - 1) * 100,
            "ret5": (c.iloc[-1] / c.iloc[-6] - 1) * 100 if len(c) > 5 else None,
            "ret20": (c.iloc[-1] / c.iloc[-21] - 1) * 100 if len(c) > 20 else None,
            "low": last.Low,
            "high": last.High,
            "prev_high": df.High.iloc[-2],
            "prev_close": c.iloc[-2],
            "low20": df.Low.tail(20).min(),
            "high20": df.High.tail(20).max(),
            "close_location": (close - last.Low) / (last.High - last.Low) * 100
            if last.High > last.Low
            else 50,
            "volume_ratio": last.Volume / df.Volume.iloc[-51:-1].mean()
            if df.Volume.iloc[-51:-1].mean() > 0
            else None,
            "adv20_usd": (df.Volume * c).iloc[-21:-1].mean(),
            "atr14_simple": atr,
            "atr_pct": atr / close * 100,
            "drawdown252": (close / last252.High.max() - 1) * 100,
            "peak_date": str(peak.date()),
            "peak": last252.High.max(),
            "peak_to_trough": (after.Low.min() / last252.High.max() - 1) * 100,
            "trough_date": str(trough.date()),
            "low63": last63.Low.min(),
            "high63": last63.High.max(),
            "notes": s["Notes"] if pd.notna(s["Notes"]) else "",
            "fpe": val["Forward P/E"],
            "tpe": val["Current P/E (TTM)"],
            "fps": val["Forward P/S (next FY)"],
            "ps": val["Current P/S (TTM)"],
            "valuation_time": val["Snapshot (UTC)"],
            "cache_checked": meta.get("last_check_at"),
            "bars": len(df),
            "cache_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }
        for n in [10, 20, 50, 150, 200]:
            d[f"ma{n}"] = c.tail(n).mean() if len(c) >= n else None
            d[f"d{n}"] = (close / d[f"ma{n}"] - 1) * 100 if d[f"ma{n}"] else None
        d.update(chart.get(symbol, {}))
        if d.get("pre"):
            d["gap"] = (d["pre"] / close - 1) * 100
            d["pre_risk_low"] = (1 - last.Low / d["pre"]) * 100
            d["ma20_upside"] = (d["ma20"] / d["pre"] - 1) * 100
            cc = pd.concat([c, pd.Series([d["pre"]], index=[c.index[-1] + pd.Timedelta(days=1)])])
            d["rsi_if_pre_close"] = relative_strength_index(cc).iloc[-1]
        rows.append(d)

    def clean(x):
        if isinstance(x, dict):
            return {k: clean(v) for k, v in x.items()}
        if isinstance(x, list):
            return [clean(v) for v in x]
        if isinstance(x, (float, np.floating)) and not np.isfinite(x):
            return None
        if isinstance(x, np.generic):
            return x.item()
        return x

    rows = clean(rows)
    (OUT / "metrics.json").write_text(json.dumps(rows, indent=2))
    df = pd.DataFrame(rows)
    atomic_csv(df, OUT / "metrics.csv", index=False)
    print(
        "Instruments",
        len(df),
        "PDF RSI matched",
        df.pdf_rsi.notna().sum(),
        "max RSI difference",
        (df.rsi - df.pdf_rsi).abs().max(),
    )
    print("US stocks", len(df[(df.market == "US") & (df.asset_type == "stock")]))
    print(
        df[df.symbol.isin(["SPY", "QQQ", "SOXX", "NVDA", "^VIX"])][
            [
                "symbol",
                "close",
                "rsi",
                "pre",
                "gap",
                "low",
                "high",
                "ma10",
                "ma20",
                "ma50",
                "ma200",
                "day",
                "volume_ratio",
                "close_location",
                "drawdown252",
            ]
        ]
        .round(3)
        .to_string(index=False)
    )
    print("\nSTOCK SCREEN")
    cols = [
        "symbol",
        "category",
        "close",
        "rsi",
        "pre",
        "gap",
        "d20",
        "d200",
        "fpe",
        "fps",
        "volume_ratio",
        "drawdown252",
        "pre_risk_low",
    ]
    print(
        df[(df.market == "US") & (df.asset_type == "stock")]
        .sort_values("rsi")[cols]
        .round(2)
        .to_string(index=False)
    )


if __name__ == "__main__":
    raise SystemExit(main())
