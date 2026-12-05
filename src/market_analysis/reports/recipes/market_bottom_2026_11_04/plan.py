"""Preserved dated research/report recipe."""
from __future__ import annotations


from market_analysis.reports.recipe_replay import replay_job


@replay_job('market-bottom-2026-11-04', 'output/runs/investment-research/2026-11-04_market_bottom_ai_trade_plan')
def main(work):
    import json, math

    OUT = work
    m = json.loads((OUT / "metrics.json").read_text())
    symbols = "MSFT NVDA AMZN TSM AAPL AVGO AMD MU ASML ETN CDNS CRWD CRM ADBE STM FSLR ON GEV QCOM META CRDO ARM PLTR NET DDOG DELL HPE SMCI ORCL NBIS LRCX AMAT SNPS VRT GOOG TSEM FN MRVL LITE COHR CIEN SNDK WDC STX CRWV IREN BE TXN KLAC AAOI".split()
    assert len(symbols) == 50

    def cap(x, lo, hi):
        return min(hi, max(lo, x))

    plans = []
    for s in symbols:
        a = m[s]
        from market_analysis.reports.history import research_history

        d = research_history(OUT, s, session=a["date"], expected_close=a["close"])
        c = a["close"]
        atr = a["atr"]
        entry = math.ceil((a["last_high"] + 0.05 * atr) * 100) / 100
        break_entry = entry
        # Resistance is observed in the cache, never an analyst percentage target.
        candidates = []
        for n in [20, 50, 150, 200]:
            v = a["mas"][str(n)]
            if v is not None and v > entry + 0.25 * atr:
                candidates.append((v, f"{n}D SMA"))
        for j in range(max(3, len(d) - 63), len(d) - 3):
            if d.High.iloc[j] >= d.High.iloc[j - 3 : j + 4].max() and d.High.iloc[j] > entry + 0.25 * atr:
                candidates.append((d.High.iloc[j], str(d.index[j].date()) + " swing high"))
        t1, t1name = min(candidates) if candidates else (a["high52"], "252-session high")
        t2 = max(d.High.tail(20).max(), a["mas"]["50"] or 0)
        t2 = min(t2, a["high63"])
        if t2 <= entry:
            t2 = a["high52"]
        setups = []
        for p in a["supports"]:
            # Old rebound lows must have produced a material recovery, not a minor wiggle.
            if p["kind"] == "rebound low" and p["bounce_pct"] < 10:
                continue
            stop = math.floor((p["level"] - 0.5 * atr) * 100) / 100
            if stop <= 0 or stop >= entry:
                continue
            route = "BREAK/HOLD"
            proposed = entry
            # A pullback alternative is usable only after a support test and intraday turn.
            # Entry is half an ATR above support; stop is half an ATR below it.
            pb = math.ceil((p["level"] + 0.5 * atr) * 100) / 100
            if (100 * (entry - stop) / entry > 9.5 or (t2 - entry) / (entry - stop) < 2) and pb < entry:
                proposed = pb
                route = "RETEST"
            risk = 100 * (proposed - stop) / proposed
            riskatr = (proposed - stop) / atr
            isma = "SMA" in p["kind"]
            breached = False
            if not isma:
                later = d.loc[p["date"] :].iloc[1:]
                breached = bool((later.Close < p["level"] - 0.5 * later.ATR).any())
            valid = risk <= 9.5 and (t2 - proposed) / (proposed - stop) >= 2
            # Prefer structural support, sensible room against daily volatility, and <=5% risk.
            q = (20 if isma else 17) + cap(5 - risk, -12, 3) * 1.3
            q += 3 if not breached else -5
            q -= 5 if riskatr < 1 else 0
            q += 10 if valid else -10
            q += 5 if route == "BREAK/HOLD" else -1
            q -= max(0, 100 * (c - proposed) / c - 3) * 2
            setups.append((q, p, stop, risk, riskatr, breached, proposed, route))
        if setups:
            _, p, stop, risk, riskatr, breached, entry, route = max(setups, key=lambda x: x[0])
            near = [
                (v, f"{n}D SMA")
                for n, v in a["mas"].items()
                if n != "10" and v is not None and v > entry + 0.25 * atr
            ]
            candidates2 = [x for x in candidates if x[0] > entry + 0.25 * atr] + near
            t1, t1name = min(candidates2) if candidates2 else (a["high52"], "252-session high")
            riskcash = entry - stop
            r1 = (t1 - entry) / riskcash
            r2 = (t2 - entry) / riskcash
            # Ceiling also protects at least 2R to the higher resistance objective.
            maxentry = math.floor(min(stop / 0.905, (t2 + 2 * stop) / 3) * 100) / 100
            preferred = math.floor(min(stop / 0.95, (t2 + 2 * stop) / 3) * 100) / 100
            status = (
                "PREFERRED"
                if risk <= 5 and r2 >= 2
                else ("CONDITIONAL" if risk <= 9.5 and r2 >= 2 else "WAIT")
            )
            if maxentry < entry:
                status = "WAIT"
            if route == "RETEST" and status in ["PREFERRED", "CONDITIONAL"]:
                status = "PULLBACK"
            # First resistance <1R is highlighted; do not represent a distant target as easy upside.
            if r1 < 1 and status == "PREFERRED":
                status = "CONDITIONAL"
            support = p
        else:
            p = stop = risk = riskatr = r1 = r2 = preferred = maxentry = None
            breached = False
            status = "NO SETUP"
            support = None
            route = "NONE"
        v = a.get("valuation", {})
        fpe = v.get("Forward P/E")
        fps = v.get("Forward P/S (next FY)")
        val = 0
        if fpe and fpe > 0:
            val += cap((50 - fpe) / 4, 0, 10)
        if fps and fps > 0:
            val += cap((15 - fps) * 0.4, 0, 5)
        # Quality scores are reviewed alongside sourced fundamental notes, not inferred from P/E alone.
        quality = {
            "MSFT": 10,
            "NVDA": 9,
            "TSM": 8,
            "ASML": 7,
            "ETN": 5,
            "CDNS": 8,
            "CRWD": 6,
            "AMZN": 7,
            "AMD": 8,
            "MU": 7,
            "ON": 7,
            "TSEM": 8,
            "FN": 8,
            "LITE": 7,
            "SNDK": 7,
            "CRDO": 7,
            "GEV": 8,
            "QCOM": 6,
            "AVGO": 7,
            "META": 6,
            "GOOG": 5,
            "SMCI": 3,
            "ORCL": 4,
            "NBIS": 5,
            "CRWV": 3,
            "IREN": 2,
            "AAOI": 2,
            "BE": 4,
            "PLTR": 6,
            "CRM": 2,
            "ADBE": 2,
            "STM": 4,
        }.get(s, 3)
        risk_score = (
            0
            if risk is None
            else cap(28 - 2.4 * risk, 0, 28) + (4 if not breached else 0) + (3 if riskatr >= 1 else 0)
        )
        upside_score = 0 if r2 is None else cap(r2 * 3.2, 0, 18) + cap((t2 / entry - 1) * 50, 0, 7)
        trend_score = 10 * a["trend_count"] / 7
        score = risk_score + upside_score + val + quality + trend_score
        if r1 is not None and r1 < 1:
            score -= 5
        if a["atr_pct"] > 6:
            score -= 5
        if status in ["WAIT", "NO SETUP"]:
            score -= 20
        if route == "RETEST":
            score -= 5
        score -= max(0, 100 * (c - entry) / c - 3) * 2
        plans.append(
            {
                "symbol": s,
                "entry": entry,
                "support": support,
                "stop": stop,
                "risk_pct": risk,
                "risk_atr": riskatr,
                "breached": breached,
                "t1": float(t1),
                "t1_basis": t1name,
                "t2": float(t2),
                "r1": r1,
                "r2": r2,
                "upside_pct": 100 * (t2 / entry - 1),
                "max_entry": maxentry,
                "preferred_cap": preferred,
                "status": status,
                "route": route,
                "break_entry": break_entry,
                "score": round(score, 1),
                "score_parts": [risk_score, upside_score, val, quality, trend_score],
            }
        )
    plans.sort(
        key=lambda a: (a["status"] in ["PREFERRED", "CONDITIONAL", "PULLBACK"], a["score"]), reverse=True
    )
    for i, p in enumerate(plans, 1):
        p["rank"] = i
    (OUT / "plans.json").write_text(json.dumps(plans, indent=2, allow_nan=False))
    for p in plans:
        s = p["symbol"]
        a = m[s]
        print(
            p["rank"],
            s,
            p["status"],
            "E",
            p["entry"],
            "S",
            p["stop"],
            "risk",
            round(p["risk_pct"] or 0, 1),
            "T1",
            round(p["t1"], 2),
            "T2",
            round(p["t2"], 2),
            "R",
            round(p["r2"] or 0, 1),
            "cap",
            p["max_entry"],
            "support",
            str(p["support"]),
            "score",
            p["score"],
        )


if __name__ == "__main__":
    raise SystemExit(main())
