"""Publish a watchlist brief and its machine-readable evidence."""

import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from filelock import FileLock
import pandas as pd

from ..assets import sha256
from ..paths import run_root
from ..publications import publish_file
from ..storage import atomic_csv
from ..utils import atomic_json


def summary(result):
    changes, meta = result.changes, result.manifest
    symbols = meta["requested_symbols"] or sorted(set(changes.symbol) - {""})
    records = []
    for symbol in symbols:
        group = changes[changes.symbol == symbol]
        counts = group.activity.value_counts()
        comparable = group.dropna(subset=["change_shares"])
        status = (
            "compared"
            if len(comparable)
            else (
                "unresolved share comparison"
                if len(group)
                else "no holding in comparable filings"
                if symbol in meta["mapped_symbols"] and meta["eligible_owners"]
                else "unresolved or outside coverage"
            )
        )
        records.append(
            dict(
                symbol=symbol,
                added=int(counts.get("newly reported", 0) + counts.get("increased", 0)),
                trimmed=int(counts.get("reduced", 0) + counts.get("no longer reported", 0)),
                unchanged=int(counts.get("unchanged", 0)),
                unresolved=len(group) - len(comparable),
                status=status,
            )
        )
    return pd.DataFrame(records, columns=["symbol", "added", "trimmed", "unchanged", "unresolved", "status"])


def render(path, result, by_symbol):
    from reportlab.lib.colors import HexColor
    from reportlab.lib.pagesizes import letter
    from reportlab.pdfgen.canvas import Canvas
    from reportlab.lib.utils import simpleSplit

    c = Canvas(str(path), pagesize=letter, invariant=1)
    m = result.manifest
    owner_type = "managers" if m["source"] == "sec-13f" else "fund series"
    label = "SEC Form 13F" if m["source"] == "sec-13f" else "SEC Form N-PORT"
    c.setTitle(f"{label} watchlist activity | {m['quarter']}")
    left, right, width = 46, 566, 520
    ink, muted, accent = [HexColor(v) for v in ("#172d3b", "#49616d", "#12746c")]
    page = 0

    def header():
        nonlocal page
        page += 1
        c.setFillColor(accent)
        c.setFont("Helvetica-Bold", 10)
        c.drawString(left, 750, f"{label.upper()}    /    {m['quarter']}")
        c.setFillColor(ink)
        c.setFont("Helvetica-Bold", 24)
        c.drawString(left, 714, "Watchlist holdings changes")
        c.setFillColor(muted)
        c.setFont("Helvetica", 9)
        c.drawString(left, 36, "Institutional portfolio disclosures")
        c.drawRightString(right, 36, str(page))
        return 685

    y = header()

    def paragraph(value):
        nonlocal y
        c.setFillColor(ink)
        c.setFont("Helvetica", 10)
        for line in simpleSplit(value, "Helvetica", 10, width):
            if y < 70:
                c.showPage()
                y = header()
                c.setFillColor(ink)
                c.setFont("Helvetica", 10)
            c.drawString(left, y, line)
            y -= 15
        y -= 8

    def heading(value):
        nonlocal y
        c.setFillColor(accent)
        c.setFont("Helvetica-Bold", 13)
        c.drawString(left, y, value)
        y -= 19

    paragraph(
        f"Available through {m['as_of'][:19].replace('T', ' ')} UTC. The archive contains "
        f"{m['observed_owners']} {owner_type} in this comparison window. "
        f"{len(m['eligible_owners'])} have comparable filings for both quarters. "
        f"{m['excluded']} were excluded. {len(result.gaps)} owner-quarter observations have coverage gaps. "
        f"The watchlist contains {len(by_symbol)} enabled U.S. equities."
    )
    paragraph(
        "Changes compare split-adjusted reported shares. The underlying trades, execution prices and "
        "intra-quarter reversals cannot be determined from period-end holdings. The detail CSV links each comparison to both filings."
    )
    heading("Largest reported share changes")
    ranked = result.changes.dropna(subset=["change_shares"]).copy()
    ranked = ranked[ranked.change_shares.ne(0)]
    ranked["magnitude"] = ranked.change_shares.abs()
    for row in ranked.sort_values(["magnitude", "symbol"], ascending=[False, True]).head(6).itertuples():
        c.setFillColor(ink)
        c.setFont("Helvetica", 9)
        name = str(row.manager)
        while c.stringWidth(name, "Helvetica", 9) > 280:
            name = name[:-1]
        c.drawString(left, y, row.symbol)
        c.drawString(left + 65, y, name)
        c.drawRightString(right, y, f"{row.change_shares:+,.0f} shares")
        y -= 15
    if ranked.empty:
        paragraph("No verified changes in this sample.")
    y -= 12

    def table_head():
        nonlocal y
        heading("Managers by stock" if m["source"] == "sec-13f" else "Fund series by stock")
        c.setFont("Helvetica-Bold", 9)
        c.setFillColor(muted)
        c.drawString(left, y, "Symbol")
        for x, name in zip((265, 365, 459, 566), ("Added", "Trimmed", "Unchanged", "Unresolved")):
            c.drawRightString(x, y, name)
        y -= 8
        c.setStrokeColor(HexColor("#c2d2d2"))
        c.line(left, y, right, y)
        y -= 14

    table_head()
    for r in by_symbol[by_symbol.status.isin(["compared", "unresolved share comparison"])].itertuples():
        if y < 85:
            c.showPage()
            y = header()
            table_head()
        c.setFillColor(ink)
        c.setFont("Helvetica", 9)
        c.drawString(left, y, r.symbol)
        for x, n in zip((265, 365, 459, 566), (r.added, r.trimmed, r.unchanged, r.unresolved)):
            c.drawRightString(x, y, str(n))
        y -= 15
    if y < 130:
        c.showPage()
        y = header()
    y -= 10
    for status, title in (
        ("no holding in comparable filings", "No reported holding in either eligible portfolio period"),
        ("unresolved or outside coverage", "Insufficient evidence to identify a holding"),
    ):
        names = by_symbol.loc[by_symbol.status.eq(status), "symbol"].tolist()
        if not names:
            continue
        lines = simpleSplit(", ".join(names), "Helvetica", 10, width)
        if y < 90 + 15 * len(lines):
            c.showPage()
            y = header()
        heading(title)
        paragraph(", ".join(names))
    c.save()


def publish(project, result):
    m = result.manifest
    by_symbol = summary(result)
    with TemporaryDirectory() as tmp:
        scratch = Path(tmp)
        outputs = {
            "changes.csv": result.changes,
            "watchlist.csv": by_symbol,
            "coverage.csv": result.gaps,
            "mappings.csv": pd.DataFrame(result.mappings, columns=["date", "cusip", "symbol", "source"]),
        }
        for filename, data in outputs.items():
            atomic_csv(data, scratch / filename, index=False)
        render(scratch / "report.pdf", result, by_symbol)
        hashes = {p.name: sha256(p) for p in sorted(scratch.iterdir())}
        identity = json.dumps([m, hashes], sort_keys=True).encode()
        run_id = f"{m['source']}-{m['quarter']}-" + hashlib.sha256(identity).hexdigest()[:16]
        parent = run_root("fund-activity", project)
        parent.mkdir(parents=True, exist_ok=True)
        dest = parent / run_id
        from ..storage import copy_artifact

        with FileLock(str(parent / ".report.lock")):
            dest.mkdir(exist_ok=True)
            for filename, digest in hashes.items():
                target = dest / filename
                if target.exists() and sha256(target) != digest:
                    raise ValueError(f"Report checksum conflict: {target}")
                if not target.exists():
                    copy_artifact(scratch / filename, target)
            atomic_json(dest / "run.json", {**m, "files": hashes, "run_id": run_id})
            out = publish_file(
                dest / "report.pdf",
                family="investment-research",
                edition=m["as_of"][:10],
                title=f"{m['source']} watchlist {m['quarter']}",
                run_id=run_id,
                root=project,
                revise=True,
                provenance={"run": str(dest.relative_to(project))},
            )
    return {
        "run": str(dest),
        "publication": str(out),
        "compared_owners": len(m["eligible_owners"]),
        "watchlist_size": len(by_symbol),
        "details": len(result.changes),
    }
