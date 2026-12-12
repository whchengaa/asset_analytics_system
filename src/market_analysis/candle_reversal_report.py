"""Publish a market, rising-window and sector book from a saved candle screen."""

from collections import Counter
from itertools import groupby
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.sax.saxutils import escape, quoteattr

from .candle_reversal import UNCLASSIFIED
from .level_chart_report import _verified_rows
from .paths import project_output, run_workflow, workflow_job
from .storage import copy_artifact

MARKET_NAMES = {"US": "United States", "HK": "Hong Kong"}
MARGIN = 36
COLUMNS = (36, 104, 296, 383, 448, 511, 576, 636, 755)
HEADERS = ("Ticker", "Company", "Setup", "Base move", "Green", "Rise move", "Close", "5D low / high", "Turnover")


def _price(value):
    n = float(value)
    if n >= 10:
        return f"{n:,.2f}"
    return f"{n:.4f}".rstrip("0").ljust(len(f"{n:.2f}"), "0")


def _percent(value):
    return f"{float(value):+.1%}"


def _turnover(value):
    if not value:
        return "n/a"
    amount = float(value)
    for unit, divisor in (("B", 1e9), ("M", 1e6), ("K", 1e3)):
        if amount >= divisor:
            return f"{amount / divisor:,.1f}{unit}"
    return f"{amount:,.0f}"


def report_candle_reversals(run_dir, destination, *, week=None):
    from matplotlib import get_data_path
    from pypdf import PdfReader
    from reportlab.lib.colors import HexColor
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen.canvas import Canvas
    from reportlab.platypus import Paragraph

    folder = Path(run_dir)
    manifest = json.loads((folder / "run.json").read_text())
    rows = _verified_rows(folder, manifest, "matches.csv")
    markets = manifest["screen"]["markets"]
    groups = manifest["groups"]
    identities = {(r["market"], r["group"], r["symbol"]) for r in rows}
    if len(identities) != len(rows) or len(rows) != manifest["returned"]:
        raise ValueError("Candle matches do not agree with the saved run")
    if any(r["market"] not in markets or r["group"] not in groups
           or r["session"] != manifest["expected_dates"][r["market"]] for r in rows):
        raise ValueError("Unexpected market, group or price date in saved matches")

    destination = project_output(destination)
    if destination.suffix.lower() != ".pdf":
        raise ValueError("The candle report output must be a PDF")
    if destination.exists():
        raise FileExistsError(f"Report already exists: {destination}")
    previews = workflow_job("work", run_workflow(run_dir, "screens"), run_dir.resolve().name)
    previews.mkdir(parents=True, exist_ok=True)
    fonts = Path(get_data_path()) / "fonts/ttf"
    pdfmetrics.registerFont(TTFont("CandleSans", fonts / "DejaVuSans.ttf"))
    pdfmetrics.registerFont(TTFont("CandleBold", fonts / "DejaVuSans-Bold.ttf"))
    width, height = landscape(A4)
    ink, mid, muted = "#142934", "#35505C", "#50656F"
    teal, blue, red = "#03756F", "#0B6290", "#A13F35"
    pale, light, rule = "#EDF5F5", "#F4F7F8", "#DCE5E8"
    regular = ParagraphStyle("body", fontName="CandleSans", fontSize=10.1, leading=15, textColor=HexColor(mid))

    with TemporaryDirectory(dir=previews, prefix="candle-book-") as temporary:
        draft = Path(temporary) / "report.pdf"
        chart = Canvas(str(draft), pagesize=(width, height))
        chart.setTitle("Flat or downtrend followed by rising candles")
        page = 0

        def text(x, y, value, size=10, color=ink, bold=False):
            chart.setFillColor(HexColor(color))
            chart.setFont("CandleBold" if bold else "CandleSans", size)
            chart.drawString(x, y, str(value))

        def divider(y):
            chart.setStrokeColor(HexColor(rule))
            chart.line(MARGIN, y, width - MARGIN, y)

        def heading(kicker, title, subtitle):
            chart.setFillColor(HexColor(teal))
            chart.rect(0, height - 5, width, 5, fill=1, stroke=0)
            text(MARGIN, height - 36, kicker, 10, teal, True)
            text(MARGIN, height - 73, title, 26, ink, True)
            text(MARGIN, height - 97, subtitle, 10, muted)

        def finish(footer):
            nonlocal page
            page += 1
            divider(42)
            text(MARGIN, 25, footer, 8.25, muted)
            text(width - MARGIN - 17, 25, page, 8.25, muted, True)
            chart.showPage()

        def paragraph(value, top, *, width_available=width - 2 * MARGIN):
            line = Paragraph(value, regular)
            _, used = line.wrap(width_available, height)
            line.drawOn(chart, MARGIN, top - used)
            return top - used

        def clip(label, width_available):
            if pdfmetrics.stringWidth(label, "CandleSans", 8.3) <= width_available:
                return label
            while label and pdfmetrics.stringWidth(label + "…", "CandleSans", 8.3) > width_available:
                label = label[:-1]
            return label.rstrip() + "…"

        chart.bookmarkPage("overview")
        chart.addOutlineEntry("Screen overview", "overview")
        dates = sorted(set(manifest["expected_dates"].values()))
        setup_days = manifest["settings"]["setup_sessions"]
        heading("US & HONG KONG STOCKS", "Flat or down, then rising",
                "Cached completed sessions | " + " / ".join(dates))
        unique = len({(r["market"], r["symbol"]) for r in rows})
        text(MARGIN, 445, f"{unique:,} stocks matched", 21, teal, True)
        text(290, 447, f"{len(rows):,} group entries   |   {setup_days} sessions per setup", 13, mid, True)
        divider(426)
        ox = (36, 204, 307, 420, 531, 643, 749)
        for x, label in zip(ox, ("Market", "Universe", "A  |  7 of 10", "B  |  13 of 20", "C  |  20 of 30", "Unique", "Unresolved"),
                            strict=True):
            text(x, 398, label, 9.2, teal, True)
        for index, market in enumerate(markets):
            scope = manifest["scope"][market]
            counts = scope["results"]
            values = (MARKET_NAMES[market], f'{sum(counts.values()):,}',
                      *(f'{scope["matches"].get(g, 0):,} / {scope["evaluated"][g]:,}' for g in groups),
                      f'{scope["unique"]:,}', f'{counts.get("unresolved", 0):,}')
            y = 372 - 25 * index
            for x, value in zip(ox, values, strict=True):
                text(x, y, value, 10.3, ink, x == MARGIN)
        text(MARGIN, 322, "A/B/C cells show matched / evaluated. A ticker can appear in multiple groups.", 9.3, muted)
        divider(306)
        y = 285
        text(MARGIN, y, "Rules", 12, teal, True)
        notes = [
            f"The base is the {setup_days} consecutive sessions immediately before each rising window.",
            "A flat base closes within 5% of its first open and its highest high is at most 10% above its lowest low.",
            "A downtrend has at least half red candles and closes at least 10% below its first open.",
            "Green means close above open. Red means close below open. Equal opens and closes count as neither.",
            "Base and rise moves measure first open to last close. Turnover is median daily close × volume in local currency.",
            "Sector labels use archived company profiles and exchange evidence in the US, and a sector snapshot in Hong Kong.",
        ]
        breakdown = [f"{MARKET_NAMES[m]} {manifest['scope'][m]['unclassified']:,}" for m in markets]
        notes.append("Unclassified matching stocks: " + " / ".join(breakdown) + ".")
        for note in notes:
            material = escape(note)
            sector_url = (manifest.get("sector_snapshot") or {}).get("url")
            if note.startswith("Sector labels") and sector_url:
                material += f' <a href={quoteattr(sector_url)} color="{blue}">Hong Kong sector source</a>'
            y = paragraph(material, y - 14)
        finish("Split-adjusted OHLC | Sector tables are ordered by median turnover within each sector")

        if week:
            chart.bookmarkPage("week")
            chart.addOutlineEntry("Week ahead", "week")
            heading("WEEK AHEAD", week["title"], week["subtitle"])
            y = height - 131
            for section in week["sections"]:
                text(MARGIN, y, section["title"], 12, teal, True)
                material = escape(section["text"])
                references = " · ".join(
                    f'<a href={quoteattr(url)} color="{blue}">{escape(label)}</a>'
                    for label, url in section.get("sources", ())
                )
                if references:
                    material += " " + references
                y = paragraph(material, y - 8) - 21
            lookup = {(r["market"], r["group"], r["symbol"]): r for r in rows}
            watch = [lookup[tuple(key)] for key in week.get("watch", ())]
            if watch:
                text(MARGIN, y, "Five-session reference levels", 12, teal, True)
                y -= 20
                for x, label in zip((36, 166, 266, 383, 489, 589, 700),
                                    ("Ticker", "Group", "Green", "Rise move", "Close", "5D low", "5D high"), strict=True):
                    text(x, y, label, 8.5, muted, True)
                divider(y - 5)
                for r in watch:
                    y -= 19
                    for x, value in zip((36, 166, 266, 383, 489, 589, 700),
                                        (r["symbol"], r["group"], f'{r["green_days"]}/{r["rise_sessions"]}',
                                         _percent(r["rise_change"]), f'{_price(r["close"])} {r["currency"]}',
                                         _price(r["five_day_low"]), _price(r["five_day_high"])), strict=True):
                        text(x, y, value, 9)
            if y < 56:
                raise ValueError("Weekly commentary exceeds the report page")
            finish("Price levels are observed highs and lows from the five completed sessions through the screen date")

        for market in markets:
            market_rows = [r for r in rows if r["market"] == market]
            for group, (period, threshold) in groups.items():
                selected = [r for r in market_rows if r["group"] == group]
                selected.sort(key=lambda r: (r["sector"] == UNCLASSIFIED, r["sector"], -float(r["median_turnover"] or 0),
                                              r["symbol"]))
                nonpositive = sum(float(r["rise_change"]) <= 0 for r in selected)
                counts = Counter(r["setup"] for r in selected)
                label = f"{MARKET_NAMES[market]} / {group}"
                date = manifest["expected_dates"][market]
                subtitle = (f"{threshold}+ green candles in {period} sessions   |   {len(selected)} matches   |   "
                            f'{counts["Flat"]} flat bases   /   {counts["Downtrend"]} downtrends   |   '
                            f"{nonpositive} with nonpositive rise move")
                section = f"{market}-{group}"
                footer = f"{date}   |   Close, 5D range and turnover in quote currency"
                chart.bookmarkPage(section)
                chart.addOutlineEntry(label, section)

                def table_page(continued=False):
                    heading(f"{MARKET_NAMES[market].upper()} STOCKS", f"Group {group}" + (" / continued" if continued else ""),
                            subtitle)
                    for x, column in zip(COLUMNS, HEADERS, strict=True):
                        text(x, 466, column, 8.4, teal, True)
                    divider(457)
                    return 444

                y = table_page()
                if not selected:
                    text(MARGIN, y - 20, "No stocks matched this group.", 11, muted)
                for sector, sector_rows in groupby(selected, key=lambda r: r["sector"]):
                    members = list(sector_rows)
                    for i, match in enumerate(members):
                        continuation = y < (86 if i == 0 else 63)
                        if continuation:
                            finish(footer)
                            y = table_page(continued=True)
                        if i == 0 or continuation:
                            chart.setFillColor(HexColor(pale))
                            chart.rect(MARGIN - 5, y - 6, width - 2 * MARGIN + 10, 18, stroke=0, fill=1)
                            suffix = " / continued" if i else ""
                            text(MARGIN, y, f"{sector}  ·  {len(members)}{suffix}", 9.3, teal, True)
                            y -= 19
                        if i % 2 == 1:
                            chart.setFillColor(HexColor(light))
                            chart.rect(MARGIN - 5, y - 4, width - 2 * MARGIN + 10, 15, stroke=0, fill=1)
                        values = (
                            match["symbol"], clip(match["name"], 185), match["setup"], _percent(match["base_change"]),
                            f'{match["green_days"]}/{period}', _percent(match["rise_change"]), _price(match["close"]),
                            f'{_price(match["five_day_low"])} / {_price(match["five_day_high"])}', _turnover(match["median_turnover"]),
                        )
                        for idx, (x, value) in enumerate(zip(COLUMNS, values, strict=True)):
                            color = red if idx == 5 and float(match["rise_change"]) < 0 else ink
                            text(x, y, value, 8.3, color, idx == 0)
                        y -= 15
                    y -= 6
                finish(footer)
        chart.save()
        if len(PdfReader(draft).pages) != page:
            raise ValueError("Generated report has missing pages")
        destination.parent.mkdir(parents=True, exist_ok=True)
        copy_artifact(draft, destination)
    return {"pdf": str(destination), "pages": page, "entries": len(rows)}
