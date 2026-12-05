"""Preserved dated research/report recipe."""
from __future__ import annotations
from market_analysis.storage import atomic_csv


from market_analysis.reports.recipe_replay import replay_job


@replay_job('market-bottom-2026-11-04', 'output/runs/investment-research/2026-11-04_market_bottom_ai_trade_plan')
def main(work):
    from market_analysis.paths import PROJECT_DIR
    import json
    import numpy as np
    import pandas as pd

    BASE = PROJECT_DIR
    REPORT = BASE / "output/runs/market-report/market_report_20261104_200201"
    CACHE = BASE / "data/market_cache/yahoo"
    OUT = work
    ASOF = pd.Timestamp("2026-11-03")
    manifest = json.loads((REPORT / "manifest.json").read_text())
    vals = pd.read_csv(REPORT / "valuations.csv").set_index("Symbol")
    summary = pd.read_csv(REPORT / "summary_daily.csv").set_index("Symbol")

    def load(symbol):
        d = pd.read_parquet(CACHE / "daily/parquet" / f"{symbol}.parquet").sort_index()
        d = d[~d.index.duplicated(keep="last")].loc[:ASOF].copy()
        # Use the report's split/dividend adjusted OHLC basis consistently.
        from market_analysis.prices import price_frame

        d = price_frame(d)
        for n in [10, 20, 50, 150, 200]:
            d[f"MA{n}"] = d.Close.rolling(n).mean()
        tr = pd.concat(
            [d.High - d.Low, (d.High - d.Close.shift()).abs(), (d.Low - d.Close.shift()).abs()], axis=1
        ).max(axis=1)
        d["ATR"] = tr.rolling(14).mean()
        d["V50"] = d.Volume.rolling(50).mean()
        return d

    def plain(o):
        if isinstance(o, np.bool_):
            return bool(o)
        if isinstance(o, dict):
            return {k: plain(v) for k, v in o.items()}
        if isinstance(o, list):
            return [plain(v) for v in o]
        if isinstance(o, (np.floating, float)):
            return float(o) if np.isfinite(o) else None
        if isinstance(o, np.integer):
            return int(o)
        if isinstance(o, (pd.Timestamp,)):
            return str(o.date())
        return o

    data = {}
    frames = {}
    spy = load("SPY")
    for inst in manifest["instruments"]:
        s = inst["symbol"]
        if inst["market"] not in ["US", "CBOE"]:
            continue
        try:
            d = load(s)
        except Exception:
            continue
        if len(d) < 30:
            continue
        frames[s] = d
        c = d.Close.iloc[-1]
        atr = d.ATR.iloc[-1]
        r = d.iloc[-1]
        m = {n: float(r[f"MA{n}"]) for n in [10, 20, 50, 150, 200]}
        rec = {
            **inst,
            "close": c,
            "date": d.index[-1],
            "atr": atr,
            "atr_pct": 100 * atr / c,
            "mas": m,
            "vrel": r.Volume / d.V50.iloc[-2],
            "return1": 100 * (c / d.Close.iloc[-2] - 1),
            "return5": 100 * (c / d.Close.iloc[-6] - 1),
            "return10": 100 * (c / d.Close.iloc[-11] - 1),
            "return20": 100 * (c / d.Close.iloc[-21] - 1),
            "high52": d.High.tail(252).max(),
            "low52": d.Low.tail(252).min(),
            "high63": d.High.tail(63).max(),
            "low63": d.Low.tail(63).min(),
            "low20": d.Low.tail(20).min(),
            "low20_date": d.Low.tail(20).idxmin(),
            "last_high": r.High,
            "ma200_slope20": 100 * (m[200] / d.MA200.iloc[-21] - 1) if len(d) >= 220 else None,
            "dollar_volume20": (d.Close * d.Volume).tail(20).mean(),
            "notes": str(summary.loc[s, "Notes"])
            if s in summary.index and pd.notna(summary.loc[s, "Notes"])
            else "",
        }
        rec["drawdown52"] = 100 * (c / rec["high52"] - 1)
        rec["rs20"] = rec["return20"] - 100 * (spy.Close.iloc[-1] / spy.Close.iloc[-21] - 1)
        rec["trend_checks"] = [
            c > m[50],
            c > m[150],
            c > m[200],
            m[50] > m[150] > m[200],
            bool(rec["ma200_slope20"] and rec["ma200_slope20"] > 0),
            c >= 0.75 * rec["high52"],
            c >= 1.25 * rec["low52"],
        ]
        rec["trend_count"] = sum(rec["trend_checks"])
        for mon, label in [("2026-03", "march"), ("2026-07", "july")]:
            a = d.loc[mon] if any(d.index.strftime("%Y-%m") == mon) else pd.DataFrame()
            if len(a):
                date = a.Low.idxmin()
                level = a.Low.min()
                sub = d.loc[date:].iloc[1:21]
                rec[label] = {
                    "date": date,
                    "low": level,
                    "bounce20_pct": 100 * (sub.High.max() / level - 1),
                    "distance_pct": 100 * (c / level - 1),
                }
        piv = []
        for j in range(max(5, len(d) - 150), len(d) - 3):
            lo = d.Low.iloc[j]
            if lo <= d.Low.iloc[j - 5 : j + 4].min():
                ahead = d.iloc[j + 1 : min(j + 21, len(d))]
                bounce = ahead.High.max() / lo - 1
                if bounce >= max(0.06, 2 * d.ATR.iloc[j] / lo):
                    piv.append(
                        {
                            "kind": "rebound low",
                            "date": d.index[j],
                            "level": lo,
                            "bounce_pct": 100 * bounce,
                            "confirmed": d.index[j + 3],
                        }
                    )
        rec["pivots"] = piv
        supports = []
        for p in piv:
            if p["level"] < c and p["level"] > c * 0.75:
                supports.append({**p, "strength": 3 + (p["bounce_pct"] >= 15)})
        for n in [20, 50, 150, 200]:
            level = m[n]
            if not np.isfinite(level) or level >= c or level < c * 0.75:
                continue
            # A MA is eligible as support only if not decisively violated in the prior
            # five completed sessions; recent touch/recovery is separately disclosed.
            sub = d.tail(5)
            intact = bool((sub.Close >= sub[f"MA{n}"] - 0.5 * sub.ATR).all())
            if intact:
                supports.append(
                    {
                        "kind": f"{n}D SMA",
                        "date": d.index[-1],
                        "level": level,
                        "strength": 2 + (n in [150, 200]),
                        "intact5": True,
                    }
                )
        rec["supports"] = supports
        if s in vals.index:
            v = vals.loc[s]
            rec["valuation"] = {k: v[k] for k in vals.columns if k not in ["Name", "Market"]}
            pe = v["Current P/E (TTM)"]
            fpe = v["Forward P/E"]
            ps = v["Current P/S (TTM)"]
            fps = v["Forward P/S (next FY)"]
            rec["implied_eps_change"] = 100 * (pe / fpe - 1) if pe > 0 and fpe > 0 else None
            rec["implied_sales_change"] = 100 * (ps / fps - 1) if ps > 0 and fps > 0 else None
        data[s] = rec
    metrics = []
    for s in [
        "SPY",
        "QQQ",
        "SOXX",
        "IWM",
        "MAGS",
        "XMAG",
        "IGV",
        "^VIX",
        "^TNX",
        "NVDA",
        "MSFT",
        "GOOG",
        "AMZN",
        "MU",
        "AMD",
    ]:
        a = data[s]
        d = frames[s]
        metrics.append(
            {
                "symbol": s,
                "close": a["close"],
                "r1": a["return1"],
                "r5": a["return5"],
                "r20": a["return20"],
                "dd52": a["drawdown52"],
                "vrel": a["vrel"],
                "low20": a["low20"],
                **{f"ma{n}": v for n, v in a["mas"].items()},
                "july_low": a.get("july", {}).get("low"),
            }
        )
    print(pd.DataFrame(metrics).round(2).to_string(index=False))
    stocks = [
        a
        for a in data.values()
        if a["asset_type"] == "stock"
        and a["date"] == ASOF
        and a["close"] >= 5
        and a["dollar_volume20"] >= 20e6
    ]
    print("LIQUID US STOCK UNIVERSE", len(stocks))
    print(
        "BREADTH",
        {
            str(n): round(100 * sum(a["close"] > a["mas"][n] for a in stocks) / len(stocks), 1)
            for n in [20, 50, 150, 200]
        },
    )
    print("STAGE PROXY", sum(a["trend_count"] == 7 for a in stocks))
    (OUT / "metrics.json").write_text(json.dumps(plain(data), indent=2, allow_nan=False))
    for s, d in frames.items():
        atomic_csv(d, OUT / (s.replace("^", "INDEX_") + "_ohlcv.csv"))


if __name__ == "__main__":
    raise SystemExit(main())
