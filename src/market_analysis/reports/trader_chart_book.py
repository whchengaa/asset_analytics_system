"""Render the frozen US trader screens as sector-indexed, annotated chart books."""
from collections import Counter
from dataclasses import replace
from datetime import date
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory

from matplotlib import get_data_path
from matplotlib.backends.backend_pdf import PdfPages
from matplotlib.ticker import FuncFormatter, MaxNLocator
import numpy as np
import pandas as pd
from pypdf import PdfReader, PdfWriter
from pypdf.annotations import Link
from reportlab.pdfbase.pdfmetrics import registerFont
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

from ..assets import sha256
from ..cache import CacheStore
from ..calendars import MarketClock, utc_timestamp
from ..charts import (
    BACKGROUND, MA_COLOURS, _style_chart_axis, _use_batch_backend, chart_page_plan,
    format_price, pack_chart_pages, plot_stock, plotting,
)
from ..discovery.inputs import classifications
from ..discovery.settings import load_settings
from ..engine import MarketReport
from ..ingestion import cached_instrument
from ..paths import run_root, workflow_root
from ..prices import average_volume, price_frame, simple_atr
from ..screen_history import frozen_us_history, saved_matches
from ..storage import copy_artifact
from ..utils import atomic_json
from .us_stage2_book import GOLD, INK, LEFT, MUTED, RIGHT, SIZE, _background, _line, _text

TRADERS = {
    "brandt": ("Peter Brandt", "us_peter_brandt", (8, 18, 50)),
    "oneil": ("William O’Neil", "us_william_oneil", (50, 200)),
    "ryan": ("David Ryan", "us_david_ryan", (10, 50, 150)),
}
STAGE = {
    "trigger_touched": "Trigger touched", "confirmed_breakout": "Confirmed breakout", "setup": "Forming",
    "intraday_only": "Intraday only", "price_only": "Unconfirmed volume", "extended": "Extended",
}
PATTERNS = {
    "rectangle": "Rectangle", "ascending_triangle": "Ascending triangle", "descending_triangle": "Descending triangle",
    "flat_base": "Flat base", "cup_handle": "Cup with handle", "double_bottom": "Double bottom",
}
GATES = {
    "industry_proxy": "industry rank", "rs_rating": "RS Rating", "rs_proxy": "saved RS rank",
    "eps_proxy": "EPS rank", "eps_yoy": "quarterly EPS",
    "sales_yoy": "quarterly sales", "annual_eps_yoy_1": "latest annual EPS",
    "annual_eps_yoy_2": "prior annual EPS", "annual_eps_yoy_3": "older annual EPS",
    "roe_proxy": "ROE", "market_proxy": "market trend", **STAGE,
}
PINK, MINT, BLUE = "#efa6b5", "#7addbb", "#83c9f5"


def _screen_runs(location):
    manifest = location / "run.json"
    data = json.loads(manifest.read_text())
    if "screen_runs" not in data:
        session, profile = data["expected_date"], data["screen"]["name"]
        return [session], {f"{session}/{profile}": (location, sha256(manifest))}
    return data["dates"], {key: (run_root("screens") / saved["run"], saved["manifest_sha256"])
                           for key, saved in data["screen_runs"].items()}


def _inputs(batch, profile, config):
    dates, runs = _screen_runs(batch)
    discovery = load_settings()
    rows, manifests = [], {}
    for key, (folder, digest) in runs.items():
        session, name = key.split("/")
        if name != profile:
            continue
        manifest = folder / "run.json"
        if sha256(manifest) != digest:
            raise ValueError(f"The saved screen manifest has changed for {key}")
        summary = json.loads(manifest.read_text())
        if summary["screen"]["name"] != profile or session != summary["expected_date"]:
            raise ValueError(f"Unexpected screen identity for {key}")
        manifests[session] = summary
        now = utc_timestamp(summary["as_of"])
        expected = pd.Timestamp(session)
        clock = MarketClock(now, "2000-01-01", config.close_delay_minutes)
        days = clock.sessions("US", expected - pd.Timedelta(weeks=105), expected)
        store = CacheStore(replace(config, price_basis=summary["price_basis"]))
        matches = saved_matches(folder, summary)
        if matches.duplicated(["session", "symbol", "side"]).any() or not matches["session"].eq(session).all():
            raise ValueError(f"Unexpected saved chart rows for {key}")
        if len(matches) != sum(sum(counts.values()) for counts in summary["match_stages"].values()):
            raise ValueError(f"Saved chart count disagrees with the screen manifest for {key}")
        for row in matches.to_dict("records"):
            item, bars = frozen_us_history(row, store, days)
            member, _, _ = classifications(discovery, item, now, archived_cap={})
            expected_class = row.get("classification_sha256")
            sector = member["sector"]
            # The archived screen sometimes had too little history to record a rank.
            # Use dated metadata for grouping and preserve mismatches as unclassified.
            if sector == "unknown" or (pd.notna(expected_class) and expected_class != member["classification_sha256"]):
                sector = "Unclassified"
            row.update(sector=sector, cutoff=now, member_digest=member["classification_sha256"])
            rows.append((row, item, bars))
    if set(manifests) != set(dates):
        raise ValueError(f"Incomplete chart inputs for {profile}")
    sectors = Counter(row["sector"] for row, _, _ in rows)
    rows.sort(key=lambda r: (-sectors[r[0]["sector"]], r[0]["sector"] == "Unclassified", r[0]["sector"],
                            -pd.Timestamp(r[0]["session"]).value, r[0]["result"] != "passed",
                            r[0]["result"] == "failed", r[0]["stage"] == "setup", r[0]["symbol"], r[0]["side"]))
    return rows, manifests


def _benchmark(batch, config):
    """Read the SPY price object pinned by the O'Neil screen once for both chart books."""
    dates, runs = _screen_runs(batch)
    key = f"{max(dates)}/{TRADERS['oneil'][1]}"
    if key not in runs:
        return pd.Series(dtype=float)
    folder, digest = runs[key]
    manifest = folder / "run.json"
    if sha256(manifest) != digest:
        raise ValueError("The benchmark's screen manifest has changed")
    record = json.loads(manifest.read_text())["market_proxy_inputs"]["SPY"]
    store = CacheStore(config)
    item = cached_instrument("SPY", store)
    if item is None or not record.get("source_sha256"):
        return pd.Series(dtype=float)
    raw = store.load_revision(item, record["source_sha256"])
    return price_frame(raw, "provider_close").loc[:record["session"], "Close"]


def _fmt(value, spec):
    return format(value, spec) if pd.notna(value) else "n/a"


def _shown_months(row):
    span = (pd.Timestamp(row["session"]) - pd.Timestamp(row["base_start"])).days
    return max(6, math.ceil((span + 30) / 30))


def _panel(fig, selected, frame, benchmark, brandt):
    axis = fig.axes[-1]
    axis.clear()
    _style_chart_axis(axis)
    # Reuse the report's price and volume axes and aligned trading-day labels.
    dates = selected.index
    axis.xaxis.set_major_locator(MaxNLocator(nbins=7, integer=True))
    axis.xaxis.set_major_formatter(FuncFormatter(
        lambda x, _: dates[int(round(x))].strftime("%Y/%m/%d") if 0 <= round(x) < len(dates) else ""
    ))
    if brandt:
        series = simple_atr(frame, 30).reindex(dates)
        title = f"ATR(30)  |  Current USD {_fmt(series.iloc[-1], '.3f')}"
        axis.set_ylabel("ATR", fontsize=8)
    else:
        series = selected["Close"].div(benchmark.reindex(dates))
        valid = series.dropna()
        if valid.empty:
            title = "Relative strength vs SPY  |  Cache coverage unavailable"
        else:
            series = 100 * series / valid.iloc[0]
            thru = valid.index[-1]
            title = f"Relative strength vs SPY  |  Base 100  |  Through {thru:%b %d}"
    axis.plot(range(len(dates)), series.to_numpy(), color=GOLD, lw=1.2)
    axis.yaxis.set_major_locator(MaxNLocator(nbins=3))
    axis.text(0, 1.07, title, transform=axis.transAxes, va="bottom", fontsize=8, color=GOLD)
    fig.axes[0].set_xlim(-1, len(dates))


def _chart(method, row, item, raw, config, benchmark, path):
    brandt = method == "brandt"
    settings = replace(config, as_of=row["cutoff"], display_months=_shown_months(row),
                       ma_windows=TRADERS[method][2], show_bollinger=False, show_volume=True,
                       price_basis="provider_close", chart_series_cache=False)
    report = MarketReport(settings, [item], progress=None)
    report.frames = {item.symbol: raw}
    report.records = {item.symbol: {"Status": "fresh"}}
    frame = report.bars(item.symbol, "daily")
    frame[f"Volume_SMA_{settings.volume_ma_window}"] = average_volume(
        frame["Volume"], settings.volume_ma_window, include_current=False,
    )
    shown = frame.loc[frame.index >= settings.chart_start(report.now)]
    start, end = [shown.index.get_loc(pd.Timestamp(row[key])) for key in ("base_start", "base_end")]
    figure = plot_stock(report, item.symbol, "daily")
    try:
        close = format_price(row["close"])
        heading, sub = figure.texts[:2]
        heading.set_text(f"{item.symbol}  |  {row['name']}")
        heading.set_parse_math(False)
        width = heading.get_window_extent(renderer=figure.canvas.get_renderer()).width
        available = figure.bbox.width * (0.97 - heading.get_position()[0])
        if width > available:
            heading.set_fontsize(heading.get_fontsize() * available / width)
        sub.set_text(f"{row['session']}  |  {PATTERNS[row['pattern']]}  |  {row['side'].title()}  |  "
                     f"{STAGE[row['stage']]}  |  {row['result'].title()}  |  Close {close} USD")
        sub.set_color({"passed": GOLD, "review": BLUE, "failed": PINK}[row["result"]])
        axis = figure.axes[0]
        bottom, top = axis.get_ylim()
        axis.axvspan(start - 0.5, end + 0.5, color=BLUE, alpha=0.08, lw=0)
        stop = row["initial_stop"] if brandt else row["stop_if_filled_at_entry"]
        axis.axhline(row["entry"], color=GOLD, lw=0.85, ls="--", zorder=7)
        axis.axhline(stop, color=PINK, lw=0.8, ls=":", zorder=7)
        target = row.get("target_1")
        if pd.notna(target):
            if method == "oneil":
                axis.axhspan(target, row["target_2"], alpha=0.12, color=MINT, lw=0)
            else:
                axis.axhline(target, color=MINT, lw=0.9, ls="--", zorder=7)
        if method == "ryan":
            axis.axhline(row["failure_below"], color=BLUE, lw=0.9, ls="-.", zorder=7)
        axis.set_ylim(bottom, top)
        if row["stage"] != "setup":
            y = row["entry"] if brandt else row["close"]
            axis.scatter([len(shown)-1], [y], marker="D", s=40, c=[GOLD if row["result"] == "passed" else PINK],
                         edgecolor=BACKGROUND, lw=0.7, zorder=19)
        _panel(figure, shown, frame, benchmark, brandt)
        level = f"Entry {format_price(row['entry'])}    |    Stop {format_price(stop)}"
        rs = _fmt(row.get("rs_rating", row.get("rs_proxy")), ".0f")
        rs_label = "RS Rating" if "rs_rating" in row else "Saved RS rank"
        if brandt:
            level += f"    |    Target {format_price(target)}    |    {row['reward_risk']:.2f}R"
            detail = f"{row['base_weeks']:.0f} weeks  |  ATR at setup {row['atr30']:.3f}  |  Buffer {row['atr_fraction']:.0%}"
        elif method == "oneil":
            level += f"    |    Buy cap {format_price(row['max_entry'])}    |    Targets {format_price(target)} / {format_price(row['target_2'])}"
            detail = f"{rs_label} {rs}  |  EPS YoY {_fmt(row.get('eps_yoy'), '+.0%')}  |  Sales YoY {_fmt(row.get('sales_yoy'), '+.0%')}"
        else:
            level += f"    |    Buy cap {format_price(row['max_entry'])}    |    Base re-entry {format_price(row['failure_below'])}"
            detail = (f"5-close range {_fmt(row.get('tightness'), '.1%')}  |  Dry-up {_fmt(row.get('quiet_volume_ratio'), '.2f')}x"
                      f"  |  {rs_label} {rs}  |  EPS rank {_fmt(row.get('eps_proxy'), '.0f')}")
        figure.text(0.065, 0.910, level, color=INK, fontsize=9, parse_math=False)
        latest_volume = shown["Volume"].iloc[-1]
        baseline = shown[f"Volume_SMA_{settings.volume_ma_window}"].iloc[-1]
        if not brandt:
            ratio = f"{latest_volume / baseline:.2f}x" if pd.notna(baseline) and baseline > 0 else "n/a"
            figure.text(0.60, 0.292, f"RVOL: {ratio}", color=BLUE, fontsize=8)
        gate = row.get("failed_gates") if row["result"] == "failed" else row.get("missing_gates")
        outcome = ""
        if pd.notna(gate) and gate:
            labels = ", ".join(GATES.get(value, value.replace("_", " ")) for value in gate.split(","))
            outcome = ("Failed: " if row["result"] == "failed" else "Missing: ") + labels
        figure.text(0.065, 0.008, detail + ("  |  " + outcome if outcome else ""), color=MUTED, fontsize=8,
                    parse_math=False)
        with PdfPages(path) as pdf:
            pdf.savefig(figure)
    finally:
        plotting().close(figure)


def _front_matter(path, method, records, manifests, sectors, page_numbers, benchmark):
    name = TRADERS[method][0]
    font = Path(get_data_path()) / "fonts/ttf"
    registerFont(TTFont("Stage2Sans", font / "DejaVuSans.ttf"))
    registerFont(TTFont("Stage2Bold", font / "DejaVuSans-Bold.ttf"))
    doc = Canvas(str(path), pagesize=SIZE)
    _background(doc)
    y = SIZE[1] - 74
    _text(doc, LEFT, y, "U.S. EQUITIES  /  CACHED BREAKOUT SCREEN", 13, GOLD, bold=True)
    _text(doc, LEFT, y-70, f"{name} · Chart book", 49, bold=True)
    _text(doc, LEFT, y-112, " · ".join(sorted(manifests)) + "   |   U.S. exchange dates", 19, MUTED)
    symbols = len({row["symbol"] for row, _, _ in records})
    _text(doc, LEFT, y-174, f"{len(records)} charts across {symbols} tickers", 28, GOLD, bold=True)
    if method == "brandt":
        by_stage = Counter(row["stage"] for row, _, _ in records)
        coverage = f"{by_stage['trigger_touched']} trigger touches   |   {by_stage['setup']} forming setups"
    else:
        by_result = Counter(row["result"] for row, _, _ in records)
        coverage = f"{by_result['passed']} passed   |   {by_result['review']} for review   |   {by_result['failed']} failed"
    _text(doc, LEFT, y-206, coverage, 16, MUTED)
    y -= 232
    _line(doc, y)
    y -= 32
    for x, label in ((LEFT, "Rank"), (LEFT+55, "Sector"), (RIGHT-95, "Charts"), (RIGHT-34, "Page")):
        _text(doc, x, y, label, 12, GOLD, bold=True)
    for rank, (sector, n) in enumerate(sectors, 1):
        y -= 21
        for x, value in ((LEFT, str(rank)), (LEFT+55, sector), (RIGHT-87, str(n)), (RIGHT-31, str(page_numbers[sector]))):
            _text(doc, x, y, value, 13)
    notes = (
        "Each chart shows one saved screen observation for a ticker and exchange date.",
        "Blue shading marks the base interval. A diamond marks a trigger touch or the session close of a rejected breakout.",
        "Open a sector by clicking its row or use the ticker bookmarks. Indicator settings and coverage appear at the end.",
    )
    if y < 202:
        raise ValueError("Sector index exceeds the cover")
    _line(doc, 178)
    for index, note in enumerate(notes):
        _text(doc, LEFT, 151-index*20, note, 11, MUTED)
    doc.showPage()
    for rank, (sector, n) in enumerate(sectors, 1):
        _background(doc)
        center, middle = SIZE[0]/2, SIZE[1]/2
        _text(doc, center, middle+47, f"SECTOR {rank:02d}", 13, GOLD, bold=True, center=True)
        _text(doc, center, middle-10, sector, 32, bold=True, center=True)
        _text(doc, center, middle-48, f"{n} {'chart' if n == 1 else 'charts'}", 14, MUTED, center=True)
        doc.showPage()
    _background(doc)
    _text(doc, LEFT, SIZE[1]-74, name.upper(), 13, GOLD, bold=True)
    _text(doc, LEFT, SIZE[1]-141, "Indicators and coverage", 40, bold=True)
    y = SIZE[1]-179
    _line(doc, y)
    indicator_notes = {
        "brandt": (
            "Daily SMA 8 and 18 cover the runner exit variants. SMA 50 shows the intermediate price trend.",
            "ATR(30) is the simple mean of 30 daily true ranges. Entry uses the saved ATR on the last full inside bar.",
            "The entry buffer is 25%, 45%, 65%, 85% or 100% of ATR as base duration rises.",
            "The dashed mint line is the measured target. Pink dots mark the initial stop level. A touch records price evidence.",
        ),
        "oneil": (
            "Daily SMA 50 and 200 show intermediate and long-term support. The 50-day volume mean excludes the current bar.",
            "Buy point is the base pivot plus $0.10. Close confirmation needs at least 1.40x prior volume and a close in the buy zone.",
            "The mint area is 20%-25% above the buy point. The pink stop illustrates 7% below a fill at the shown entry.",
            "Charts retain rejected formations. The chart footer gives the failed screening gates.",
        ),
        "ryan": (
            "Daily SMA 10, 50 and 150 show short-, intermediate- and longer-term price behavior.",
            "The screen requires five-close range at or below 3% and median dry-up at or below 0.80x the preceding 50 sessions.",
            "The close must clear the new-high trigger on at least 2.00x prior 50-session mean volume to confirm.",
            "The blue line is base re-entry. The pink stop illustrates 7% below a fill at the shown entry.",
        ),
    }[method]
    shared = [
        "Each chart uses the frozen Yahoo price object and ends on its stated session. Charts show at least six months when available.",
        "Longer bases extend the chart window. Off-scale stop and target prices are printed above the panel.",
        "RVOL compares the displayed session's volume with the preceding 50-session mean. Chart observations imply no fills.",
    ]
    if method != "brandt":
        end = benchmark.index[-1].strftime("%B %d, %Y") if len(benchmark) else "an unavailable cutoff"
        shared.extend((
            f"The RS line is stock close divided by SPY close, rebased at the first common displayed session. SPY ends {end}.",
            "Each chart shows the RS Rating saved with its screen. EPS and industry rankings use screening proxies.",
        ))
    groups = [
        ("Technical indicators", indicator_notes),
        ("Reading the chart", shared),
        ("Coverage by U.S. session", [
            f"{session}  |  {d['universe']:,} listings  |  {d['outcomes'].get('unresolved', 0):,} unresolved  |  "
            + " / ".join(f"{n} {kind}" for kind, n in sorted(Counter(
                row["result"] for row, _, _ in records if row["session"] == session
            ).items())) + " among charted rows"
            for session, d in sorted(manifests.items(), reverse=True)
        ]),
    ]
    for title, statements in groups:
        y -= 35
        _text(doc, LEFT, y, title, 17, GOLD, bold=True)
        for statement in statements:
            y -= 22
            _text(doc, LEFT, y, statement, 13, MUTED)
    doc.showPage()
    doc.save()


def chart_trader_book(batch, method, destination, config):
    _use_batch_backend()
    MA_COLOURS.update({8: "#efa6c3", 18: "#83c9f5"})
    records, manifests = _inputs(batch, TRADERS[method][1], config)
    benchmark = _benchmark(batch, config) if method != "brandt" else pd.Series(dtype=float)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if not records:
        doc = Canvas(str(destination), pagesize=SIZE)
        _background(doc)
        _text(doc, LEFT, SIZE[1] - 94, TRADERS[method][0], 34, bold=True)
        _text(doc, LEFT, SIZE[1] - 142, " · ".join(sorted(manifests)), 16, MUTED)
        _text(doc, LEFT, SIZE[1] - 192, "No saved chart observations for these sessions.", 18)
        doc.save()
        return {"output": str(destination), "charts": 0, "pages": 1}
    # The packing helper indexes pages by symbol. Include the exchange date and side
    # in this key to keep repeated observations on their own vector pages.
    charts = [(replace(item, symbol=f"{row['symbol']}/{row['session']}/{row['side']}", category=row["sector"]), "daily")
              for row, item, _ in records]
    plan = chart_page_plan(charts, 4, 2)
    sectors = list(Counter(row["sector"] for row, _, _ in records).items())
    pages = {entry["category"]: entry["page"] for entry in plan if not entry["charts"]}
    if list(pages) != [sector for sector, _ in sectors]:
        raise ValueError("Sector index and chart plan disagree")
    parent = workflow_root("work", "trader-chart-books")
    parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=parent, prefix=method + "-") as temporary:
        temporary = Path(temporary)
        front = temporary / "front.pdf"
        _front_matter(front, method, records, manifests, sectors, pages, benchmark)
        units = []
        for index, (row, item, raw) in enumerate(records, 1):
            path = temporary / f"chart-{index:03d}.pdf"
            _chart(method, row, item, raw, config, benchmark, path)
            units.append(path)
            if index % 15 == 0 or index == len(records):
                print(f"Rendered {index}/{len(records)} {method} charts", flush=True)
        packed = temporary / "packed.pdf"
        pack_chart_pages(front, packed, 1, charts, 4, plan, individual=units)
        front_reader, sheets = PdfReader(front), PdfReader(packed)
        output = PdfWriter()
        output.add_page(front_reader.pages[0])
        output.add_outline_item("Screen overview", 0)
        divider = 0
        inventory = []
        for entry in plan:
            index, sector = entry["page"] - 1, entry["category"]
            if not entry["charts"]:
                divider += 1
                output.add_page(front_reader.pages[divider])
                bookmark = output.add_outline_item(sector, index)
                y = SIZE[1]-106-divider*21-232
                output.add_annotation(0, Link(rect=(LEFT, y-5, RIGHT, y+13),
                                              target_page_index=index, border=[0, 0, 0]))
            else:
                output.add_page(sheets.pages[index])
                for item, _ in entry["charts"]:
                    ticker, session, side = item.symbol.split("/")
                    output.add_outline_item(f"{ticker} · {session} · {side}", index, parent=bookmark)
                    inventory.append({"symbol": ticker, "session": session, "side": side, "page": index+1})
        output.add_page(front_reader.pages[-1])
        output.add_outline_item("Indicators and coverage", len(output.pages) - 1)
        output.add_metadata({"/Title": f"{TRADERS[method][0]} · US stock chart book",
                             "/Subject": " · ".join(sorted(manifests)) + " · Frozen stock screen observations"})
        output.compress_identical_objects()
        finished = temporary / "finished.pdf"
        output.write(finished)
        checked = PdfReader(finished)
        if len(checked.pages) != len(plan) + 2 or len(checked.pages[0]["/Annots"]) != len(sectors):
            raise ValueError("Unexpected chart-book page or link count")
        for info in inventory:
            content = checked.pages[info["page"]-1].extract_text()
            if f"{info['symbol']}  |" not in content or info["session"] not in content:
                raise ValueError(f"Missing chart for {info}")
        copy_artifact(finished, destination)
    snapshots = {(row["symbol"], row["session"], row["side"]): row for row, _, _ in records}
    for chart in inventory:
        row = snapshots[(chart["symbol"], chart["session"], chart["side"])]
        chart.update(sector=row["sector"], stock_price_sha256=row["source_sha256"],
                     classification_sha256=row["member_digest"])
    receipt = {"method": method, "batch": batch.name, "pages": len(plan)+2, "sectors": dict(sectors),
               "chart_count": len(inventory), "charts": inventory, "pdf_sha256": sha256(destination)}
    atomic_json(destination.with_suffix(".json"), receipt)
    return receipt
