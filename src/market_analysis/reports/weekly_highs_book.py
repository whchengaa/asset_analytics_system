"""Render the saved regional weekly-high screen as sector-ranked chart books."""

from argparse import ArgumentParser
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from io import BytesIO
from pathlib import Path
import re
import unicodedata

from matplotlib import get_data_path
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.ticker import FuncFormatter, MaxNLocator
import numpy as np
import pandas as pd
from pypdf import PdfReader, PdfWriter
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A3, landscape
from reportlab.pdfbase.pdfmetrics import registerFont, stringWidth
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

from ..assets import sha256
from ..cache import CacheStore
from ..calendars import utc_timestamp
from ..charts import BACKGROUND, GRID, INK, MUTED, format_price, plot_stock, plotting
from ..config import ReportConfig
from ..discovery.inputs import read_json
from ..discovery.inputs import latest_profile
from ..discovery.settings import load_settings
from ..engine import MarketReport
from ..market_caps import _fx_quote
from ..martin_luk_regional import REGIONS
from ..martin_luk_regional_metadata import VENUE_CURRENCY, enrich
from ..paths import OUTPUT_DIR, project_output
from ..prices import repair_split_prices
from ..screen_history import frozen_instrument, sector_order
from ..storage import atomic_csv
from ..utils import atomic_json
from .weekly_highs_industry import SHORT_INDUSTRIES, add_chart_industries, clean_label
from .weekly_highs_rs import RS_TITLE, prepare_rs_ratings
from .weekly_highs_screen import GROUPS, WINDOWS, WeeklyHighClock

SIZE = landscape(A3)
WIDTH, HEIGHT = SIZE
MARGIN = 30
PAPER = "#101113"
ACCENT = "#82dacf"
CAPACITY = 4
KIND = {"stock": "Stocks", "etf": "ETFs"}
GROUP_LABELS = {GROUPS[0]: "ALL-TIME HIGH", GROUPS[1]: "52-WEEK HIGH ONLY"}
SANS, BOLD = "WeeklyHighSans", "WeeklyHighBold"
ETF_EXPOSURE_HINTS = {
    "Currency": r"\b(?:US Dollar|U\.S\. Dollar|USD Futures|USD Inverse|UltraShort Euro)\b",
    "Fixed Income and Cash": r"\b(?:KTB|Short Term Note|AAA CLO|BBB-B CLO|[1-9]-[1-9] Month Box)\b",
    "Technology": r"\b(?:Cyber Security|PANW)\b",
    "Health Care": r"\b(?:Life Sciences|Health Innovation)\b",
    "Defined-Outcome Equity": r"\b(?:Buffer ETF|Defined Protec)\b|Defined Protection|Moderate Buffer",
    "Water": r"\b(?:Water Resources|Water ETF)\b",
    "Consumer Discretionary": r"\b(?:Leisure and Entertainment|Live and Sports)\b",
    "Broad and Multi-Sector Equity": r"\b(?:US SMID Cap Equity|U\.S\. Large Cap|Active Mid Cap|Quality GARP)\b",
}
INDUSTRY_SECTORS = {"Package Goods/Cosmetics": "Consumer Staples", "Broadcasting": "Communication Services",
                    "Paints/Coatings": "Materials", "Diversified Commercial Services": "Industrials",
                    "Office Equipment/Supplies/Services": "Industrials"}


def pdf_text(doc, x, y, text, points, color=INK, *, bold=False, right=False):
    font = BOLD if bold else SANS
    doc.setFont(font, points)
    doc.setFillColor(HexColor(color))
    (doc.drawRightString if right else doc.drawString)(x, y, text)


def base(doc, number, label):
    doc.setFillColor(HexColor(PAPER))
    doc.rect(0, 0, *SIZE, fill=1, stroke=0)
    doc.setFillColor(HexColor(ACCENT))
    doc.rect(0, HEIGHT - 5, WIDTH, 5, fill=1, stroke=0)
    doc.setStrokeColor(HexColor(GRID))
    doc.line(MARGIN, 37, WIDTH - MARGIN, 37)
    pdf_text(doc, MARGIN, 19, label, 9, MUTED)
    pdf_text(doc, WIDTH - MARGIN, 19, str(number), 9, MUTED, right=True)


def cover(doc, label, dated, order, coverage, quality, fx, *, rs_rating=False):
    base(doc, 1, label)
    pdf_text(doc, MARGIN, HEIGHT - 55, label.upper(), 15, ACCENT, bold=True)
    pdf_text(doc, MARGIN, HEIGHT - 111, "Weekly highs with rising moving averages", 44, bold=True)
    pdf_text(doc, MARGIN, HEIGHT - 150, dated, 18, MUTED)
    left, right = MARGIN, WIDTH * .52
    for x in (left, right):
        doc.setStrokeColor(HexColor(GRID))
        doc.line(x, HEIGHT - 183, x + WIDTH * .44, HEIGHT - 183)
    num = sum(r["count"] for r in order)
    ath = sum(r["ath"] for r in order)
    pdf_text(doc, left, HEIGHT - 215, f"{num:,} {'match' if num == 1 else 'matches'}", 25, bold=True)
    pdf_text(doc, left, HEIGHT - 247, f"{ath:,} all-time highs     /     {num-ath:,} 52-week highs only", 14, ACCENT)
    indicator = RS_TITLE if rs_rating else "RSI(14)"
    rules = [
        "A traded intraday high this week reached the trailing 52-week high.",
        "Week means Monday through the last completed session of the same week.",
        "The final close must be above the 50-day, 150-day and 200-day SMAs in that order.",
        "Each of those SMAs must be above its level five trading sessions earlier.",
        "All-time highs refer to the maximum available in the split-adjusted cache.",
        "Ties at the prior record qualify. The two high groups are disjoint.",
        f"Charts show daily candles, Bollinger Bands, volume with its 50-day average, and {indicator}.",
        "The dot marks the qualifying high. Each card lists the three SMA changes.",
        "A late-starting 200-day SMA is marked where the required closing prices become available.",
    ]
    stock = label.endswith(KIND["stock"])
    caps = ("Stocks rank by cached market cap in USD. Unknown sizes appear last." if stock else
            "ETFs rank by cached market cap, or by labeled AUM / total assets when cap is unavailable.")
    details = [
        f"{coverage['candidates']:,} stock or ETF listings checked in this report's universe.",
        f"{coverage['no_target']:,} lacked a usable final close. {coverage['incomplete']:,} lacked required history.",
        f"{coverage['other']:,} had another data or listing-identity issue.",
        f"{quality['missing_size']} missing size snapshots and {quality['unclassified']} unclassified listings.",
        f"{quality['unverified_max']} all-time-high matches lack a recorded maximum-history fetch.",
        caps,
        "Sizes are the latest available archived snapshots and may predate this screen.",
    ]
    if not stock:
        details.append("ETF sectors describe the exposure in the archived fund name, benchmark or category.")
    if "industry_shown" in quality:
        detail = "Industry" if stock else "Fund exposure"
        details.append(f"Chart headings show {detail.lower()} where it adds detail to the sector.")
    if fx:
        details.append("Cached FX dates used for USD comparisons: " + fx + ".")
    if rs_rating:
        details.extend([
            "RS Rating runs from 1 to 99 and uses Fred6724's method with market-specific cutoffs.",
            "It compares weighted 3-, 6-, 9- and 12-month performance with the market benchmark.",
        ])
    for i, line in enumerate(rules):
        pdf_text(doc, left, HEIGHT - 282 - i * 22, line, 11, MUTED)
    pdf_text(doc, left, HEIGHT - 484, "Cache coverage and ranking", 18, bold=True)
    for i, line in enumerate(details):
        pdf_text(doc, left, HEIGHT - 514 - i * 22, line, 11, MUTED)

    right_edge = WIDTH - MARGIN
    pdf_text(doc, right, HEIGHT - 215, "Sector index", 25, bold=True)
    for x, text in [(right, "SECTOR / EXPOSURE"), (right_edge - 154, "ALL-TIME"), (right_edge - 65, "52-WEEK"), (right_edge, "PAGE")]:
        pdf_text(doc, x, HEIGHT - 254, text, 9, ACCENT, bold=True, right=x != right)
    stride = min(26, 505 / max(len(order), 1))
    for i, row in enumerate(order):
        y = HEIGHT - 280 - i * stride
        pdf_text(doc, right, y, row["sector"], 11)
        pdf_text(doc, right_edge - 154, y, str(row["ath"]), 11, MUTED, right=True)
        pdf_text(doc, right_edge - 65, y, str(row["count"] - row["ath"]), 11, MUTED, right=True)
        pdf_text(doc, right_edge, y, str(row["page"]), 11, ACCENT, right=True)
        doc.setStrokeColor(HexColor(GRID))
        doc.setLineWidth(.5)
        doc.line(right, y - 5, right_edge, y - 5)
    doc.showPage()


def divider(doc, label, entry):
    base(doc, entry["page"], label)
    pdf_text(doc, MARGIN + 34, HEIGHT * .62, "SECTOR / EXPOSURE", 14, ACCENT, bold=True)
    title = entry["sector"]
    points = min(56, 56 * (WIDTH - 2 * (MARGIN + 34)) / stringWidth(title, BOLD, 56))
    pdf_text(doc, MARGIN + 34, HEIGHT * .49, title, points, bold=True)
    pdf_text(doc, MARGIN + 34, HEIGHT * .41,
             f"{entry['count']:,} {'chart' if entry['count'] == 1 else 'charts'}   /   {entry['ath']:,} all-time highs   /   "
             f"{entry['count'] - entry['ath']:,} 52-week highs only", 19, MUTED)
    doc.showPage()


def size_label(row):
    amount = row["market_cap"]
    if not pd.notna(amount):
        return ("MCap / AUM" if row["asset_type"] == "etf" else "MCap") + " N/A"
    for scale, suffix in [(1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "K"), (1, "")]:
        if amount >= scale or scale == 1:
            return f"{row['size_label']} US${amount / scale:,.2f}{suffix}"


def job_init(config, history_start=None, rs_ratings=None):
    global cache, book_config, clock, book_rs
    book_config = config
    book_rs = rs_ratings
    cache = CacheStore(config)
    warmup_start = config.history_start(utc_timestamp(config.as_of))
    history_start = min(pd.Timestamp(history_start), warmup_start) if history_start else warmup_start
    clock = WeeklyHighClock(config.as_of, history_start, config.close_delay_minutes)
    plotting()


def tick(value, _):
    if abs(value) >= 10000:
        return f"{value / 1000:g}k"
    return format_price(value)


def _label_key(label):
    return re.sub(r"[^\w]", "", unicodedata.normalize("NFKC", label).casefold())


def industry_label(row):
    industry = clean_label(row.get("industry_or_exposure"))
    sector = clean_label(row.get("sector")) or ""
    if not industry or _label_key(industry) == _label_key(SHORT_INDUSTRIES.get(sector, sector)):
        return ""
    detail = "Industry" if row["asset_type"] == "stock" else "Exposure"
    return f"{detail}: {industry}"


def plot_panel(fig, panel, report, row):
    symbol = row["symbol"]
    bars = report.bars(symbol, "daily")
    actual = [bars["Close"].iloc[-1], *[bars[f"SMA_{w}"].iloc[-1] for w in WINDOWS]]
    values = [row["close"], *[row[f"sma_{w}"] for w in WINDOWS]]
    legs = [bars[f"SMA_{w}"].iloc[-1] / bars[f"SMA_{w}"].iloc[-6] - 1 for w in WINDOWS]
    motion = [row[f"sma_{w}_change_5"] for w in WINDOWS]
    end = pd.Timestamp(row["session"])
    high_at = pd.Timestamp(row["high_date"])
    if (bars.index[-1] != end or not np.allclose(actual, values)
            or not np.allclose(legs, motion) or not np.isclose(bars.at[high_at, "High"], row["high"])):
        raise ValueError(f"Screen and chart values differ for {symbol}")

    cap = size_label(row)
    lower_panel = book_rs[symbol] if book_rs is not None else None
    plot_stock(report, symbol, "daily", figure=panel, title_suffix=cap, lower_panel=lower_panel)
    title = panel.texts[0]
    title.set_parse_math(False)
    title.set_text("  |  ".join(filter(None, (symbol, row["name"], industry_label(row), cap))))
    renderer = fig.canvas.get_renderer()
    title_width = title.get_window_extent(renderer).width
    title.set_fontsize(min(12, title.get_fontsize() * panel.bbox.width * .91 / title_width))
    group_color = ACCENT if row["group"] == GROUPS[0] else "#b6baff"
    panel.texts[1].set_text(f"{GROUP_LABELS[row['group']]}   |   {high_at:%b %d} high {format_price(row['high'])}   |   "
                            f"{end:%b %d} close {format_price(row['close'])} {row['currency']}   |   "
                            "5D SMA " + " / ".join(f"{x:+.2%}" for x in motion))
    panel.texts[1].set_color(group_color)
    axis = panel.axes[0]
    axis.set_ylabel("")
    axis.yaxis.set_major_locator(MaxNLocator(nbins=5, min_n_ticks=4))
    axis.yaxis.set_major_formatter(FuncFormatter(tick))
    visible = bars.loc[bars.index >= book_config.chart_start(report.now)]
    axis.scatter(visible.index.get_loc(high_at), row["high"], s=20, marker="o",
                 facecolor=BACKGROUND, edgecolor=group_color, linewidths=1.2, zorder=10)
    for aux in panel.axes[1:]:
        aux.set_ylabel("")
    lower_ax = panel.axes[-1]
    lower_ax.xaxis.set_major_locator(MaxNLocator(nbins=6, integer=True))
    for i, label in enumerate(lower_ax.texts):
        label.set_position((0 if i == 0 else .055, 1.04))
    sma = visible["SMA_200"]
    if pd.isna(sma.iloc[0]):
        start = sma.first_valid_index()
        lower_ax.text(1, 1.04, f"MA200 starts {start:%b %d}", transform=lower_ax.transAxes, va="bottom",
                      ha="right", fontsize=8, color=MUTED)


def sheet(job):
    index, label, sector, page_in_sector, rows = job
    items = [replace(frozen_instrument(row, cache), name=row["name"], category=sector) for row in rows]
    report = MarketReport(book_config, items, progress=None)
    report.clock = clock
    for item, row in zip(items, rows):
        raw = cache.load_revision(item, row["source_sha256"])
        end = pd.Timestamp(row["session"])
        sessions = clock.sessions(item.market, clock.start, end)
        raw, _ = repair_split_prices(raw.loc[(raw.index <= end) & ((raw.index < sessions[0]) | raw.index.isin(sessions))])
        report.frames[item.symbol] = raw.loc[raw.index.isin(sessions)]
        report.records[item.symbol] = {"Status": "fresh"}

    fig = Figure(figsize=(WIDTH / 72, HEIGHT / 72), facecolor=PAPER)
    FigureCanvasAgg(fig)
    gutter, top, bottom = 16, 53, 40
    card_w = (WIDTH - 2 * MARGIN - gutter) / 2
    card_h = (HEIGHT - top - bottom - gutter) / 2
    grid = fig.add_gridspec(5, 5, wspace=0, hspace=0, width_ratios=(MARGIN, card_w, gutter, card_w, MARGIN),
                           height_ratios=(top, card_h, gutter, card_h, bottom))
    fig.text(MARGIN / WIDTH, 1 - 36 / HEIGHT, sector, color=INK, weight="bold", fontsize=17)
    fig.text(1 - MARGIN / WIDTH, 1 - 36 / HEIGHT, f"CHART SHEET {page_in_sector}", ha="right", color=ACCENT, fontsize=9)
    fig.text(MARGIN / WIDTH, 17 / HEIGHT, label, color=MUTED, fontsize=9)
    fig.text(1 - MARGIN / WIDTH, 17 / HEIGHT, str(index), ha="right", color=MUTED, fontsize=9)
    for slot, row in enumerate(rows):
        panel = fig.add_subfigure(grid[1 + 2 * (slot // 2), 1 + 2 * (slot % 2)])
        plot_panel(fig, panel, report, row)
    out = BytesIO()
    fig.savefig(out, format="pdf", metadata={"CreationDate": None})
    fig.clear()
    return out.getvalue()


def plan(frame, label):
    ordering = sector_order(frame)
    groups = frame.sort_values(["market_cap", "symbol"], ascending=[False, True], na_position="last")
    entries, tasks = [], []
    index = 2
    for sector, count in ordering:
        data = groups.loc[groups["sector"].eq(sector)].to_dict("records")
        entries.append({"sector": sector, "page": index, "count": int(count),
                        "ath": sum(row["group"] == GROUPS[0] for row in data)})
        for start in range(0, len(data), CAPACITY):
            section_index = 1 + start // CAPACITY
            tasks.append((index + section_index, label, sector, section_index, data[start:start + CAPACITY]))
        index += 1 + (len(data) + CAPACITY - 1) // CAPACITY
    return entries, tasks


def verify(path, entries, tasks, *, rs_rating=False):
    book = PdfReader(path)
    partial_ma200 = 0
    assert len(book.pages) == 1 + len(entries) + len(tasks)
    assert all(float(p.mediabox.width) > float(p.mediabox.height) for p in book.pages)
    if rs_rating:
        assert "RS Rating runs from 1 to 99" in book.pages[0].extract_text()
    for entry in entries:
        assert entry["sector"] in book.pages[entry["page"] - 1].extract_text()
    for number, _, sector, _, rows in tasks:
        page = book.pages[number - 1].extract_text()
        partial_ma200 += page.count("MA200 starts ")
        assert 0 < len(rows) <= CAPACITY and page.count("MAVOL50D") == len(rows)
        assert page.count("5D SMA") == len(rows)
        if rs_rating:
            assert len(re.findall(r"RS Rating (?:[0-9]{1,2}|N/A)\s*\|", page)) == len(rows)
        else:
            assert page.count("RSI14") == len(rows)
        # Matplotlib preserves the glyphs, while PDF extraction can insert
        # spaces at kerning boundaries (for example LTH may extract as L TH).
        compact = [re.sub(r"\s+", "", line) for line in page.splitlines()]
        headers = [line for line in compact if re.search(r"\|(?:MCap|AUM|Totalassets)", line)]
        actual = [(fields[0], *fields[2:]) for fields in (line.split("|") for line in headers)]
        expected = [tuple(re.sub(r"\s+", "", field) for field in filter(None, (
            row["symbol"], industry_label(row), size_label(row)))) for row in rows]
        groups = [line.split("|")[0] for line in compact if "5DSMA" in line and "|" in line]
        if actual != expected or groups != [GROUP_LABELS[row["group"]].replace(" ", "") for row in rows]:
            raise ValueError(f"Chart order or labels differ on page {number}: {actual} vs {expected}")
    return {"pages": len(book.pages), "charts": sum(len(task[-1]) for task in tasks), "partial_ma200": partial_ma200,
            "sha256": sha256(path), "sectors": entries}


def front_matter(frame, results, label, dates, fx, entries, *, rs_rating=False):
    fonts = Path(get_data_path()) / "fonts" / "ttf"
    registerFont(TTFont(SANS, fonts / "DejaVuSans.ttf"))
    registerFont(TTFont(BOLD, fonts / "DejaVuSans-Bold.ttf"))
    buffer = BytesIO()
    doc = Canvas(buffer, pagesize=SIZE, pageCompression=1, invariant=1, initialFontName=SANS)
    counts = Counter(results["reason"])
    coverage = {"candidates": len(results), "no_target": counts["missing_prices"] + counts["missing_target_close"],
                "incomplete": counts["insufficient_sma_history"] + counts["incomplete_52w_history"],
                "other": counts["cache_read_error"] + counts["conflicting_cached_identity"] + counts["no_traded_high_this_week"]}
    quality = {"missing_size": int(frame["market_cap"].isna().sum()),
               "unclassified": int(frame["sector"].eq("Unclassified").sum()),
               "unverified_max": int((frame["group"].eq(GROUPS[0]) & ~frame["maximum_history_checked"].eq(True)).sum())}
    if "industry_or_exposure" in frame:
        quality["industry_shown"] = sum(bool(industry_label(row)) for row in frame.to_dict("records"))
    cover(doc, label, dates, entries, coverage, quality, fx, rs_rating=rs_rating)
    for entry in entries:
        divider(doc, label, entry)
    doc.save()
    return PdfReader(buffer), {"coverage": coverage, **quality}


def build_pdf(destination, frame, results, label, dates, fx, executor, *, rs_rating=False):
    entries, tasks = plan(frame, label)
    headers, quality = front_matter(frame, results, label, dates, fx, entries, rs_rating=rs_rating)
    writer = PdfWriter()
    writer.add_metadata({"/Title": f"{label} | Weekly highs with rising moving averages"})
    writer.add_page(headers.pages[0])
    writer.add_outline_item("Screen rules and sector index", 0)
    section = 0
    for task, body in zip(tasks, executor.map(sheet, tasks, chunksize=2), strict=True):
        if task[3] == 1:
            section += 1
            writer.add_page(headers.pages[section])
            writer.add_outline_item(task[2], len(writer.pages) - 1)
        page = PdfReader(BytesIO(body))
        writer.add_page(page.pages[0])
        writer.reset_translation(page)
    writer.write(destination)
    return {**verify(destination, entries, tasks, rs_rating=rs_rating), **quality}


def refine_sectors(enriched, now):
    settings = load_settings()
    for i, row in enriched.iterrows():
        sector, reason = None, None
        if row["asset_type"] == "etf" and row["sector"] == "Unclassified":
            sector = next((name for name, pattern in ETF_EXPOSURE_HINTS.items()
                           if re.search(pattern, row["name"], re.IGNORECASE)), None)
            reason = "Explicit exposure in cached fund name"
        if row["asset_type"] == "stock" and row["market"] == "US":
            if row["sector"] == "Unclassified" and re.search(r"\b(?:acquisition|merger)\b.*\b(?:corp|corporation|ltd)\b",
                                                              row["name"], re.IGNORECASE):
                sector, reason = "Acquisition Companies", "Acquisition company name in listing cache"
            elif row["sector"] == "Unclassified" and re.search(r"\bbank\b", row["name"], re.IGNORECASE):
                sector, reason = "Financials", "Bank name in listing cache"
            elif row["sector"] in {"Unclassified", "Consumer Discretionary"}:
                profile = latest_profile(settings, row["symbol"], now)
                industry = profile["raw"].get("industry") if profile else None
                sector = INDUSTRY_SECTORS.get(industry)
                if sector:
                    reason = f"{profile['source']} (industry: {industry})"
        if sector:
            enriched.loc[i, ["sector", "sector_source"]] = sector, reason
    return enriched


def build(run, work, workers, *, reuse_metadata=False, rs_rating=False):
    summary = read_json(run / "run.json")
    now = utc_timestamp(summary["as_of"])
    config = ReportConfig(as_of=summary["as_of"], price_basis="provider_close", data_mode="cache_only")
    store = CacheStore(config)
    csv_options = {"dtype": {"symbol": str}, "keep_default_na": False, "na_values": [""]}
    results = pd.read_csv(run / "results.csv", **csv_options)
    matches = pd.read_csv(run / "matches.csv", **csv_options)
    if reuse_metadata:
        enriched = pd.read_csv(run / "ranked-matches.csv", **csv_options)
        metadata = read_json(run / "metadata.json")
        rates, receipts = metadata["fx"], metadata["sources"]
    else:
        rates = {"USD": {"rate": 1.0, "date": None}}
        day = pd.Timestamp(min(entry["end"] for entry in summary["dates"].values()))
        for currency in {*VENUE_CURRENCY.values(), "HKD"} - {"USD"}:
            symbol, date, rate = _fx_quote(currency, store, day)
            rates[currency] = {"symbol": symbol, "date": date, "rate": rate}
        summary["fx"] = rates
        print(f"Enriching {len(matches):,} qualifying tickers using cached reference and valuation data", flush=True)
        enriched, receipts = enrich(matches, summary, store)
        enriched = refine_sectors(enriched, now)
    if len(enriched) != len(matches):
        raise ValueError("Metadata enrichment dropped listings")
    if "industry_or_exposure" not in enriched:
        enriched, industry_receipts = add_chart_industries(enriched, now)
        receipts = {**receipts, **industry_receipts}
    groups = ["region", "asset_type", "sector"]
    enriched["sector_count"] = enriched.groupby(groups)["symbol"].transform("size")
    enriched = enriched.sort_values(["region", "asset_type", "sector_count", "sector", "market_cap", "symbol"],
                                    ascending=[True, True, False, True, False, True], na_position="last")
    atomic_csv(enriched, run / "ranked-matches.csv", index=False)
    atomic_json(run / "metadata.json", {"sources": receipts, "fx": rates})
    ratings = prepare_rs_ratings(run, config, summary, enriched) if rs_rating else None
    checks = {}
    work.mkdir(parents=True, exist_ok=True)
    with ProcessPoolExecutor(workers, initializer=job_init, initargs=(config, None, ratings)) as executor:
        for region, (name, markets, _) in REGIONS.items():
            for kind, kind_label in KIND.items():
                subset = enriched.loc[enriched["region"].eq(region) & enriched["asset_type"].eq(kind)]
                if subset.empty:
                    continue
                label = f"{name} {kind_label}"
                stem = f"ath-52whigh-risingsma-{region.replace('_', '-')}-{kind_label.lower()}"
                print(f"Rendering {label}: {len(subset):,} charts", flush=True)
                universe = results.loc[results["region"].eq(region) & results["asset_type"].eq(kind)]
                periods = sorted({(summary["dates"][m]["first"], summary["dates"][m]["end"]) for m in markets})
                dates = " / ".join(f"{pd.Timestamp(a):%b %d} to {pd.Timestamp(b):%b %d, %Y}" for a, b in periods)
                fx = ", ".join(f"{c} {rates[c]['date']}" for c in sorted(set(subset["size_currency"].dropna()) - {"USD"}))
                checks[stem] = build_pdf(work / f"{stem}.pdf", subset, universe, label, dates, fx, executor,
                                         rs_rating=rs_rating)
                print(f"Verified {label}: {checks[stem]['pages']} pages", flush=True)
                atomic_json(run / "books.json", checks)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--reuse-metadata", action="store_true")
    parser.add_argument("--rs-rating", action="store_true", help="Plot Fred6724 RS Ratings in the lower panel")
    args = parser.parse_args()
    if Path(args.run_id).name != args.run_id or args.run_id in {"", ".", ".."}:
        parser.error("Supply a single run directory name")
    run = project_output(OUTPUT_DIR / "runs/weekly-highs" / args.run_id)
    work = project_output(OUTPUT_DIR / "work/weekly-highs" / args.run_id)
    build(run, work, args.workers, reuse_metadata=args.reuse_metadata, rs_rating=args.rs_rating)


if __name__ == "__main__":
    main()
