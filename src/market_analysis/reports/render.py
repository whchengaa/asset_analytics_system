"""Render a source-linked Markdown market summary as a paginated PDF."""

from __future__ import annotations

import argparse
import re
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import unquote
from xml.sax.saxutils import escape, quoteattr

from lxml import html
from reportlab.lib import colors
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import (
    BaseDocTemplate,
    Frame,
    HRFlowable,
    KeepTogether,
    Image as ReportImage,
    PageBreak,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, help="Explicit destination for a standalone PDF")
    from ..publications import FAMILIES, publish_file

    parser.add_argument("--family", choices=FAMILIES)
    parser.add_argument("--run-id", help="Source run for a library edition")
    parser.add_argument("--header")
    parser.add_argument("--footer")
    parser.add_argument("--continuous", action="store_true", help="Keep report sections in the normal page flow")
    parser.add_argument("--title")
    parser.add_argument("--edition", help="Report edition shown in the page footer")
    args = parser.parse_args(argv)
    from ..paths import project_output

    source = args.source.resolve()
    if args.output is None and not (args.family and args.edition and args.run_id):
        parser.error("Supply --output, or --family, --edition and --run-id to publish")
    output = project_output(args.output) if args.output is not None else None
    heading = re.search(r"^#\s+(.+)$", source.read_text(encoding="utf-8"), re.MULTILINE)
    args.title = args.title or (heading[1].strip() if heading else source.stem)
    args.header = args.header or args.title
    args.footer = args.footer or args.edition or args.title
    if output:
        from ..paths import OUTPUT_DIR
        if output.parent.parent.parent.resolve() == (OUTPUT_DIR / "reports").resolve() and output.parent.parent.name in FAMILIES:
            parser.error("Use --family, --edition and --run-id to write a managed publication")
        output.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="market-summary-") as temp:
        html_path = Path(temp) / "report.html"
        subprocess.run(
            ["pandoc", str(source), "-f", "markdown", "-t", "html5", "-o", str(html_path)],
            check=True,
        )
        body = html.fragment_fromstring(html_path.read_text(), create_parent="div")

    substitutions = {
        "—": "-",
        "–": "-",
        "−": "-",
        "‑": "-",
        "“": '"',
        "”": '"',
        "‘": "'",
        "’": "'",
        "…": "...",
        "→": "->",
        "≈": "~",
        "×": "x",
        "·": " | ",
    }

    def clean(value: str) -> str:
        for old, new in substitutions.items():
            value = value.replace(old, new)
        return value

    def inline(node) -> str:
        result = escape(clean(node.text or ""))
        for child in node:
            tag = child.tag.lower() if isinstance(child.tag, str) else ""
            content = inline(child)
            if tag in {"b", "strong"}:
                content = f"<b>{content}</b>"
            elif tag in {"em", "i"}:
                content = f"<i>{content}</i>"
            elif tag == "a":
                href = child.get("href", "")
                if not href.startswith(("https://", "http://")):
                    local = Path(unquote(href))
                    local = local if local.is_absolute() else source.parent / local
                    if not local.exists():
                        raise FileNotFoundError(f"Local report citation is missing: {local}")
                    href = str(local.resolve())
                content = f'<link href={quoteattr(href)} color="#166B83">{content}</link>'
            elif tag == "br":
                content = "<br/>"
            elif tag == "code":
                content = f'<font name="Courier" size="8">{content}</font>'
            result += content + escape(clean(child.tail or ""))
        return result.replace("\n", " ")

    styles = getSampleStyleSheet()
    definitions = {
        "Text": dict(
            fontName="Helvetica", fontSize=9.6, leading=13.0, spaceAfter=6.0, textColor=HexColor("#253141")
        ),
        "TitleLocal": dict(
            fontName="Helvetica-Bold",
            fontSize=25,
            leading=29,
            spaceAfter=9,
            textColor=HexColor("#15364D"),
            keepWithNext=True,
        ),
        "Section": dict(
            fontName="Helvetica-Bold",
            fontSize=16,
            leading=20,
            spaceBefore=0,
            spaceAfter=11,
            textColor=HexColor("#155E75"),
            keepWithNext=True,
        ),
        "Subsection": dict(
            fontName="Helvetica-Bold",
            fontSize=11.0,
            leading=14,
            spaceBefore=9,
            spaceAfter=5,
            textColor=HexColor("#1B6175"),
            keepWithNext=True,
        ),
        "Cell": dict(
            fontName="Helvetica", fontSize=8.2, leading=11.1, spaceAfter=0, textColor=HexColor("#253141")
        ),
        "CellHead": dict(
            fontName="Helvetica-Bold", fontSize=8.1, leading=10.6, spaceAfter=0, textColor=colors.white
        ),
        "Reading": dict(
            fontName="Helvetica", fontSize=8.2, leading=11.2, spaceAfter=7, textColor=HexColor("#526274")
        ),
        "MetaLocal": dict(
            fontName="Helvetica", fontSize=8.6, leading=12, spaceAfter=10, textColor=HexColor("#526274")
        ),
    }
    for name, values in definitions.items():
        styles.add(
            ParagraphStyle(name=name, parent=styles["BodyText"], allowWidows=0, allowOrphans=0, **values)
        )

    page_w, page_h = A4
    left = right = 44
    bottom, top = 44, 48
    width = page_w - left - right

    def decorate(canvas, doc):
        canvas.saveState()
        canvas.setStrokeColor(HexColor("#CBD7DF"))
        canvas.setLineWidth(0.45)
        canvas.line(left, page_h - 30, page_w - right, page_h - 30)
        canvas.setFillColor(HexColor("#64748B"))
        canvas.setFont("Helvetica", 7)
        canvas.drawString(left, page_h - 23, clean(args.header))
        canvas.line(left, 31, page_w - right, 31)
        canvas.drawString(left, 19, clean(args.footer))
        canvas.drawRightString(page_w - right, 19, str(doc.page))
        canvas.restoreState()

    class SummaryDoc(BaseDocTemplate):
        def __init__(self):
            super().__init__(
                str(build_path), invariant=1,
                pagesize=A4,
                leftMargin=left,
                rightMargin=right,
                topMargin=top,
                bottomMargin=bottom,
            )
            frame = Frame(
                left,
                bottom,
                width,
                page_h - top - bottom,
                id="main",
                leftPadding=0,
                rightPadding=0,
                topPadding=0,
                bottomPadding=0,
            )
            self.addPageTemplates(PageTemplate(id="main", frames=[frame], onPage=decorate))

    def make_table(node):
        trs = node.xpath(".//tr")
        count = max(len(row.xpath("./th|./td")) for row in trs)
        headings = " ".join(trs[0].itertext()).lower()
        if args.continuous:
            proportions = [1 / count] * count
        elif count == 4:
            proportions = [0.12, 0.29, 0.24, 0.35] if "company" in headings else [0.08, 0.21, 0.34, 0.37]
        elif "asset or index" in headings:
            proportions = [0.29, 0.18, 0.53]
        elif "requested folder" in headings:
            proportions = [0.30, 0.22, 0.48]
        elif "reported measure" in headings:
            proportions = [0.36, 0.22, 0.42]
        elif "scenario" in headings:
            proportions = [0.35, 0.16, 0.49]
        else:
            proportions = [1 / count] * count
        rows = []
        for row in trs:
            rows.append(
                [
                    Paragraph(inline(cell) or " ", styles["CellHead" if cell.tag == "th" else "Cell"])
                    for cell in row.xpath("./th|./td")
                ]
            )
        table = Table(rows, colWidths=[p * width for p in proportions], repeatRows=1, hAlign="LEFT")
        table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), HexColor("#155E75")),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [HexColor("#F1F6F8"), colors.white]),
                    ("GRID", (0, 0), (-1, -1), 0.3, HexColor("#CCD9E1")),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 6),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                    ("TOPPADDING", (0, 0), (-1, -1), 5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ]
            )
        )
        return table

    story = []
    ticker_block = []

    def flush_ticker():
        if ticker_block:
            story.append(KeepTogether(ticker_block.copy()))
            ticker_block.clear()

    def append(flowable):
        (ticker_block if ticker_block else story).append(flowable)

    first_section = True
    for node in body:
        tag = node.tag.lower() if isinstance(node.tag, str) else ""
        if tag in {"h1", "h2", "h3"}:
            flush_ticker()
            title = " ".join(node.itertext())
            if tag == "h2" and not args.continuous:
                if not first_section:
                    story.append(PageBreak())
                first_section = False
            paragraph = Paragraph(
                inline(node), styles[{"h1": "TitleLocal", "h2": "Section", "h3": "Subsection"}[tag]]
            )
            if tag == "h3" and re.match(r"^\d+\.", title):
                ticker_block.append(paragraph)
            else:
                story.append(paragraph)
        elif tag == "figure" or (tag == "p" and node.find(".//img") is not None):
            image_node = node.find(".//img")
            if image_node is None:
                continue
            image_path = Path(unquote(image_node.get("src", "")))
            if not image_path.is_absolute():
                image_path = source.parent / image_path
            if not image_path.is_file():
                raise FileNotFoundError(f"Chart image is missing: {image_path}")
            picture = ReportImage(str(image_path))
            # Initialize ReportLab's lazy image before setting display dimensions;
            # otherwise the first intrinsic-size lookup resets drawWidth to pixels.
            image_width, image_height = picture.imageWidth, picture.imageHeight
            picture.drawWidth = width
            picture.drawHeight = width * image_height / image_width
            append(picture)
            append(Spacer(1, 7))
        elif tag == "p":
            text = inline(node).strip()
            if not text:
                continue
            raw = " ".join(node.itertext()).strip()
            style = (
                "Reading"
                if raw.startswith("Read 3:")
                else "MetaLocal"
                if raw.startswith("25 October,")
                else "Text"
            )
            append(Paragraph(text, styles[style]))
        elif tag == "table":
            append(make_table(node))
            append(Spacer(1, 8))
        elif tag in {"ul", "ol"}:
            for index, li in enumerate(node.xpath("./li"), 1):
                bullet = str(index) + "." if tag == "ol" else "-"
                style = ParagraphStyle(
                    "BulletLocal", parent=styles["Text"], leftIndent=12, firstLineIndent=0, bulletIndent=0
                )
                append(Paragraph(inline(li), style, bulletText=bullet))
        elif tag == "hr":
            append(HRFlowable(width="100%", thickness=0.4, color=HexColor("#CBD7DF")))
    flush_ticker()
    from ..storage import copy_artifact
    with tempfile.TemporaryDirectory(prefix="market-render-") as staging:
        build_path = Path(staging) / "report.pdf"
        doc = SummaryDoc()
        doc.title = clean(args.title)
        doc.author = "Investment Analysis"
        doc.subject = clean(args.title)
        doc.build(story)
        if output is None:
            output = publish_file(build_path, family=args.family, edition=args.edition,
                                  title=args.title, run_id=args.run_id, revise=True)
        else:
            copy_artifact(build_path, output)
    print(output)


if __name__ == "__main__":
    main()
