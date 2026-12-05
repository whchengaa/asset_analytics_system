"""Preserved dated research/report recipe."""
from __future__ import annotations


from market_analysis.reports.recipe_replay import publish_recipe, replay_job


@replay_job('weekly-market-summary-2026-10-27')
def main(work):
    from market_analysis.paths import OUTPUT_DIR
    from pathlib import Path
    from lxml import html
    from xml.sax.saxutils import escape, quoteattr
    import subprocess, re, unicodedata
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.units import inch
    from reportlab.platypus import (
        BaseDocTemplate,
        Frame,
        PageTemplate,
        Paragraph,
        Spacer,
        Table,
        TableStyle,
        ListFlowable,
        ListItem,
        HRFlowable,
        KeepTogether,
        PageBreak,
        Image as ReportImage,
    )
    from reportlab.lib.colors import HexColor

    name = "weekly_market_summary_2026-10-19_to_2026-10-23_outlook_2026-10-26_to_2026-10-30"
    md = OUTPUT_DIR / "runs/published-sources/markdown" / (name + ".md")
    out = work / (name + ".pdf")
    out.parent.mkdir(parents=True, exist_ok=True)
    htmlpath = work / "report.html"
    htmlpath.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "pandoc",
            str(md),
            "-f",
            "markdown",
            "-t",
            "html5",
            "--standalone",
            "--metadata",
            "title=Weekly Market Review and Conditional Buy Watchlist",
            "-o",
            str(htmlpath),
        ],
        check=True,
    )
    docroot = html.parse(str(htmlpath))
    body = docroot.find(".//body")
    MAP = {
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
        "€": "EUR ",
        "≤": "<=",
        "≥": ">=",
        "×": "x",
        "•": "-",
    }

    def clean(s):
        for a, b in MAP.items():
            s = s.replace(a, b)
        s = unicodedata.normalize("NFKD", s)
        return "".join(ch for ch in s if ord(ch) < 128)

    def inline(node):
        parts = []
        if node.text:
            parts.append(escape(clean(node.text)))
        for c in node:
            tag = c.tag.lower() if isinstance(c.tag, str) else ""
            content = inline(c)
            if tag in ("strong", "b"):
                content = f"<b>{content}</b>"
            elif tag in ("em", "i"):
                content = f"<i>{content}</i>"
            elif tag == "code":
                content = f'<font name="Courier" size="7.6">{content}</font>'
            elif tag == "a":
                href = clean(c.get("href", ""))
                # Resolve relative local references from the Markdown file's directory.
                if (
                    href
                    and not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", href)
                    and not href.startswith(("/", "#"))
                ):
                    href = str((md.parent / href).resolve())
                content = f'<link href={quoteattr(href)} color="#176B87">{content}</link>'
            elif tag == "br":
                content = "<br/>"
            parts.append(content)
            if c.tail:
                parts.append(escape(clean(c.tail)))
        return "".join(parts).replace("\n", " ")

    styles = getSampleStyleSheet()
    styles.add(
        ParagraphStyle(
            name="BodyCustom",
            parent=styles["BodyText"],
            fontName="Helvetica",
            fontSize=9.3,
            leading=12.8,
            textColor=HexColor("#202936"),
            spaceBefore=3.0,
            spaceAfter=5.4,
            allowWidows=0,
            allowOrphans=0,
            splitLongWords=1,
        )
    )
    styles.add(
        ParagraphStyle(
            name="TitleCustom",
            parent=styles["Title"],
            fontName="Helvetica-Bold",
            fontSize=23,
            leading=27,
            textColor=HexColor("#15364D"),
            spaceAfter=7,
            keepWithNext=True,
        )
    )
    styles.add(
        ParagraphStyle(
            name="H2Custom",
            parent=styles["Heading2"],
            fontName="Helvetica-Bold",
            fontSize=15,
            leading=18,
            textColor=HexColor("#155E75"),
            spaceBefore=13,
            spaceAfter=6,
            keepWithNext=True,
        )
    )
    styles.add(
        ParagraphStyle(
            name="H3Custom",
            parent=styles["Heading3"],
            fontName="Helvetica-Bold",
            fontSize=11,
            leading=14,
            textColor=HexColor("#24677A"),
            spaceBefore=9,
            spaceAfter=4,
            keepWithNext=True,
        )
    )
    styles.add(
        ParagraphStyle(
            name="H4Custom",
            parent=styles["Heading4"],
            fontName="Helvetica-Bold",
            fontSize=9.5,
            leading=12,
            textColor=HexColor("#334155"),
            spaceBefore=7,
            spaceAfter=3,
            keepWithNext=True,
        )
    )
    styles.add(
        ParagraphStyle(
            name="TableCustom",
            parent=styles["BodyText"],
            fontName="Helvetica",
            fontSize=7.7,
            leading=10.1,
            textColor=HexColor("#202936"),
            spaceAfter=0,
            splitLongWords=1,
        )
    )
    styles.add(
        ParagraphStyle(
            name="TableHeadCustom",
            parent=styles["BodyText"],
            fontName="Helvetica-Bold",
            fontSize=7.5,
            leading=9.7,
            textColor=colors.white,
            spaceAfter=0,
            splitLongWords=1,
        )
    )
    styles.add(
        ParagraphStyle(
            name="SmallCustom",
            parent=styles["BodyText"],
            fontName="Helvetica-Oblique",
            fontSize=7.4,
            leading=9.5,
            textColor=HexColor("#546273"),
            spaceBefore=2,
            spaceAfter=5,
        )
    )
    PAGE_W, PAGE_H = letter
    LEFT = 0.62 * inch
    RIGHT = 0.62 * inch
    TOP = 0.62 * inch
    BOTTOM = 0.62 * inch
    avail = PAGE_W - LEFT - RIGHT

    def decorate(canvas, doc):
        canvas.saveState()
        canvas.setStrokeColor(HexColor("#D8E1E8"))
        canvas.setLineWidth(0.5)
        canvas.line(LEFT, PAGE_H - 0.39 * inch, PAGE_W - RIGHT, PAGE_H - 0.39 * inch)
        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(HexColor("#64748B"))
        canvas.drawString(LEFT, PAGE_H - 0.31 * inch, "WEEKLY MARKET REVIEW  |  OCT 19-23, 2026")
        canvas.line(LEFT, 0.42 * inch, PAGE_W - RIGHT, 0.42 * inch)
        canvas.drawString(LEFT, 0.25 * inch, "Research snapshot: October 24, 2026  |  HKT")
        canvas.drawRightString(PAGE_W - RIGHT, 0.25 * inch, str(doc.page))
        canvas.restoreState()

    class ReportDoc(BaseDocTemplate):
        def __init__(self, path, **kw):
            super().__init__(
                path,
                pagesize=letter,
                leftMargin=LEFT,
                rightMargin=RIGHT,
                topMargin=TOP,
                bottomMargin=BOTTOM,
                **kw,
            )
            frame = Frame(
                LEFT,
                BOTTOM,
                avail,
                PAGE_H - TOP - BOTTOM,
                id="normal",
                leftPadding=0,
                rightPadding=0,
                topPadding=7,
                bottomPadding=5,
            )
            self.addPageTemplates([PageTemplate(id="main", frames=[frame], onPage=decorate)])

    def get_table(node):
        trs = node.xpath(".//tr")
        if not trs:
            return None
        rows = []
        ncols = 0
        for ri, tr in enumerate(trs):
            cells = []
            for cell in tr.xpath("./th|./td"):
                text = inline(cell).strip()
                # Empty table-cell content is avoided because ReportLab tables need a flowable.
                cells.append(
                    Paragraph(
                        text or " ",
                        styles["TableHeadCustom"]
                        if cell.tag.lower() == "th" or "header" in (tr.get("class") or "")
                        else styles["TableCustom"],
                    )
                )
            ncols = max(ncols, len(cells))
            rows.append(cells)
        if ncols == 0:
            return None
        # Tailor column widths to the type of content while keeping all tables on the page.
        headers = " ".join(" ".join(c.itertext()) for c in trs[0].xpath("./th|./td")).lower()
        if ncols == 1:
            widths = [avail]
        elif ncols == 2:
            widths = [1.27 * inch, avail - 1.27 * inch]
        elif ncols == 3:
            if "measure" in headers:
                widths = [2.15 * inch, 2.65 * inch, avail - 4.80 * inch]
            elif "company" in headers:
                widths = [0.75 * inch, 3.0 * inch, avail - 3.75 * inch]
            elif "hypothesis" in headers:
                widths = [2.25 * inch, 0.82 * inch, avail - 3.07 * inch]
            elif "outcome" in headers:
                widths = [1.5 * inch, 1.55 * inch, avail - 3.05 * inch]
            else:
                widths = [1.55 * inch, 2.65 * inch, avail - 4.20 * inch]
        elif ncols == 4:
            if "original rank" in headers:
                widths = [0.60 * inch, 0.65 * inch, 1.42 * inch, avail - 2.67 * inch]
            else:
                widths = [1.2 * inch, 1.45 * inch, 2.55 * inch, avail - 5.20 * inch]
        elif ncols == 5:
            widths = [0.40 * inch, 0.60 * inch, 1.13 * inch, 3.30 * inch, avail - 5.43 * inch]
        else:
            widths = [avail / ncols] * ncols
        for row in rows:
            row.extend([Paragraph(" ", styles["TableCustom"])] * (ncols - len(row)))
        t = Table(rows, colWidths=widths, repeatRows=1, hAlign="LEFT", splitByRow=1)
        t.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), HexColor("#155E75")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [HexColor("#F5F8FA"), colors.white]),
                    ("GRID", (0, 0), (-1, -1), 0.35, HexColor("#D6E0E7")),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 4),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ]
            )
        )
        return t

    story = []
    for el in body:
        tag = el.tag.lower() if isinstance(el.tag, str) else ""
        if tag in ("h1", "h2", "h3", "h4"):
            if tag == "h2" and (
                " ".join("".join(el.itertext()).split()).startswith(
                    "Methodology, definitions and limitations"
                )
                or " ".join("".join(el.itertext()).split()).startswith("Top 10 coming-week tickers")
                or " ".join("".join(el.itertext()).split()).startswith("Sector analysis:")
            ):
                story.append(PageBreak())
            if tag == "h3" and " ".join("".join(el.itertext()).split()) in {
                "Coming-week charts",
                "Past-week repair/watch charts",
            }:
                story.append(PageBreak())
            level = int(tag[1])
            style = {1: "TitleCustom", 2: "H2Custom", 3: "H3Custom", 4: "H4Custom"}[level]
            story.append(Paragraph(inline(el).strip(), styles[style]))
        elif tag == "figure" or (tag == "p" and el.find(".//img") is not None):
            from urllib.parse import unquote

            image_node = el.find(".//img")
            if image_node is None:
                continue
            image_path = Path(unquote(image_node.get("src", "")))
            if not image_path.is_absolute():
                image_path = md.parent / image_path
            picture = ReportImage(str(image_path))
            height = avail * picture.imageHeight / picture.imageWidth
            picture.drawWidth = avail
            picture.drawHeight = height
            caption_node = el.find(".//figcaption")
            caption = (
                inline(caption_node) if caption_node is not None else escape(clean(image_node.get("alt", "")))
            )
            elements = [picture]
            if caption:
                elements.append(Paragraph(caption, styles["SmallCustom"]))
            elements.append(Spacer(1, 5))
            if story and isinstance(story[-1], Paragraph) and story[-1].style.name == "H3Custom":
                heading = story.pop()
                heading._ticker_start = image_path.stem.split("_daily")[0]
                story.extend([heading, *elements])
            else:
                story.append(KeepTogether(elements))
        elif tag == "p":
            text = inline(el).strip()
            if not text:
                continue
            if text.startswith("Review:"):
                style = ParagraphStyle(
                    "Meta",
                    parent=styles["BodyCustom"],
                    fontSize=8.1,
                    leading=11,
                    textColor=HexColor("#526274"),
                    spaceAfter=10,
                )
                story.append(Paragraph(text, style))
            elif len(text) < 220 and text.startswith("HKT ="):
                story.append(Paragraph(text, styles["SmallCustom"]))
            elif text.startswith("*Also selected") or text.startswith("*The report"):
                story.append(Paragraph(text, styles["SmallCustom"]))
            else:
                story.append(Paragraph(text, styles["BodyCustom"]))
        elif tag == "table":
            t = get_table(el)
            if t:
                if len(t._colWidths) == 5:
                    story.append(KeepTogether([Spacer(1, 3), t, Spacer(1, 7)]))
                else:
                    story.extend([Spacer(1, 3), t, Spacer(1, 7)])
        elif tag in ("ul", "ol"):
            items = []
            for li in el.xpath("./li"):
                p = Paragraph(inline(li).strip(), styles["BodyCustom"])
                items.append(ListItem(p, leftIndent=8))
            if items:
                ordered = tag == "ol"
                if (
                    not ordered
                    and story
                    and isinstance(story[-1], Paragraph)
                    and story[-1].style.name == "H3Custom"
                ):
                    heading = story.pop()
                    first = ListFlowable(
                        items[:1],
                        bulletType="bullet",
                        start="-",
                        leftIndent=18,
                        bulletFontName="Helvetica",
                        bulletFontSize=8,
                        bulletColor=HexColor("#155E75"),
                        spaceBefore=1,
                        spaceAfter=0,
                    )
                    story.append(KeepTogether([heading, first]))
                    items = items[1:]
                if items:
                    story.append(
                        ListFlowable(
                            items,
                            bulletType="1" if ordered else "bullet",
                            start="1" if ordered else "-",
                            leftIndent=18,
                            bulletFontName="Helvetica",
                            bulletFontSize=8,
                            bulletColor=HexColor("#155E75"),
                            spaceBefore=1,
                            spaceAfter=5,
                        )
                    )
        elif tag == "hr":
            story.extend(
                [
                    Spacer(1, 4),
                    HRFlowable(width="100%", thickness=0.6, color=HexColor("#D6E0E7")),
                    Spacer(1, 5),
                ]
            )
        elif tag == "blockquote":
            story.append(Paragraph(inline(el).strip(), styles["SmallCustom"]))
    grouped = []
    pending = []

    def flush_ticker():
        if pending:
            grouped.append(KeepTogether(list(pending)))
            pending.clear()

    for flowable in story:
        if getattr(flowable, "_ticker_start", None):
            flush_ticker()
            pending.append(flowable)
        elif isinstance(flowable, PageBreak) or (
            isinstance(flowable, Paragraph)
            and flowable.style.name in {"TitleCustom", "H2Custom", "H3Custom", "H4Custom"}
        ):
            flush_ticker()
            grouped.append(flowable)
        elif pending:
            pending.append(flowable)
        else:
            grouped.append(flowable)
    flush_ticker()
    ReportDoc(
        str(out), title="Weekly Market Review and Conditional Buy Watchlist", author="Investment Analysis"
    ).build(grouped)
    print(out)
    print(publish_recipe(work, out, family="weekly", edition="2026-10-27", title="weekly-market-summary"))


if __name__ == "__main__":
    raise SystemExit(main())
