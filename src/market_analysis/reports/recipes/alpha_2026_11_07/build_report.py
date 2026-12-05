"""Preserved dated research/report recipe."""
from __future__ import annotations


from market_analysis.reports.recipe_replay import publish_recipe, replay_job


@replay_job('alpha-2026-11-07', 'output/runs/investment-research/alpha_2026-11-07')
def main(work):
    from market_analysis.paths import PROJECT_DIR, REPOSITORY_DIR
    from pathlib import Path
    import json, html
    from collections import Counter
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak, Image
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from .report_content import STOCKS, PRIMARY

    ROOT = REPOSITORY_DIR
    WORK = work
    DEST = work / "non_consensus_investment_hypotheses_2026-11-07.pdf"
    M = {x["symbol"]: x for x in json.loads((WORK / "fresh_technicals.json").read_text())}
    for x in M.values():
        x["trend7"] = sum(x["rules"][2:]) + int(x["rules"][0] and x["rules"][1])
    for s in STOCKS:
        s["p"] = M[s["s"]]["price"]
        s["currency"] = "KRW" if s["s"] == "005930.KS" else "EUR" if s["s"] == "SOI.PA" else "USD"

        def val(c):
            if s["model"] == "eps":
                return c[0] * c[1]
            if s["model"] == "sales":
                return (c[0] * c[1] - c[2]) / c[3]
            return c[0] * c[1] / c[2] * c[3]

        s["values"] = [val(c) for c in s["cases"]]
        s["score"] = sum(s["scores"]) if s["scores"] else None
        assert all(v > 0 for v in s["values"]) and s["values"] == sorted(s["values"])
    (WORK / "valuation_scenarios.json").write_text(json.dumps(STOCKS, indent=2, ensure_ascii=False))
    for name, f in [("A", "Arial.ttf"), ("AB", "Arial Bold.ttf"), ("AI", "Arial Italic.ttf")]:
        pdfmetrics.registerFont(TTFont(name, "/System/Library/Fonts/Supplemental/" + f))
    pdfmetrics.registerFontFamily("A", normal="A", bold="AB", italic="AI", boldItalic="AB")
    pdfmetrics.registerFont(TTFont("CN", "/System/Library/Fonts/STHeiti Light.ttc", subfontIndex=0))
    pdfmetrics.registerFont(TTFont("CNB", "/System/Library/Fonts/STHeiti Medium.ttc", subfontIndex=0))
    pdfmetrics.registerFontFamily("CN", normal="CN", bold="CNB", italic="CN", boldItalic="CNB")
    NAVY = colors.HexColor("#14283f")
    TEAL = colors.HexColor("#008b81")
    MUTED = colors.HexColor("#536474")
    PALE = colors.HexColor("#edf4f4")
    AMBER = colors.HexColor("#c57537")
    LINE = colors.HexColor("#dbe3e9")
    W, H = A4
    width = W - 88
    styles = {
        "body": ParagraphStyle(
            "body", fontName="A", fontSize=9.5, leading=13.2, textColor=NAVY, spaceAfter=8
        ),
        "small": ParagraphStyle(
            "small", fontName="A", fontSize=8, leading=10.6, textColor=MUTED, spaceAfter=6
        ),
        "tiny": ParagraphStyle("tiny", fontName="A", fontSize=7.5, leading=10, textColor=MUTED, spaceAfter=4),
        "dossier": ParagraphStyle(
            "dossier", fontName="A", fontSize=10.2, leading=14.3, textColor=NAVY, spaceAfter=7
        ),
        "title": ParagraphStyle(
            "title", fontName="AB", fontSize=23, leading=28, textColor=NAVY, spaceAfter=13
        ),
        "subtitle": ParagraphStyle(
            "subtitle", fontName="A", fontSize=12, leading=17, textColor=MUTED, spaceAfter=13
        ),
        "h2": ParagraphStyle(
            "h2", fontName="AB", fontSize=12, leading=15, textColor=TEAL, spaceBefore=9, spaceAfter=7
        ),
        "cell": ParagraphStyle("cell", fontName="A", fontSize=8, leading=10.6, textColor=NAVY),
        "headcell": ParagraphStyle(
            "headcell", fontName="AB", fontSize=8, leading=10.5, textColor=colors.white
        ),
        "cjk": ParagraphStyle("cjk", fontName="CN", fontSize=10, leading=15, textColor=NAVY, spaceAfter=10),
    }
    story = []
    sections = []

    def clean(t):
        return (
            t.replace("\u2011", "-")
            .replace("\u2013", "-")
            .replace("\u2014", "-")
            .replace("\u2019", "'")
            .replace("\u201c", '"')
            .replace("\u201d", '"')
        )

    def P(t, sty="body"):
        return Paragraph(clean(t), styles[sty])

    def add(t, sty="body"):
        story.append(P(t, sty))

    def heading(t):
        add(t, "h2")

    def page(title, kicker=None):
        if story:
            story.append(PageBreak())
        if kicker:
            add(kicker.upper(), "small")
        add(title, "title")
        sections.append(title)

    def table(rows, widths=None, small=False):
        data = []
        for i, row in enumerate(rows):
            data.append([P(str(x), "headcell" if i == 0 else "tiny" if small else "cell") for x in row])
        t = Table(
            data, colWidths=widths or [width / len(rows[0])] * len(rows[0]), hAlign="LEFT", repeatRows=1
        )
        t.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), NAVY),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 7),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 7),
                    ("TOPPADDING", (0, 0), (-1, -1), 7),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f2f5f7")]),
                    ("LINEBELOW", (0, -1), (-1, -1), 0.5, LINE),
                ]
            )
        )
        story.append(t)
        story.append(Spacer(1, 9))

    def callout(text):
        t = Table([[P(text)]], colWidths=[width])
        t.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), PALE),
                    ("BOX", (0, 0), (-1, -1), 0.6, LINE),
                    ("LEFTPADDING", (0, 0), (-1, -1), 12),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 12),
                    ("TOPPADDING", (0, 0), (-1, -1), 10),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ]
            )
        )
        story.append(t)
        story.append(Spacer(1, 10))

    def fmt(v, s):
        return f"{v:,.0f}" if s["currency"] == "KRW" else f"{v:,.2f}"

    def ret(v, p):
        return f"{(v/p-1)*100:+.0f}%"

    page("Where the market<br/>may be wrong", "Independent idea discovery | 07 November 2026")
    add("Twelve stock hypotheses, explicit failure tests and the price of being wrong.", "subtitle")
    callout(
        "<b>Main finding:</b> the most useful disagreement is whether the recent selloff reflects temporary delivery/funding friction or permanently weaker shareholder economics. Several conditional 2-3x outcomes are plausible. None is a verified tenbagger or an unconditional 1-2 month double."
    )
    heading("Start with four research questions")
    add(
        "<b>VIAV:</b> can testing intensity sustain cash earnings even as investor enthusiasm for AI hardware fades? <b>INDI:</b> can a cleaner retained business repair a levered equity base? <b>AXTI:</b> do wafer shortages survive capacity expansion and subsidiary dilution? <b>Soitec:</b> can photonics change the group's cash profile before the market recognizes the mix shift?"
    )
    heading("Keep return potential separate from entry quality")
    add(
        "JAKKS has the clearest trend in this shortlist. Most optical and semiconductor candidates remain in markdown, with large daily ranges and overhead supply. The technical work therefore rejects immediate trend entries in several of the most interesting fundamental ideas. An inexpensive scenario is not a buy signal."
    )
    heading("Use the requested horizons honestly")
    table(
        [
            ["Horizon / requested return", "What the evidence supports"],
            [
                "1-2 months / +50% to 2x",
                "Event watch: Soitec and JAKKS. No sufficiently supported two-month double; +50% requires a substantial surprise.",
            ],
            [
                "3-12 months / 2-5x",
                "Conditional bull cases: VIAV, AXTI, AAOI, BKSY, AKAM, JAKKS and selected macro alternatives. Recognition may arrive before modeled earnings.",
            ],
            [
                "1-2 years / 5-10x",
                "INDI and AAOI have explicit 5x tail scenarios; BKSY needs a stretch beyond the main bull. Ten times requires exceptional assumptions.",
            ],
        ],
        [width * 0.34, width * 0.66],
    )
    add(
        "Prices: 6 November 2026 local-market closes, refreshed from Yahoo histories. Baseline: supplied market report generated 6 November 2026 at 21:14 HKT, whose US bars generally end 5 November. Research synthesis: 7 November 2026 HKT. All future valuations are analyst scenarios, not company guidance or probabilities. Returns exclude dividends, tax, FX and dealing costs.",
        "small",
    )
    add(
        "Reading map: priorities and scenarios pp. 2-6; company dossiers pp. 7-18; tenbagger arithmetic and events pp. 19-21; charts and technical audit pp. 22-28; references pp. 29 onward.",
        "small",
    )
    page("The shortlist at a glance", "Research order, not portfolio weights")
    rows = [["Stock / exchange", "Close", "Research role", "Main bull / return"]]
    for s in STOCKS:
        role = s["tag"].split("|")[-1].strip()
        rows.append(
            [
                s["s"]
                + "<br/>"
                + (
                    "Euronext Paris"
                    if s["s"] == "SOI.PA"
                    else "KRX common"
                    if s["s"] == "005930.KS"
                    else "US listed"
                ),
                s["currency"] + " " + fmt(s["p"], s),
                role,
                fmt(s["values"][2], s) + "<br/>" + ret(s["values"][2], s["p"]),
            ]
        )
    table(rows, [82, 84, 237, 104])
    add(
        "<b>Best evidence-adjusted research:</b> VIAV, AXTI and Soitec have tangible infrastructure demand, but none has a confirmed trend entry. <b>Largest modeled per-share convexity:</b> INDI, with the greatest financing sensitivity. <b>Cleanest chart:</b> JAKKS. <b>Watch-only valuation failures:</b> Ouster and Aehr need more success than the current price may suggest.",
        "body",
    )
    add(
        "“Non-consensus” here means a specific disagreement with the dominant interpretation visible in the supplied archives or the price-implied assumptions under the stated model. A full contemporary sell-side estimate distribution was not available. Obscurity, a large drawdown and social enthusiasm are not evidence of mispricing.",
        "small",
    )
    page("What was actually reviewed", "Coverage and evidence quality")
    rows = [["Archive", "MD / PDF", "How it contributes"]]
    roles = [
        ("tech_investment_tweets", "Discovery, specialist threads and repeated earnings claims"),
        ("tech_investment_2_tweets", "Valuation counterarguments and product detail"),
        ("macro_investment_tweets", "Market-regime and flow hypotheses; low causal confidence"),
        ("general_substack", "Cross-theme essays; derivative interviews de-duplicated conceptually"),
        ("Citrini_substack", "Fieldwork, experiments and theme rotation"),
        ("Gaetano_substack", "Company models, calls and earnings bridges"),
        ("feedly", "Cross-industry coverage and original-page summaries"),
        ("lok_patreon", "Chinese market regime and trading context"),
        ("SemiAnalysis_substack", "Architecture, capacity and project-level constraints"),
        ("reddit", "Bear cases and questions; unresolved claims excluded"),
    ]
    inv = json.loads((WORK / "inventory.json").read_text())
    dirs = {a for a, b in roles}
    for d, role in roles:
        files = [x for x in inv if x["path"].startswith(d + "/")]
        counts = Counter(Path(x["path"]).suffix for x in files)
        rows.append([d, f"{counts['.md']} / {counts['.pdf']}", role])
    table(rows, [144, 58, 305], True)
    add(
        "<b>Scope:</b> all 525 Markdown/PDF reading documents were full-text indexed (about 19.0m extracted characters), then candidate evidence, contradictory passages and technical references were read in depth. This is not a claim to have close-read every paragraph or independently OCR every attached image. Existing OCR was used. MD/PDF versions and quoted reposts can overlap; document count is not independent evidence count.",
        "body",
    )
    heading("Original observation is valuable; stock linkage still needs proof")
    add(
        "<b>Higher originality:</b> SemiAnalysis's facility/capacity work and workload-specific benchmarking; Citrini's factory visits and therapeutics experiment. These generate mechanisms to test, not automatic ticker recommendations. <b>Useful interpretation:</b> Gaetano's segment models and Semiconsight's reverse valuation, subject to assumptions. <b>Mostly transmission:</b> earnings tweets, Feedly headlines, repeated interviews and most Reddit assertions. [L1-L5, L10-L14]"
    )
    add(
        "Examples of de-duplication: an earnings release, a Gaetano recap and five tweets count as one reported data source; a Dylan Patel interview in general_substack is not independent corroboration of SemiAnalysis. Accessible previews remain previews. Reddit exports include coverage gaps and unresolved detail pages; unsupported figures were not promoted to facts.",
        "small",
    )
    page("Apply the 10x framework without forcing it", "Supplied 10x framework | 13-question screen")
    add(
        "The supplied system links narrative misclassification, a released physical/structural constraint and confirmation from large customers. It asks for at least three hidden-business signals, then financial improvement and an entry catalyst. This report applies its 13 questions; the scores are research judgments, not calibrated probabilities. [T4]"
    )
    rows = [["Stock", "A /10", "B /5", "C /25", "D /25", "Total /65"]]
    for s in STOCKS:
        if s["scores"]:
            sc = s["scores"]
            rows.append([s["s"], sum(sc[:2]), sc[2], sum(sc[3:8]), sum(sc[8:]), sum(sc)])
    table(rows, [102, 76, 76, 88, 88, 77])
    add(
        "<b>A:</b> released constraint + 3x TAM potential. <b>B:</b> hard-to-replace infrastructure. <b>C:</b> narrative mismatch, shortage/share, vertical integration, countercyclical capex, asset support. <b>D:</b> new customers, product generation, language change, long-term commitments, cash flow/margins. Scores run 1-5 per item; 1 means weak or unverified, not proof of absence. Exact component scores are retained in the audit data.",
        "small",
    )
    callout(
        "No candidate reaches the framework's 55/65 “rare” band. AXTI and Soitec are stronger framework fits; INDI's high equity upside comes with a weaker moat and balance sheet. JAKKS, FSLR and Samsung are evaluated as separate value/macro ideas and are not certified tenbagger candidates."
    )
    heading("Hard exclusions and unresolved gates take precedence")
    add(
        "All modeled companies have operating revenue. Nevertheless, the framework's full insider-selling screen, market-share test and asset-replacement valuation were not independently completed for every company. No company is declared to pass all hard exclusions. Samsung is a well-known first-circle company; INDI has a profitability timetable but material leverage; AAOI has severe capital intensity; Ouster faces multiple substitute technologies."
    )
    add(
        "Gross or restricted cash is not an equity safety cushion after debt, commitments and minority claims. Positive FCF yield, asset growth versus EBITDA growth and a bottom-quartile historical valuation were not established for every candidate; high capex is not automatically a positive signal. The framework's referenced historical multibagger study was not replicated here. The 65-point rubric does not establish the probability or speed of a 10x return.",
        "small",
    )
    page("Technical permission comes after the thesis", "AhJu + Minervini + Wyckoff")
    heading("The market is not giving a broad green light")
    add(
        "At the refreshed November 6 close, QQQ was 656.10, below MA200 679.79 and MA50 720.75. SPY was 735.29, just above MA200 727.65 but below MA50 765.15. In the supplied 205-instrument cache, only 23 closed above MA50 and 44 above MA200. That is this mixed user universe, not exchange-wide breadth. VIX was 28.18 in the supplied November 5 cache. [D1-D3]"
    )
    add(
        "原報以 Primary Trend: Downtrend 描述市況，NYSE／NASDAQ 當日上升股份比例為14%／16%；這是原報的盤面描述，並非本報自行驗證的市場寬度。個股價值假說須與建倉時機分開；不能把恐慌直接視為吸籌完成。 [L12]",
        "cjk",
    )
    heading("Operational rules used in this report")
    add(
        "<b>AhJu:</b> prefer a tight base or successful retest; avoid opening a new position just before earnings; wait if a logical technical stop requires more than roughly 5%; add only after favorable confirmation, not to rescue a loser. A 5% stop cannot be manufactured inside a stock's ordinary 10-15% daily range. [T1]"
    )
    add(
        "<b>Minervini:</b> seven numeric price checks: price above both MA150 and MA200; MA150 above MA200; MA200 rising over about one month; MA50 above both; price above MA50; at least 30% above the 52-week low; within 25% of the 52-week high. Official RS rank and earnings-quality checks are separate. JAKKS passes 7/7 here; that alone is not a complete SEPA qualification. [T2]"
    )
    add(
        "<b>Wyckoff:</b> look for a stopping action, an automatic rally, repeated tests, a successful spring where applicable, a sign of strength and a low-volume last point of support. None of the broken optical charts proves all phases. BKSY has an attempted local-base breakout; JAKKS is in markup. A large fall plus one green day is not evidence of completed accumulation. [T3]"
    )
    heading("Entry and failure are different from a valuation forecast")
    add(
        "Each dossier gives current repair levels and a structural failure reference, not an executable standing order. A fresh tight base must supply the eventual entry and stop. If a hypothetical 0.25% capital-risk budget meets a 5% stop, the algebraic exposure cap is 5% of capital before gap/slippage allowance. Actual risk tolerance and portfolio exposures were not supplied, so no allocation is prescribed."
    )
    add(
        "Six-week relative strength is the change in the stock/SPY adjusted-price ratio over 30 sessions; it is not the proprietary IBD RS rating. For non-US stocks it is a local-currency proxy with differing market hours, not a hedged USD comparison.",
        "small",
    )
    page("Valuation ranges and the cost of being wrong", "All assumptions belong to this report")
    rows = [["Stock", "Bear", "Base", "Bull", "Base / bull return", "Bear loss"]]
    for s in STOCKS:
        vals = s["values"]
        rows.append(
            [
                s["s"],
                fmt(vals[0], s),
                fmt(vals[1], s),
                fmt(vals[2], s),
                ret(vals[1], s["p"]) + " / " + ret(vals[2], s["p"]),
                ret(vals[0], s["p"]),
            ]
        )
    table(rows, [78, 75, 75, 75, 116, 88])
    add(
        "Values use each stock's trading currency: USD, EUR for Soitec, KRW for Samsung. A bull value is a conditional endpoint, not an expected return. Bear cases are scenarios, not worst-case loss limits; insolvency or severe dilution can be worse. No subjective probabilities are assigned because this evidence does not calibrate them.",
        "small",
    )
    heading("How to read the operating year versus the trading horizon")
    add(
        "The company pages state 2027 or 2028 operating assumptions. A 3-12 month stock-price move can occur only if the market credibly brings that future forward. The tables show terminal values without discounting; they are not present-value estimates. For illustration, discounting a 2028 value by two years at 15% reduces it by 24.4%; at 25%, by 36.0%. This materially reduces the apparent asymmetry."
    )
    add(
        "EPS models value earnings after financing and dilution; they do not add cash a second time. Sales models convert enterprise value to equity using explicit future net debt and diluted shares. Negative net debt means net cash. The margin model for AEHR explicitly includes net margin and shares. Trading multiples are judgment calls, not observed peer medians."
    )
    callout(
        "A simple hurdle check: under the stated bull values, the success probability needed merely to break even in a two-outcome bull/bear world is (price - bear)/(bull - bear). This is a sensitivity tool only; the real world includes intermediate outcomes, time value and permanent loss. The report does not confuse an attractive ratio with a demonstrated probability advantage."
    )
    for ix, s in enumerate(STOCKS, 1):
        page(f'{s["s"]} | {s["name"]}', s["tag"])
        m = M[s["s"]]
        vals = s["values"]
        table(
            [
                ["Reference close", "Bear / base / bull", "Primary horizon"],
                [s["currency"] + " " + fmt(s["p"], s), " / ".join(fmt(v, s) for v in vals), s["horizon"]],
            ],
            [103, 211, 193],
        )
        for key, label in [
            ("thesis", "Falsifiable hypothesis"),
            ("facts", "Verified anchor"),
            ("edge", "Why it might be mispriced"),
            ("catalysts", "What can change the price"),
            ("kill", "What would invalidate it"),
            ("value", "Valuation and financing"),
            ("technical", "Technical decision"),
            ("test", "Next independent check"),
        ]:
            add("<b>" + label + ".</b> " + s[key], "dossier")
        add(
            f"Model basis: {s['basis']}. Bull {ret(vals[2],s['p'])}; bear {ret(vals[0],s['p'])}. Numeric trend checks {m['trend7']}/7; six-week RS vs SPY {m['rs6w']:+.1f}%. Sources [D1-D3] for prices; cited P/L IDs for evidence.",
            "tiny",
        )
    page("What would a real 5x or 10x require?", "Reverse the valuation before believing the story")
    rows = [["Candidate", "Explicit 5x-type path", "What 10x would require"]]
    indi = next(s for s in STOCKS if s["s"] == "INDI")
    aaoi = next(s for s in STOCKS if s["s"] == "AAOI")
    bksy = next(s for s in STOCKS if s["s"] == "BKSY")
    rows += [
        [
            "INDI",
            "$550m retained-core sales x 6, less $200m net debt, /290m shares = $10.69 (5.91x).",
            "$700m x 8, less $200m net debt, /300m = $18.00 (9.94x). Needs an exceptional growth/margin reset and a rich multiple.",
        ],
        [
            "AAOI",
            "2028 stretch: $7bn sales x 4.5, less $300m net debt, /120m shares = $260 (5.19x).",
            "$13.43bn annual sales at 4.5x, with $300m net debt and 120m shares. Over 12x Q3 2026 sales annualized.",
        ],
        [
            "BKSY",
            "2028 stretch: $550m sales x 10, zero net debt, /50m shares = $110 (5.16x).",
            "$1.067bn sales at 10x and 50m shares with no net debt. Consortium headline value does not supply this revenue.",
        ],
        [
            "AXTI",
            "$6.48 EPS x 30 = $194.40 (5x). This is >4x the latest GAAP quarter annualized.",
            "$12.96 EPS at 30x. Requires >8x the latest quarter annualized and continued scarcity after expansion.",
        ],
    ]
    table(rows, [64, 221, 222])
    add(
        "These are arithmetic pathways, not probability-weighted targets. A rich multiple and outsized earnings growth must often occur together; dilution, customer concentration and funding can absorb enterprise-value gains. A 10x return in two years implies about 216% annualized appreciation; a 5x return implies about 124%. Extraordinary speed is part of the hypothesis, not a free assumption."
    )
    heading("What the current price already assumes depends on the multiple")
    add(
        "Under INDI's base 4x sales / $300m net-debt / 275m-share model, today's price corresponds to roughly $199m retained-core annual sales; the $400m base case approximately doubles that requirement. Under AAOI's base 2.5x / $300m net-debt / 110m-share model, today implies about $2.33bn sales. These are conditional reverse valuations, not measured consensus estimates."
    )
    add(
        "The honest conclusion is a small tail-upside watchlist, not twelve tenbaggers. INDI and AAOI deserve financing diligence; BKSY needs contract conversion far beyond current annual revenue; AXTI has a clearer bottleneck but a much more demanding 5-10x earnings hurdle.",
        "body",
    )
    page("Catalysts and a falsification calendar", "Dates are confirmed only where stated")
    table(
        [
            ["Window", "Evidence to collect", "Decision consequence"],
            [
                "13 Nov 2026",
                "RVTY investor day [P19]: quantify AI-linked demand instead of attributing all life-science growth to it.",
                "Reconsider only if earnings power improves enough to overcome valuation; currently rejected for the return hurdle.",
            ],
            [
                "18 Nov 2026",
                "Soitec H1 FY2027 results [P6]: photonics mix, RF drag, cash and capex.",
                "No pre-results entry under AhJu. Missed photonics growth or worsening cash weakens the thesis.",
            ],
            [
                "18 Nov / 16 Dec",
                "Ouster conference appearances [P15]; seek disclosed orders and customer economics.",
                "Presentations alone are not new demand evidence.",
            ],
            [
                "27 Nov / 28 Dec",
                "JAKKS dividend record/payment dates [P12]; monitor actual holiday sell-through.",
                "Dividend is small. Need replenishment and margins, not calendar speculation.",
            ],
            [
                "Dec 2026 expected",
                "Tongmei financing close [P4], subject to approvals and other conditions.",
                "Rebuild AXTI ownership and cash claims; delay or onerous redemption rights can reduce value.",
            ],
            [
                "Next 1-3 quarters",
                "VIAV earnings/cash, AAOI ramp, BKSY funded awards, INDI core run-rate. Exact reporting dates not independently confirmed here.",
                "Apply the numeric failure tests in each dossier; do not shift them merely because the price falls.",
            ],
            [
                "Q2-Q3 2027 targets",
                "INDI profitability/cash targets and AKAM compute conversion [L2, P11].",
                "Treat delayed milestones as new negative evidence; targets are not contracts.",
            ],
        ],
        [91, 252, 164],
    )
    heading("Two-month hurdle: identify the surprise, not just the upside number")
    add(
        "Soitec +50% means EUR141.51; JAKKS +50% means $50.46. Both need a material revision to expected earnings or valuation. Their 2x prices, EUR188.68 and $67.28, require even more. No evidence in this review supports presenting those moves as likely by January 2027. INDI has already rebounded 33.6% in one day; that reduces the attractiveness of chasing an event reaction."
    )
    add(
        "The watchlist is not a set of standing orders. Recheck the latest price, corporate-action adjustments, filings and event dates at the time an actual entry is considered.",
        "small",
    )
    page("Ideas rejected, and the macro alternative", "A useful screen must be able to say no")
    table(
        [
            ["Idea", "Why it attracted attention", "Why it is not a priority here"],
            [
                "CRCL / stablecoin rails",
                "Large onchain and payments volume; “agentic finance” could expand usage. [L15]",
                "Q3 other revenue included $182m token presale; reserve income fell 8%. Transaction volume is not recurring issuer profit. At $67.88 the chart also fails the trend screen. [P18]",
            ],
            [
                "RVTY / AI therapeutics",
                "Original Citrini experiment; Q3 life-science organic growth 9%. [L16, P19]",
                "At $155.11 and FY2026 pro forma adjusted EPS guide midpoint $5.425, valuation is about 28.6x. Good trend (7/7) and Nov 13 event, but no demonstrated 2-5x mispricing.",
            ],
            [
                "POET / SIVEF / NVTS",
                "Compelling interconnect or power narratives in the archives.",
                "Insufficient independently validated cash/valuation case in this review; thin or promotional evidence and execution/funding questions. Exclusion is not a short thesis.",
            ],
            [
                "INOD / neocloud basket",
                "Fast demand growth and compute scarcity.",
                "Customer concentration, funding and capital intensity need a stronger independent bridge to per-share cash returns. No blanket AI-growth multiple.",
            ],
            [
                "TE / early solar optionality",
                "Domestic manufacturing and power scarcity.",
                "At $2.36, 0/7 numeric trend checks. A low stock price does not solve dilution, factory execution or funding risk.",
            ],
            [
                "Large first-circle AI leaders",
                "Strong businesses and widely discussed demand.",
                "Potentially investable elsewhere, but familiarity and already explicit expectations weaken the specific early-discovery mandate.",
            ],
        ],
        [81, 183, 243],
    )
    heading("Contrarian macro: demand can be real while equity duration reprices")
    add(
        "SemiAnalysis's capacity work and its subsequent permitting/backlash discussion can both be right: demand exists, yet energized capacity arrives late. In that world, software/security cash flow, testing, funded government services and proven power supply may outperform expensive capacity owners. This is a relative hypothesis, not a claim that all AI investment stops. [L1, L4, L5, L11]"
    )
    add(
        "FSLR and JAKKS diversify the mechanism; Samsung tests a memory-cycle reset. The shortlist still has substantial correlated AI capex exposure: VIAV, AXTI, Soitec, AAOI, AEHR and AKAM can fall together. Shorting an index to hedge them introduces basis and timing risk; no hedge ratio is prescribed without portfolio data.",
        "small",
    )
    chartcomments = {
        "VIAV": "Persistent lower highs; a high-volume rebound has not repaired the trend.",
        "INDI": "One-day earnings rebound above MA20; long averages remain far overhead.",
        "AXTI": "A severe decline despite reported profit growth; no proven low-volume retest.",
        "SOI.PA": "Fresh failure below the long trend ahead of the November 18 event.",
        "AAOI": "New intraday low on the latest bar; the bounce is not a completed spring.",
        "BKSY": "Local base breakout attempt. A successful retest is still missing.",
        "AKAM": "Price must build support before a falling long-trend structure can reverse.",
        "JAKK": "Markup with rising averages and strong relative performance; wait for tighter risk.",
        "AEHR": "Strong earnings did not prevent markdown. Price action is contrary evidence.",
        "OUST": "Reclaiming MA200 but still testing the MA50/150 supply band.",
        "FSLR": "Recovery above MA50; long averages near 215 remain the main hurdle.",
        "005930.KS": "Latest break lower; peak-profit valuation does not establish a price floor.",
    }
    for i in range(0, len(STOCKS), 2):
        pair = STOCKS[i : i + 2]
        page(
            "Price and volume | " + " / ".join(s["s"] for s in pair),
            "Daily adjusted OHLC | approximately six months",
        )
        for s in pair:
            story.append(Image(str(WORK / "charts" / f'{s["s"]}.png'), width=width, height=width * 4.3 / 10))
            add("<b>" + s["s"] + ":</b> " + chartcomments[s["s"]], "small")
            story.append(Spacer(1, 10))
        add(
            "Source [D3]. Green/red candles indicate close above/below open. Volume is raw shares in millions. All four simple moving averages use the full fetched history before this view is cropped. Prices and levels are adjusted for dividends/splits using Yahoo Adj Close / Close.",
            "small",
        )
    page("Technical audit and reproducibility", "Price basis, formula choices and unresolved checks")
    rows = [["Stock", "MA20", "MA50", "MA200", "7 checks", "RS 6w", "ATR / P"]]
    for s in STOCKS:
        m = M[s["s"]]
        rows.append(
            [
                s["s"],
                fmt(m["ma20"], s),
                fmt(m["ma50"], s),
                fmt(m["ma200"], s),
                str(m["trend7"]) + "/7",
                f"{m['rs6w']:+.1f}%",
                f"{m['atr14']/m['price']*100:.1f}%",
            ]
        )
    table(rows, [74, 75, 75, 75, 62, 73, 73])
    add(
        "<b>Price integrity:</b> supplied parquet histories were read without modifying the originals. Missing INDI, AKAM, RVTY, SOI.PA and JAKK histories were fetched directly, and the main shortlist plus benchmarks refreshed through November 6. US common-date adjusted closes agree with the cache within rounding. Samsung's revised adjusted history differs by up to about 1.7%; this report consistently uses the refreshed history for its chart/averages. No point-in-time backtest is claimed."
    )
    add(
        "<b>Conventions:</b> OHLC adjusted by Adj Close/Close; volume unchanged. 52-week extremes use the prior 365-calendar-day window. MA200 slope compares the current average with 21 sessions earlier. ATR is the mean true range over 14 sessions (not Wilder smoothing). Volume ratio, where discussed, uses the prior 50 sessions excluding the current day. Traded value uses 20-day average price x volume."
    )
    add(
        "<b>Limits:</b> Yahoo is a price-data vendor, not audited execution records. Non-US sessions and FX differ. Cached forward valuations were not treated as verified consensus; AAOI share-count mismatch was replaced with explicit future dilution assumptions. The optional notebook did not need to run because direct histories supplied the missing instruments. No notebook outputs or original cache files were changed."
    )
    add(
        f"Research records: {WORK.relative_to(ROOT)}/inventory.json (complete source manifest); fresh_technicals.json and valuation_scenarios.json (inputs and calculations); fresh/ (retrieved OHLC and selected metadata); charts.py and build_report.py (reproduction). These are supporting files in the same project, not additional investment recommendations.",
        "small",
    )
    for i in range(0, len(PRIMARY), 10):
        page(
            "Primary evidence | " + str(i + 1) + "-" + str(min(i + 10, len(PRIMARY))),
            "Company releases and regulatory exhibits",
        )
        for ident, label, url in PRIMARY[i : i + 10]:
            add(
                f'<b>[{ident}] {html.escape(label)}</b><br/><link href="{html.escape(url,quote=True)}" color="#008b81">Open original source</link>',
                "body",
            )
        add(
            "Accessed during this review on 7 November 2026. Reported financial figures and management guidance are kept distinct from this report's scenarios. Primary releases independently verify company disclosures; they do not independently verify all management forecasts or establish fair value.",
            "small",
        )
    LOCAL = [
        (
            "L1",
            "Citrini: State of the Themes, 4 Nov; allocation rotation rather than stock proof",
            "Citrini_substack/2026-11-03T20-57_2026-11-05T00-21.md",
        ),
        (
            "L2",
            "Gaetano: AAOI/INDI/AKAM and COHR/VIAV/BKSY/OUST earnings work",
            "Gaetano_substack/Gaetano_substack_2026-11-05T07-48_2026-11-06T19-55.md",
        ),
        (
            "L3",
            "Citrini: Robotics Tipping Point, direct factory fieldwork",
            "Citrini_substack/sent to kindle/202609-Robotics Tipping Point- A Citrini Field Trip.pdf",
        ),
        (
            "L4",
            "SemiAnalysis: Datacenters 2027, construction and capacity modeling",
            "SemiAnalysis_substack/pending to kindle/202610-Datacenters 2027: The Year of Acceleration.pdf",
        ),
        (
            "L5",
            "SemiAnalysis: latest workload/architecture discussion; accessible excerpt",
            "SemiAnalysis_substack/2026-11-06T03-03.md",
        ),
        (
            "L6",
            "Gaetano: INDI at $3, older thesis and model, not a current target",
            "Gaetano_substack/pending to kindle/202609-INDI at $3 - Why I Think the Setup Is Compelling.pdf",
        ),
        (
            "L7",
            "Gaetano: Soitec Deep Dive; legacy versus photonics business mix",
            "Gaetano_substack/sent to kindle/Soitec Deep Dive - Must Read.pdf",
        ),
        (
            "L8",
            "Gaetano: AKAM thesis and model; superseded assumptions identified",
            "Gaetano_substack/pending to kindle/202609-AKAM - My Newest Position. Let’s Visit the Thesis and Financial Model.pdf",
        ),
        (
            "L9",
            "Tech archive: VIAV earnings recap and Soitec supply-chain assertions",
            "tech_investment_tweets/tech_investment_2026-11-04T23-47_2026-11-05T13-46.md",
        ),
        (
            "L10",
            "Tech 2: Semiconsight reverse valuation of AEHR, post #18",
            "tech_investment_2_tweets/tech_investment_2_2026-10-13T14-25_2026-10-14T12-19.md",
        ),
        (
            "L11",
            "SemiAnalysis: permitting/backlash and construction timing",
            "SemiAnalysis_substack/2026-11-02T02-40.md",
        ),
        (
            "L12",
            "Lok Patreon: 美股日報／美股盤前速報，原文市場背景",
            "lok_patreon/2026-11-05T20-47_2026-11-06T19-55.md",
        ),
        (
            "L13",
            "General Substack: compute/capital interview, same underlying SemiAnalysis chain",
            "general_substack/pending to kindle/202611-Compute, capital, and who actually delivers it.pdf",
        ),
        (
            "L14",
            "Feedly: latest original-article summary export; corroboration only",
            "feedly/feedly_read_later_article_summaries_2026-11-05T13-47_2026-11-06T12-13.md",
        ),
        (
            "L15",
            "Citrini: Breaking-The-Wall; stablecoins and agentic finance",
            "Citrini_substack/pending to kindle/202610-Breaking-The-Wall.pdf",
        ),
        (
            "L16",
            "Citrini: Therapeutics; original experiment, stock-revenue linkage unproven",
            "Citrini_substack/pending to kindle/202610-Therapeutics.pdf",
        ),
        (
            "L17",
            "General Substack: Marvellous Value Destruction; pricing/competition countercase",
            "general_substack/pending to kindle/202611-Marvellous Value Destruction.pdf",
        ),
        (
            "L18",
            "Macro tweets: latest export; market breadth/flows are attributed claims",
            "macro_investment_tweets/macro_investment_2026-11-06T19-11_2026-11-07T10-46.md",
        ),
        (
            "L19",
            "Citrini: Semis Memo, supply-chain inheritance",
            "Citrini_substack/sent to kindle/202605-Semis Memo- Supply Chain Inheritance.pdf",
        ),
        (
            "L20",
            "SemiAnalysis: behind-the-meter power, Part 1; orders versus energized capacity",
            "SemiAnalysis_substack/pending to kindle/202609-What is So Hard About Behind-The-Meter Power For Datacenters? Part 1.pdf",
        ),
    ]
    for i in range(0, len(LOCAL), 10):
        page(
            "Archive evidence | " + str(i + 1) + "-" + str(min(i + 10, len(LOCAL))),
            "Local sources, retained in your project",
        )
        for ident, label, path in LOCAL[i : i + 10]:
            full = ROOT / path
            assert full.exists(), path
            # Keep Chinese Lok title in Chinese and use CJK for that source label only.
            sty = "cjk" if ident == "L12" else "body"
            add(f"<b>[{ident}]</b> " + html.escape(label), sty)
            add(
                '<link href="'
                + html.escape(full.as_uri(), quote=True)
                + '" color="#008b81">'
                + html.escape(path)
                + "</link>",
                "tiny",
            )
        add(
            "These local captures are the discovery corpus. Article titles and dates are provenance labels, not proof that every accessible statement is true. Reconstructed PDFs, MD summaries, quoted interviews and reposts can share one underlying source.",
            "small",
        )
    page("Methods and the remaining evidence gaps", "Reference files and audit trail")
    refs = [
        ("T1", "AhJu technical rules", "other/AhJu trading course.md"),
        ("T2", "Minervini: trend template and SEPA", "other/Trade Like a Stock Market Wizard.md"),
        ("T3", "Wyckoff phases and tests", "other/Wyckoff-accumulation-phases.md"),
        ("T4", "宇十一：10倍股爆发扫描与计算系统", "宇十一pdf/sent to kindle/10倍股爆发扫描与计算系统.pdf"),
    ]
    for ident, label, path in refs:
        full = ROOT / path
        assert full.exists(), path
        add(f"[{ident}] " + label, "cjk" if ident == "T4" else "body")
        add(
            '<link href="'
            + html.escape(full.as_uri(), quote=True)
            + '" color="#008b81">Open local reference</link>',
            "small",
        )
    market = PROJECT_DIR / "output/runs/market-report/market_report_20261106_211428/market_report.pdf"
    assert market.exists()
    add(
        "[D1] Supplied 101-page market report: 204 reported instruments; generated 6 Nov 2026, 21:14 HKT. Reviewed macro and selected stock panels, plus summary/valuation tables.",
        "body",
    )
    add('<link href="' + market.as_uri() + '" color="#008b81">Open baseline market report</link>', "small")
    add(
        f"[D2] Actual local cache: {PROJECT_DIR.name}/data/market_cache/yahoo/daily/parquet/ and valuation JSON files. 205 daily instrument histories screened; this can differ from the 204 report panels.",
        "body",
    )
    add(
        f"[D3] Yahoo OHLC retrieved through 6 Nov 2026 for 18 instruments; archived under {WORK.relative_to(ROOT)}/fresh/. This report uses those histories consistently for the final shortlist.",
        "body",
    )
    heading("Gaps that could change the ranking")
    add(
        "Full insider-sales and ownership review; complete subsidiary financing covenants; customer-specific contract cancellation rights; independently confirmed market shares; contemporaneous consensus estimate dispersion; and detailed project-level return on capital remain incomplete. These are explicitly part of the next validation step, not facts presumed favorable."
    )
    add(
        "A conflict in the archive: COHR commentary contains differing monthly/quarterly capacity figures across duplicate summaries. Those disputed quantities are not used in the valuation models. Similarly, the Soitec 95% share claim and rumored AAOI follow-on orders are not treated as verified facts. Dates cited only in Reddit for export policy were not promoted into the catalyst calendar.",
        "small",
    )
    add(
        "Technical limitation: referenced external Wyckoff scanner/support files were not available; the main supplied methodology and actual OHLC/volume were used. Pattern labels are conservative analyst interpretations, not automated confirmation.",
        "small",
    )
    add(
        "This report is a falsifiable research watchlist. A hypothesis earns more capital only when company economics and price behavior provide additional evidence; a good story cannot substitute for either.",
        "body",
    )

    class Doc(SimpleDocTemplate):
        def afterFlowable(self, flowable):
            if isinstance(flowable, Paragraph) and flowable.style.name == "title":
                title = flowable.getPlainText()
                key = "p" + str(self.page)
                self.canv.bookmarkPage(key)
                self.canv.addOutlineEntry(title, key, level=0, closed=False)

    def footer(c, doc):
        c.saveState()
        c.setStrokeColor(LINE)
        c.setLineWidth(0.5)
        c.line(44, 38, W - 44, 38)
        c.setFont("A", 7.5)
        c.setFillColor(MUTED)
        c.drawString(44, 25, "INDEPENDENT HYPOTHESES  |  07 NOV 2026  |  PRICES: 06 NOV")
        c.drawRightString(W - 44, 25, str(doc.page))
        if doc.page > 1:
            c.setFont("A", 7)
            c.setFillColor(TEAL)
            c.drawString(
                44, H - 27, "RESEARCH WATCHLIST  /  CONDITIONAL SCENARIOS  /  NOT A CONSENSUS TARGET LIST"
            )
        c.restoreState()

    doc = Doc(
        str(DEST),
        pagesize=A4,
        rightMargin=44,
        leftMargin=44,
        topMargin=47,
        bottomMargin=49,
        title="Non-consensus investment hypotheses | 7 November 2026",
        author="Independent research synthesis",
        pageCompression=1,
    )
    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    print(DEST)
    print("Sections:", len(sections))

    print(publish_recipe(work, DEST, family="investment-research", edition="2026-11-07", title="non-consensus-investment-hypotheses"))


if __name__ == "__main__":
    raise SystemExit(main())
