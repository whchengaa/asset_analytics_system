"""Preserved dated research/report recipe."""
from __future__ import annotations


from market_analysis.reports.recipe_replay import publish_recipe, replay_job


@replay_job('bounce-2026-11-06', 'output/runs/investment-research/bounce_2026-11-06')
def main(work):
    from market_analysis.paths import PROJECT_DIR, REPOSITORY_DIR
    from pathlib import Path
    import json, math, copy, io, hashlib
    from xml.sax.saxutils import escape
    from reportlab.platypus import (
        SimpleDocTemplate,
        Paragraph,
        Spacer,
        Table,
        TableStyle,
        PageBreak,
        KeepTogether,
        Flowable,
    )
    from reportlab.lib import colors
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas
    from pypdf import PdfReader, PdfWriter, Transformation
    from pypdf.generic import RectangleObject

    ROOT = REPOSITORY_DIR
    TMP = work
    RUN = PROJECT_DIR / "output/runs/market-report/market_report_20261106_211428"
    FINAL = work / "2026-11-06_US_open_rebound_and_50_stock_ranking.pdf"
    M = {x["symbol"]: x for x in json.loads((TMP / "metrics.json").read_text())}
    DATA = [
        (
            "NVDA",
            "Best overall liquid rebound vehicle",
            "RSI washout, heavy turnover and 11.4x forward P/E provide a liquid way to trade an AI relief rally. Citrini prefers its earnings franchise to AMD.",
            "Today's TPU competition evidence and reported HBM4/Rubin and China delivery bottlenecks challenge the earnings path. The close gave almost no reversal signal.",
            "S04,S05,S11,S16",
        ),
        (
            "GOOG",
            "Best nearby support among the leaders",
            "The Nov. 5 low stayed above Nov. 3's $272 low. Today's TPU evidence supports inference competitiveness; 18.2x forward P/E and a flat premarket quote leave less rebound already spent.",
            "Citrini prefers META against Alphabet because of search disruption and defensive capex. The Oct. 29 earnings gap remains overhead; a higher low is only a tentative base.",
            "S10,S11,S16",
        ),
        (
            "TSM",
            "Quality semiconductor exposure",
            "RSI below 30 and 15.1x forward P/E offer a relatively clean semiconductor rebound expression. The reading describes strong demand and constrained advanced packaging capacity.",
            "Premarket has already recovered 6.6%. Permitting or GPU delivery delays can postpone orders; the low-based stop is too wide for an immediate entry at this snapshot.",
            "S04,S08",
        ),
        (
            "MRVL",
            "Deep optical/ASIC washout",
            "RSI remains below 30 even in the hypothetical premarket-close calculation. The Lumentum combination and optical demand provide a business thesis beyond price alone.",
            "The 4.5-share exchange ratio links it to LITE; closing is expected only in H1 2028. ASIC cuts are a conditional risk in today's reading, and the 9.1% gap needs a fresh base.",
            "S04,S09",
        ),
        (
            "LITE",
            "Strong growth, large gap",
            "The archived call review shows $1.263B revenue, $4.57 adjusted EPS and $1.575-1.625B next-quarter revenue guidance, plus over $5B of purchase commitments.",
            "Delivery dates for commitments are not a revenue schedule. MRVL merger exposure, a 9.4% premarket gap and very high daily range make chasing unattractive.",
            "S04,S09",
        ),
        (
            "MU",
            "DRAM rebound with cycle risk",
            "RSI 27.1, a 3.2x forward P/E snapshot and today's DRAM/HBM scarcity commentary create substantial reflex-bounce potential.",
            "Low peak-cycle P/E is not proof of cheap normalized earnings. Today's HBM4 yield reports and the Taiwan fab dispute temper the thesis; memory sources disagree on future supply.",
            "S04,S11,S12,S13",
        ),
        (
            "COHR",
            "Excellent growth, financing burden",
            "Today's detailed review reports revenue +50% to $2.37B, $2.55-2.75B next-quarter guidance and a new $20B five-year PhotonLink agreement.",
            "Quarterly FCF was negative $868.2M and inventory rose $760M. The new deal's funding and cancellation terms are undisclosed; premarket is 13.4% above yesterday's low.",
            "S08",
        ),
        (
            "DELL",
            "Valuation-backed AI server rebound",
            "The report shows 10.5x forward P/E and 0.87x forward sales after a roughly 15% daily fall. RSI remains depressed after the indicated gap.",
            "The supplied three-day material does not provide a fresh Dell earnings or balance-sheet review. Server delivery and capex exposure remain; require a tighter opening setup.",
            "S01,S07",
        ),
        (
            "AMAT",
            "Equipment oversold with order support",
            "RSI 25.9 and 17.2x forward P/E combine with today's reported long equipment lead times and discussions for 2028 supply.",
            "These are secondary industry reports, not a verified new AMAT order release. 2029 discussions are not booked revenue; the 8.0% gap weakens immediate entry economics.",
            "S04",
        ),
        (
            "TER",
            "Very low RSI, weaker fundamental coverage",
            "RSI stays around 28 if the premarket price were the next close; 17.7x forward P/E supplies a valuation anchor for a high-beta test-equipment rebound.",
            "No detailed new Teradyne earnings review is present in the selected reading. The business case here is sector and consensus based; a large drawdown is not a confirmed bottom.",
            "S01,S02",
        ),
        (
            "LRCX",
            "Large bounce potential already partly realized",
            "RSI 22.6 is deeply oversold. Lok cites $8.219B quarterly sales and $8.2-9.0B next-quarter guidance; the cache shows 15.1x forward P/E.",
            "The 11.1% premarket rebound has already lifted indicative RSI above 30. Equipment orders can move with capex timing; do not use old RSI to justify chasing.",
            "S04,S15",
        ),
        (
            "KLAC",
            "Process-control rebound candidate",
            "RSI 28.0 and 18.3x forward P/E give a valuation and momentum-reversion setup; equipment lead-time reporting is a supportive sector signal.",
            "The reading does not independently validate current KLA bookings. Its 6.7% premarket gap leaves a wide low-based stop; evidence of a sustained demand turn is incomplete.",
            "S01,S04",
        ),
        (
            "ASML",
            "Higher-quality equipment watch",
            "RSI 27.1 and 21.4x forward P/E place the ADR in the oversold equipment group. Reported long tool lead times support the backlog narrative.",
            "This is sector evidence, not a new ASML forecast. At premarket, indicative RSI is already 36.8 and the first rebound has occurred; wait for a controlled pullback.",
            "S01,S04",
        ),
        (
            "TSEM",
            "Direct earnings support",
            "The archived review reports revenue +33% to $526M, Q4 guidance of $600M and about $240M of silicon-photonics revenue in the quarter.",
            "Customer discussions through 2029 are not all firm contracts. Capacity monetization is mainly a 2027 story, while the 9.1% premarket gap demands patience.",
            "S09,S19",
        ),
        (
            "GLW",
            "Oversold optics exposure",
            "RSI 26.9 and 22.9x forward P/E offer a liquid optics-related rebound candidate with less premarket appreciation than several optical peers.",
            "The supplied recent material supports optical demand at sector level, not a fresh Corning cash-flow assessment. A bounce would initially face substantial overhead supply.",
            "S01,S04,S08",
        ),
        (
            "AVGO",
            "Diversified AI exposure, less oversold",
            "Forward P/E is 15.0x and the stock is 40.9% below its trailing 252-session high. Custom silicon can participate if AI risk appetite returns.",
            "Completed RSI is 31.5, so this is stretched rather than strictly oversold. Today's ASIC-cut discussion is a conditional bear case; TPU wins do not automatically prove AVGO revenue.",
            "S01,S04,S16",
        ),
        (
            "PLTR",
            "Tactical RSI trade, expensive fundamentals",
            "Completed and indicative RSI both remain below 30. The close is near its 200-day average, and the 2.0% premarket gap leaves more manageable reference risk.",
            "At 62.3x forward earnings and 28.6x forward sales, this is not a low-valuation bounce. The recent material offers no comparable new issuer-level financial validation.",
            "S01,S02",
        ),
        (
            "DDOG",
            "Software washout with limited new evidence",
            "Completed and indicative RSI remain below 30; the price is 31.6% below its 20-day average. The gap is smaller than in many hardware names.",
            "58.5x forward earnings and 11.4x forward sales remain demanding. The supplied window lacks a detailed fresh Datadog earnings review; keep this a tactical setup.",
            "S01,S02",
        ),
        (
            "AMKR",
            "Packaging rebound",
            "RSI 26.5, 11.0x forward earnings and 0.88x forward sales support a valuation-based packaging rebound watch.",
            "No new issuer-specific catalyst is established in the supplied window. Customer delivery delays and a 7.6% premarket gap limit conviction; low multiples are not a cash-flow audit.",
            "S01,S13",
        ),
        (
            "HPE",
            "Low multiple, longer trend relatively intact",
            "RSI 29.6 and 9.3x forward P/E accompany a close still 7.2% above the 200-day average, a better long-term position than many server peers.",
            "There is no detailed fresh HPE earnings review in the selected reading. Premarket is already +6.9%; an AI-server label alone does not establish profitable order conversion.",
            "S01,S02",
        ),
        (
            "WDC",
            "Storage washout",
            "The stock has RSI 28.8 and a 6.6x forward P/E snapshot after a severe selloff. Storage can rebound sharply with AI capex sentiment.",
            "The reading's storage and memory warnings argue against treating consensus peak earnings as permanent. No new company-specific cash-flow validation supports an aggressive entry.",
            "S01,S07,S11",
        ),
        (
            "STX",
            "Deeply oversold storage",
            "RSI 24.8 and 7.1x forward P/E leave room for mean reversion. Indicative RSI is only around 30 despite a 7.3% gap.",
            "Storage demand and valuations are sensitive to customer investment schedules. The provided window lacks a new Seagate earnings review; volatility and overhead supply remain high.",
            "S01,S07",
        ),
        (
            "ETN",
            "Better entry geometry than many AI suppliers",
            "RSI 31.5 is stretched, and a 4.0% premarket gain leaves a relatively tighter reference stop. 20.0x forward P/E provides a valuation cross-check.",
            "This is not strictly RSI-oversold. Today's data-center permitting and construction risks can defer electrical-equipment orders; issuer-level new evidence is limited.",
            "S01,S07,S10",
        ),
        (
            "VIAV",
            "Cash-flow-supported optical test growth",
            "Today's review reports $469.3M revenue, $505-515M next-quarter guidance and $92.7M quarterly free cash flow. Forward P/E is 13.5x.",
            "RSI 32.8 is not below 30. Results include acquisition, extra-week and tariff effects; price is far above yesterday's low, so use a new higher low for entry.",
            "S08",
        ),
        (
            "CRDO",
            "Connectivity rebound, evidence needs care",
            "The valuation snapshot shows 11.6x forward P/E; the stock is 32.5% below its 20-day average. Recent posts continue to emphasize connectivity growth.",
            "Social claims of zero debt and 100% growth are not independently established by these inputs. Completed RSI is 30.4 and the +10.4% premarket gap calls for a new base.",
            "S01,S04",
        ),
        (
            "AMD",
            "Growth beat versus cash conversion",
            "The earlier-window article reports Q3 revenue +45%, data-center revenue +97% and a $17B Q4 revenue midpoint. Completed RSI is below 30.",
            "FCF fell 64% to $554M in that account; reported inventory figures conflict. Citrini prefers NVDA against AMD, and today's premarket gap is already +7.6%.",
            "S11,S17",
        ),
        (
            "ASX",
            "Packaging beta",
            "RSI 28.5 and 13.6x forward P/E provide an oversold, earnings-positive consensus screen within the packaging group.",
            "The +10.7% premarket gain is already a sizable bounce. Recent issuer-specific financial evidence is thin; require a pullback and confirm dollar liquidity at the open.",
            "S01,S13",
        ),
        (
            "SNDK",
            "Large rebound potential, high value-trap risk",
            "RSI remains below 30 even in the indicative calculation. A 2.8x forward P/E explains the apparent cheapness and potential for a violent relief move.",
            "Citrini is cautious on NAND supply and the latest social reading warns that low cycle-peak P/E can mislead. A 9.4% premarket gap is not a bottom confirmation.",
            "S04,S11,S12",
        ),
        (
            "CIEN",
            "Optics-related stretch",
            "The close is 32.1% below its 20-day average and forward P/E is 19.5x. The optical-demand theme can support a relief move.",
            "RSI is just above 30, and the source set has no new detailed Ciena earnings assessment. A +7.0% gap reduces upside left before overhead resistance.",
            "S01,S04",
        ),
        (
            "FN",
            "Good earnings, no longer strict oversold",
            "The call review reports $1.474B sales, $4.34 adjusted EPS and next-quarter revenue around $1.625B. Forward P/E is 12.3x.",
            "RSI was already 35.6 and rises to about 40.8 at premarket. Capex exceeded operating cash flow, and MRVL/LITE manufacturing allocation remains uncertain.",
            "S09",
        ),
        (
            "ON",
            "Improving AI contribution",
            "The archived call review reports $180M quarterly AI revenue, expected 2027 doubling and improving gross-margin guidance. Forward P/E is 13.4x.",
            "Completed RSI 33.6 is stretched, not strict oversold. Automotive revenue is expected to fall sequentially; the Ferric acquisition adds execution and spending demands.",
            "S09,S19",
        ),
        (
            "META",
            "Better medium-term mix than rebound intensity",
            "A flat premarket quote and 17.0x forward P/E offer cleaner entry geometry. Citrini favors META versus Alphabet; Gaetano highlights AI-driven advertising monetization.",
            "RSI 35.0 is not oversold. Ad improvement still has to offset large investment; it may bounce less than the most damaged chip names.",
            "S10,S11",
        ),
        (
            "GEV",
            "Diversified power preference",
            "Citrini favors GEV versus BE, and the early-window update cites a $197B backlog. Premarket is only +2.7%.",
            "RSI 34.7 is stretched and forward P/E is 29.8x. Permitting can defer power demand; the backlog headline is not guaranteed near-term free cash flow.",
            "S11,S19",
        ),
        (
            "STM",
            "Analog/power value screen",
            "14.9x forward P/E and 2.05x forward sales provide a valuation anchor; RSI 32.7 places it near the oversold cohort.",
            "This is sector-level reasoning, not a fresh STMicroelectronics earnings validation. Auto/industrial demand and a +6.0% gap require confirmation.",
            "S01,S11",
        ),
        (
            "SIMO",
            "Controller/storage exposure",
            "The close is 25.9% below the 20-day average and forward P/E is 7.3x, supporting a tactical value-screen entry to the storage group.",
            "RSI is above 30 and premarket is +8.8%. The supplied window has no detailed issuer update; memory-cycle valuations can be misleading.",
            "S01,S04,S11",
        ),
        (
            "VECO",
            "Small-cap equipment watch",
            "RSI 27.0 and 11.4x forward P/E satisfy an oversold-plus-valuation screen; equipment lead-time commentary is supportive only at sector level.",
            "No fresh company-specific catalyst was established. Trailing dollar turnover is lower than the leaders, and the low-based risk remains too wide.",
            "S01,S04",
        ),
        (
            "PENG",
            "Low-multiple server exposure",
            "Forward P/E is 7.1x and forward sales 0.69x; the close is 36.3% under its 20-day average.",
            "RSI 32.6 is not below 30 and premarket is +9.7%. The readings lack a new detailed Penguin Solutions financial review; do not infer balance-sheet safety from P/S.",
            "S01,S02",
        ),
        (
            "VRT",
            "Growth participation, less immediate oversold",
            "AI cooling/power deployment remains a central theme, and the cache shows 18.1x forward P/E after a 53.5% drawdown from the 252-session high.",
            "RSI 34.1 is not below 30. Social claims about debt and growth are not a substitute for accounts; permitting delays and a +7.2% gap warrant restraint.",
            "S01,S04,S10",
        ),
        (
            "PRLB",
            "Oversold but weak outlook",
            "Both completed and indicative RSI remain below 30, with only a +1.3% gap and a manageable reference-risk distance.",
            "Citrini explicitly reports weak Q4 guidance despite a beat. Dollar turnover is the lowest in this 50-name list; this is a small tactical rebound candidate, not a high-conviction recovery.",
            "S01,S11",
        ),
        (
            "NOW",
            "Reclaim required",
            "Completed RSI is 27.8 and forward P/E 21.3x. Enterprise workflows and the NVIDIA partnership provide a business narrative.",
            "The premarket quote is below yesterday's low, so a low-based long stop is not valid until price reclaims that level. Lok also contrasts slowing cRPO with NET's acceleration.",
            "S01,S15",
        ),
        (
            "VST",
            "Wait for the reported earnings event",
            "RSI 29.3 and 11.8x forward P/E make Vistra a potential oversold power rebound.",
            "The recent roundup says results are due Nov. 6, but the supplied market snapshot does not establish the outcome. Texas demand risk is material; verify the event before any entry.",
            "S01,S04",
        ),
        (
            "ORCL",
            "Quality relative to neoclouds, weaker absolute setup",
            "Citrini prefers Oracle versus Nebius and the valuation snapshot shows 10.4x forward P/E.",
            "RSI 37.8 is not oversold. Gaetano highlights costs before revenue and sensitivity to facility-delivery timing; a relative-value long is not an outright buy signal.",
            "S10,S11",
        ),
        (
            "CEG",
            "Power rebound reserve",
            "17.8x forward P/E and a modest +2.6% premarket move keep it on a power-sector rebound watch.",
            "RSI 36.7 is not oversold, and the recent material gives little new company-specific financial detail. AI construction delays can weaken expected incremental power demand.",
            "S01,S07",
        ),
        (
            "AAOI",
            "True oversold, but fresh execution damage",
            "Completed and indicative RSI remain below 30. Today's review reports revenue +40.6% sequentially and strong 1.6T demand.",
            "Q4 guidance and ramp timing fell short; $600M ATM dilution, negative operating cash flow and large commitments matter. The second LTA is unsigned; the cache flags a historical >50% move.",
            "S04,S08",
        ),
        (
            "ARM",
            "Growth does not remove valuation risk",
            "RSI 27.2 qualifies as oversold; recent reading reports revenue +27% and doubled data-center royalties.",
            "Royalty/outlook disappointment and handset weakness are real. At 54.5x forward earnings, a low RSI does not make it inexpensive; the +7.0% gap needs a new setup.",
            "S07,S13",
        ),
        (
            "QCOM",
            "Business transition still painful",
            "Today's review reports a $5B FY27 data-center target and $8.65B FY26 FCF; forward P/E is 12.2x.",
            "Handset revenue fell 26%, EPS fell 28% and capital returns exceeded FCF. RSI 37.5 is not oversold; the long data-center ramp does not solve tonight's setup.",
            "S08,S13",
        ),
        (
            "INTC",
            "Extreme RSI, damaged near-term thesis",
            "The lowest RSI among the selected 50 creates strong mechanical rebound potential, and the indicative reading remains below 25.",
            "The accessible post-mortem describes client weakness, server supply/packaging constraints and fab disruption. Forward P/E is still 29.0x; technical oversold is not fundamental undervaluation.",
            "S14",
        ),
        (
            "BE",
            "Competing theses, large gap",
            "Today's posts describe a 702MW Google-related fuel-cell project and a 900MW NTT DATA agreement; this can support sentiment.",
            "Citrini prefers GEV against BE. RSI 33.7 is not oversold; the +9.4% gap leaves large low-based risk. Project announcements do not establish realized profit or cash conversion.",
            "S04,S11",
        ),
        (
            "INOD",
            "Growth headline masks deterioration",
            "Today's review reports 53% revenue growth and roughly $154M cash excluding customer prepayments, with no debt.",
            "The Q4 revenue floor is about 17% below Q3, customer concentration is 74% and margins compressed. RSI is not below 30; the +10.4% gap and historical data-move flag lower priority.",
            "S08",
        ),
        (
            "NET",
            "Good results; oversold signal already reset",
            "Lok reports 39% revenue growth, an upgraded Q4 outlook and cRPO acceleration to 37%, supporting a company-specific earnings rebound.",
            "Premarket is already +19.0%; indicative RSI is 46.3 versus the old 29.4. At 144.5x forward earnings, this is an event-momentum watch, not an oversold purchase at the snapshot.",
            "S01,S15",
        ),
    ]
    assert len(DATA) == 50 and len({x[0] for x in DATA}) == 50
    NAVY = colors.HexColor("#132b45")
    TEAL = colors.HexColor("#087f8c")
    INK = colors.HexColor("#223347")
    MUTED = colors.HexColor("#5c6d7e")
    LIGHT = colors.HexColor("#eef4f8")
    RED = colors.HexColor("#a44335")
    W, H = A4
    margin = 23
    frame_width = W - 2 * margin - 12
    source = PdfReader(RUN / "market_report.pdf")
    manifest = json.loads((RUN / "manifest.json").read_text())
    locations = {x["symbol"]: x for x in manifest["chart_pages"] if x["timeframe"] == "daily"}
    chart_records = []
    stock_charts = {}

    def chart_panel(sym):
        loc = locations[sym]
        original = source.pages[loc["page"] - 1]
        sw, sh = float(original.mediabox.width), float(original.mediabox.height)
        tw, th = sw / 3, sh / 3
        row, col = divmod(loc["slot"] - 1, 3)
        return original, col * tw, sh - (row + 1) * th, tw, th

    class StockChart(Flowable):
        def __init__(self, symbol):
            super().__init__()
            self.symbol = symbol
            _, _, _, tw, th = chart_panel(symbol)
            self.width = frame_width
            self.height = th * self.width / tw

        def drawOn(self, canv, x, y, _sW=0):
            stock_charts[canv.getPageNumber()] = (self.symbol, x, y, self.width)

    def merge_chart(sheet, sym, dx, dy, destw, output_page):
        original, x0, y0, tw, th = chart_panel(sym)
        original = copy.copy(original)
        original.cropbox = RectangleObject((x0, y0, x0 + tw, y0 + th))
        placement = Transformation().translate(-x0, -y0).scale(destw / tw).translate(dx, dy)
        sheet.merge_transformed_page(original, placement)
        loc = locations[sym]
        chart_records.append(
            {"symbol": sym, "source_page": loc["page"], "slot": loc["slot"], "output_page": output_page}
        )

    styles = getSampleStyleSheet()
    styles.add(
        ParagraphStyle(
            name="TitleX", fontName="Helvetica-Bold", fontSize=27, leading=31, textColor=NAVY, spaceAfter=14
        )
    )
    styles.add(
        ParagraphStyle(
            name="HeadingX", fontName="Helvetica-Bold", fontSize=18, leading=22, textColor=NAVY, spaceAfter=12
        )
    )
    styles.add(
        ParagraphStyle(
            name="SubX",
            fontName="Helvetica-Bold",
            fontSize=11,
            leading=14,
            textColor=TEAL,
            spaceBefore=8,
            spaceAfter=5,
        )
    )
    styles.add(
        ParagraphStyle(
            name="BodyX", fontName="Helvetica", fontSize=9.3, leading=13, textColor=INK, spaceAfter=7
        )
    )
    styles.add(
        ParagraphStyle(
            name="SmallX", fontName="Helvetica", fontSize=8, leading=10.5, textColor=MUTED, spaceAfter=5
        )
    )
    styles.add(ParagraphStyle(name="CellX", fontName="Helvetica", fontSize=8.1, leading=10.7, textColor=INK))
    styles.add(
        ParagraphStyle(
            name="CardX", fontName="Helvetica", fontSize=8.5, leading=11.1, textColor=INK, spaceAfter=3
        )
    )
    styles.add(
        ParagraphStyle(
            name="WhiteX", fontName="Helvetica-Bold", fontSize=8, leading=10, textColor=colors.white
        )
    )
    story = []

    def p(t, style="BodyX"):
        return Paragraph(t, styles[style])

    def add(t, style="BodyX"):
        story.append(p(t, style))

    def head(t):
        add(t, "HeadingX")

    def sub(t):
        add(t, "SubX")

    def page():
        story.append(PageBreak())

    def fmt(x, n=2):
        return "n/a" if x is None or not math.isfinite(x) else f"{x:,.{n}f}"

    def pct(x, n=1):
        return "n/a" if x is None else f"{x:+.{n}f}%"

    def table(headers, rows, widths, fs=8.1):
        cells = [[p(str(x), "WhiteX") for x in headers]] + [[p(str(x), "CellX") for x in row] for row in rows]
        t = Table(cells, colWidths=widths, repeatRows=1, hAlign="LEFT")
        t.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), NAVY),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 6),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                    ("TOPPADDING", (0, 0), (-1, -1), 6),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, LIGHT]),
                    ("LINEBELOW", (0, 0), (-1, 0), 0.5, NAVY),
                ]
            )
        )
        return t

    def refstop(x):
        return x["low"] * 0.995

    def risk(x):
        return 100 * (1 - refstop(x) / x["pre"])

    def cap(x):
        return refstop(x) / 0.95

    def resistances(x):
        pairs = [
            ("prior high", x["high"]),
            ("prior close", x["prev_close"]),
            ("10D", x["ma10"]),
            ("20D", x["ma20"]),
            ("50D", x["ma50"]),
        ]
        return sorted([(n, v) for n, v in pairs if v and v > x["pre"] * 1.005], key=lambda q: q[1])

    def action(x):
        if x["symbol"] == "VST":
            return "Event check"
        if x["symbol"] == "NET":
            return "Already bounced"
        if x["pre"] <= x["low"]:
            return "Reclaim first"
        if risk(x) <= 5 and x["gap"] <= 5:
            return "Opening setup"
        if x["gap"] >= 10 or risk(x) > 10:
            return "New base first"
        return "Pullback first"

    add("US OPEN / 6 NOVEMBER 2026", "SubX")
    add("A rebound setup.<br/>A bottom still unproven.", "TitleX")
    add("Three days of reading, daily price evidence and 50 ranked stock candidates", "SubX")
    add(
        "<b>My judgment:</b> I would look for a tradable 2-5 session relief rally, particularly in selected AI hardware names. I would not yet call November 5 the final low. Heavy selling, oversold RSI and improving premarket prices support a bounce; the near-low closes and unresolved financing, policy and delivery risks argue against declaring a durable turn."
    )
    add(
        "<b>For the next 1-2 months:</b> a volatile recovery is plausible, with SPY better placed than QQQ and SOXX for durability. A broad return to the old AI leadership is not my base case from these inputs. I prefer selective recovery trades and would upgrade the outlook only after price reclaims and holds key resistance."
    )
    rows = []
    for sym in ["SPY", "QQQ", "SOXX"]:
        x = M[sym]
        rows.append([sym, fmt(x["close"]), fmt(x["rsi"], 1), fmt(x["pre"]), pct(x["gap"]), pct(x["d200"])])
    story.append(
        table(["ETF", "Close", "RSI 14", "Pre-market", "Gap", "vs 200D"], rows, [47, 78, 62, 93, 67, 102])
    )
    story.append(Spacer(1, 10))
    sub("Where I would focus first")
    add(
        "<b>NVDA and GOOG:</b> first screens for a manageable opening setup. <b>TSM, MRVL, LITE, MU and COHR:</b> compelling rebound watches, but most need a pullback or new intraday base after large premarket gains. <b>INTC, AAOI and INOD:</b> low prices coexist with specific operating problems. <b>NET:</b> good results, but much of the bounce is already in the premarket quote."
    )
    add(
        "Your clarification governs this report: a small rally over the next few days is a valid trade objective. A completed Wyckoff accumulation is not required. The ranking is a conditional watchlist, not 50 instructions to buy at the opening print."
    )
    sub("Which names still look strictly oversold after the gap?")
    add(
        "32 of the 50 had completed RSI below 30; only 10 remain below 30 if the archived premarket quote becomes the next close: <b>GOOG, MRVL, TER, PLTR, DDOG, SNDK, PRLB, NOW, AAOI and INTC</b>. GOOG has the clearest nearby support among them. Several others have weak guidance, rich valuations or operating damage, so this subset is not automatically the best ten trades. NVDA leads the overall watchlist on combined liquidity and business evidence, although its indicative RSI has risen to 33.2.",
        "SmallX",
    )
    sub("Snapshot and scope")
    add(
        "Decision snapshot: <b>November 6, 21:14 HKT / 08:14 EST</b>. Daily prices end November 5. Most quoted premarket prints are <b>08:05 EST / 21:05 HKT</b>; individual times are shown in the stock notes. The regular US open is 22:30 HKT. These are archived report quotes, not live opening prices. [S01-S02]",
        "SmallX",
    )
    add(
        "Reading window: November 3, 21:14 HKT through November 6, 21:14 HKT, limited by each completed fetch. Today's evidence takes priority; older material supplies context. The stock notes and benchmark appendix use original charts from the market report.",
        "SmallX",
    )
    page()
    head("The rebound case: pros and cons")
    add(
        "The strongest positive is the intensity of the washout. The strongest negative is that selling pressure had not yet visibly exhausted at the daily close. Sources repeated across folders count as the same underlying evidence."
    )
    pros = [
        (
            "Momentum is washed out",
            "QQQ RSI 26.9, SOXX 26.0 and NVDA 25.4. In the 158 US-stock cache universe, 62 stocks have RSI below 30. This supports mean reversion, not a timing guarantee. [S01-S02]",
        ),
        (
            "Panic creates rebound fuel",
            "SPY, QQQ and SOXX traded 2.87x, 3.45x and 2.64x their preceding 50-session average volume. Today's macro archive cites an equity put/call ratio of 1 and severe fund stress. Position liquidation can eventually clear supply. [S02,S06]",
        ),
        (
            "Premarket has turned upward",
            "QQQ +1.5%, SOXX +4.8%, NVDA +4.2%; the latest Tech 2 post described VIX near 27, down roughly 5%. That is early relief evidence, not evidence of sustained cash-session demand. [S01,S05]",
        ),
        (
            "Orders and revenue did not vanish",
            "Today's COHR review shows revenue +50%; VIAV generated $92.7M FCF. Earlier-window LITE and TSEM reports showed strong guidance. Anthropic's reported October run rate exceeded $80B. [S07-S09]",
        ),
        (
            "Delays can differ from cancellation",
            "Gaetano distinguishes permitting delays from destroyed AI demand. Existing capacity can gain scarcity value if it can serve customers. The archive also describes continuing compute and power agreements. [S04,S10]",
        ),
        (
            "Macro provides some cushion",
            "The cache has the 10-year yield at 4.837%. Today's macro posts cite 189,000 initial claims and 3.6% Q3 productivity growth, while rate-hike pricing eased during the selloff. [S02,S06]",
        ),
    ]
    cons = [
        (
            "The close did not show buyers winning",
            "SPY finished in the bottom 0.9% of its daily range, QQQ at its low and SOXX in the bottom 8.9%. Volume can be distribution as well as capitulation. [S02]",
        ),
        (
            "The intermediate trend is broken",
            "QQQ is 4.8% below its 200D average and SOXX 17.2% below. Their 252-session-high drawdowns are 15.2% and 39.6%. SPY is stronger, only 0.8% above its 200D. [S02]",
        ),
        (
            "Credit and flows remain a threat",
            "The archive reports CoreWeave unsecured bonds around 79.5 cents and some yields over 15%; an estimate of more than $100B potential Friday systematic selling is a forecast, not a confirmed flow. [S06-S07]",
        ),
        (
            "Fundamentals are also changing",
            "Citrini contrasts nearly $1T annualized hyperscaler capex with at least $200B ecosystem ARR. Today's AAOI ramp delays, INOD margin/concentration problems and COHR cash burn show why a cheap multiple is insufficient. [S08,S11]",
        ),
        (
            "Policy and supply timing are unresolved",
            "Texas permitting is a meaningful risk, but proposals are not enacted nationwide AI bans. Today's HBM4/Rubin delay claims and TPU competition increase company-level dispersion. [S04,S07,S16]",
        ),
        (
            "Rates, oil and IPO funding can interrupt",
            "Hawkish Fed comments, Brent near $100 in macro posts and Iran escalation scenarios remain risks. Anthropic's contemplated $80-100B raise could absorb liquidity; terms are not final. [S06-S07]",
        ),
    ]
    for i in range(6):
        t = table(["PRO: " + pros[i][0], "CON: " + cons[i][0]], [[pros[i][1], cons[i][1]]], [274.5, 274.5])
        story.append(t)
        story.append(Spacer(1, 6))
    page()
    head("SPY, QQQ and SOXX: what would change my view?")
    rows = []
    for sym in ["SPY", "QQQ", "SOXX"]:
        x = M[sym]
        rows.append(
            [
                sym,
                f"{fmt(x['low'])}<br/>Nov. 5 low",
                f"{fmt(x['ma200'])}<br/>200D",
                f"{fmt(x['high'])}<br/>Nov. 5 high",
                f"{fmt(x['ma10'])}<br/>10D",
                f"{fmt(x['ma20'])}<br/>20D",
                f"{fmt(x['ma50'])}<br/>50D",
            ]
        )
    story.append(
        table(
            [
                "ETF",
                "Near support",
                "Long trend",
                "First full-day repair",
                "Short trend",
                "Next repair",
                "Medium trend",
            ],
            rows,
            [39, 82, 82, 91, 82, 82, 91],
        )
    )
    story.append(Spacer(1, 10))
    sub("Next 2-5 sessions: constructive only while support holds")
    add(
        "<b>SPY:</b> 732.71 is the fresh panic low; 727.39 is the nearby 200D reference. A recovery toward the old 750-760 area is a plausible relief path, but RSI 33.6 is not strictly oversold. A loss of both references undermines the local-low thesis."
    )
    add(
        "<b>QQQ:</b> 647.05 is the cash-session low, not a verified overnight low. Holding it and repairing 679.61-683.64 would materially improve the setup. From the 656.70 premarket snapshot, the 200D and November 5 high are about 3.5% and 4.1% higher. The archive's $639 after-hours print is social commentary, not a cached OHLCV level. [S02,S05]"
    )
    add(
        "<b>SOXX:</b> 130.75 is the cash-session low; 143.73 is the first full-day repair hurdle. That high is only about 3.9% above the 138.28 premarket quote, while a buffered prior-low stop risks about 5.9%. The premarket bounce can be real and still be a poor chase."
    )
    sub("Next 1-2 months: recovery, retest, or renewed breakdown")
    story.append(
        table(
            ["Path", "What confirms it", "Implication"],
            [
                [
                    "Relief, then retest",
                    "Price initially rebounds; QQQ stalls below 679.6-697.5 or SOXX below 143.7-159.3; selling returns on rallies.",
                    "My working case: trade partial rebounds and reassess. A rally need not mean a new bull leg.",
                ],
                [
                    "Sustained recovery",
                    "Higher lows, stronger breadth, falling volatility and holds above QQQ 200D/10D and SOXX 10D/200D; later 20D/50D repairs.",
                    "Upgrade the 1-2 month outlook. SPY 765.5-765.8, QQQ 712.4-722.0 and SOXX 165.3-174.4 are moving resistance references, not forecasts.",
                ],
                [
                    "Failure / new lows",
                    "Fresh lows persist after the open, breadth stays weak and attempted reclaims fail; credit and delivery news worsen.",
                    "Withdraw the bottom thesis. Oversold can deepen; no requirement to buy because a name is ranked.",
                ],
            ],
            [97, 240, 212],
        )
    )
    sub("Wyckoff: a reference, not a gate to a short rebound")
    add(
        "November 5 is a <b>candidate selling-climax day</b>, but no subsequent completed automatic rally and successful secondary test are yet available for the benchmark ETFs. Phase A/stopping-action hypothesis: low confidence; Phase C/D accumulation: unconfirmed. A 2-5 day bounce can precede any proper base. GOOG's $272 Nov. 3 low and $276.23 Nov. 5 low offer a tentative short base, but several sessions are insufficient to declare accumulation. [S02-S03]"
    )
    page()
    head("Tonight: turn a watchlist into a conditional trade")
    add(
        "<b>Opening approach:</b> allow the first 15-30 minutes to establish a range. Look for a higher low, a reclaim/hold of session VWAP, then a break of that range or a successful pullback. For hardware trades, require QQQ and preferably SOXX to confirm rather than make new lows. These are future conditions; the supplied data cannot show whether they occur."
    )
    add(
        "<b>A small rebound is enough:</b> the first objective is nearby overhead supply, not an automatic return to an all-time high. Take the entry only when the actual opening structure gives acceptable risk. A new intraday higher low can provide a closer invalidation than yesterday's low; inventing a tight stop inside normal noise cannot."
    )
    sub("Top-ten reference-risk audit at the archived premarket quote")
    rows = []
    for rank, (sym, *_) in enumerate(DATA[:10], 1):
        x = M[sym]
        res = resistances(x)
        n, t = res[0] if res else ("n/a", None)
        rr = (t - x["pre"]) / (x["pre"] - refstop(x)) if t and x["pre"] > refstop(x) else None
        rows.append(
            [
                str(rank) + " " + sym,
                fmt(x["pre"]),
                fmt(refstop(x)),
                pct(risk(x)),
                fmt(t),
                fmt(rr, 2) + "R" if rr else "n/a",
                action(x),
            ]
        )
    story.append(
        table(
            ["Rank / stock", "Pre", "Ref. stop", "Risk", "First overhead", "Reward / risk", "Action"],
            rows,
            [62, 65, 66, 53, 78, 68, 117],
        )
    )
    add(
        "Reference stop = 0.5% below the November 5 regular-session low. Reward/risk uses the nearest listed overhead level above premarket among prior high, prior close and 10/20/50D averages. These are illustrative geometry checks, not executable orders or predicted returns. Gaps and slippage can exceed a stop. [S01-S02]",
        "SmallX",
    )
    sub("Rules that keep the trade matched to the thesis")
    add(
        "1. If the price is already far above the prior low, wait for a fresh base. The detailed cards show a maximum entry consistent with 5% reference risk; that ceiling is a risk calculation, not a fair-value target.<br/>2. Prefer an actual setup offering roughly 2R to a plausible objective; otherwise reduce ambition, wait for a better entry, or pass. Many snapshots above fail this test at their first overhead level.<br/>3. Size shares as chosen dollar risk divided by entry-minus-invalidation. The 50 names are highly correlated: owning several chip names does not create 50 independent bets.<br/>4. A tactical bounce that stalls at resistance should not silently become a 1-2 month investment."
    )
    sub("Material event limitation")
    add(
        "The archived Market Math preview flags Friday's Employment Situation report. The market PDF's typical 08:05 ET premarket quotes predate the usual 08:30 ET data window; the supplied snapshot does not contain an outcome. VST is separately reported as releasing results Nov. 6. Revalidate price and event outcomes before using these levels. The supplied inputs do not provide a complete earnings calendar or current bid/ask spreads for all 50 stocks. This report does not claim to know post-release or opening conditions. [S04,S13]"
    )
    page()
    head("Fundamentals: where the bounce has support")
    story.append(
        table(
            ["Group", "Support from the reading", "What limits the trade"],
            [
                [
                    "Profitable AI leaders",
                    "NVDA's valuation/earnings profile and TSM's production role provide better anchors than distant TAM stories. GOOG has fresh TPU evidence; META monetizes AI through ads. [S10-S11,S16]",
                    "TPU strength helps GOOG but challenges NVDA's moat. Higher competition and spending pressure can persist after an initial rebound. MSFT and AMZN have stronger trends but RSI near 54-55, so they are excluded from the oversold list.",
                ],
                [
                    "Optics and connectivity",
                    "LITE, COHR, TSEM and VIAV have direct recent results/guidance support. VIAV's positive FCF is a useful distinction. [S08-S09]",
                    "COHR cash burn, AAOI dilution/ramp delays and late-2027/2028 revenue timing prevent treating every backlog dollar as current cash flow. MRVL/LITE transaction exposure is correlated.",
                ],
                [
                    "Memory and storage",
                    "The interview archived today estimates a near-term DRAM deficit and slow fab additions; MU/HBM demand commentary remains constructive. [S04,S12]",
                    "Citrini is wary of NAND expansion; another post argues 3x peak earnings can still be expensive. These conflict, so MU/SNDK multiples are cyclically fragile, not proof of fundamental mispricing. [S04,S11]",
                ],
                [
                    "Equipment and packaging",
                    "Reported long equipment lead times and constrained packaging support an oversold sector rebound. [S04,S08,S13]",
                    "2028 discussions are not realized revenue and 2029 talks are not firm orders. AMAT/KLAC/ASML/TER/AMKR/ASX coverage is less issuer-specific than the optical call reviews.",
                ],
                [
                    "Power and cooling",
                    "Existing power and permitted capacity may gain scarcity value; the archive describes GEV backlog and BE project agreements. [S04,S10-S11,S19]",
                    "A construction pause can also delay demand, installations and revenue. Citrini's GEV-over-BE preference conflicts with the bullish BE social posts; no automatic sector-wide winner follows.",
                ],
                [
                    "Neoclouds and software",
                    "NET has stronger new operating evidence than a generic AI label. ORCL has better relative support than speculative neoclouds. [S11,S15]",
                    "CoreWeave credit stress, financing and delivery risk make CRWV/NBIS/IREN poor core bounce choices despite low RSI. NET already gapped 19%; PLTR/DDOG remain expensive and lack comparable new financial review here.",
                ],
            ],
            [104, 220, 225],
        )
    )
    story.append(Spacer(1, 10))
    sub("Evidence that changed the ranking today")
    add(
        "The later AAOI/INOD call analysis receives more weight than the earlier upbeat earnings-chat reaction. The detailed COHR/VIAV results receive more weight than generalized panic posts. Today's SemiAnalysis TPU comparison raises GOOG's relative attraction while tempering NVDA confidence. Its results depend on model, precision and cost basis: it is not a claim that TPU wins every workload. [S08,S16]"
    )
    add(
        "The public SemiAnalysis article was also checked for source provenance during this review. The report's pro/con set otherwise remains confined to the user-specified archive, market PDF/cache and Wyckoff reference; no outside market thesis or new quote feed was added.",
        "SmallX",
    )
    page()
    head("How to read the ranking and the numbers")
    sub("Selection and weighting")
    add(
        "This is a discretionary ranking of <b>50 selected US-traded stocks from the 158-stock US cache universe</b>, emphasizing AI, semiconductors and adjacent businesses represented in the reading. It is not an exhaustive ranking of all US listings. Index ETFs, OTC names, sub-$5 speculation and most loss-making neocloud/space names are not in the 50. Stronger names absent from the cache, such as GFS, MTSI and AKAM, cannot be ranked on consistent technical data here."
    )
    add(
        "Priority is short-horizon rebound suitability: oversold depth, quality of the fundamental evidence, liquidity, premarket gap already realized and risk to nearby support. The order is analytical judgment, not a fitted model, win probability or promised return. Closely ranked names are not meaningfully precise. Fresh negative company evidence can outweigh a lower RSI."
    )
    add(
        "Today's Nov. 6 material has the greatest qualitative weight, Nov. 5 the next, and the earliest portion of the 72-hour window supplies context. This is not an arithmetic vote count. Original publication timestamps govern recency where available; re-shared old material and duplicated posts are not independent confirmations. Company detail outweighs unverified social rumor."
    )
    sub("Technical definitions and validation")
    add(
        "<b>RSI:</b> Wilder 14-period RSI, seeded by the first 14 daily changes, calculated on split/dividend-adjusted closes. Strict oversold means completed daily RSI &lt;30; 30-40 means stretched. Neither is a buy trigger. In the US-stock universe, 136/158 are below 20D and 125/151 stocks with available 200D history are below that average. This AI-heavy sample is not broad US-market breadth."
    )
    add(
        "<b>Indicative RSI:</b> an extra hypothetical daily close equal to the archived premarket price, using the same Wilder calculation. It is a sensitivity check, not an observed intraday RSI or a completed Nov. 6 signal. A big positive gap can remove yesterday's oversold condition; NET is the clearest example."
    )
    add(
        "<b>Price basis:</b> each raw Open/High/Low/Close is adjusted by Adj Close / Close, matching the report. Volume stays on the cache's share basis. Volume multiples use the preceding 50 sessions, excluding Nov. 5, so they differ slightly from the report's inclusive 50-session average. Drawdowns use the prior 252 sessions' highest high; prior peak-to-trough decline is tracked separately. Forward multiples are cached consensus snapshots, not audited intrinsic value, and are not repriced to the later premarket quote."
    )
    add(
        "<b>Checks:</b> recalculated RSI matches the 203 available PDF RSI labels to within 0.0005 points. Selected closes and moving-average distances are cross-checked against the report tables. All 50 have cached completed daily prices and premarket labels. AAOI and INOD carry the report's historical adjusted-move-over-50% warning; they are downgraded, not silently treated as clean deep-drawdown evidence."
    )
    sub("Conflicts and access limits retained")
    add(
        'VIX daily-change claims vary from roughly 60% to 70%; the cache computes +69.7% to 28.18. Nasdaq Composite -5.52% and QQQ -6.49% refer to different instruments. The Guardian Dow figure differs from WSJ/Lok; index trade calculations use the cache. Fed-hike probabilities shift between timestamps, while hawkish comments are policy opinions rather than decisions. NVDA\'s social "most oversold in 7.5 years" claim is not verified by the roughly six-year NVDA cache and is not used.'
    )
    add(
        "Tech 2 has an unresolved ~20-minute Nov. 5 list boundary; Tech had two posts without authored text. SemiAnalysis and Capital Flows entries are previews where gated. Some Feedly originals were unavailable and their summaries use Feedly text. No missing content is inferred. Wyckoff's linked playbook/scanner files were not present alongside the supplied reference, so no automated phase classifier is claimed.",
        "SmallX",
    )
    page()
    head("The 50-stock ranking at a glance")
    add(
        "Ranks reflect conditional 2-5 session trade interest. O = completed daily RSI below 30. S = RSI 30-40. The indicative column asks what RSI would be if the premarket quote became the next daily close. All dollar prices are USD.",
        "SmallX",
    )
    rows = []
    for i, (sym, *_) in enumerate(DATA, 1):
        x = M[sym]
        rows.append(
            [
                i,
                sym,
                fmt(x["rsi"], 1) + (" O" if x["rsi"] < 30 else " S"),
                fmt(x["rsi_if_pre_close"], 1),
                fmt(x["pre"]),
                pct(x["gap"]),
                action(x),
            ]
        )
    for block in [rows[:25], rows[25:]]:
        story.append(
            table(
                ["Rank", "Stock", "Daily RSI", "Indicative", "Pre-market", "Gap", "Entry status"],
                block,
                [35, 51, 71, 70, 88, 58, 176],
            )
        )
        if block == rows[:25]:
            page()
            head("Ranks 26-50: tactical and event-sensitive names")
    add(
        "The last ranks are lower-priority watches, not equivalent alternatives to the leaders. Many are stretched rather than strictly oversold; NET's indicated gap has already reset the oversold signal.",
        "SmallX",
    )
    page()
    for rank, (sym, title, pro, con, refs) in enumerate(DATA, 1):
        x = M[sym]
        mark = "OVERSOLD" if x["rsi"] < 30 else "STRETCHED"
        rtxt = " / ".join(f"{n} {fmt(v)}" for n, v in resistances(x)[:2]) or "No nearby reference above quote"
        add(f"RANK {rank:02d} / 50  |  {sym}", "SubX")
        head(escape(title))
        story.append(StockChart(sym))
        status = action(x)
        sub("Opening setup" if status == "Opening setup" else f"Opening setup / {status}")
        add(
            f"<b>Nov. 5 low</b> {fmt(x['low'])} &nbsp; | &nbsp; <b>5% entry cap</b> {fmt(cap(x))} &nbsp; | &nbsp; <b>Overhead</b> {rtxt}"
        )
        add(
            "The cap limits risk to 5% using a stop 0.5% below the prior low. An entry above the cap requires a tighter price structure.",
            "SmallX",
        )
        sub("Technical and fundamental context")
        add(
            f"<b>{mark}</b> | Nov. 5 close {fmt(x['close'])} | RSI {fmt(x['rsi'],1)} / indicative {fmt(x['rsi_if_pre_close'],1)} | Nov. 6 premarket {fmt(x['pre'])} ({pct(x['gap'])}, {x['pre_time']})"
        )
        add(
            f"Fwd P/E {fmt(x['fpe'],1)}x | Fwd P/S {fmt(x['fps'],2)}x | 20D distance {pct(x['d20'])} | 252-session-high drawdown {pct(x['drawdown252'])}"
        )
        add("<b>Why it can bounce:</b> " + escape(pro))
        add("<b>Why it can fail:</b> " + escape(con))
        add(f"Original chart p. {x['page']}. [{refs}; S01-S02]", "SmallX")
        page()
    head("Evidence register / market data and current reading")
    add(
        "Bracketed IDs in the analysis and stock notes point here. Local exports are the supplied evidence; original links identify the author or article, not a claim that every underlying figure was independently audited.",
        "SmallX",
    )
    SOURCES = [
        (
            "S01",
            "Latest market report and companion tables",
            str(RUN / "market_report.pdf"),
            "Generated Nov. 6, 21:14 HKT; 101 pages, 204 instruments. summary_daily.csv, valuations.csv, manifest.json and configuration.json in the same run folder. Valuations are generally stamped Nov. 6, 00:39 UTC.",
            "",
        ),
        (
            "S02",
            "Daily market cache",
            str(PROJECT_DIR / "data/market_cache/yahoo/daily/parquet"),
            "Per-symbol parquet OHLCV plus JSON provenance. Adjusted prices recomputed as described; US daily bars end Nov. 5. Analysis used all 204 instruments for validation and 158 US stocks for the universe.",
            "",
        ),
        (
            "S03",
            "Wyckoff accumulation reference",
            "other/Wyckoff-accumulation-phases.md",
            "Conceptual framework only. No forced Phase C/D assignment or guaranteed institutional-accumulation inference.",
            "",
        ),
        (
            "S04",
            "Tech Investment: latest 172-post export",
            "tech_investment_tweets/tech_investment_2026-11-05T13-44_2026-11-06T11-55.md",
            "UTC capture through Nov. 6, 11:55. Relevant records include #5-8, #33, #36, #62/#71, #100/#107, #115-117, #126/#132, #142/#149/#153, #161 and #168-169. Social claims remain attributed.",
            "https://x.com/i/lists/1942766115802993064",
        ),
        (
            "S05",
            "Tech Investment 2: latest 74-post export",
            "tech_investment_2_tweets/tech_investment_2_2026-11-05T13-50_2026-11-06T12-48.md",
            "UTC capture through 12:48. #2 VIX relief; #13/#21 overnight quotes; #30/#33 volume; #42 RSI claim. The last is not independently established. Boundary gap retained.",
            "https://x.com/i/lists/2057764361922343046",
        ),
        (
            "S06",
            "Macro Investment: latest 100-post export",
            "macro_investment_tweets/macro_investment_2026-11-05T21-20_2026-11-06T19-54.md",
            "HKT capture through 19:54. #241-244 labor/productivity; #276 credit; #298/#305 rate pricing; #301 semiconductor decline; #325 put/call; #329 oil; #333 Korea.",
            "https://x.com/i/lists/2068009227910807787",
        ),
        (
            "S07",
            "Feedly: latest expanded summaries",
            "feedly/feedly_read_later_article_summaries_2026-11-05T13-47_2026-11-06T12-13.md",
            "UTC capture through 12:13. #3 rates, #4 Iran, #5 permits, #6 forced-selling forecasts, #7 Guardian, #14 editorial, #16 WSJ market close and #17 Anthropic funding. WallStreetCN entries use Feedly text.",
            "https://www.wsj.com/finance/stocks/u-s-stocks-slide-as-ai-rally-hits-a-wall-ec689f1e",
        ),
    ]

    def source_item(row):
        sid, title, path, note, url = row
        full = Path(path) if path.startswith("/") else ROOT / path
        assert full.exists(), full
        arr = [
            p(f"<b>{sid} | {escape(title)}</b>", "SubX"),
            p(escape(note), "SmallX"),
            p(escape(str(full)).replace("/", "/<wbr/>"), "SmallX"),
        ]
        if url:
            arr.append(p(f'<link href="{escape(url)}" color="#087f8c">Original source</link>', "SmallX"))
        story.append(KeepTogether(arr))

    for row in SOURCES:
        source_item(row)
    page()
    head("Evidence register / company and thematic analysis")
    MORE = [
        (
            "S08",
            "Gaetano: AAOI/INDI/AKAM/INOD and COHR/QCOM/VIAV/MTSI/others",
            "Gaetano_substack/Gaetano_substack_2026-11-05T07-48_2026-11-06T19-55.md",
            "Nov. 6 articles at 14:29 and 02:54 HKT; accessible detailed call reviews. The later full review supersedes the brief upbeat earnings-chat reaction.",
            "https://gaetanoresearch.substack.com/p/cohr-qcom-viav-mtsi-bksy-aeva-oust",
        ),
        (
            "S09",
            "Gaetano: LITE/FN/TSEM/ON earnings",
            "Gaetano_substack/Gaetano_substack_2026-11-03T04-15_2026-11-04T04-14.md",
            "Main article published Nov. 3, 22:12 HKT, inside the 72-hour window; use the article rather than duplicate PDF text.",
            "https://gaetanoresearch.substack.com/p/strong-earnings-to-start-the-week",
        ),
        (
            "S10",
            "Gaetano: Texas and the AI trade",
            "Gaetano_substack/Gaetano_substack_2026-11-04T19-56_2026-11-05T07-48.md",
            "Nov. 4, 21:26 HKT. Permitting versus cancellation, existing-capacity economics and hyperscaler delivery differences.",
            "https://gaetanoresearch.substack.com/p/hinojosa-wins-texas-what-does-this",
        ),
        (
            "S11",
            "Citrini: State of the Themes",
            "Citrini_substack/2026-11-03T20-57_2026-11-05T00-21.md",
            "Published Nov. 5, 04:28 HKT. Full accessible summary; quality-versus-speculation pairs, capex/ARR gap, memory caution and PRLB guidance. No new Citrini item in latest fetch.",
            "https://citriniresearch.com/p/state-of-the-themes-556",
        ),
        (
            "S12",
            "General Substack: current mixed reading",
            "general_substack/substack_following_2026-11-05T21-09_2026-11-06T20-14.md",
            "Nov. 6: Capital Flows preview, memory supply/demand interview, d-Matrix transcript and duplicate Gaetano/SemiAnalysis articles. Duplicates do not add independent weight.",
            "https://pequityresearch.substack.com/p/memory-supplydemand-q-and-a",
        ),
        (
            "S13",
            "General Substack: November 5 update and Market Math",
            "general_substack/substack_following_2026-11-05T04-28_2026-11-05T21-47.md",
            "Micron fab, QCOM/ARM, materials, infrastructure and the Friday employment-report calendar reference. Unconfirmed industry chatter remains unconfirmed.",
            "https://daily.semidoped.com/p/daily-update-november-5th-2026",
        ),
    ]
    for row in MORE:
        source_item(row)
    page()
    head("Evidence register / remaining sources and chart guide")
    LAST = [
        (
            "S14",
            "General Substack: Intel post-mortem preview",
            "general_substack/substack_following_2026-11-04T08-17_2026-11-04T19-58.md",
            "Nov. 4, 17:32 HKT. Public preview only; operating and outlook concerns are attributed to the author.",
            "https://viksnewsletter.com/p/intel-why-didnt-we-see-this-coming",
        ),
        (
            "S15",
            "Lok Patreon: Black Thursday daily report",
            "lok_patreon/2026-11-05T20-47_2026-11-06T19-55.md",
            "Nov. 6 report; downtrend, weak breadth and NET operating results. Watchlist price moves are not used as current trading quotes because their timing is not uniformly clear.",
            "https://www.patreon.com/investnobullshit/posts/mei-gu-ri-bao-se-174543398",
        ),
        (
            "S16",
            "SemiAnalysis: TPU inference comparison",
            "SemiAnalysis_substack/2026-11-06T03-03.md",
            "Nov. 6, 03:03 HKT; accessible preview only. Workload/precision/cost basis matters. Public page checked during this review; no paywall bypass.",
            "https://newsletter.semianalysis.com/p/tpu-strikes-the-king",
        ),
        (
            "S17",
            "Feedly: early-window AMD earnings",
            "feedly/feedly_read_later_article_summaries_2026-11-03T13-20_2026-11-04T11-56.md",
            "AMD #2 and related #12/#17; original-page access varies. Internal inventory discrepancy is preserved, not reconciled.",
            "https://wallstreetcn.com/articles/3785112",
        ),
        (
            "S18",
            "SemiAnalysis: SpaceX buildout preview",
            "SemiAnalysis_substack/2026-11-04T04-44.md",
            "Reviewed as early-window context, not a fresh revenue guarantee or tonight's ranking catalyst.",
            "https://newsletter.semianalysis.com/p/elon-is-doing-it-again-spacex-will",
        ),
        (
            "S19",
            "General Substack: November 3/4 readings",
            "general_substack/substack_following_2026-11-03T15-48_2026-11-04T08-21.md",
            "Daily Update at Nov. 4, 00:50 HKT and Fireside Alpha at Nov. 3, 21:15 HKT. GEV backlog, optics, TSEM and earlier compute-demand context; older conference claims carry lower weight.",
            "https://daily.semidoped.com/p/daily-update-november-3rd-2026",
        ),
    ]
    for row in LAST:
        source_item(row)
    add(
        "<b>Chart guide:</b> Each ranked stock page places the original chart directly above its opening setup. SPY/QQQ and SOXX/VIX appear in the benchmark appendix. The copied panels retain the original axes, RSI, moving averages, prices, volume and timestamps.",
        "SmallX",
    )

    def decorate(c, doc):
        c.setFillColor(NAVY)
        c.rect(0, H - 14, W, 14, fill=1, stroke=0)
        c.setFont("Helvetica", 8)
        c.setFillColor(MUTED)
        c.drawString(36, 20, "NOV 6, 2026  |  READING AND MARKET REVIEW  |  21:14 HKT SNAPSHOT")
        c.drawRightString(W - 36, 20, str(doc.page))

    textpdf = TMP / "analysis.pdf"
    doc = SimpleDocTemplate(
        str(textpdf),
        pagesize=A4,
        rightMargin=margin,
        leftMargin=margin,
        topMargin=35,
        bottomMargin=38,
        title="November 6 US open rebound review",
        author="Investment analysis",
    )
    doc.build(story, onFirstPage=decorate, onLaterPages=decorate)
    writer = PdfWriter()
    textreader = PdfReader(textpdf)
    assert [stock_charts[n][0] for n in range(9, 59)] == [d[0] for d in DATA]
    for n, pg in enumerate(textreader.pages, 1):
        if n in stock_charts:
            merge_chart(pg, *stock_charts[n], output_page=n)
        writer.add_page(pg)
    analysis_pages = len(textreader.pages)
    writer.add_outline_item("Assessment and trade framework", 0)
    writer.add_outline_item("50-stock ranking", 6)
    stock_outline = writer.add_outline_item("Stock charts and opening setups", 8, is_open=False)
    for n, (sym, *_) in enumerate(DATA, 1):
        writer.add_outline_item(f"{n:02d} {sym}", n + 7, parent=stock_outline)
    writer.add_outline_item("Evidence register", analysis_pages - 3)
    chartsyms = ["SPY", "QQQ", "SOXX", "^VIX"]
    for i in range(0, len(chartsyms), 2):
        pair = chartsyms[i : i + 2]
        buf = io.BytesIO()
        c = canvas.Canvas(buf, pagesize=A4)
        c.setFillColor(colors.HexColor("#101213"))
        c.rect(0, 0, W, H, fill=1, stroke=0)
        c.setFillColor(colors.white)
        c.setFont("Helvetica-Bold", 11)
        c.drawString(25, H - 22, "ORIGINAL CHARTS / " + " + ".join(pair))
        c.setFillColor(colors.HexColor("#aebac4"))
        c.setFont("Helvetica", 7)
        c.drawString(
            25, 13, "Source: market_report_20261106_211428 / unchanged chart content, enlarged panels"
        )
        c.drawRightString(W - 25, 13, str(analysis_pages + i // 2 + 1))
        c.showPage()
        c.save()
        buf.seek(0)
        sheet = PdfReader(buf).pages[0]
        for j, sym in enumerate(pair):
            _, _, _, tw, th = chart_panel(sym)
            destw = W - 48
            desth = th * destw / tw
            dx = 24
            dy = H - 39 - (j + 1) * desth - j * 4
            merge_chart(sheet, sym, dx, dy, destw, analysis_pages + i // 2 + 1)
        writer.add_page(sheet)
        writer.add_outline_item("Charts: " + " / ".join(pair), len(writer.pages) - 1)
    writer.add_metadata(
        {
            "/Title": "US open rebound assessment and 50 ranked stocks - November 6, 2026",
            "/Author": "Investment analysis",
            "/Subject": "Short rebound versus 1-2 month recovery; supplied-source analysis and original charts",
        }
    )
    writer.compress_identical_objects()
    for pg in writer.pages:
        pg.compress_content_streams()
    staged = TMP / "integrated.pdf"
    with open(staged, "wb") as f:
        writer.write(f)
    audit = {
        "report_source": str(RUN / "market_report.pdf"),
        "source_sha256": hashlib.sha256((RUN / "market_report.pdf").read_bytes()).hexdigest(),
        "reading_window_hkt": ["2026-11-03T21:14+08:00", "2026-11-06T21:14+08:00"],
        "analysis_pages": analysis_pages,
        "total_pages": len(writer.pages),
        "ranking": [
            {"rank": i + 1, "symbol": d[0], "title": d[1], "sources": d[4]} for i, d in enumerate(DATA)
        ],
        "chart_panels": chart_records,
        "sources": [
            {"id": r[0], "path": str(Path(r[2]) if r[2].startswith("/") else ROOT / r[2])}
            for r in SOURCES + MORE + LAST
        ],
    }
    (TMP / "report_audit.json").write_text(json.dumps(audit, indent=2))
    print(
        json.dumps(
            {
                "staged": str(staged),
                "output": str(FINAL),
                "analysis_pages": analysis_pages,
                "chart_panels": len(chart_records),
                "total_pages": len(writer.pages),
                "bytes": staged.stat().st_size,
            },
            indent=2,
        )
    )

    print(publish_recipe(work, staged, family="investment-research", edition="2026-11-06", title="us-open-rebound-and-50-stock-ranking"))


if __name__ == "__main__":
    raise SystemExit(main())
