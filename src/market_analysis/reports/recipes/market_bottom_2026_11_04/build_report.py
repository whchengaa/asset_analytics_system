"""Preserved dated research/report recipe."""
from __future__ import annotations


from market_analysis.reports.recipe_replay import publish_recipe, replay_job


@replay_job('market-bottom-2026-11-04', 'output/runs/investment-research/2026-11-04_market_bottom_ai_trade_plan')
def main(work):
    import os, json, html

    os.environ.setdefault("MPLCONFIGDIR", "/private/tmp/market_mpl")
    from pathlib import Path
    import numpy as np
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import matplotlib.dates as mdates
    from reportlab.pdfgen import canvas
    from reportlab.lib import colors
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import Paragraph, Table, TableStyle
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from .report_content import ROOT, SOURCES, NOTES, READINGS

    HERE = work
    OUT = work / "2026-11-04_market_bottom_ai_trade_plan.pdf"
    OUT.parent.mkdir(parents=True, exist_ok=True)
    CHARTS = HERE / "charts"
    CHARTS.mkdir(exist_ok=True)
    M = json.loads((HERE / "metrics.json").read_text())
    PLANS = json.loads((HERE / "plans.json").read_text())
    P = {p["symbol"]: p for p in PLANS}
    S = {x[0]: x for x in SOURCES}
    FONT = Path(matplotlib.get_data_path()) / "fonts/ttf"
    pdfmetrics.registerFont(TTFont("DV", str(FONT / "DejaVuSans.ttf")))
    pdfmetrics.registerFont(TTFont("DV-B", str(FONT / "DejaVuSans-Bold.ttf")))
    pdfmetrics.registerFontFamily("DV", normal="DV", bold="DV-B", italic="DV", boldItalic="DV-B")
    NAVY = "#112B43"
    TEAL = "#007F7C"
    RED = "#B64842"
    GOLD = "#A97924"
    GRAY = "#586878"
    PALE = "#EDF3F7"
    comparison_style = {
        "font.family": "DejaVu Sans",
        "font.size": 9,
        "axes.spines.top": False,
        "axes.spines.right": False,
        "axes.labelcolor": GRAY,
        "xtick.color": GRAY,
        "ytick.color": GRAY,
        "text.color": "black",
        "axes.edgecolor": "#cad4dc",
        "grid.color": "#e0e6eb",
        "axes.facecolor": "white",
        "figure.facecolor": "white",
        "savefig.facecolor": "white",
        "axes.titleweight": "bold",
    }

    def frame(s):
        from market_analysis.reports.history import research_history

        return research_history(
            HERE,
            s,
            session=M[s]["date"],
            expected_close=M[s]["close"],
            min_bars=200 if M[s]["mas"].get("200") is not None else 30,
        )

    def fmt(v, n=2):
        return "N/A" if v is None or not np.isfinite(v) else f"{v:,.{n}f}"

    def pct(v):
        return "N/A" if v is None else f"{v:.2f}%"

    def clean(t):
        for a, b in [("–", "-"), ("—", "-"), ("−", "-"), ("’", "'"), ("“", '"'), ("”", '"'), ("\u00a0", " ")]:
            t = t.replace(a, b)
        return t

    def price_chart(s, plan=None):
        from market_analysis.reports.charts import render_saved_frame
        from market_analysis import Instrument

        a = M[s]
        item = Instrument(
            s,
            a.get("name", s),
            a.get("market", "US"),
            a.get("currency", "USD"),
            category=a.get("category", "Research"),
        )
        return render_saved_frame(
            s,
            frame(s),
            CHARTS / s,
            basis="provider_close",
            instrument=item,
            entry=plan["entry"] if plan else None,
            stop=plan["stop"] if plan else None,
        )

    for p in PLANS:
        price_chart(p["symbol"], p)
    for s in ["SPY", "QQQ", "SOXX"]:
        if s not in P:
            price_chart(s)
    stocks = [
        a
        for a in M.values()
        if a["asset_type"] == "stock"
        and a["date"] == "2026-11-03"
        and a["close"] >= 5
        and a["dollar_volume20"] >= 20e6
    ]
    breadth = []
    breadth_denoms = []
    for n in [20, 50, 150, 200]:
        eligible = [a for a in stocks if a["mas"][str(n)] is not None]
        breadth_denoms.append(len(eligible))
        breadth.append(100 * sum(a["close"] > a["mas"][str(n)] for a in eligible) / len(eligible))
    with plt.rc_context(comparison_style):
        fig, axes = plt.subplots(2, 1, figsize=(8.2, 6), layout="constrained")
        for s, col in [("SPY", NAVY), ("QQQ", TEAL), ("SOXX", RED), ("XMAG", GOLD), ("IGV", "#9772ba")]:
            d = frame(s).tail(64)
            axes[0].plot(d.index, 100 * d.Close / d.Close.iloc[0], label=s, lw=1.5, color=col)
        axes[0].set_title("The correction is concentrated in technology", loc="left", color=NAVY)
        axes[0].set_ylabel("First session = 100")
        axes[0].legend(ncols=5, fontsize=8)
        axes[0].grid(alpha=0.5)
        axes[0].xaxis.set_major_formatter(mdates.DateFormatter("%b %d"))
        axes[1].bar(["20D", "50D", "150D", "200D"], breadth, color=[TEAL, NAVY, GOLD, "#9772ba"])
        for i, v in enumerate(breadth):
            axes[1].text(i, v + 1, f"{v:.1f}%", ha="center")
        axes[1].set_ylim(0, 100)
        axes[1].set_ylabel("% above moving average")
        axes[1].set_title(
            f"Weak breadth in the supplied stock universe (n={len(stocks)})", loc="left", color=NAVY
        )
        axes[1].grid(axis="y", alpha=0.4)
        fig.savefig(CHARTS / "breadth.png", dpi=170)
        plt.close(fig)
    W, H = 595.276, 841.89
    L = 40
    CW = W - 2 * L
    C = canvas.Canvas(str(OUT), pagesize=(W, H), pageCompression=1)
    C.setTitle("November 4 2026 | Market bottom and AI trade plan")
    C.setAuthor("Research synthesis from the supplied local archive")
    PAGE = 0
    Y = 0
    LOG = []
    styles = {
        k: ParagraphStyle(
            k, fontName="DV", fontSize=fs, leading=ld, textColor=colors.HexColor(NAVY), spaceAfter=0
        )
        for k, fs, ld in [
            ("body", 9.4, 14),
            ("small", 8.2, 11.5),
            ("stock", 9.0, 13),
            ("tiny", 7.2, 10),
            ("large", 13, 19),
            ("table", 7.7, 10.5),
        ]
    }

    def para(t, style="body", gap=9, x=None, width=None):
        nonlocal Y
        x = L if x is None else x
        width = CW if width is None else width
        p = Paragraph(clean(t), styles[style])
        w, h = p.wrap(width, 1000)
        if Y - h < 50:
            raise RuntimeError(f"Overflow page {PAGE}, y={Y}, h={h}: {t[:100]}")
        p.drawOn(C, x, Y - h)
        Y -= h + gap
        LOG.append((PAGE, Y, t[:80]))
        return h

    def heading(t):
        nonlocal Y
        Y -= 4
        para(f"<b>{t}</b>", "large", gap=8)

    def page(title, kicker="MARKET & AI RESEARCH", bookmark=None):
        nonlocal PAGE, Y
        if PAGE:
            C.showPage()
        PAGE += 1
        Y = H - 92
        C.setFillColor(colors.HexColor(NAVY))
        C.rect(0, H - 15, W, 15, fill=1, stroke=0)
        C.setFont("DV-B", 8)
        C.setFillColor(colors.HexColor(TEAL))
        C.drawString(L, H - 39, kicker)
        title = clean(title)
        size = min(20, 20 * CW / pdfmetrics.stringWidth(title, "DV-B", 20))
        C.setFont("DV-B", size)
        C.setFillColor(colors.HexColor(NAVY))
        C.drawString(L, H - 67, title)
        C.setStrokeColor(colors.HexColor("#d7e1e8"))
        C.line(L, 43, W - L, 43)
        C.setFont("DV", 7)
        C.setFillColor(colors.HexColor(GRAY))
        C.drawString(L, 29, "4 NOV 2026  |  Daily prices: 3 NOV close  |  USD unless stated")
        C.drawRightString(W - L, 29, str(PAGE))
        if bookmark:
            C.bookmarkPage(bookmark)
            C.addOutlineEntry(clean(title), bookmark, 0, False)

    def box(t, color=PALE):
        nonlocal Y
        p = Paragraph(clean(t), styles["body"])
        w, h = p.wrap(CW - 22, 1000)
        if Y - h - 22 < 50:
            raise RuntimeError("Box overflow")
        C.setFillColor(colors.HexColor(color))
        C.roundRect(L, Y - h - 20, CW, h + 20, 5, fill=1, stroke=0)
        p.drawOn(C, L + 11, Y - h - 10)
        Y -= h + 32

    def img(path, height):
        nonlocal Y
        C.drawImage(str(path), L, Y - height, width=CW, height=height, mask="auto")
        Y -= height + 10

    def table(rows, widths, fs="table", rowheights=None):
        nonlocal Y
        rr = [[Paragraph(clean(str(v)), styles[fs]) for v in r] for r in rows]
        t = Table(rr, colWidths=widths, rowHeights=rowheights, hAlign="LEFT", repeatRows=1)
        t.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor(PALE)),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 5),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                    ("TOPPADDING", (0, 0), (-1, -1), 7),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
                    ("LINEBELOW", (0, 0), (-1, 0), 0.7, colors.HexColor("#9aafbd")),
                    ("LINEBELOW", (0, 1), (-1, -1), 0.35, colors.HexColor("#dce4e9")),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f7f9fb")]),
                ]
            )
        )
        w, h = t.wrap(CW, 1000)
        if Y - h < 50:
            raise RuntimeError(f"Table overflow {PAGE}: {Y} {h}")
        t.drawOn(C, L, Y - h)
        Y -= h + 12

    page(
        "A bottoming zone, not a confirmed bottom", "NOVEMBER 4, 2026  |  US OPENING-SESSION PLAN", "overview"
    )
    box(
        "<b>Judgment:</b> A selective relief rally over the next 1-2 months is plausible and is my modest-confidence directional lean. The evidence is not strong enough to declare a durable bottom in SPY, QQQ, SOXX or AI stocks as a group. Expect retests and sharp differences between companies."
    )
    para(
        "QQQ is testing its 200-day average. NVDA is also near that support, and MSFT has stronger cash-flow and price characteristics. SOXX has broken below its 200-day average and undercut its July low. One strong bounce does not repair that damage. [D01-D02,S13-S14]"
    )
    heading("What is actionable tonight")
    para(
        "<b>50 ranked names; 38 conditional plans; 12 wait/no-setup names.</b> Only 23 plans use a break-and-hold trigger; 15 require a support retest/pullback. None is an unconditional market-on-open buy. Fourteen plans have stop distances at or below 5%. All eligible plans use an observed moving average or a previous rebound low, with planned stop distance at most 9.5% and at least 2R to a higher resistance objective."
    )
    para(
        "<b>First focus:</b> NVDA, MU and TSM rank highest in the screen. MSFT is a stronger cash-flow candidate at its retest entry. CRM ranks well on structure and valuation but has limited fresh fundamental evidence. AMD and SMCI earnings gaps may put them beyond their permitted entry prices. [D02-D03,S01,S08]"
    )
    heading("Data and timing")
    para(
        "This report was prepared after FETCH ALL completed. Reading window: October 22-November 4, 2026, using publication dates where available. The newest captured source windows extend into November 4 evening HKT. Latest supplied market PDF: November 4, 20:02 HKT; daily price bars end November 3. Valuation snapshot: November 4, 00:37 UTC. These are not live November 4 quotes. [D01-D03]"
    )
    para(
        "Tonight means November 4 regular US trading: 09:30 New York / 22:30 Hong Kong. External verification was limited to exchange session timing. All market and company arguments below come from the requested local sources. [T01]"
    )
    heading("How to use this report")
    para(
        "Pages 2-11: evidence, scenarios and rules. Pages 12-16: ranked screen. Pages 17-19: ten readings. Pages 20-69: one chart and trade/fundamental sheet per stock. Final pages: source ledger. Stock tickers in the rank tables link to their detailed pages.",
        "small",
    )
    page("The case for and against a rally", "EVIDENCE BALANCE", "balance")
    heading("Pros")
    for t in [
        "<b>Demand is showing up in results.</b> AWS grew 39%, Azure 48%, and Google Cloud about 103%; AMD revenue grew 45% with data-center sales up 97%. This is stronger evidence than a purely narrative AI trade. [S01,S07]",
        "<b>Profits are visible in selected suppliers.</b> FN revenue rose 51%, TSEM revenue 33% with adjusted EPS more than doubling, and LITE delivered a 42.3% adjusted operating margin. [S05]",
        "<b>Existing buildout has momentum.</b> SemiAnalysis estimates roughly three-quarters of 33.8GW scheduled in its top 20 US states for 2027 is already under construction. That cushions near-term deliveries relative to unstarted 2028 plans. [S03]",
        "<b>Positioning can amplify a rebound.</b> Ren reports unusually large gross deleveraging and high QQQ short interest. The Nov 4 macro update describes weaker yields/USD; cached 10-year yields are lower over 20 sessions. These support a relief-rally mechanism, not a bottom guarantee. [S02,S11,D02]",
    ]:
        para(t, gap=8)
    heading("Cons")
    for t in [
        "<b>Price trends remain damaged.</b> QQQ is down 9.79% and SOXX 21.11% over 20 sessions. Both are below their 20D and 50D averages; the curated stock sample has only 12.6% above its 50D. [D02]",
        "<b>Funding and cash conversion are the fault line.</b> Amazon trailing FCF is about -$42.4B; Google and Meta had negative quarterly FCF. OpenAI fundraising terms softened in recent reporting. Demand can be strong while suppliers wait for financed projects. [S14]",
        "<b>Permits and power can shift orders.</b> Texas is close to 30% of modeled 2028 US additions; on-site generation does not automatically escape review. Delays are a timing and funding problem, not merely a higher electricity bill. [S03]",
        "<b>Inflation, conflict and earnings reactions remain adverse.</b> Ren reports high inflation and restrictive policy expectations; Citrini gives Iran more attention than election noise. ALAB fell sharply after a beat, and LRCX/SNDK also showed that good results can fail to support prices. [S02,S12,S01,S18-S19]",
    ]:
        para(t, gap=8)
    page("What would confirm or disprove the bottom", "NOVEMBER-DECEMBER SCENARIOS", "scenarios")
    box(
        "My base case is a choppy stabilization process followed by selective relief, with repeated tests of support. A straight, broad advance to new highs is less supported. These are judgment scenarios, not calibrated probabilities."
    )
    table(
        [
            ["Instrument", "Current support test", "Repair / confirmation"],
            [
                "SPY",
                "750.36 recent low; 744.69 150D. Deeper 727.29 July low / 726.65 200D.",
                "Reclaim 766.40-768.09 (50D/20D), then hold a higher low.",
            ],
            [
                "QQQ",
                "680.33 recent low / 679.01 200D. July low 660.45 if that zone fails.",
                "Reclaim 704.56-706.53 (150D/10D), then 720.71-723.67 (20D/50D).",
            ],
            [
                "SOXX",
                "452.10 recent low. July low 463.78 was undercut; 465 close only just above it.",
                "First regain 477.17 200D, then 489.31 10D and 510.84 20D. 526.87 50D remains above.",
            ],
        ],
        [63, 225, 227],
    )
    para(
        "<b>Bull path:</b> earnings gains hold, selling volume fades on retests, breadth improves and the averages above are reclaimed. Existing capacity converts into revenue while financing remains available. This could sustain a 1-2 month advance. [D02,S05-S08]"
    )
    para(
        "<b>Bear path:</b> QQQ loses 680/679 without reclaiming it, SOXX loses 452, and SPY loses 745. QQQ 660 and SPY 727/727 become the next historical tests; the archive also contains a SOXX 440 author support zone, but it is not a guaranteed floor. [D02,S14]"
    )
    para(
        "<b>Wyckoff interpretation:</b> the recent low and bounce can be treated as a selling-climax/automatic-rally hypothesis only. A spring requires a meaningful prior support undercut, reclaim and successful test; Phase D requires a sign of strength and supportive retest. One up day is insufficient. QQQ has not yet executed the tweeted July-660 spring scenario. [F03,S09]"
    )
    para(
        "<b>Minervini/AhJu interpretation:</b> many names are countertrend rebound candidates, not fully qualified Stage-2 or SEPA entries. The market must earn larger exposure through higher lows, improving relative strength and favorable price reactions. Never move a structural stop closer merely to manufacture a 5% risk number. [F01-F02]"
    )
    for sym, title, interpret in [
        (
            "SPY",
            "SPY: shallow index decline, weak internals",
            "SPY is only 3.49% below its 252-session high, while the tech-heavy universe is much weaker. The 750-745 zone is the first test; the July/200D zone around 727 is a deeper structural reference. Being near the index high does not prove healthy participation.",
        ),
        (
            "QQQ",
            "QQQ: the 200-day test matters",
            "At 685.28, QQQ is close to its 679.01 200D average and 680.33 recent low. A rebound can reach overhead averages without establishing a durable uptrend. July 660.45 remains below; the archive spring scenario at that level has not happened yet.",
        ),
        (
            "SOXX",
            "SOXX: rebound after a July-low undercut",
            "SOXX rose 2.50% on 1.62 times prior 50-day average volume on November 3, but remains below its 200D average and 29.06% below its 252-session high. A spring hypothesis needs a successful retest and a move through resistance.",
        ),
    ]:
        a = M[sym]
        page(title, "BENCHMARK PRICE & VOLUME", sym)
        img(CHARTS / f"{sym}.png", 274)
        table(
            [
                ["Close", "1 day", "5 sessions", "20 sessions", "From 252D high"],
                [
                    fmt(a["close"]),
                    pct(a["return1"]),
                    pct(a["return5"]),
                    pct(a["return20"]),
                    pct(a["drawdown52"]),
                ],
            ],
            [103] * 5,
        )
        para(interpret)
        table(
            [
                ["Historical low", "Adjusted level", "Following 20-session rebound high"],
                [
                    "March " + a["march"]["date"],
                    fmt(a["march"]["low"]),
                    pct(a["march"]["bounce20_pct"]) + " above low",
                ],
                [
                    "July " + a["july"]["date"],
                    fmt(a["july"]["low"]),
                    pct(a["july"]["bounce20_pct"]) + " above low",
                ],
            ],
            [168, 112, 235],
        )
        para(
            "Sources: [D01-D02]. March and July lows are established price anchors. The requested liquidation/war descriptions are not independently proven as causes by this 14-day reading set. Historical rebound size is descriptive and is not a forecast. Charts use split/dividend-adjusted OHLC and raw provider volume.",
            "small",
        )
    page("Breadth and relative strength are still weak", "MARKET INTERNALS", "breadth")
    img(CHARTS / "breadth.png", 377)
    para(
        f'The breadth sample contains {len(stocks)} report-classified US stocks with November 3 prices of at least $5 and average 20-session traded value of at least $20M. It is a curated, technology-heavy cache universe; it includes some OTC/preferred classifications. It is not S&P 500, NYSE or Nasdaq breadth. Available-history denominators for 20D/50D/150D/200D are 135/135/132/130. Only {sum(a["trend_count"]==7 for a in stocks)} pass all seven mechanical trend checks. [D01-D02]'
    )
    para(
        "VIX is 20.83, up 38.77% over 20 sessions. The cached 10-year yield is 4.952%, down 6.02% in relative terms over 20 sessions but still above its 200D average near 4.55%. Lower yields can aid valuation, while the elevated level and volatility still argue for small initial exposure. [D02]"
    )
    para(
        "Lok reports NYSE/Nasdaq positive-trend percentages of 36%/51%, using a different universe and metric. Those figures should not be averaged with the moving-average breadth above. XMAG holding up better than QQQ supports a rotation interpretation, not proof of universal capitulation. [S01,D02]",
        "small",
    )
    page("AI: separate demand from financing and delivery", "FUNDAMENTAL MAP", "ai-map")
    table(
        [
            ["Segment", "Evidence supporting the trade", "What can still go wrong"],
            [
                "Cloud / software",
                "AWS +39%, Azure +48%, Google Cloud +103%; PLTR revenue +96%. [S07,S20]",
                "Segment growth can coexist with negative consolidated FCF. Expensive software can de-rate despite growth.",
            ],
            [
                "Accelerators / foundry",
                "AMD data-center sales +97%; compute scarcity and higher GPU rents discussed by Patel. [S01,S06]",
                "Lab funding, customer concentration and guarantees create credit exposure. No fresh NVDA/TSM growth table was established.",
            ],
            [
                "Memory / storage",
                "JPM sees supply gaps and prepayments protecting memory earnings; SNDK beat/raised guide. [S10,S18]",
                "Broker forecasts are not results. Low forward P/E can reflect peak-cycle earnings. HDD and NAND economics differ.",
            ],
            [
                "Optics / networking",
                "FN +51% sales; TSEM +33% sales and >100% adjusted EPS growth; LITE strong margins. [S05]",
                "Permits can delay orders; capacity, yields, merger integration and cash outlays matter.",
            ],
            [
                "Power / neoclouds",
                "2027 construction and SpaceX capacity plans create demand; high-quality operators can monetize scarce capacity. [S03,S04,S06]",
                "Announced GW is not delivered IT capacity. Financing, commissioning, legal limits and customer quality determine value.",
            ],
        ],
        [86, 215, 214],
    )
    heading("Most useful distinctions")
    para(
        "MSFT has better current FCF evidence than several hyperscalers. AMD has fresh operating acceleration but opening-gap risk. NVDA/TSM offer stronger nearby technical anchors, with missing current growth rates kept explicit. FN/TSEM/LITE have excellent recent operating evidence but worse entry geometry. [S01,S05,S13-S14,D02]"
    )
    para(
        "The strongest business is not automatically the best trade tonight. Conversely, a low-risk price structure in CRM or ADBE is not evidence of strong AI monetization. The ranking blends these dimensions and labels gaps in the fundamental record. [D02-D03]"
    )
    page("Recency, access limits and conflicting figures", "EVIDENCE INTEGRITY", "integrity")
    para(
        "<b>Recency rule:</b> the October 22-November 4 publication window was reviewed through overlapping exports in all nine requested folders. November 4 and the prior two days lead the judgment; October 29-November 1 establish the recent backdrop; October 22-28 is background. New earnings supersede older outlooks. Duplicate articles or reposts count as one thesis, not extra votes."
    )
    para(
        "<b>Weighting discipline:</b> think 3:2:1 priority for those three recency buckets, then discount gated previews and unverified secondary claims. This is a qualitative evidence hierarchy, not a numerical sentiment model. Actual cached prices and identifiable company results outweigh speculative social narratives. No claim is made that every archived post was individually verified."
    )
    table(
        [
            ["Issue", "How it is handled"],
            [
                "Access",
                "Citrini Election Thoughts is truncated; SemiAnalysis pieces are previews; six newest Feedly items were preview-only/original-unverified. Only accessible captured content is used. [S03-S04,S08,S12]",
            ],
            [
                "Different forecast sets",
                "Capex totals from Ren, Goldman and Patel use different scope/dates. They are not summed or reconciled into a single consensus. [S02,S06,S14]",
            ],
            [
                "Accounting bases",
                "Microsoft cash capex differs from capex including leases. Segment margins, GAAP income, adjusted EPS and FCF stay separate. [S13-S14]",
            ],
            [
                "SMCI / AMD",
                "SMCI FY revenue guidance is inconsistent in the export; no single guide is adopted. AMD GAAP income $2.428B differs from roughly $3.5B adjusted income; no mixed-basis profit comparison. [S01,S08]",
            ],
            [
                "Backlog / capacity",
                "AWS $496B and $578B figures refer to different dates/reporting in the archive. IT GW, nameplate GW and BESS GWh are not interchangeable. [S04,S07,S15]",
            ],
            [
                "Valuation / data",
                "TSM trailing P/S 0.42x is flagged and excluded from comparison. AAOI has an adjusted-move warning. VIX has off-calendar/large-move notes; it is context, not a trade input. [D01-D03]",
            ],
        ],
        [100, 415],
        fs="small",
    )
    para(
        "Actual revenue and profit growth are reported only where the reviewed material supplies them. Missing means not established here, not zero growth. Forward P/E and P/S are provider estimates; their ratios to trailing multiples are not presented as actual growth.",
        "small",
    )
    page("Execution rules for tonight", "STRUCTURAL RISK BEFORE POSITION SIZE", "execution")
    for h, t in [
        (
            "1. Wait for the trigger",
            "BREAK/HOLD means clear the November 3 high plus 0.05 ATR, then hold it on a retest. Prefer at least a 15-30 minute opening range and relative strength versus QQQ. RETEST means the named support is tested, holds, and price turns up through the listed entry. A blind limit at support is not the plan.",
        ),
        (
            "2. Respect the entry ceiling",
            "Recalculate using the actual fill. Maximum entry = the lower of stop / 0.905 and (T2 + 2 x stop) / 3. Above that price, risk exceeds 9.5% or reward to T2 falls below 2R. Do not chase an earnings gap or tighten the stop to make it fit.",
        ),
        (
            "3. Use the structural invalidation",
            "The displayed stop is 0.5 ATR below the selected MA or rebound low. It is frozen for this session; a close-based or discretionary exit would not preserve the modeled risk. A gap/slippage can make realized loss greater than the stated distance. If price opens below the anchor or stop, discard and reassess.",
        ),
        (
            "4. Treat T1 as a real obstacle",
            "T1 is the nearest qualifying overhead MA or confirmed swing high. T2 is a higher observed resistance objective, not fair value or an expected return. Many plans have less than 1R to T1; they need an actual reclaim to make the 2R-plus stretch case credible.",
        ),
        (
            "5. Keep correlated exposure small",
            "Illustrative risk budget: 0.25% of account equity per initial position and 1% aggregate initial open risk across this correlated basket. Shares = floor(account equity x risk fraction / (entry - stop)), also capped by cash. These are implementation assumptions, not a statement about your personal risk capacity.",
        ),
        (
            "6. Verify event risk before activation",
            "The provided sources do not establish a complete next-earnings calendar for all 50 names. Treat that as an activation requirement: if timing cannot be checked or a report is imminent, leave the idea on watch. AMD, SMCI and FN already have fresh earnings reactions to absorb. No brokerage orders are placed.",
        ),
    ]:
        heading(h)
        para(t, gap=6)
    page("How the 50 names were ranked", "TRANSPARENT HEURISTICS, NOT A BACKTEST", "ranking")
    para(
        "This is a curated list of 50 liquid, AI-linked or related technology/power candidates in the supplied cache, not a claim that these are the 50 best stocks in the entire market. It includes weaker names to show where your entry rules reject otherwise interesting businesses."
    )
    heading("Support and target construction")
    para(
        "Eligible supports are below the last close and within 25%: 20D/50D/150D/200D simple moving averages not decisively broken over the last five closes (0.5 ATR tolerance), or local lows with five prior and three later bars and at least a 10% subsequent rebound within 20 sessions. Previously breached lows are flagged for reclaim validation. This mechanical definition is a reproducible proxy for a meaningful rebound low, not proof of institutional support."
    )
    para(
        "ATR is the 14-session simple mean true range. Stop = support - 0.5 ATR. Break entry = prior high + 0.05 ATR. When the break entry fails risk/reward, a support-retest entry = support + 0.5 ATR is considered. This volatility buffer is a disclosed choice; it is not a fixed 5% stop. No arbitrary trendline is drawn."
    )
    para(
        "T1 is the nearest qualifying 20D/50D/150D/200D average or confirmed recent swing high above entry. T2 is the lower of the 63-session high and the greater of the 20-session high / 50D average; if below entry, the 252-session high is used. Both are observed-price objectives. The approach favors recoverable upside but does not estimate its probability."
    )
    heading("Score components")
    table(
        [
            ["Component", "Maximum", "Rule"],
            [
                "Structural risk",
                "35",
                "28 - 2.4 x risk percentage points, floored at 0; +4 if support not previously breached; +3 if stop distance >=1 ATR.",
            ],
            ["Stretch upside", "25", "min(3.2 x T2 R,18) + min(0.5 x upside %,7)."],
            [
                "Valuation",
                "15",
                "Up to 10 from forward P/E below 50x; up to 5 from forward P/S below 15x. Missing multiples earn no credit.",
            ],
            [
                "Recent fundamentals",
                "10",
                "Judgment score: source quality, realized economics, delivery and financing; stock sheet shows evidence and gaps.",
            ],
            [
                "Trend proxy",
                "10",
                "Seven equally weighted mechanical trend checks; not the complete Minervini template or an IBD RS rating.",
            ],
        ],
        [100, 54, 361],
        fs="small",
    )
    para(
        "Trend proxy: close above each of 50D/150D/200D; 50D > 150D > 200D; 200D rising over 20 sessions; within 25% of the 252-session high; at least 25% above its low. This is a mixed framework proxy, not the full Wizard screen.",
        "tiny",
        gap=6,
    )
    para(
        "Penalties: 5 points for T1 below 1R, 5 for ATR >6% of price, 5 for a retest route, 2 for each percentage point a desired pullback exceeds 3%, and 20 for rejected setups. Eligible plans sort before rejected names. Scores are unbacktested, subjective in part, and not return forecasts. [F01-F03,D02-D03]",
        "small",
    )
    for k in range(5):
        page(f"Ranked watchlist: {k*10+1}-{k*10+10}", "ENTRY PRICES ARE CONDITIONAL", f"ranks{k}")
        rows = [["Rank / stock", "Route / status", "Entry / max", "Stop / risk", "T1 / T2", "T2 upside / R"]]
        for p in PLANS[k * 10 : k * 10 + 10]:
            active = p["status"] in ["PREFERRED", "CONDITIONAL", "PULLBACK"]
            sym = p["symbol"]
            status = {
                "PREFERRED": "TIGHT",
                "CONDITIONAL": "CONDITIONAL",
                "PULLBACK": "RETEST",
                "WAIT": "WAIT",
                "NO SETUP": "NO SETUP",
            }[p["status"]]
            rows.append(
                [
                    f'<b><link href="#stock{sym}" color="{TEAL}">{p["rank"]}. {sym}</link></b><br/>score {p["score"]:.1f}',
                    ("Break/hold" if p["route"] == "BREAK/HOLD" else "Retest") + "<br/>" + status
                    if active
                    else status,
                    f'{fmt(p["entry"])}<br/>max {fmt(p["max_entry"])}' if active else "No active<br/>entry",
                    f'{fmt(p["stop"])}<br/>{pct(p["risk_pct"])}' if active else "Not eligible",
                    f'{fmt(p["t1"])}<br/>{fmt(p["t2"])}',
                    f'{pct(p["upside_pct"])}<br/>{p["r2"]:.1f}R' if active else "Not scored<br/>as trade",
                ]
            )
        table(rows, [72, 88, 88, 83, 90, 94], fs="table")
        para(
            "Risk = (entry - stop) / entry. R = (target - entry) / (entry - stop). T2 upside is a resistance-recovery scenario, not expected return. T1 can block progress well before T2. All prices use the November 3 adjusted basis. Exact risk uses unrounded inputs before display. [D02]",
            "small",
        )
        if k < 4:
            para(
                "The stock sheets give the anchor type/date, past rebound size, prior breach status, actual growth where available, valuation and case against the trade. A high rank does not override a failed trigger or an event-risk check.",
                "small",
            )
        else:
            para(
                "LITE, MRVL and CRWV need more than 10% structural room at the tested entries. BE fits below 10% but misses the report 9.5% buffer. VRT lacks 2R to the stretch objective. Seven additional names have no qualifying support plan under this method.",
                "small",
            )
    for start, end in [(0, 4), (4, 7), (7, 10)]:
        page(f"Ten readings: {start+1}-{end}", "READ IN THIS ORDER", f"reading{start}")
        for n, (id, title, why, limit) in enumerate(READINGS[start:end], start + 1):
            src = S[id]
            heading(f"{n}. {title}")
            para(f"<b>{src[1]}</b> | {src[2]} [{id}]", "small", gap=6)
            para(why, gap=6)
            para("<b>Limit:</b> " + limit, "small", gap=6)
            local = Path(src[4])
            local = local if local.is_absolute() else ROOT / local
            links = f'<link href="{html.escape(local.as_uri(),quote=True)}" color="{TEAL}">Open local reading</link>'
            if src[5]:
                links += (
                    f' | <link href="{html.escape(src[5],quote=True)}" color="{TEAL}">Original source</link>'
                )
            para(links, "small", gap=13)
    for p in PLANS:
        s = p["symbol"]
        a = M[s]
        v = a["valuation"]
        note = NOTES[s]
        active = p["status"] in ["PREFERRED", "CONDITIONAL", "PULLBACK"]
        page(f'{p["rank"]:02d}  {s} | {a["name"][:35]}', "INDIVIDUAL SETUP  |  " + p["status"], f"stock{s}")
        img(CHARTS / f"{s}.png", 280)
        if active:
            table(
                [
                    ["Entry / ceiling", "Structural stop", "Risk / T1 R", "T2 / upside"],
                    [
                        f'{fmt(p["entry"])} / {fmt(p["max_entry"])}',
                        fmt(p["stop"]),
                        f'{pct(p["risk_pct"])} / {p["r1"]:.2f}R',
                        f'{fmt(p["t2"])} / {pct(p["upside_pct"])}',
                    ],
                ],
                [142, 114, 114, 145],
                fs="small",
            )
            sup = p["support"]
            st = f'{sup["kind"]} {fmt(sup["level"])}'
            if sup["kind"] == "rebound low":
                st += f' on {sup["date"]}; subsequent rebound {sup["bounce_pct"]:.1f}%'
            trigger = (
                "Clear and hold/retest the Nov 3 high trigger."
                if p["route"] == "BREAK/HOLD"
                else "Support must first be tested and hold, then turn up to entry."
            )
            detail = f'<b>Anchor:</b> {st}. Stop = anchor minus 0.5 ATR ({fmt(a["atr"])} ATR). {trigger}'
            if p["breached"]:
                detail += " <b>Previously breached:</b> reclaim/retest validation is required."
            para(detail, "stock", gap=6)
            para(
                f'<b>Resistance:</b> T1 {fmt(p["t1"])} ({p["t1_basis"]}); T2 {fmt(p["t2"])} = {p["r2"]:.2f}R. Five-percent-risk ceiling: {fmt(p["preferred_cap"])}'
                + (
                    " (below trigger; no 5% entry at this trigger)."
                    if p["preferred_cap"] < p["entry"]
                    else "."
                )
                + f' Score {p["score"]:.1f}; trend proxy {a["trend_count"]}/7.',
                "stock",
                gap=6,
            )
        else:
            reason = "No qualifying intact MA or major rebound-low support within the screen. A new base/reclaim must form; no entry or stop is authorized by this plan."
            if p["stop"]:
                reason = f'Tested structural anchor: {p["support"]["kind"]} {fmt(p["support"]["level"])}. Diagnostic entry {fmt(p["entry"])}, stop {fmt(p["stop"])} gives {pct(p["risk_pct"])} risk and {p["r2"]:.2f}R to T2. '
                reason += (
                    "Fails the report 9.5% risk buffer."
                    if p["risk_pct"] > 9.5
                    else "Fails the minimum 2R requirement."
                )
                reason += " These are diagnostic levels, not an active order."
            box("<b>WAIT / NO TRADE:</b> " + reason)
            para(
                f'Close {fmt(a["close"])}; recent 20-session low {fmt(a["low20"])} on {a["low20_date"]}; 20D / 50D: {fmt(a["mas"]["20"])} / {fmt(a["mas"]["50"])}. A fresh low alone is not proven support.',
                "stock",
                gap=6,
            )
        tpe = fmt(v.get("Current P/E (TTM)"), 1)
        fpe = fmt(v.get("Forward P/E"), 1)
        tps = fmt(v.get("Current P/S (TTM)"), 1)
        fps = fmt(v.get("Forward P/S (next FY)"), 1)
        if s == "TSM":
            tps = "flagged"
        para(
            f"<b>Valuation:</b> P/E trailing / forward {tpe}x / {fpe}x; P/S trailing / next FY {tps} / {fps}x. [D03] <b>Actual growth:</b> {note[0]}",
            "stock",
            gap=6,
        )
        para("<b>Pro:</b> " + note[1], "stock", gap=6)
        para("<b>Con:</b> " + note[2], "stock", gap=6)
        para(
            f"<b>Evidence:</b> {note[3]}. All chart levels [D02]; estimates [D03]. A complete next-earnings calendar was not supplied: verify before activating.",
            "tiny",
            gap=0,
        )
    for start in range(0, len(SOURCES), 5):
        page("Source ledger", "LOCAL ARCHIVE & ORIGINAL LINKS", f"sources{start}")
        for id, title, date, access, path, url in SOURCES[start : start + 5]:
            heading(f"[{id}] {title}")
            para(date + " | " + access, "small", gap=6)
            if path:
                local = Path(path)
                local = local if local.is_absolute() else ROOT / local
                if not local.exists():
                    raise FileNotFoundError(local)
                label = str(local.relative_to(ROOT)) if local.is_relative_to(ROOT) else str(local)
                para(
                    f'<link href="{html.escape(local.as_uri(),quote=True)}" color="{TEAL}">{html.escape(label)}</link>',
                    "tiny",
                    gap=6,
                )
            if url:
                para(
                    f'<link href="{html.escape(url,quote=True)}" color="{TEAL}">Open original source</link>',
                    "small",
                    gap=9,
                )
        if start + 5 >= len(SOURCES):
            heading("Reproducibility and boundaries")
            para(
                "Price calculations use the supplied cache on its split/dividend-adjusted basis and a November 3 cutoff. Support/target selection and scoring are disclosed on page 11. Forward estimates are not independently refreshed. The PDF is a conditional research plan; it does not certify a market bottom or guarantee execution within a stop distance.",
                "small",
            )
    C.save()
    (HERE / "layout_log.json").write_text(json.dumps(LOG))
    print(f"Wrote {OUT} with {PAGE} pages; {OUT.stat().st_size/1e6:.1f} MB")

    print(publish_recipe(work, OUT, family="portfolio", edition="2026-11-04", title="market-bottom-ai-trade-plan"))


if __name__ == "__main__":
    raise SystemExit(main())
