"""Create the combined technical, fundamental and macro ranking PDF.

All input CSVs, technical plans and price caches are read-only. PDF charts use
the requested dark reference palette and the aligned price/volume layout.
Run with the bundled artifact Python. No live quote/valuation refresh is implied."""
from __future__ import annotations
from market_analysis.storage import copy_artifact


from market_analysis.reports.recipe_replay import frozen_seed, publish_recipe, replay_job


@replay_job('combined-top10-2026-11-02')
def main(work):
    from market_analysis.paths import PROJECT_DIR
    from pathlib import Path
    from io import BytesIO
    import csv
    import hashlib
    import html
    import json
    from reportlab.pdfgen import canvas
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.lib.colors import HexColor, white
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import Paragraph
    from pypdf import PdfReader, PdfWriter, Transformation

    DATE = "2026-11-02"
    W, H = 1200, 900
    WORK = work
    OUT = work / "combined_structural_fundamental_top10_2026-11-02.pdf"
    RESEARCH = frozen_seed("output/runs/investment-research/combined_top10_2026-11-02.json")
    PLANS = PROJECT_DIR / "output/runs/investment-research/structural_trade_ranking_2026-11-01.json"
    MACRO = (
        PROJECT_DIR / "output/runs/published-sources/markdown"
        / "seven_day_market_summary_2026-10-25T16-00_2026-11-01T16-00_revised.md"
    )
    VAL_ROOT = PROJECT_DIR / "output/runs/market-report"
    CHART_ROOT = WORK / "chart_inputs/charts"
    RATINGS = {
        "ADSK": ([8, 10, 9], 13, 3, 3),
        "INTU": ([7, 10, 10], 14, 3, 2),
        "BSY": ([7, 8, 9], 10, 3, 4),
        "SNPS": ([8, 8, 9], 10, 3, 3),
        "OKTA": ([7, 9, 9], 6, 5, 3),
        "MU": ([10, 9, 6], 12, 2, 1),
        "FROG": ([9, 8, 7], 4, 5, 2),
        "COHR": ([9, 8, 7], 12, 1, 1),
        "SHOP": ([9, 9, 8], 5, 5, 2),
        "CRWD": ([9, 9, 9], 1, 5, 3),
        "IFNNY": ([7, 8, 7], 11, 2, 4),
        "GTLB": ([8, 5, 7], 9, 5, 2),
        "CIEN": ([9, 7, 8], 10, 1, 1),
        "SMCI": ([9, 6, 5], 12, 1, 1),
        "FIG": ([10, 5, 6], 8, 1, 1),
        "TSLA": ([5, 5, 6], 1, 3, 1),
        "NBIS": ([10, 4, 4], 4, 1, 0),
        "HSAI": ([7, 5, 5], 4, 1, 1),
        "WRD": ([5, 1, 3], 3, 1, 1),
        "RDW": ([5, 2, 3], 5, 1, 2),
    }
    SOURCES = {
        "ADSK": (
            "Autodesk Q2 FY2027 results, Aug 27, 2026",
            "https://investors.autodesk.com/index.php/news-releases/news-release-details/autodesk-inc-announces-fiscal-2027-second-quarter-results",
        ),
        "INTU": (
            "Intuit FY2026 results and FY2027 guidance, Aug 25, 2026",
            "https://www.sec.gov/Archives/edgar/data/896878/000089687826000029/fy26q4earningspressrelease.htm",
        ),
        "BSY": (
            "Bentley Q2 2026 results, Aug 6, 2026",
            "https://investors.bentley.com/news-releases/news-release-details/bentley-systems-announces-second-quarter-2026-results",
        ),
        "SNPS": (
            "Synopsys Q3 FY2026 results, Aug 26, 2026",
            "https://investor.synopsys.com/news/news-details/2026/Synopsys-Posts-Financial-Results-for-Third-Quarter-Fiscal-Year-2026/",
        ),
        "OKTA": (
            "Okta Q2 FY2027 results, Aug 27, 2026",
            "https://investor.okta.com/news-and-events/news-releases/news-details/2026/Okta-Announces-Second-Quarter-Fiscal-Year-2027-Financial-Results/default.aspx",
        ),
        "MU": (
            "Micron Q4 FY2026 results, Sep 30, 2026",
            "https://investors.micron.com/news/press-release/2026/Micron-Technology-Inc--Reports-Record-Fiscal-Fourth-Quarter-and-Full-Year-2026-Results/",
        ),
        "FROG": (
            "JFrog Q2 2026 results, Aug 6, 2026",
            "https://investors.jfrog.com/news/news-details/2026/JFrog-Announces-Second-Quarter-2026-Results/default.aspx",
        ),
        "COHR": (
            "Coherent Q4 FY2026 results, Aug 12, 2026",
            "https://ir.coherent.com/news-releases/news-release-details/coherent-corp-reports-fourth-quarter-and-full-year-fiscal-2026",
        ),
        "SHOP": (
            "Shopify Q2 2026 results, Aug 5, 2026",
            "https://www.shopify.com/investors/press-releases/shopify-delivers-big-30-growth-across-gmv-revenue-gross-profit",
        ),
        "CRWD": (
            "CrowdStrike Q2 FY2027 results, Aug 26, 2026",
            "https://ir.crowdstrike.com/news-releases/news-release-details/crowdstrike-reports-second-quarter-fiscal-year-2027-financial",
        ),
        "IFNNY": (
            "Infineon Q3 FY2026 results, Aug 5, 2026",
            "https://www.infineon.com/press-release/2026/infpr202608-125",
        ),
        "GTLB": (
            "GitLab Q2 FY2027 results, Sep 1, 2026",
            "https://ir.gitlab.com/news/news-details/2026/GitLab-Reports-Second-Quarter-Fiscal-Year-2027-Financial-Results/default.aspx",
        ),
        "CIEN": (
            "Ciena Q3 FY2026 results, Sep 3, 2026",
            "https://investor.ciena.com/news/news-details/2026/Ciena-Reports-Fiscal-Third-Quarter-2026-Financial-Results/default.aspx",
        ),
        "SMCI": (
            "Supermicro preliminary Q1 FY2027 update, Oct 20, 2026",
            "https://www.supermicro.com/en/pressreleases/supermicro-provides-first-quarter-fiscal-year-2027-preliminary-business-update",
        ),
        "FIG": (
            "Figma Q2 2026 results, Aug 5, 2026",
            "https://investor.figma.com/news-events/news/news-details/2026/Figma-Announces-Second-Quarter-2026-Financial-Results/default.aspx",
        ),
        "NBIS": (
            "Nebius Q2 2026 results, Aug 12, 2026",
            "https://www.sec.gov/Archives/edgar/data/1513845/000110465926094568/tm2622968d1_ex99-1.htm",
        ),
        "HSAI": (
            "Hesai Q2 2026 results, Aug 18, 2026",
            "https://investor.hesaitech.com/news-releases/news-release-details/hesai-group-reports-second-quarter-2026-unaudited-financial",
        ),
        "WRD": (
            "WeRide Q2 2026 results, Aug 12, 2026",
            "https://ir.weride.ai/news-releases/news-release-details/accelerating-european-expansion-through-proven-asset-light-model",
        ),
        "RDW": (
            "Redwire Q2 2026 results, Aug 5, 2026",
            "https://ir.rdw.com/news-events/press-releases/detail/240/redwire-corporation-reports-second-quarter-2026-financial",
        ),
        "TSLA": (
            "Tesla Q3 2026 Form 10-Q, Oct 2026",
            "https://www.sec.gov/Archives/edgar/data/1318605/000162828026066775/tsla-20260930.htm",
        ),
    }
    NOTES = {
        "ADSK": {
            "thesis": "Best combined score: cash generation, moderate forward valuation and the smallest planned stop distance.",
            "facts": "Q2 FY27 revenue $2.046B (+16% YoY), GAAP operating margin 29%, FCF $561M (+24%). FY27 FCF guide $2.725-2.750B. Current RPO grew 12%; total RPO only 2%.",
            "fund": "Recurring design workflows and profitable growth earn high quality marks. MaintainX integration and weaker total RPO deserve scrutiny; management attributes some RPO weakness to shorter contract duration.",
            "macro": "Infrastructure and manufacturing workflows offer a better fit than generic seat-based software, but Citrini's broad software short remains a headwind. Rate and construction sensitivity persist.",
            "risk": "The $0.45 entry band is only 0.19% wide. A genuine reversal may never fill it. Long-MA repair is incomplete; this is not a full Trend Template pass.",
            "value": "17.58x forward P/E and 5.64x forward P/S are more forgiving than the high-growth SaaS group. They do not establish fair value.",
            "trigger": "Wait for a constructive retest near the $240.03 20D and a bullish reversal inside $240.37-240.82. Preserve the $233.15 stop below the $233.95 200D. Skip a trigger above the ceiling.",
        },
        "INTU": {
            "thesis": "Strongest blend of established profitability and low recorded forward multiples, with a wider entry band than ADSK.",
            "facts": "FY26 revenue $21.4B (+14%), GAAP operating income $5.9B (+20%), GAAP EPS $16.46 (+20%), operating cash flow $8.838B. FY27 revenue guide +9-10%; TurboTax US units fell 2% in FY26.",
            "fund": "Tax/accounting workflows support repeat business and cash conversion. Slower guided growth and falling tax units temper the durability score. FY27 adjusted metrics begin including stock compensation.",
            "macro": "Less dependent on AI infrastructure funding, but vulnerable to AI tax/accounting competition, small-business stress and credit demand. Citrini's software concern applies here too.",
            "risk": "The 200D at $357.61 caps the first trade objective; it is declining resistance. A sustained business is not proof that the right-side chart repair will succeed.",
            "value": "12.66x forward P/E and 3.57x forward P/S support relative value. Consensus EPS periods and new SBC treatment are not reconciled to company guidance.",
            "trigger": "Require a successful retest and bullish reversal around the $328.19 150D, filled at $326.85-330.56. Keep the stop below the $318.41 50D. Reassess or exit before Nov 19 results.",
        },
        "BSY": {
            "thesis": "Recurring infrastructure software with low observed volatility; high research rank, but an earnings wait and very narrow band.",
            "facts": "Q2 revenue $410.7M (+12.8% YoY), subscriptions $378.6M (+13.6%), constant-currency ARR growth 12%, retention 109%. GAAP operating margin 21.6% versus 23.2%; FCF $63.8M versus $57.0M. H1 FCF fell to $251.7M from $273.4M.",
            "fund": "Infrastructure subscriptions support visibility and positive cash generation. Slower retention and contracting margins prevent a top quality score despite the recurring model.",
            "macro": "Physical infrastructure investment fits the weekly report's preference for power and industrial demand. Software repricing and public/private project delays remain relevant.",
            "risk": "Nov 5 results can erase the support reference. The $0.13 band is just 0.34% wide; the score rewards low measured volatility, not guaranteed execution.",
            "value": "25.90x forward P/E and 6.59x forward P/S are reasonable relative to expensive SaaS peers, but not a deep-value multiple for roughly low-teens growth.",
            "trigger": "Wait until after Nov 5 results. Rebuild support after any gap; then require a successful lower retest near the 20D and a bullish reversal at $38.23-38.36. Do not chase the $40.90 close.",
        },
        "SNPS": {
            "thesis": "Profitable semiconductor design infrastructure with a tighter planned stop than the more volatile chip suppliers.",
            "facts": "Q3 FY26 revenue $2.477B versus $1.740B; GAAP EPS $2.84 and adjusted EPS $3.91. FY26 revenue midpoint guide $9.715B and FCF guide about $2.6B. Full-year revenue includes $2.98B of expected Ansys sales.",
            "fund": "EDA and engineering workflows have recurring design demand and switching costs. Acquisition contribution means headline growth is not organic; integration, leverage and export restrictions reduce cash-quality confidence.",
            "macro": "Benefits from chip-design complexity without owning a neocloud's full buildout. Semiconductor weakness and China/export controls can still overwhelm that advantage.",
            "risk": "A 50D below the long MAs leaves a repair setup. First objective is the $491.39 rebound high; there is no evidence here for a higher 4-12 week target.",
            "value": "25.17x forward P/E and 8.14x forward P/S are moderate relative to premium software, with acquisition accounting and forecast execution still important.",
            "trigger": "Wait for a lower retest around the 10D near $457, while the 150D/200D cluster near $443 holds. Fill only at $455.15-458.12; stop $441.49. Verify the next official earnings date first.",
        },
        "OKTA": {
            "thesis": "The strongest retained-trend setup with a sizeable target, supported by GAAP profitability and cash flow.",
            "facts": "Q2 FY27 revenue $805M (+11% YoY), cRPO +14%, GAAP operating income $107M (13% margin), FCF $227M (28% margin). Cash/investments $2.299B after settling $350M of notes.",
            "fund": "Identity and governance are necessary security workloads. Positive GAAP income and cash generation are stronger evidence than an AI narrative alone, although revenue growth is only low teens.",
            "macro": "Security may retain budget priority as AI agent identities proliferate. Broad software de-rating and slower enterprise spending remain opposing forces.",
            "risk": "47.56x forward earnings and 10.26x forward sales leave rerating risk. ATR is 6.84% of reference entry, above the 5% stop: whipsaw risk remains material.",
            "value": "Valuation earns only 6/15 despite good cash quality; the growth rate does not justify treating the recorded multiple as a bargain.",
            "trigger": "Require a lower retest and bullish reversal above the rising $192.78 50D, filled at $197.32-201.47. The $213.72 20D is an intermediate barrier. This MA stop does not invalidate the entire base.",
        },
        "MU": {
            "thesis": "The cheapest recorded forward P/E with exceptionally strong cash results, offset by memory-cycle and market-trend risk.",
            "facts": "Q4 FY26 revenue $54.23B versus $41.46B in Q3 and $11.32B a year earlier. GAAP EPS $32.87. Adjusted FCF $33.20B for Q4 and $62.31B for FY26.",
            "fund": "AI memory demand and current cash production are substantial. A cyclical supply/pricing business receives a lower durability score than recurring workflow software despite much faster current growth.",
            "macro": "The weekly memory discussion favors checking realized prices, not extrapolating peak margins. SOX below its 200D and stressed AI funding argue for patience even with strong results.",
            "risk": "4.26x forward P/E embeds consensus earnings growth, not a guaranteed cheap normalized profit stream. The CSV's next-FY revenue estimate is $319.68B versus FY26 $133.19B, about +140% implied.",
            "value": "Low multiple receives a cycle discount: 12/15 rather than a maximum score. Forward P/S is 3.13x. Neither ratio is a price target.",
            "trigger": "Wait for a constructive retest and reversal at $870.26-879.61. Keep $844.15 below the dated $849.25 Oct 22 rebound low. Repair the 20D/50D damage; first objective $950.55 precedes the $990 rebound high.",
        },
        "FROG": {
            "thesis": "Largest retained upside and R multiple, with strong cloud growth; valuation, volatility and results make it conditional.",
            "facts": "Q2 revenue $163.8M (+29% YoY), cloud revenue $87.5M (+53%), retention 121%, RPO +38%. FCF $53.7M and cash/investments $824.5M; GAAP operating loss $13.2M.",
            "fund": "Software supply-chain security and artifact management benefit from AI-generated code. Positive cash flow is useful, while GAAP losses and stock compensation still matter.",
            "macro": "Governance/security spending may prove durable, but Citrini's software short and market liquidity stress challenge premium multiples. Cloud growth alone cannot protect the share price.",
            "risk": "82.38x forward P/E and 15.16x forward P/S are expensive. ATR is 7.65% of entry; results Nov 5 can invalidate the entire band. The $94.39 close is above the entry ceiling.",
            "value": "Only 4/15 for value. Missing TTM P/E remains unavailable; it is not zero. The strong target payoff is not a win-probability estimate.",
            "trigger": "Wait until after Nov 5 results and revalidate the floor. Consider only a successful lower-base test and bullish reversal at $85.92-87.72. Keep $83.34 below the $84.02 Oct 16 low; reclaim the $94-97 MA cluster later.",
        },
        "COHR": {
            "thesis": "High rebound upside and much lower forward multiples than premium software, with the weakest loss-risk score of the ten.",
            "facts": "Q4 FY26 revenue $2.05B (+34% YoY; +42% pro forma), GAAP gross margin 38.5% (+277 bp), adjusted gross margin 40.2% (+215 bp). GAAP EPS $1.19; adjusted EPS $1.74.",
            "fund": "Optical components benefit from AI connectivity demand and demonstrated margin improvement. Capacity spending, customer funding and industry cyclicality limit durability confidence.",
            "macro": "The LITE/MRVL discussion reinforces optics' strategic importance but provides no acquisition floor for COHR. AI-credit stress and weak semiconductor price action remain headwinds.",
            "risk": "ATR is 9.17% of entry. Friday's test volume was 1.93x the anchor day's volume, contradicting a clean supply-dry-up test. Event Nov 4: no pre-results entry.",
            "value": "15.12x forward P/E and 2.82x forward P/S support a relative-value case, conditional on the forecast earnings ramp. Low multiples do not confirm the chart floor.",
            "trigger": "After Nov 4 results, rebuild the plan if there is a gap. Require the $203.55 Oct 23 floor to survive, then a higher low and bullish reversal within $207.84-212.21. A falling close in the band is not an entry.",
        },
        "SHOP": {
            "thesis": "Profitable growth and a retained long-term trend support inclusion despite a premium multiple and imminent earnings.",
            "facts": "Q2 revenue $3.583B (+34% YoY; +33% constant currency), GAAP operating income $488M, FCF $654M versus $422M; FCF margin 18% versus 16%.",
            "fund": "Merchant scale and cash conversion are attractive. A growth/valuation mismatch or weak consumer demand can still compress the equity multiple.",
            "macro": "Commerce is less directly dependent on neocloud funding, but oil-driven inflation and credit pressure can hurt merchants and consumers. Broad software valuation pressure still applies.",
            "risk": "64.06x forward P/E and 10.54x forward sales are demanding. Nov 3 results occur before the US open; existing support levels may become obsolete.",
            "value": "Only 5/15 for valuation. Strong growth and FCF support business quality but leave limited room for an earnings disappointment.",
            "trigger": "No new entry before Nov 3 results. After the event, require a successful $152.78 50D test and bullish reversal within $156.69-157.73. Keep $151.98; a gap below support invalidates the inherited plan.",
        },
        "CRWD": {
            "thesis": "High business quality and retained trend earn the final slot, with almost no valuation cushion; rank 10 is fragile.",
            "facts": "Q2 FY27 revenue $1.471B (+26% YoY), ARR $5.84B (+25%), net new ARR $332.8M, operating cash flow $530.3M and FCF $377.4M (26% margin).",
            "fund": "Security subscriptions and expanding platform adoption support durable demand. FCF includes stock-compensation effects and should not be treated as equivalent to owner earnings.",
            "macro": "Security is a relative budget priority, but the weekly report's broad software short and financing stress can overwhelm a premium stock even with good operating execution.",
            "risk": "155.43x forward P/E and 34.75x forward sales leave the most severe valuation downside here. The next official event date remains unverified; the last close is slightly above the entry ceiling.",
            "value": "1/15 for valuation. The recorded TTM P/E above 4,000x reflects a near-zero earnings denominator and is not a useful normal valuation anchor.",
            "trigger": "Require an actual bullish reversal above the rising $240.25 50D, filled within $246.27-250.01. Preserve $238.88 and the $272.29 first objective. Reclaim the 20D for continuation and verify the event calendar first.",
        },
    }
    RESERVE_NOTES = {
        "IFNNY": "Q3 revenue EUR4.172B and segment margin 19.1%; FY adjusted FCF guide EUR1.85B. Good AI-power fit and 16.57x forward P/E, but OTC execution/FX risk and a preliminary Nov 10 calendar keep it marginally below CRWD. These two are effectively tied.",
        "GTLB": "Q2 revenue +21%, but GAAP operating margin -20%, operating cash flow -$3.1M and adjusted FCF only $9.8M. At 52.09x forward P/E, weaker current cash conversion offsets the trend and 10.26% target upside.",
        "CIEN": "Q3 revenue $1.671B (+37%) and adjusted EPS $2.11 (+215%). Attractive optics growth at 27.04x forward P/E, but ATR 7.89% of entry and weak long-MA structure leave more loss/whipsaw risk than the leaders.",
        "SMCI": "Oct 20 preliminary Q1 revenue $18.5-19.5B and gross margin 12.0-12.5% improved versus guidance. At 5.80x forward P/E it is cheap on estimates; product-mix, working-capital/funding risk and Nov 3 results weaken confidence. Final results remain pending.",
        "FIG": "Q2 revenue +48% to $370.1M and retention 136%, but GAAP operating loss $117.3M; FCF $53.2M fell from $60.6M. Nov 4 results, 60.77x forward P/E and an unconfirmed reversal dilute the upside case.",
        "TSLA": "185.50x forward P/E and 12.92x forward sales price substantial future execution. The tighter 3.72% planned stop and 2R target do not offset valuation and project/capex uncertainty for this quality-focused screen.",
        "NBIS": "Q2 revenue $582.3M (+454%), adjusted EBITDA $236.2M, but net loss from continuing operations $190.4M. Forecast revenue ramp, heavy capex and customer financing dominate; missing forward P/E and 28.88x TTM sales reduce valuation confidence.",
        "HSAI": "Q2 net income RMB70.6M; growth is real, but the technical source flags an adjusted daily move above 50%. The CSV's 17.79x forward P/S versus 4.59x TTM P/S requires FX/ADS/unit reconciliation. No entry until the anomaly is resolved.",
        "WRD": "Q2 revenue RMB231.7M (+82.2%) versus loss RMB400.7M. Both P/Es are unavailable, the entry band is only $0.02, and forward P/S exceeds TTM P/S. Growth does not yet establish durable owner earnings.",
        "RDW": "Q2 FCF -$35.3M. Cash burn, integration and financing risk outweigh 10.53% target upside at 2.15R. Nov 4 results require a wait and subsequent support recheck.",
    }

    def esc(s):
        return html.escape(str(s).replace("\u2013", "-").replace("\u2014", " - ").replace("\u2019", "'"))

    def clip(x):
        return max(0, min(1, x))

    def load_data():
        source = json.loads(PLANS.read_text())
        # Reproduce the saved report's inputs even when newer runs now exist.
        if RESEARCH.exists():
            recorded = json.loads(RESEARCH.read_text()).get("valuation_snapshots", [])
        else:
            recorded = []
        if recorded:
            paths = [VAL_ROOT / Path(row["file"]).parent.name / "valuations.csv" for row in recorded]
            for row, path in zip(recorded, paths):
                if hashlib.sha256(path.read_bytes()).hexdigest() != row["sha256"]:
                    raise ValueError(f"Saved valuation snapshot changed: {path}")
        else:
            cutoff = "market_report_" + DATE.replace("-", "")
            paths = sorted(
                path for path in VAL_ROOT.glob("market_report_*/valuations.csv") if path.parent.name[:22] <= cutoff
            )
        snapshots = []
        candidates = {}
        for path in paths:
            rows = list(csv.DictReader(path.open(encoding="utf-8-sig")))
            syms = [r["Symbol"] for r in rows]
            assert len(syms) == len(set(syms)), path
            snapshots.append(
                {
                    "file": str(path),
                    "rows": len(rows),
                    "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                }
            )
            for r in rows:
                # Latest actual snapshot wins, report directory breaks duplicate ties.
                key = (r["Snapshot (UTC)"], path.parent.name)
                if r["Symbol"] not in candidates or key > candidates[r["Symbol"]][0]:
                    candidates[r["Symbol"]] = (key, r, str(path))
        ranked = []
        for p in source["plans"]:
            p = dict(p)
            sym = p["symbol"]
            assert sym in candidates
            _, val, valfile = candidates[sym]
            p["valuation"] = val
            p["valuation_source"] = valfile
            p["old_rank"] = p["rank"]
            f, v, trend, macro = RATINGS[sym]
            p["fundamental_factors"] = f
            atr = 100 * p["atr14"] / p["reference_entry"]
            p["atr_entry_pct"] = atr
            risk = 100 * (p["reference_entry"] - p["stop"]) / p["reference_entry"]
            gain = 100 * (p["target"]["value"] - p["reference_entry"]) / p["reference_entry"]
            rr = (p["target"]["value"] - p["reference_entry"]) / (p["reference_entry"] - p["stop"])
            assert abs(risk - p["risk_pct"]) < 1e-8
            assert abs(gain - p["gain_pct"]) < 1e-8
            assert abs(rr - p["rr"]) < 1e-8
            assert 3 <= 100 * (p["entry_band"][0] - p["stop"]) / p["entry_band"][0] <= risk <= 5.00000001
            assert rr >= 2 - 1e-8
            assert p["latest_bar"]["Low"] > p["stop"]
            # Calendars are assessed as of Monday Nov 2, ahead of the next five US sessions.
            event = p["event"]
            confirmed = event["date"] is not None and event["verification"].startswith("Confirmed")
            event_score = 0 if event["date"] and event["date"] <= "2026-11-06" else 4 if confirmed else 2
            execution_haircut = 4 if sym == "IFNNY" or p["source_flag"] else 0
            reward = 12.5 * clip(gain / 18) + 12.5 * clip(rr / 3.6)
            stop_part = 8 * clip((5 - risk) / 2)
            volatility_part = 8 * clip((10 - atr) / 7)
            loss = max(0, stop_part + volatility_part + event_score - execution_haircut)
            scores = {
                "fundamentals": sum(f),
                "payoff": reward,
                "loss_proxy": loss,
                "valuation": v,
                "context": trend + macro,
            }
            p.update(
                scores=scores,
                score=sum(scores.values()),
                trend_score=trend,
                macro_score=macro,
                event_score=event_score,
                execution_haircut=execution_haircut,
                loss_parts={
                    "stop_distance": stop_part,
                    "volatility": volatility_part,
                    "calendar": event_score,
                },
                entry_width_pct=100 * (p["entry_band"][1] - p["entry_band"][0]) / p["reference_entry"],
            )
            ranked.append(p)
        ranked.sort(key=lambda p: (-p["score"], p["symbol"]))
        for i, p in enumerate(ranked, 1):
            p["rank"] = i
        sensitivity = {}
        for title, weights in [
            ("Base", [30, 25, 20, 15, 10]),
            ("More payoff", [30, 35, 10, 15, 10]),
            ("More quality", [40, 15, 20, 15, 10]),
        ]:
            maximums = [30, 25, 20, 15, 10]
            results = [
                (
                    sum(p["scores"][key] / maxi * w for key, maxi, w in zip(p["scores"], maximums, weights)),
                    p["symbol"],
                )
                for p in ranked
            ]
            sensitivity[title] = [s for _, s in sorted(results, reverse=True)[:10]]
        return source, ranked, snapshots, sensitivity

    NAVY, TEAL, MUTED, RULE, BG, RED, BLUE, GOLD = map(
        HexColor, ["#172B43", "#10786C", "#637286", "#DCE4EB", "#F1F5F8", "#AF3B48", "#2F70AA", "#98600B"]
    )
    FONT_ROOT = Path(__import__("matplotlib").get_data_path()) / "fonts/ttf"
    for name, fname in [("Body", "DejaVuSans.ttf"), ("Bold", "DejaVuSans-Bold.ttf")]:
        pdfmetrics.registerFont(TTFont(name, str(FONT_ROOT / fname)))
    pdfmetrics.registerFontFamily("Body", normal="Body", bold="Bold", italic="Body", boldItalic="Bold")

    class Report:
        def __init__(self, total=18):
            self.buffer = BytesIO()
            self.c = canvas.Canvas(self.buffer, pagesize=(W, H))
            self.total = total
            self.styles = {
                k: ParagraphStyle(k, fontName="Body", fontSize=size, leading=lead, textColor=NAVY)
                for k, size, lead in [
                    ("body", 12, 16.5),
                    ("small", 10.5, 14),
                    ("side", 10, 13.3),
                    ("table", 11.5, 15),
                    ("tiny", 9.3, 12),
                ]
            }
            self.audit = []
            self.titles = []

        def label(self, s, x, y, size=10, color=MUTED, font="Bold"):
            self.c.setFillColor(color)
            self.c.setFont(font, size)
            self.c.drawString(x, y, s)

        def para(self, s, x, top, width, style="body", floor=48):
            p = Paragraph(s, self.styles[style])
            _, h = p.wrap(width, 1000)
            assert top - h >= floor, (self.c._pageNumber, top - h, s[:120])
            p.drawOn(self.c, x, top - h)
            self.audit.append(
                {"page": self.c._pageNumber, "x": x, "top": top, "bottom": top - h, "width": width}
            )
            return top - h

        def start(self, tag, title, subtitle):
            self.titles.append(title)
            self.c.setFillColor(white)
            self.c.rect(0, 0, W, H, stroke=0, fill=1)
            self.c.setFillColor(TEAL)
            self.c.rect(32, 864, 34, 4, stroke=0, fill=1)
            self.label(tag, 76, 863)
            self.label(title, 32, 817, 28, NAVY)
            self.para(subtitle, 32, 798, 1136, "small")

        def end(self):
            c = self.c
            c.setStrokeColor(RULE)
            c.line(32, 38, 1168, 38)
            self.label(
                "EQUITY DATA: OCT 30, 2026 US CLOSE  |  RESEARCH: NOV 2, 2026 HKT  |  ALL TRADE LEVELS USD",
                32,
                22,
                8,
            )
            c.setFillColor(MUTED)
            c.setFont("Body", 9)
            c.drawRightString(1168, 21, f"{c._pageNumber:02d} / {self.total}")
            c.showPage()

        def box(self, x, top, width, height, title, text, color=TEAL):
            self.c.setFillColor(BG)
            self.c.roundRect(x, top - height, width, height, 7, stroke=0, fill=1)
            self.label(title, x + 16, top - 26, 11, color)
            self.para(text, x + 16, top - 41, width - 32, "body", top - height + 12)

        def table(self, headers, rows, widths, top, row_h=46, styles=None):
            x0 = 32
            c = self.c
            total = sum(widths)
            c.setFillColor(NAVY)
            c.rect(x0, top - 38, total, 38, stroke=0, fill=1)
            x = x0
            for head, width in zip(headers, widths):
                p = Paragraph(
                    head, ParagraphStyle("head", fontName="Bold", fontSize=9.3, leading=11.5, textColor=white)
                )
                _, h = p.wrap(width - 16, 100)
                p.drawOn(c, x + 8, top - 19 - h / 2)
                x += width
            y = top - 38
            for i, row in enumerate(rows):
                heights = []
                for text, width in zip(row, widths):
                    p = Paragraph(str(text), self.styles["table"])
                    _, h = p.wrap(width - 16, 1000)
                    heights.append(h)
                rh = max(row_h, max(heights) + 16)
                assert y - rh >= 52, (c._pageNumber, y, rh)
                c.setFillColor(white if i % 2 else BG)
                c.rect(x0, y - rh, total, rh, stroke=0, fill=1)
                x = x0
                for j, (text, width, h) in enumerate(zip(row, widths, heights)):
                    p = Paragraph(str(text), self.styles["table"])
                    p.wrap(width - 16, 1000)
                    p.drawOn(c, x + 8, y - 8 - h)
                    x += width
                c.setStrokeColor(RULE)
                c.line(x0, y - rh, x0 + total, y - rh)
                y -= rh
            return y

    def mult(v):
        return f"{float(v):,.2f}x" if v else "n.a."

    def main():
        from market_analysis.reports.trade_charts import THEME_VERSION, make_charts

        WORK.mkdir(parents=True, exist_ok=True)
        (WORK / "charts").mkdir(exist_ok=True)
        source, ranked, snapshots, sensitivity = load_data()
        picks = ranked[:10]
        assert all(p["symbol"] in NOTES for p in picks), [p["symbol"] for p in picks]
        theme_marker = CHART_ROOT.parent / "theme_version.txt"
        if (
            not theme_marker.exists()
            or theme_marker.read_text() != THEME_VERSION
            or not all((CHART_ROOT / f"{p['old_rank']:02d}_{p['symbol']}.pdf").exists() for p in picks)
        ):
            make_charts(CHART_ROOT.parent, symbols=[p["symbol"] for p in picks])
        for p in picks:
            src = CHART_ROOT / f"{p['old_rank']:02d}_{p['symbol']}.pdf"
            dst = WORK / "charts" / f"{p['symbol']}.pdf"
            copy_artifact(src, dst)
            chart = PdfReader(dst).pages[0]
            assert f"{p['close']:,.2f}" in chart.extract_text()
            assert "Latest daily close:" in chart.extract_text()
        report = Report(18)
        c = report.c

        # 1: main answer.
        report.start(
            "01 / COMBINED RESEARCH RANKING",
            "Top 10: fundamentals, payoff and loss risk",
            "Selected from the latest 20 structural-stop plans. Working horizon: 4-12 weeks, conditional. Valuations: Nov 1, 09:41 UTC snapshot.",
        )
        report.para(
            "<b>ADSK and INTU lead the combined screen.</b> BSY and SNPS follow with tighter planned stops. FROG and COHR retain the largest targets, but volatility and earnings risk reduce their ranks. Every name remains a wait for confirmation.",
            32,
            760,
            1136,
        )
        rows = []
        for p in picks:
            event = (
                "After results " + p["event"]["date"][5:]
                if p["event_score"] == 0
                else "Calendar + reversal check"
                if p["event_score"] == 2
                else "Retest; results " + p["event"]["date"][5:]
            )
            rows.append(
                [
                    f"<b>{p['rank']:02d} {p['symbol']}</b><br/><font color='#637286'>{p['score']:.1f}/100</font>",
                    f"${p['entry_band'][0]:,.2f}-{p['entry_band'][1]:,.2f}",
                    f"${p['stop']:,.2f}",
                    f"${p['target']['value']:,.2f}",
                    f"<b>{p['gain_pct']:.2f}%</b>",
                    f"{p['risk_pct']:.2f}%",
                    f"{p['rr']:.2f}R",
                    mult(p["valuation"]["Forward P/E"]),
                    event,
                ]
            )
        y = report.table(
            [
                "RANK / SCORE",
                "ENTRY BAND",
                "STOP",
                "FIRST OBJECTIVE",
                "UPSIDE*",
                "STOP RISK*",
                "R*",
                "FORWARD P/E",
                "ACTIVATION GATE",
            ],
            rows,
            [112, 165, 100, 125, 98, 100, 75, 120, 241],
            707,
            47,
        )
        report.para(
            "<b>*Payoff arithmetic uses the entry ceiling.</b> Upside = target/entry - 1; stop risk = 1 - stop/entry; R = upside/stop risk. All eligible bands preserve the original 3-5% stop constraint and at least 2R. Actual losses can exceed the stop distance through gaps or slippage.",
            32,
            y - 17,
            1136,
            "small",
        )
        report.para(
            "<b>Meaning of the ranking:</b> a transparent research-priority score, combining source facts with analyst judgments. The supplied data do not establish target-hit probabilities or statistical expected gain/loss. Scores within 3 points should be treated as one tier. CRWD and reserve IFNNY are effectively tied.",
            32,
            y - 64,
            1136,
            "small",
        )
        report.end()

        # 2: understandable model and complete contribution audit.
        report.start(
            "02 / SCORING METHOD",
            "Why the order changes",
            "Base weights: fundamentals 30, conditional payoff 25, loss-risk proxy 20, valuation 15, technical/macro fit 10. All 20 source candidates were scored.",
        )
        left = 32
        right = 614
        report.box(
            left,
            761,
            552,
            182,
            "FUNDAMENTALS 30 + VALUE 15",
            "Fundamentals sum three 0-10 judgments: growth/visibility, profit/cash quality, and durability/funding. Value is a 0-15 judgment on recorded P/E and P/S in light of growth and business risk. Cash burn, cycle peaks, missing metrics and very optimistic estimates reduce confidence. Neither score is a backtested factor.",
        )
        report.box(
            right,
            761,
            554,
            182,
            "PAYOFF 25 + LOSS PROXY 20",
            "Payoff = 12.5 x min(upside%/18, 1) + 12.5 x min(R/3.6, 1). Loss proxy = 8 x clip((5 - stop risk%)/2) + 8 x clip((10 - ATR%)/7) + calendar points, less execution haircut, floored at zero. clip limits a value to 0-1. Higher loss-proxy points mean less measured risk.",
        )
        report.para(
            "<b>Calendar:</b> 0 points if results fall in Nov 2-6; 4 for a confirmed later date; 2 if unverified/preliminary. Deduct 4 for OTC execution (IFNNY) or a flagged source-price anomaly (HSAI). These are conservative judgment haircuts, not measured expected gap losses. ATR% = simple ATR14 / entry ceiling. Context = trend 0-5 + macro fit 0-5.",
            32,
            559,
            1136,
            "small",
        )
        rows = []
        for p in ranked:
            s = p["scores"]
            f = p["fundamental_factors"]
            rows.append(
                [
                    f"{p['rank']:02d} {p['symbol']}",
                    f"{sum(f)} ({f[0]}/{f[1]}/{f[2]})",
                    f"{s['payoff']:.1f}",
                    f"{s['loss_proxy']:.1f}",
                    str(s["valuation"]),
                    f"{p['trend_score']} + {p['macro_score']}",
                    f"<b>{p['score']:.1f}</b>",
                ]
            )
        # Two parallel ten-row score tables preserve readable type.
        report.styles["table"].fontSize = 10.5
        report.styles["table"].leading = 13
        # Table uses a translated origin for the right half.
        headers = [
            "RANK / TICKER",
            "FUND /30 (G/P/D)",
            "PAY /25",
            "LOSS /20",
            "VAL /15",
            "TREND+MACRO",
            "TOTAL",
        ]
        widths = [81, 119, 62, 67, 62, 96, 65]
        report.table(headers, rows[:10], widths, 493, 31)
        c.saveState()
        c.translate(584, 0)
        report.table(headers, rows[10:], widths, 493, 31)
        c.restoreState()
        report.styles["table"].fontSize = 11.5
        report.styles["table"].leading = 15
        report.para(
            "Fund factor judgments: 9-10 strong; 7-8 good with material caveats; 5-6 mixed; 0-4 weak or unproved. Trend: 5 retained observable template, 3 repair, 2 partial support, 1 weak reversal. Macro: 4 infrastructure fit, 3 supported but exposed, 2 mixed, 1 direct stressed-theme exposure, 0 funding-led risk. No candidate receives full macro clearance.",
            32,
            94,
            1136,
            "tiny",
        )
        report.end()

        # 3: macro is inherited, not claimed reverified through Nov 2.
        report.start(
            "03 / MACRO AND EXECUTION",
            "A defensive watchlist in a damaged market",
            "Macro claims below are attributed to the supplied seven-day summary, covering Oct 25, 16:00 to Nov 1, 16:00 HKT. They were not independently refreshed.",
        )
        report.box(
            32,
            758,
            552,
            228,
            "WHAT THE WEEKLY REPORT SAYS",
            "Reported weekly S&P 500 -0.9%, Nasdaq -2.0%, Russell 2000 +1.3%, VIX +12%. SPX broke its 100D and SOX its 200D. October semiconductors -15.4% is a monthly figure. The cited Fed hold was 3.75-4.00%, with core PCE 3.1% YoY. These conditions favor confirmation and cash generation over an immediate rebound assumption.",
        )
        report.box(
            614,
            758,
            554,
            228,
            "HOW IT CHANGES THIS RANKING",
            "Favor recurring cash generators and infrastructure workflows: ADSK, INTU, BSY and SNPS. Security gives OKTA/CRWD some demand support, but their valuation premiums remain exposed. Discount memory/optics cyclicality and AI funding sensitivity in MU/COHR. FROG needs growth to survive de-rating. No healthcare or energy name has a qualifying inherited technical plan here.",
        )
        report.box(
            32,
            510,
            552,
            210,
            "THE FUNDAMENTAL / MACRO CONFLICT",
            "Citrini is short broad software through IGV and warns about AI monetization; eight of these ten are software or design/security platforms. The ranking is relative to a technology-heavy 20-stock pool, not a diversified portfolio or a sector-neutral list. Do not interpret eight software names as eight independent risks. LLY, FLEX and MSFT are not added without their own compliant structural plans.",
        )
        report.box(
            614,
            510,
            554,
            210,
            "MARKET CONFIRMATION TO WATCH",
            "The source summary uses SPX 7,620 as an earlier range boundary, not a live buy trigger. A durable recovery needs several sessions of price repair, semiconductor recovery through the 200D, and easing AI-credit stress. Oil/transport disruption could prolong inflation pressure. The Nov 3 election/AMD catalyst adds uncertainty; outcome is not forecast here.",
        )
        report.label("ENTRY RULES THAT OVERRIDE A HIGH SCORE", 32, 276, 12, TEAL)
        report.para(
            "<b>1.</b> Verify the official calendar immediately before entry. Freeze new entries within five US sessions before results; rebuild after an earnings gap. Unverified dates provide no clearance.<br/><b>2.</b> Require a constructive retest and bullish reversal within the displayed band. A falling price entering the green zone is insufficient. If support breaks, cancel the plan.<br/><b>3.</b> Keep the support-based stop. If confirmation occurs above the ceiling, skip it; do not move the stop or objective to force 2R.<br/><b>4.</b> Treat 3-5% as planned price distance. Stop orders, spreads, gap risk and correlated declines can create larger realized losses. Position sizing must reflect those risks.",
            32,
            255,
            1136,
        )
        report.para(
            "Macro reference: supplied revised weekly Markdown, sections 'The week in numbers', 'What drove the week', 'Sector analysis' and 'What would change the reading next week?'. Author claims and this report's inferences remain distinct.",
            32,
            99,
            1136,
            "small",
        )
        report.end()

        # 4: evidence/valuation comparison.
        report.start(
            "04 / FUNDAMENTAL AND VALUATION CROSS-CHECK",
            "Business quality and the price paid",
            "Company-reported facts were checked on primary issuer/SEC pages on Nov 2 HKT. Multiples come from the latest supplied CSV snapshot; next fiscal years differ by company.",
        )
        rows = []
        for p in picks:
            s = p["symbol"]
            v = p["valuation"]
            rows.append(
                [
                    f"<b>{p['rank']:02d} {s}</b>",
                    esc(NOTES[s]["facts"]),
                    mult(v["Current P/E (TTM)"]) + " / " + mult(v["Forward P/E"]),
                    mult(v["Current P/S (TTM)"]) + " / " + mult(v["Forward P/S (next FY)"]),
                    f"{v['Status']}<br/>[{s}]",
                ]
            )
        report.styles["table"].fontSize = 10.5
        report.styles["table"].leading = 13.5
        y = report.table(
            [
                "RANK / TICKER",
                "REPORTED BUSINESS EVIDENCE (USD EXCEPT PER-SHARE DATA)",
                "TTM / FWD P/E",
                "TTM / NEXT-FY P/S",
                "CSV / SOURCE",
            ],
            rows,
            [110, 615, 145, 155, 111],
            758,
            48,
        )
        report.styles["table"].fontSize = 11.5
        report.styles["table"].leading = 15
        report.para(
            "<b>Interpretation:</b> FCF definitions differ and can benefit from stock compensation or working-capital timing. TTM and forward P/E may use different earnings bases; provider consensus definitions are not reconciled here. 'Partial' means metrics are missing; 'fresh' describes snapshot age/completeness, not an accounting audit. n.a. remains unavailable. [TICKER] links are listed in Sources.",
            32,
            y - 15,
            1136,
            "small",
        )
        report.end()

        # 5-14: latest requested chart arrangement and narrow side panel.
        chart_pages = []
        for p in picks:
            sym = p["symbol"]
            n = NOTES[sym]
            report.start(
                f"{p['rank']:02d} / COMBINED SCORE {p['score']:.1f} / ORIGINAL UPSIDE RANK {p['old_rank']:02d}",
                f"{sym}  |  {p['name']}",
                esc(n["thesis"]),
            )
            panel_w = 191.8
            panel_x = W - 32 - panel_w
            sx = panel_x + 12
            sw = panel_w - 24
            c.setFillColor(BG)
            c.roundRect(panel_x, 62, panel_w, 714, 8, stroke=0, fill=1)
            report.label("PLAN STATUS", sx, 751, 9, TEAL)
            sy = 729

            def metric(title, value, color=NAVY, size=18):
                nonlocal sy
                assert pdfmetrics.stringWidth(value, "Bold", size) <= sw, (sym, value)
                report.label(title, sx, sy, 8.3)
                report.label(value, sx, sy - 22, size, color)
                sy -= 44

            metric("FIRST OBJECTIVE", f"${p['target']['value']:,.2f}", BLUE)
            metric("ELIGIBLE ENTRY BAND", f"${p['entry_band'][0]:,.2f}-{p['entry_band'][1]:,.2f}", size=15.5)
            metric("SUPPORT-BASED STOP", f"${p['stop']:,.2f}", RED)
            r0 = 100 * (p["entry_band"][0] - p["stop"]) / p["entry_band"][0]
            metric("PLANNED PRICE RISK", f"{r0:.2f}-{p['risk_pct']:.2f}%", size=16)
            metric("UPSIDE AT ENTRY CEILING", f"{p['gain_pct']:.2f}%", TEAL)
            metric("OBJECTIVE / RISK", f"{p['rr']:.2f}R", size=17)
            c.setStrokeColor(RULE)
            c.line(sx, sy + 12, sx + sw, sy + 12)
            state = "WAIT UNTIL AFTER RESULTS" if p["event_score"] == 0 else "WAIT FOR CONFIRMATION"
            sy = report.para(f"<b>{state}</b>", sx, sy, sw, "side", 74) - 9
            a = p["anchor"]
            at = a["type"].replace("Major rebound low", "rebound low")
            sy = (
                report.para(
                    f"<b>Anchor:</b> ${a['value']:,.2f} {esc(at)} / {a['date']}.<br/><b>Target:</b> {esc(p['target']['type'])} / {p['target']['date']}.",
                    sx,
                    sy,
                    sw,
                    "side",
                    74,
                )
                - 9
            )
            sy = (
                report.para(
                    f"<b>ATR14 / entry:</b> {p['atr_entry_pct']:.2f}%.<br/><b>Entry width:</b> {p['entry_width_pct']:.2f}%.<br/><b>Trend Template:</b> {'observable pass' if p['strict_trend'] else 'not a pass'}.",
                    sx,
                    sy,
                    sw,
                    "side",
                    74,
                )
                - 9
            )
            ev = p["event"]
            event_text = (
                ev["date"] + "; " + ev["verification"]
                if ev["date"]
                else "Next date unverified; check issuer calendar."
            )
            sy = report.para(f"<b>Results:</b> {esc(event_text)}", sx, sy, sw, "side", 74) - 9
            barriers = (
                ", ".join(f"{b['type']} {b['value']:,.2f}" for b in p["barriers"])
                or "No intervening MA listed"
            )
            sy = report.para(
                f"<b>Overhead:</b> {esc(barriers)}.<br/><b>Technical evidence:</b> {p['grade']}.",
                sx,
                sy,
                sw,
                "side",
                74,
            )
            report.label("FUNDAMENTAL CASE / VALUATION", 32, 253, 11, TEAL)
            yl = report.para(esc(n["fund"] + " " + n["value"]) + f" <b>[{sym}]</b>", 32, 238, 448, "small")
            report.label("MACRO / MAIN LOSS RISKS", 506, 253, 11, TEAL)
            yr = report.para(esc(n["macro"] + " " + n["risk"]), 506, 238, 448, "small")
            y = min(yl, yr) - 19
            report.label("ACTIVATION / INVALIDATION", 32, y, 10.5, GOLD)
            report.para(esc(n["trigger"]), 32, y - 14, 922, "small")
            chart_pages.append((c._pageNumber - 1, sym))
            report.end()

        # 15: rejected alternatives, no hidden selection.
        report.start(
            "15 / OTHER TEN SOURCE CANDIDATES",
            "Why these names did not make the top 10",
            "Exclusion means lower combined score within this pool. It does not mean the company has no investment merit. All retained source levels remain conditional.",
        )
        report.styles["table"].fontSize = 10.8
        report.styles["table"].leading = 14
        rows = [
            [
                f"<b>{p['rank']:02d} {p['symbol']}</b><br/>{p['score']:.1f}/100",
                f"{p['gain_pct']:.2f}% / {p['risk_pct']:.2f}%",
                esc(RESERVE_NOTES[p["symbol"]]) + f" <b>[{p['symbol']}]</b>",
            ]
            for p in ranked[10:]
        ]
        report.table(
            ["RANK / SCORE", "UPSIDE / STOP RISK", "FUNDAMENTAL, VALUATION AND EXECUTION REASON"],
            rows,
            [125, 145, 866],
            758,
            55,
        )
        report.styles["table"].fontSize = 11.5
        report.styles["table"].leading = 15
        report.end()

        # 16: provenance, numeric limitations and sensitivity.
        report.start(
            "16 / ROBUSTNESS AND DATA LIMITS",
            "Use the ranking as tiers, then require a trigger",
            "Weights and qualitative judgments are explicit assumptions. Small score differences cannot establish a statistically superior stock.",
        )
        rows = []
        for title, ss in sensitivity.items():
            weights = {
                "Base": "30 / 25 / 20 / 15 / 10",
                "More payoff": "30 / 35 / 10 / 15 / 10",
                "More quality": "40 / 15 / 20 / 15 / 10",
            }[title]
            rows.append([title, weights, ", ".join(ss)])
        y = report.table(
            ["WEIGHT CASE", "FUND / PAY / LOSS / VALUE / CONTEXT", "TOP 10 IN THAT ORDER"],
            rows,
            [155, 310, 671],
            758,
            50,
        )
        report.para(
            "Reweighting the same inputs changes the middle and final places. The base ranking's final slot is only about 0.1 points above IFNNY. If OTC access and execution are acceptable, IFNNY is a reasonable reserve to research beside CRWD; CRWD has much higher valuation risk. No short list is robust to an unresolved data defect.",
            32,
            y - 20,
            1136,
        )
        report.box(
            32,
            511,
            552,
            250,
            "CSV SNAPSHOT AUDIT",
            "Read nine valuations.csv files: the earliest test export has 5 rows; eight full exports have 204 each. Join by exact Symbol and choose the latest actual Snapshot UTC per symbol, with the newest report directory breaking duplicate ties. All selected rows resolve to market_report_20261101_182748, snapshot Nov 1 09:41:31 UTC. Do not average duplicate files or treat them as independent analyst forecasts.",
        )
        report.box(
            614,
            511,
            554,
            250,
            "VALUATION AND SOURCE CONFLICTS",
            "MU's 4.26x forward P/E relies on a very large forecast expansion; normalized earnings may differ. HSAI forward sales and its flagged adjusted-price move remain unresolved. Missing TTM P/E for FROG is preserved. Forward P/S is market cap / next-FY consensus revenue; it is not EV/sales. Foreign quote and reporting currencies and ADS ratios require care. 'Fresh' is not proof of economic plausibility.",
        )
        report.para(
            "<b>Technical text conflict:</b> the source COHR narrative calls the 200D declining, but its saved 21-session slope is +2.88%. This report uses the saved numeric levels and weak overall MA ordering, and does not repeat the declining-200D claim. No entry, stop or objective was altered to improve a score.",
            32,
            240,
            1136,
            "small",
        )
        report.para(
            "<b>Expected-loss limit:</b> loss probability, gap distribution, correlation and target-hit rates have not been calibrated. An illustrative 10% gap from entry would lose 10% before fees, even where the planned stop is 3-5%. The score's ATR/calendar penalties are risk proxies; they do not estimate expected loss or insure the stop.",
            32,
            179,
            1136,
            "small",
        )
        report.para(
            "<b>Data horizons:</b> price charts run May 1-Oct 30, 2026. Moving averages use the full preceding cached history. Equity prices and original trade analysis are from the Nov 1 technical report; updated company-page checks are Nov 2 HKT. The macro summary ends Nov 1, 16:00 HKT. These timestamps are intentionally separate.",
            32,
            118,
            1136,
            "small",
        )
        report.end()

        # 17: local provenance and selected issuer sources.
        report.start(
            "17 / SOURCES",
            "Source trail: supplied research and issuer results",
            "Source labels [TICKER] identify the linked primary result pages. Financial facts are company-reported; views, scores and macro inferences are this report's judgments.",
        )
        local = [
            (
                "Technical source",
                f"{PROJECT_DIR.name}/output/runs/published-sources/pdf/structural_stop_top20_2026-11-01.pdf; saved structural_trade_ranking_2026-11-01.json. Underlying market report generated Nov 1, 18:27 HKT; equity session Oct 30.",
            ),
            (
                "Latest referenced chat",
                "Find top 20 tickers with tight stops, chat 01a189fe-59a9-7ff0-8052-c2ca71f5c6d5. Read Nov 2 HKT, including the latest request for aligned volume, right-axis close, and a panel narrowed by 30%.",
            ),
            (
                "Macro source",
                f"{PROJECT_DIR.name}/output/runs/published-sources/markdown/{MACRO.name}. Source URLs and numerical conflicts are preserved there.",
            ),
            (
                "Valuation source",
                f"{PROJECT_DIR.name}/output/runs/market-report/*/valuations.csv, deduplicated by actual Snapshot UTC. Latest chosen full export: market_report_20261101_182748/valuations.csv. Snapshot 2026-11-01T09:41:31.238208+00:00. Supporting MU next-FY revenue estimate is from the corresponding data/market_cache/yahoo/valuations/MU.json record.",
            ),
        ]
        y = 760
        for title, txt in local:
            y = report.para(f"<b>{title}.</b> {esc(txt)}", 32, y, 1136, "small") - 13
        report.label("PRIMARY FINANCIAL RESULTS - TOP 10", 32, y - 5, 11, TEAL)
        y -= 26
        for p in picks:
            sym = p["symbol"]
            title, url = SOURCES[sym]
            y = (
                report.para(
                    f'<b>[{sym}]</b> <link href="{esc(url)}" color="#2F70AA">{esc(title)}</link>',
                    32,
                    y,
                    1136,
                    "small",
                )
                - 10
            )
        report.para(
            "No new social posts were fetched. The macro evidence is read from the user-supplied export; this report does not represent its social claims as newly verified company disclosures. The chart's green band is a price constraint, not a buy signal.",
            32,
            105,
            1136,
            "small",
        )
        report.end()

        # 18: reserve sources, official event links and reproducible technical arithmetic.
        report.start(
            "18 / SOURCES AND RECHECKS",
            "Supporting sources and the final trade constraints",
            "Official event dates remain separate from a statistical risk forecast. Reconfirm dates, support and actual executable prices before placing an order.",
        )
        y = 760
        report.label("RESERVE COMPANY RESULTS", 32, y, 11, TEAL)
        y -= 20
        for p in ranked[10:]:
            sym = p["symbol"]
            title, url = SOURCES[sym]
            y = (
                report.para(
                    f'<b>[{sym}]</b> <link href="{esc(url)}" color="#2F70AA">{esc(title)}</link>',
                    32,
                    y,
                    1136,
                    "small",
                )
                - 8
            )
        report.label("OFFICIAL CALENDAR CHECKS FOR SELECTED NAMES", 32, y - 8, 11, TEAL)
        y -= 29
        events = [
            (
                "SHOP: Nov 3 before US open",
                "https://www.shopify.com/investors/press-releases/shopify-announce-third-quarter-2026-financial-results",
            ),
            (
                "COHR: Nov 4 after US close; call 4:30 pm EST",
                "https://ir.coherent.com/events/event-details/first-quarter-fiscal-year-2027-conference-call",
            ),
            (
                "FROG: Nov 5 after US close; call 5:00 pm EST",
                "https://jfrog.com/press-room/jfrog-announces-timing-of-third-quarter-2026-financial-results/",
            ),
            (
                "BSY: Nov 5 before US open; call 8:15 am EST",
                "https://investors.bentley.com/news-events/events-and-presentations",
            ),
            ("INTU: Nov 19 after US close; call 4:30 pm EST", "https://investors.intuit.com/"),
        ]
        for title, url in events:
            y = (
                report.para(
                    f'<link href="{esc(url)}" color="#2F70AA">{esc(title)}</link>', 32, y, 1136, "small"
                )
                - 7
            )
        report.para(
            "EST is UTC-5: the above after-close calls fall on the next HKT morning (+13 hours). Unverified next results dates: ADSK, SNPS, OKTA, MU, CRWD. The absence of a confirmed date is not permission to enter. BSY/FROG/COHR/SHOP must be rescanned after their imminent reports.",
            32,
            y - 5,
            1136,
            "small",
        )
        report.box(
            32,
            225,
            1136,
            160,
            "UNCHANGED STRUCTURAL-STOP MATH",
            "Stop S = selected support - max($0.01, 0.10 x simple ATR14), rounded down to a cent. Entry minimum = ceil-to-cent(S/0.97). Entry maximum = floor-to-cent(min(S/0.95, (T + 2S)/3)), where T is the saved chart-based first objective. Support, not a desired risk percentage, determines the stop. After a gap or support break, this old arithmetic is no longer a valid new trade plan. Charts use the same adjusted daily price convention as the source plan and preserve the May 1-Oct 30 price/volume horizon.",
        )
        report.end()

        c.save()
        base = PdfReader(BytesIO(report.buffer.getvalue()))
        assert len(base.pages) == 18
        writer = PdfWriter()
        writer.append(base)
        keep = []
        for page_i, sym in chart_pages:
            reader = PdfReader(WORK / "charts" / f"{sym}.pdf")
            keep.append(reader)
            writer.pages[page_i].merge_transformed_page(
                reader.pages[0], Transformation().translate(32, 270), over=True
            )
        for i, title in enumerate(report.titles):
            writer.add_outline_item(title, i)
        writer.add_metadata(
            {
                "/Title": "Top 10 combined structural, fundamental and macro ranking - 2026-11-02",
                "/Author": "Investment research",
                "/Subject": "Conditional research ranking; October 30 equity data, November 1 valuations, November 2 issuer checks.",
            }
        )
        OUT.parent.mkdir(parents=True, exist_ok=True)
        with OUT.open("wb") as f:
            writer.write(f)
        final = PdfReader(OUT)
        assert len(final.pages) == 18
        for idx, p in chart_pages:
            t = final.pages[idx].extract_text()
            plan = next(x for x in picks if x["symbol"] == p)
            assert t.index("FIRST OBJECTIVE") < t.index("ELIGIBLE ENTRY BAND") < t.index("SUPPORT-BASED STOP")
            assert f"{plan['close']:,.2f}" in t
            assert "MAVOL50D:" in t
            assert "MA10D:" in t
            assert f"${plan['stop']:,.2f}" in t
        links = sum(
            1
            for page in final.pages
            for ref in page.get("/Annots", [])
            if ref.get_object().get("/Subtype") == "/Link"
        )
        assert links >= 25, links
        artifact = {
            "prepared_hkt": DATE,
            "source_thread": "01a189fe-59a9-7ff0-8052-c2ca71f5c6d5",
            "technical_sources": source["sources"],
            "macro_source": str(MACRO),
            "source_sha256": {
                "plans": hashlib.sha256(PLANS.read_bytes()).hexdigest(),
                "macro": hashlib.sha256(MACRO.read_bytes()).hexdigest(),
            },
            "valuation_snapshots": snapshots,
            "weights": {"fundamentals": 30, "payoff": 25, "loss_proxy": 20, "valuation": 15, "context": 10},
            "ranked": ranked,
            "sensitivity": sensitivity,
            "notes": NOTES,
            "reserve_notes": RESERVE_NOTES,
            "primary_sources": SOURCES,
            "pdf": str(OUT),
            "validation": {
                "pages": len(final.pages),
                "links": links,
                "all_20_stop_band_and_2R_checks": "passed",
                "selected_charts_close_and_shared_dates": "passed",
            },
        }
        artifact["chart_style"] = json.loads((CHART_ROOT.parent / "chart_audit.json").read_text())
        (work / "combined_top10_2026-11-02.json").write_text(json.dumps(artifact, indent=2))
        print(publish_recipe(work, OUT, family="screens", edition=DATE, title="combined-structural-fundamental-top10"))
        (WORK / "layout_audit.json").write_text(json.dumps(report.audit, indent=2))
        print(
            json.dumps(
                {
                    "pdf": str(OUT),
                    "pages": len(final.pages),
                    "links": links,
                    "picks": [[p["rank"], p["symbol"], round(p["score"], 1)] for p in picks],
                    "sensitivity": sensitivity,
                },
                indent=2,
            )
        )

    main()


if __name__ == "__main__":
    raise SystemExit(main())
