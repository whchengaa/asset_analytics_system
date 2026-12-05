"""Rebuild the twenty chart pages while preserving the report's analysis and index.

Run `charts` and `build` with this project's environment, installed with the
`reports` extra (pandas/matplotlib/pyarrow/reportlab/pypdf).
The output is a review candidate; replacement of the published PDF follows QA.
"""
from market_analysis.paths import PROJECT_DIR

from pathlib import Path
from io import BytesIO
import argparse
import hashlib
import html
import json

PLANS_PATH = PROJECT_DIR / "output/runs/investment-research/structural_trade_ranking_2026-11-01.json"
SOURCE_PATH = PROJECT_DIR / "output/runs/published-sources/pdf/structural_stop_top20_2026-11-01.pdf"
PAGE_W, PAGE_H = 1200, 900
OLD_PANEL_W = 274
PANEL_W = OLD_PANEL_W * 0.70
PANEL_X = PAGE_W - 32 - PANEL_W
CHART_X, CHART_Y, CHART_W, CHART_H = 32, 270, 922, 505
COLORS = {10: "#6c7987", 20: "#af5f93", 50: "#c59419", 150: "#987536", 200: "#3172ad"}


def load_plans():
    return json.loads(PLANS_PATH.read_text())


from market_analysis.reports.recipe_replay import replay_job


@replay_job('layout-revision-2026-11-02')
def make_charts(WORK):
    from market_analysis.reports.trade_charts import make_charts as render

    return render(WORK, plans_path=PLANS_PATH)


@replay_job("layout-revision-2026-11-02")
def build_pdf(WORK):
    from reportlab.pdfgen import canvas
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.colors import HexColor, white
    from reportlab.platypus import Paragraph
    from pypdf import PdfReader, PdfWriter, Transformation
    from pypdf.generic import NameObject

    WORK.mkdir(parents=True, exist_ok=True)
    data = load_plans()
    fonts = Path(__import__("matplotlib").get_data_path()) / "fonts/ttf"
    for name, filename in [("Body", "DejaVuSans.ttf"), ("Bold", "DejaVuSans-Bold.ttf")]:
        pdfmetrics.registerFont(TTFont(name, str(fonts / filename)))
    pdfmetrics.registerFontFamily("Body", normal="Body", bold="Bold", italic="Body", boldItalic="Bold")
    navy, teal, muted, rule, bg, red, blue = [
        HexColor(s) for s in ["#172B43", "#10786C", "#637286", "#DCE4EB", "#F1F5F8", "#AF3B48", "#2F70AA"]
    ]
    styles = {
        "note": ParagraphStyle("note", fontName="Body", fontSize=11, leading=15.5, textColor=navy),
        "small": ParagraphStyle("small", fontName="Body", fontSize=10, leading=14, textColor=muted),
        "side": ParagraphStyle("side", fontName="Body", fontSize=10.2, leading=13.3, textColor=muted),
        "state": ParagraphStyle("state", fontName="Bold", fontSize=10.0, leading=13, textColor=navy),
    }

    def esc(value):
        return html.escape(str(value).replace("\u2014", " - ").replace("\u2013", "-").replace("\u2019", "'"))

    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=(PAGE_W, PAGE_H))
    sidebar_audit = []

    def label(text, x, y, size=10, color=muted, font="Bold"):
        c.setFillColor(color)
        c.setFont(font, size)
        c.drawString(x, y, text)

    def paragraph(text, x, top, width, style="note", minimum=44):
        p = Paragraph(text, styles[style])
        _, height = p.wrap(width, 1000)
        assert top - height >= minimum, (c._pageNumber, top - height, text)
        p.drawOn(c, x, top - height)
        return top - height

    for plan in data["plans"]:
        c.setFillColor(white)
        c.rect(0, 0, PAGE_W, PAGE_H, stroke=0, fill=1)
        c.setFillColor(teal)
        c.rect(32, 864, 34, 4, stroke=0, fill=1)
        label(f"{plan['rank']:02d} / {plan['status']}", 76, 863)
        label(f"{plan['symbol']}  |  {plan['name']}", 32, 817, 28, navy)
        paragraph(
            f"Original report page {plan['chart_source']['page']}, chart slot {plan['chart_source']['slot']} | Regenerated from actual cached OHLCV | Rank is upside, not confidence",
            32,
            799,
            1136,
            "small",
        )
        c.setFillColor(bg)
        c.roundRect(PANEL_X, 62, PANEL_W, 714, 8, stroke=0, fill=1)
        sx, sw = PANEL_X + 12, PANEL_W - 24
        label("PLAN STATUS", sx, 751, 9, teal)
        sy = 729

        def metric(title, value, color=navy, size=19):
            nonlocal sy
            label(title, sx, sy, 8.6)
            label(value, sx, sy - 22, size, color)
            assert pdfmetrics.stringWidth(value, "Bold", size) <= sw, (plan["symbol"], value)
            sy -= 44

        # The requested three primary metrics precede all other plan information.
        metric("FIRST OBJECTIVE", f"${plan['target']['value']:,.2f}", blue)
        metric("ELIGIBLE ENTRY BAND", f"${plan['entry_band'][0]:,.2f}-{plan['entry_band'][1]:,.2f}", size=16)
        metric("SUPPORT-BASED STOP", f"${plan['stop']:,.2f}", red)
        risks = [100 * (value - plan["stop"]) / value for value in plan["entry_band"]]
        metric("PLANNED PRICE RISK", f"{risks[0]:.2f}-{risks[1]:.2f}%", size=16)
        metric("UPSIDE AT ENTRY CEILING", f"{plan['gain_pct']:.2f}%", teal)
        metric("OBJECTIVE / RISK", f"{plan['rr']:.2f}R", size=17)
        c.setStrokeColor(rule)
        c.line(sx, sy + 12, sx + sw, sy + 12)
        sy = paragraph(esc(plan["status"]), sx, sy - 1, sw, "state", 74) - 9
        anchor = plan["anchor"]
        anchor_type = "rebound low" if anchor["type"] == "Major rebound low" else anchor["type"]
        target_type = (
            plan["target"]["type"]
            .replace("Observed rebound high", "rebound high")
            .replace("Observed 63-session high", "63-session high")
        )
        sy = (
            paragraph(
                f"<b>Anchor:</b> ${anchor['value']:,.2f} {esc(anchor_type)} / {anchor['date']}.<br/><b>Target:</b> {esc(target_type)} / {plan['target']['date']}.",
                sx,
                sy,
                sw,
                "side",
                74,
            )
            - 9
        )
        sy = (
            paragraph(
                f"<b>Evidence:</b> {plan['grade']}.<br/><b>Phase/stage:</b> {esc(plan['phase'])}.",
                sx,
                sy,
                sw,
                "side",
                74,
            )
            - 9
        )
        event = plan["event"]
        event_text = (
            (event["date"] + "; " + event["verification"]) if event["date"] else event["verification"]
        )
        sy = paragraph(f"<b>Results:</b> {esc(event_text)}.", sx, sy, sw, "side", 74) - 9
        barriers = (
            ", ".join(f"{b['type']} {b['value']:,.2f}" for b in plan["barriers"]) or "No intervening MA"
        )
        sy = paragraph(f"<b>Overhead before objective:</b> {esc(barriers)}.", sx, sy, sw, "side", 74) - 9
        lookback = min(504, plan["cache_audit"]["rows"])
        sy = paragraph(
            f"<b>Historical drawdown:</b> {plan['drawdown_pct']:.1f}% ({lookback} sessions), {plan['drawdown_peak']} to {plan['drawdown_trough']}.",
            sx,
            sy,
            sw,
            "side",
            74,
        )
        sidebar_audit.append(
            {
                "symbol": plan["symbol"],
                "panel_width": PANEL_W,
                "original_width": OLD_PANEL_W,
                "bottom_text_y": sy,
            }
        )
        label("OBSERVED EVIDENCE / INTERPRETATION", 32, 253, 11, teal)
        y = paragraph(esc(plan["why"]), 32, 238, CHART_W, "note")
        label("ACTIVATION / WHAT WOULD CHANGE THE VIEW", 32, y - 21, 10.5, HexColor("#98600B"))
        paragraph(esc(plan["confirm"]), 32, y - 35, CHART_W, "note")
        c.setStrokeColor(rule)
        c.line(32, 38, 1168, 38)
        label("PRICE DATA: OCT 30, 2026 US CLOSE  |  RESEARCH: NOV 1, 2026 HKT  |  ALL LEVELS USD", 32, 22, 8)
        c.setFont("Body", 9)
        c.setFillColor(muted)
        c.drawRightString(1168, 21, f"{plan['rank'] + 3:02d} / 25")
        c.showPage()
    c.save()
    replacements = PdfReader(BytesIO(buf.getvalue()))
    assert len(replacements.pages) == 20
    source_bytes = SOURCE_PATH.read_bytes()
    source = PdfReader(BytesIO(source_bytes))
    writer = PdfWriter()
    writer.clone_document_from_reader(source)
    chart_readers = []
    for plan, replacement in zip(data["plans"], replacements.pages):
        original = writer.pages[plan["rank"] + 2]
        cloned = replacement.clone(writer)
        original.replace_contents(cloned["/Contents"])
        original[NameObject("/Resources")] = cloned["/Resources"]
        original.pop(NameObject("/Annots"), None)
        # Merge into a writer-owned page so foreign font/resource objects are cloned.
        reader = PdfReader(WORK / f"charts/{plan['rank']:02d}_{plan['symbol']}.pdf")
        chart_readers.append(reader)
        chart = reader.pages[0]
        assert abs(float(chart.mediabox.width) - CHART_W) < 0.01
        original.merge_transformed_page(chart, Transformation().translate(CHART_X, CHART_Y), over=True)
    writer.add_metadata(
        {
            "/Subject": "Chart layout revised November 2, 2026; trade analysis remains as of November 1 with October 30 equity data."
        }
    )
    candidate = WORK / "revised.pdf"
    with candidate.open("wb") as out:
        writer.write(out)
    verify = PdfReader(candidate)
    assert len(verify.pages) == 25
    for i in [0, 1, 2, 23, 24]:
        assert source.pages[i].extract_text() == verify.pages[i].extract_text(), i
    for plan in data["plans"]:
        text = verify.pages[plan["rank"] + 2].extract_text()
        assert "LATEST COMPLETED CLOSE" not in text
        assert "12-SESSION DETAIL" not in text
        assert (
            text.index("FIRST OBJECTIVE")
            < text.index("ELIGIBLE ENTRY BAND")
            < text.index("SUPPORT-BASED STOP")
            < text.index("PLANNED PRICE RISK")
        )
        assert f"{plan['close']:,.2f}" in text, (plan["symbol"], "chart close missing")
        assert f"${plan['stop']:,.2f}" in text
        assert "Volume" in text and "RSI14:" in text
    audit = {
        "source_pdf_sha256": hashlib.sha256(source_bytes).hexdigest(),
        "plans_sha256": hashlib.sha256(PLANS_PATH.read_bytes()).hexdigest(),
        "panel_width_reduction_pct": 30,
        "panels": sidebar_audit,
        "charts": json.loads((WORK / "chart_audit.json").read_text()),
    }
    (WORK / "layout_audit.json").write_text(json.dumps(audit, indent=2))
    print(
        f"Candidate: {candidate}\n25 pages; preserved cover, ranking, methods, events, source pages and bookmarks."
    )
    print(
        f"Plan panel {OLD_PANEL_W} -> {PANEL_W:.1f} pt; lowest panel text {min(r['bottom_text_y'] for r in sidebar_audit):.1f} pt."
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["charts", "build"])
    args = parser.parse_args()
    make_charts() if args.action == "charts" else build_pdf()


if __name__ == "__main__":
    raise SystemExit(main())
