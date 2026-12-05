"""Render a frozen long-pattern run and any dated issuer review as a PDF."""

import json
from io import BytesIO
from math import floor
from pathlib import Path
from xml.sax.saxutils import escape

import pandas as pd
from reportlab.graphics.shapes import Drawing, Line, PolyLine, String
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Image, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from ..calendars import utc_timestamp
from ..paths import OUTPUT_DIR

INK = "#142E35"
TEAL = "#006B62"
RUST = "#9B4933"
RULE = "#CCDBD9"
WIDTH = 520
LABEL = {
    "range_break": "20-day range breakout",
    "ma_reclaim": "Moving-average reclaim",
    "failed_break": "Failed 20-day breakdown",
    "gap_hold": "Gap up and hold",
    "vcp": "Volatility contraction (VCP)",
    "cup_handle": "Cup with handle",
}
SEC_STOP = "https://www.investor.gov/introduction-investing/general-resources/news-alerts/alerts-bulletins/investor-bulletins-15"


def paragraph(value, size=11, *, font="LongSans", color=INK, leading=None, after=7):
    style = ParagraphStyle(
        "body",
        fontName=font,
        fontSize=size,
        leading=leading or size * 1.36,
        alignment=TA_LEFT,
        textColor=colors.HexColor(color),
        spaceAfter=after,
    )
    return Paragraph(value, style)


def heading(title):
    return paragraph(title, 18, font="LongSerif", after=6)


def section(kicker, title):
    return [
        paragraph(kicker.upper(), 9, font="LongSansBold", color=TEAL, after=5),
        paragraph(title, 29, font="LongSerif", leading=32, after=13),
    ]


def table(headers, rows, widths):
    cells = [
        [paragraph(escape(str(s)), 8.6, font="LongSansBold", color="#ffffff", after=0) for s in headers]
    ]
    cells.extend([[paragraph(escape(str(s)), 9.5, after=0) for s in row] for row in rows])
    grid = Table(cells, colWidths=widths, hAlign="LEFT", repeatRows=1)
    grid.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor(INK)),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#EEF4F3")]),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    return grid


def pct(n):
    return f"{n:+.2%}" if pd.notna(n) else "n/a"


def growth_chart(folder):
    frames = [pd.read_csv(folder / f"{key}_portfolio.csv") for key in ("pilot", "replication")]
    d = Drawing(WIDTH, 128)
    bottom = min(f.equity.min() for f in frames) * 0.995
    top = max(f.equity.max() for f in frames) * 1.005
    lo, hi = 49, WIDTH - 9

    def y(v):
        return 20 + 85 * (v - bottom) / (top - bottom)

    for val in [95000, 100000, 105000]:
        if bottom < val < top:
            d.add(Line(lo, y(val), hi, y(val), strokeColor=colors.HexColor(RULE), strokeWidth=0.5))
            d.add(String(0, y(val) - 3, f"${val / 1000:.0f}k", fontName="LongSans", fontSize=8))
    for f, color in zip(frames, [TEAL, RUST]):
        coords = [n for i, v in enumerate(f.equity) for n in (lo + i * (hi - lo) / max(1, len(f) - 1), y(v))]
        d.add(PolyLine(coords, strokeWidth=1.35, strokeColor=colors.HexColor(color)))
    for x, txt in [(lo, str(frames[0].session.iat[0])), (hi - 57, str(frames[0].session.iat[-1]))]:
        d.add(String(x, 4, txt, fontName="LongSans", fontSize=8))
    d.add(
        String(
            50,
            115,
            "Original 512 tickers",
            fontName="LongSansBold",
            fontSize=9,
            fillColor=colors.HexColor(TEAL),
        )
    )
    d.add(
        String(
            200,
            115,
            "Replication tickers",
            fontName="LongSansBold",
            fontSize=9,
            fillColor=colors.HexColor(RUST),
        )
    )
    return d


def formation_chart(row, session):
    from ..charts import _use_batch_backend, plotting
    from ..config import ReportConfig
    from ..discovery.long_patterns import frozen_stock
    from ..instruments import Instrument
    from ..pattern_chart_report import _pattern_chart

    _use_batch_backend()
    params = row.to_dict()
    params.update(setup=row.kind, has_handle=str(row.kind == "cup_handle"), state=row.stage.title())
    bars = frozen_stock(row.symbol, row.source_sha256).loc[:session]
    item = Instrument(row.symbol, row["name"], "US", "USD")
    fig = _pattern_chart(params, bars, item, ReportConfig(price_basis="provider_close", show_bollinger=False))
    image = BytesIO()
    try:
        fig.savefig(image, format="png", dpi=150, facecolor=fig.get_facecolor())
        ratio = fig.get_figheight() / fig.get_figwidth()
    finally:
        plotting().close(fig)
    image.seek(0)
    w = min(WIDTH, 304 / ratio)
    return Image(image, width=w, height=w * ratio)


def source_links(items):
    return " &nbsp; | &nbsp; ".join(
        f'<a href="{escape(url)}" color="{TEAL}"><u>{escape(name)}</u></a>' for name, url in items
    )


def render_brief(folder, destination):
    from matplotlib import get_data_path

    system_fonts = Path("/System/Library/Fonts/Supplemental")
    bundled = Path(get_data_path()) / "fonts/ttf"
    for name, native, fallback in (
        ("LongSans", "Arial.ttf", "DejaVuSans.ttf"),
        ("LongSansBold", "Arial Bold.ttf", "DejaVuSans-Bold.ttf"),
        ("LongSerif", "Georgia Bold.ttf", "DejaVuSerif-Bold.ttf"),
        ("LongMono", "Courier New.ttf", "DejaVuSansMono.ttf"),
    ):
        path = system_fonts / native
        pdfmetrics.registerFont(TTFont(name, str(path if path.is_file() else bundled / fallback)))
    pdfmetrics.registerFontFamily("LongSans", normal="LongSans", bold="LongSansBold")
    folder = Path(folder)

    def read(name):
        return json.loads((folder / name).read_bytes())

    run, rep, decision, peer_info = map(
        read, ["run.json", "replication.json", "decision.json", "peer_coverage.json"]
    )
    session = run["session"]
    date_label = pd.Timestamp(session).strftime("%d %b %Y")
    pilot = pd.read_csv(folder / "evidence.csv")
    rep_file = folder / "replication_evidence.csv"
    tested = pd.read_csv(rep_file) if rep_file.is_file() else pilot.iloc[:0]
    watch = pd.read_csv(folder / "action_watchlist.csv", keep_default_na=False)
    forms = pd.read_csv(folder / "formations.csv", keep_default_na=False)
    pairs = pd.read_csv(folder / "earnings_peers.csv", keep_default_na=False)
    active = watch[watch.action.str.startswith("alert on")]
    sel = run["selection"]
    name = LABEL.get(sel.get("family"), "No eligible setup")
    filtered = sel.get("filter") == "market_and_rs"

    def selected(df):
        return df[(df.family == sel.get("family")) & (df["filter"] == sel.get("filter"))]

    from ..paths import find_run
    review_file = find_run("long-patterns", "reviews", OUTPUT_DIR.parent) / (session + ".json")
    review = json.loads(review_file.read_bytes()) if review_file.is_file() else None
    if review and (
        utc_timestamp(review["as_of"]) > utc_timestamp(run["as_of"])
        or not set(review["leaders"]) <= set(pairs.loc[pairs.peer == review["peer"], "leader"])
    ):
        review = None
    story = section("US stocks  /  close of " + date_label, "Which long setups survive a second test?")
    decision_title = (
        "Keep this strategy in paper trading."
        if decision["historical_gate_passed"]
        else "No new funded long from this screen."
    )
    story += [
        heading(decision_title),
        paragraph(
            f"The development period selected <b>{name.lower()}</b>"
            + (" with a market and relative-strength filter" if filtered else "")
            + f". The latest close produced <b>{decision['selected_matches']} matching signals</b>. SPY closed at "
            f"${rep['market_close']:.2f} against its 200-session average of ${rep['market_sma200']:.2f}."
        ),
        heading("How the selected rule performed"),
    ]
    rows = []
    for d, label in [(selected(pilot), "Original universe"), (selected(tested), "Other tickers")]:
        for row in d.itertuples():
            label_time = {"development": "2017-21", "validation": "2022-23", "holdout": "2024 onward"}[
                row.period
            ]
            rows.append(
                [label, label_time, f"{row.trades:,}", pct(row.net), f"{100 * row.advantage:+.2f} pp"]
            )
    story += [
        table(
            ["Universe", "Signal period", "Trades", "Mean net", "Vs. control"], rows, [135, 116, 63, 92, 114]
        ),
        Spacer(1, 9),
        paragraph(
            "Each result includes modeled trading costs. The last two rows use the same dates and different stocks. The control buys another liquid stock on the same date with the same percentage risk and exit rules.",
            10,
        ),
        heading("Actions at the next US session"),
    ]
    if len(active):
        nearest = active.iloc[0]
        story.append(
            paragraph(
                f"<b>{nearest.symbol} price alert.</b> Watch the ${nearest.trigger:.2f} pivot. A qualifying breakout needs a completed close above the pivot on at least 1.40 times average volume. The working stop is ${nearest.stop:.2f}. Page 3 shows the fill and sizing rules."
            )
        )
    if review:
        story.append(
            paragraph(
                f"<b>{review['peer']} earnings watch.</b> {escape(review['title'])}. Record the peer signal now. Keep new exposure from this read-through at zero ahead of the release. The issuer evidence and decision conditions appear on page 4."
            )
        )
    story += [
        heading("What qualified for research"),
        paragraph(
            f"The named-pattern screen covered {run['stocks']:,} US stock listings. {run['screen_results'].get('passed', 0)} matched and "
            f"{run['screen_results'].get('unresolved', 0)} had unresolved inputs. The earnings comparison produced {len(pairs)} leader/peer pairs across "
            f"{pairs.peer.nunique()} upcoming reporters. Similarity places a stock on a watchlist. A trading decision also needs positive net expectancy, sufficient observations and an executable price."
        ),
        PageBreak(),
    ]
    story += section("Historical evidence", "Six different paths into a long trade")
    story.append(
        paragraph(
            f"The table uses the {rep['priced']:,} price histories outside the selection cohort, from January 2024 through {date_label}. These are the versions without the optional market filter. Advantage is the mean return difference against the same-day stock control."
        )
    )
    rows = []
    for row in tested[tested["filter"] == "all"].itertuples():
        interval = f"{100 * row.lower:+.2f} to {100 * row.upper:+.2f}" if pd.notna(row.lower) else "n/a"
        rows.append(
            [
                LABEL[row.family],
                f"{row.trades:,}",
                f"{row.win:.0%}" if pd.notna(row.win) else "n/a",
                pct(row.net),
                pct(row.stress_net),
                interval,
            ]
        )
    story += [
        table(
            ["Setup", "Fills", "Wins", "Net / fill", "Double costs", "95% advantage (pp)"],
            rows,
            [150, 50, 46, 70, 83, 121],
        ),
        Spacer(1, 8),
        paragraph(
            "Intervals use 3,000 calendar-quarter resamples and require at least six quarters. Controls match signal date, liquidity eligibility and stop width. Sector and volatility may differ. The cup row counts fills under this exact entry and risk policy.",
            9.7,
        ),
        heading("What capital limits did to the selected rule"),
    ]
    if (folder / "replication_portfolio.csv").exists():
        story.append(growth_chart(folder))
        for key, tag in [("pilot", "Original universe"), ("replication", "Other tickers")]:
            v = pd.read_csv(folder / (key + "_portfolio.csv"))
            story.append(
                paragraph(
                    f"<b>{tag}.</b> A $100,000 account finished at ${v.equity.iat[-1]:,.0f} "
                    f"({pct(v.equity.iat[-1] / 100000 - 1)}). Maximum peak-to-trough loss was "
                    f"{abs((v.equity / v.equity.cummax() - 1).min()):.2%} across {int(v.entries.sum())} entries.",
                    10,
                )
            )
    story += [
        paragraph(
            "Both books used up to three positions, 0.25% planned equity risk per entry, a 10% position cap and zero cash yield. The most liquid signals received priority. Idle cash and overlapping opportunities make portfolio returns differ from average event returns.",
            10,
        ),
        PageBreak(),
    ]
    story += section("Technical watchlist", "Levels for the next decision")
    candidates = []
    for row in watch[watch.stage.isin(["setup", "breakout"])].head(10).itertuples():
        short = row.action
        if short.startswith("alert on"):
            short = "Waiting for price and volume"
        elif "weak-volume" in short:
            short = "Weak breakout volume"
        elif "structural stop" in short:
            short = "Risk exceeds 8% at pivot"
        candidates.append(
            [
                row.symbol,
                LABEL[row.family],
                f"{row.close:.2f}",
                f"{row.trigger:.2f}",
                f"{row.stop:.2f}",
                short,
            ]
        )
    story.append(
        table(
            ["Stock", "Pattern", "Close $", "Pivot $", "Stop* $", "Action"],
            candidates,
            [49, 135, 60, 61, 62, 153],
        )
    )
    story.append(
        paragraph(
            "*Working stop is the handle or contraction low less one-quarter of 14-session average true range (ATR). Refresh the stop and check the next earnings date on confirmation. Retire an untriggered alert at a floor breach or after five sessions.",
            9.4,
        )
    )
    if len(active):
        row = forms[forms.symbol == active.iloc[0].symbol].iloc[0]
        story.append(formation_chart(row, session))
        atr = float(row.atr)
        pivot = float(row.pivot)
        stop = round(float(row.floor) - 0.25 * atr, 2)
        entry = round(pivot + 0.15 * atr, 2)
        target = round(entry + 2 * (entry - stop), 2)
        per = entry - stop + 0.00125 * (entry + stop)
        shares = floor(min(250 / per, 10000 / entry))
        story.append(
            paragraph(
                f"<b>{row.symbol} paper illustration.</b> Suppose a qualifying close and the following opening fill are both ${entry:.2f}. With the current ${stop:.2f} stop, the 2R target is ${target:.2f}. A $100,000 account allows {shares} whole shares and about ${shares * per:.0f} planned loss including modeled costs. A gap can increase the loss."
            )
        )
    story.append(PageBreak())
    story += section(
        "Fundamental and event signals", escape(review["title"]) if review else "Earnings read-through watch"
    )
    story.append(
        paragraph(
            f"The US earnings archive covered {peer_info['calendar_symbols']:,} tickers. Within the last five completed sessions the scanner found {peer_info['liquid_leaders']} liquid leaders that beat EPS and outperformed SPY by at least three points. It checked {peer_info['upcoming_symbols']} upcoming reporters in the next ten sessions."
        )
    )
    if review:
        for line in review["paragraphs"]:
            story.append(paragraph(escape(line)))
        story.append(paragraph(source_links(review["sources"]), 9.5))
    else:
        story.append(
            table(
                ["Reporter", "Peer", "Reaction", "Upcoming report", "Leader vs. SPY"],
                [
                    [r.leader, r.peer, r.reaction, r.peer_earnings_et, f"{r.leader_excess * 100:+.2f} pp"]
                    for r in pairs.head(7).itertuples()
                ],
                [90, 82, 110, 130, 108],
            )
        )
    if peer_info.get("economic_groups"):
        groups = "; ".join(g["name"] + " (" + ", ".join(sorted(g["members"])) + ")" for g in peer_info["economic_groups"])
        story.append(paragraph("The scanner also checks dated economic peer groups across industries. This run included "
                               + escape(groups) + ".", 10))
    story += [
        heading("What would establish a peer effect?"),
        paragraph(
            "Specify the economic link before the first company reports. For neoclouds, common GPU rental demand or contract pricing could carry across. A financing deal, customer migration or a capacity award to one supplier could benefit just that company or harm its rival. Archive the link, the estimate vintage and the known release times."
        ),
        paragraph(
            "Measure two payoffs separately. For a pre-release trade, enter only after the leader's news is tradable and exit before the peer reports. For post-release drift, use the peer's own surprise and reaction. Compare each against similar reporters without a positive leader shock. Group observations by sector and earnings cycle to avoid counting one shock several times."
        ),
        paragraph(
            "The US calendar snapshots used here begin in November 2026. Earlier earnings dates inside those snapshots cannot reconstruct the consensus or scheduled release known on each historical day. Today's pairs are prospective observations.",
            10,
        ),
        PageBreak(),
    ]
    story += section("Research and execution", "How to run the next search")
    rules = [
        (
            "Find a repeatable setup.",
            "Test the prior 20-session high on heavy volume, a 20-day moving-average reclaim in a rising trend, a failed 20-session low with a close in the top quarter, and a gap of at least 4% that holds its open on heavy volume. Add the repo's exact VCP and cup rules. Heavy volume is 1.40 times the preceding 50-session mean.",
        ),
        (
            "Select on earlier data.",
            "Test each family alone and with SPY above its 200-day average plus the stock outperforming SPY over 63 sessions. Rank development rules by matched net advantage with at least 60 pairs across eight quarters. Hold the choice fixed for later years and other tickers. Preserve the reference run for future checks.",
        ),
        (
            "Price the trade before entry.",
            "Require median daily dollar volume of at least $10M over 20 sessions. Use the next opening price only if it holds the trigger, stays within 0.25 ATR of the signal close on the upside, and leaves 1%-8% risk to the stop. The four non-base setups use the five-session low less 0.25 ATR. In a paper trial, record the first executable quote and any difference from the official open.",
        ),
        (
            "Size from the loss.",
            "For a paper fill, divide 0.25% of equity by entry less stop plus estimated round-trip costs per share. Round down and cap principal at 10%. Cap aggregate planned risk at 0.75%. For correlated names, treat the group as one risk allocation. A stop-market order can fill below its trigger. "
            + source_links([("SEC stop-order guidance", SEC_STOP)]),
        ),
        (
            "Measure the exit consistently.",
            "Use a 2R price objective or exit at the tenth session close. The event study charges 12.5 basis points per side, credits eligible dividends, fills overnight gaps at the open and assumes the stop hits first if both levels trade in one bar. Historical earnings exposure is included. For fresh short-term alerts, avoid scheduled reports inside the holding window.",
        ),
        (
            "Expand the search deliberately.",
            "Next research families include estimate revisions plus price strength, supplier-order surprises and quiet retests after sector leadership. Use dated filings and the repo's qualitative evidence ledger to define exposures. Learn short feature sequences on training data, log every variant, correct for multiple tests, then freeze the rule for paper trading. Today's listing universe omits past delistings and some histories have gaps.",
        ),
    ]
    for title, body in rules:
        story.append(paragraph("<b>" + title + "</b> " + body, 10.3, after=8))
    story += [
        heading("Repeat with the same rule"),
        paragraph(
            "From asset_analytics_system, refresh cached prices, run the US base-pattern screen, then run the discovery command with the saved research directory. The command writes the decision, current watchlists, matched-event ledgers and cash portfolio histories.",
            9.6,
        ),
        paragraph(
            "market-analysis screen run --name us_base_patterns --profile us_hk<br/>market-analysis discovery long-patterns --reference-run RUN_DIR",
            9.0,
            font="LongMono",
            color=TEAL,
        ),
    ]

    def frame(c, doc):
        c.setTitle("Long-side pattern discovery and trade decisions")
        c.setFillColor(colors.HexColor(TEAL))
        c.rect(0, 780, 612, 12, stroke=0, fill=1)
        c.setFont("LongSansBold", 8)
        c.drawString(46, 756, "MARKET RESEARCH   /   US EQUITIES")
        c.setFont("LongSans", 8)
        c.drawRightString(
            566, 756, "DATA FREEZE   " + pd.Timestamp(run["as_of"]).strftime("%d %b %Y  %H:%M UTC").upper()
        )
        c.setStrokeColor(colors.HexColor(RULE))
        c.line(46, 40, 566, 40)
        c.setFillColor(colors.HexColor(INK))
        c.drawString(46, 26, "LONG-SIDE PATTERN DISCOVERY   /   " + date_label.upper())
        c.drawRightString(566, 26, str(doc.page))

    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    SimpleDocTemplate(
        str(destination), pagesize=(612, 792), leftMargin=40, rightMargin=40, topMargin=50, bottomMargin=46
    ).build(story, onFirstPage=frame, onLaterPages=frame)


def publish_brief(folder):
    from tempfile import TemporaryDirectory
    from ..assets import sha256
    from ..publications import publish_file

    folder = Path(folder)
    manifest = json.loads((folder / "checksums.json").read_bytes())
    for name, signature in manifest.items():
        if Path(name).name != name or sha256(folder / name) != signature:
            raise ValueError(f"Long-pattern input checksum failed for {name}")
    run = json.loads((folder / "run.json").read_bytes())
    with TemporaryDirectory() as tmp:
        draft = Path(tmp) / "brief.pdf"
        render_brief(folder, draft)
        return publish_file(draft, family="investment-research", title="us-long-patterns",
                            edition=run["session"], run_id=folder.name, revise=True, root=OUTPUT_DIR.parent)
