"""Render the offline catalog from publication receipts and local evidence."""
from collections import defaultdict
from html import escape
from pathlib import Path
from urllib.parse import quote

from .backtesting.catalog import FORMATS, report_metadata, study_names
from .paths import output_reference

TARGET = "START-HERE.html"
FAMILY_NAMES = {
    "daily": "Daily",
    "weekly": "Weekly",
    "screens": "Screens",
    "investment-research": "Investment research",
    "backtests": "Backtests",
    "portfolio": "Portfolio",
}


def _label(name):
    return name.replace("-", " ").replace("_", " ")


def _link(label, location, *, primary=False):
    href = quote(Path(location).relative_to("output").as_posix())
    style = ' class="primary"' if primary else ""
    return f'<a href="{href}"{style} title="{escape(location)}">{escape(label)}</a>'


def _evidence_index(root, kind):
    by_id = defaultdict(set)
    for path in sorted((root / "output" / kind).glob("*/*")):
        if path.parent.is_symlink() or not (path.is_dir() or kind == "checks" and path.is_file()):
            continue
        if location := output_reference(path, kind, root):
            by_id[path.name if path.is_dir() else path.stem].add(location)
    return by_id


def _evidence(entry, provenance, root, runs, checks):
    identity = entry["run_id"]
    run = output_reference(provenance.get("run_path") or provenance.get("run"), "runs", root)
    if run is None and len(runs[identity]) == 1:
        run = next(iter(runs[identity]))
    parent = provenance.get("parent_run", "")
    if not run and isinstance(parent, str) and len(runs[parent]) == 1:
        run = next(iter(runs[parent]))
    if run:
        yield ("Run" if Path(run).name == identity else "Source run"), run
    else:
        archived = output_reference(provenance.get("archive_path"), "runs", root)
        original = Path(provenance.get("source") or ".")
        if not archived and original.is_relative_to("output") and ".." not in original.parts:
            archived = (Path("output/runs/published-sources") / original.relative_to("output")).as_posix()
        if archived and (root / archived).is_file():
            yield "Archived original", archived

    check = output_reference(provenance.get("checks_path") or provenance.get("evidence"), "checks", root)
    if check:
        yield "Checks", check
    else:
        for path in sorted(checks[identity]):
            yield "Checks", path


def catalog_html(output, rows, records):
    root = output.parent
    runs, checks = (_evidence_index(root, kind) for kind in ("runs", "checks"))
    names = study_names(root) if any(row["family"] == "backtests" for row in rows) else {}
    provenance = {record["path"]: record.get("provenance", {}) for record in records}
    editions = defaultdict(list)
    for row in rows:
        key = tuple(row[field] for field in ("edition", "family", "title", "status", "draft", "revision"))
        editions[key].append(row)

    topics = set()
    rendered = []
    for key, entries in sorted(editions.items(), key=lambda item: (item[0][0], int(item[0][4]), int(item[0][5])),
                               reverse=True):
        day, family, slug, status, draft, revision = key
        title, topic = _label(slug), FAMILY_NAMES[family]
        views = defaultdict(list)
        evidence = {}
        for entry in sorted(entries, key=lambda row: (row["view"], FORMATS.index(row["format"]))):
            views[entry["view"]].append(_link(entry["format"].upper(), entry["path"],
                                             primary=entry["format"] == "pdf"))
            for label, location in _evidence(entry, provenance[entry["path"]], root, runs, checks):
                evidence[location] = label

        run = next((path for path, label in evidence.items() if label in {"Run", "Source run"}), None)
        if family == "backtests":
            topic, title = names.get(slug, ("Other backtests", title))
            if run:
                manifest = report_metadata(root / run)
                metadata = manifest.get("catalog") or manifest.get("config", {}).get("catalog", {})
                topic, title = metadata.get("topic", topic), metadata.get("title", title)
        elif run:
            workflow = Path(run).parts[2]
            if workflow != family:
                topic = _label(workflow).capitalize()
        topics.add(topic)

        files = "".join(
            f'<div class="files"><span>{escape(_label(view))}</span>{"".join(links)}</div>'
            for view, links in views.items()
        )
        links = " ".join(_link(label, location) for location, label in evidence.items()) or "Unavailable"
        issue = f"Draft {draft}" if status == "draft" else f"Revision {revision}"
        if status == "superseded":
            issue += " · Superseded"
        description = " · ".join(dict.fromkeys((FAMILY_NAMES[family], topic, issue)))
        hidden = " hidden" if status != "current" else ""
        search = " ".join([slug, title, topic, FAMILY_NAMES[family], *views])
        rendered.append(
            f'<tr data-family="{family}" data-topic="{escape(topic)}" data-month="{day[:7]}" '
            f'data-status="{status}" data-search="{escape(search)}"{hidden}>'
            f'<td><time>{day}</time></td><th scope="row">{escape(title)}'
            f'<small>{escape(description)}</small></th>'
            f'<td>{files}</td><td class="evidence">{links}</td></tr>'
        )

    def options(values):
        return "".join(f'<option value="{escape(value)}">{escape(label)}</option>' for value, label in values)

    return (PAGE_START
            + options(FAMILY_NAMES.items()) + TOPIC_FILTER
            + options((topic, topic) for topic in sorted(topics, key=str.casefold)) + MONTH_FILTER
            + options((month, month) for month in sorted({row["edition"][:7] for row in rows}, reverse=True))
            + TABLE_START + "\n".join(rendered) + PAGE_END)


PAGE_START = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Market analysis reports</title>
<style>
:root { color-scheme: light; font-family: "Instrument Sans", system-ui, sans-serif; color: #192d2a; background: #f4f5ef; }
* { box-sizing: border-box; }
body { margin: 0; }
main { max-width: 80rem; margin: auto; padding: clamp(1rem, 4vw, 3.5rem); }
header { border-block: 3px solid #1c574b; padding: 1rem 0; display: flex; flex-wrap: wrap;
         justify-content: space-between; align-items: baseline; gap: .5rem 1.5rem; }
h1 { margin: 0; font-family: "Instrument Serif", Georgia, serif; font-weight: 500; font-size: clamp(2.4rem, 5vw, 4.25rem); }
nav { display: flex; flex-wrap: wrap; gap: .9rem; }
a { color: #165a4e; text-underline-offset: .18em; }
a:hover { color: #0a3830; }
:focus-visible { outline: 2px solid #a34722; outline-offset: 3px; }
form { display: grid; grid-template-columns: 2fr repeat(4, minmax(0, 1fr)); gap: .75rem; margin-top: 1.5rem; }
label { display: grid; align-content: start; gap: .4rem; min-width: 0; font-size: .82rem; font-weight: 650; }
input, select { width: 100%; padding: .6rem .65rem; font: inherit; background: #fff; color: inherit;
                border: 1px solid #83968d; border-radius: .3rem; }
#count, small { color: #4e6258; font-size: .8rem; }
.table { overflow: auto; border: 1px solid #c7d2c8; background: #fff; border-radius: .45rem; }
table { width: 100%; min-width: 42rem; border-collapse: collapse; text-align: left; }
th, td { padding: .8rem .85rem; vertical-align: top; border-bottom: 1px solid #dfe6df; }
thead { background: #e1ebe3; font-size: .83rem; }
th[scope="row"] { width: 44%; font-weight: 650; }
td:first-child { white-space: nowrap; font-variant-numeric: tabular-nums; }
small { display: block; margin-top: .25rem; font-weight: 400; }
.files { display: flex; align-items: baseline; flex-wrap: wrap; gap: .25rem .45rem; margin-bottom: .25rem; }
.files span { flex-basis: 100%; font-size: .78rem; color: #4e6258; }
.files span:empty { display: none; }
.files a, .evidence a { white-space: nowrap; }
a.primary { font-weight: 700; }
.evidence { font-size: .85rem; }
.evidence a { display: inline-block; margin: 0 .45rem .25rem 0; }
@media (max-width: 49rem) {
  form { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  label:first-child { grid-column: 1 / -1; }
}
</style>
</head>
<body>
<main>
<header>
<h1>Market analysis reports</h1>
<nav aria-label="Report indexes">
<a href="reports/index.csv">Publication CSV</a>
<a href="../README.md">Project guide</a>
</nav>
</header>
<form aria-label="Filter reports" autocomplete="off">
<label>Search reports <input id="search" type="search" placeholder="Title, ticker or topic"></label>
<label>Family <select id="family"><option value="">All families</option>"""

TOPIC_FILTER = """</select></label>
<label>Topic <select id="topic"><option value="">All topics</option>"""

MONTH_FILTER = """</select></label>
<label>Edition month <select id="month"><option value="">All months</option>"""

TABLE_START = """</select></label>
<label>Status <select id="status">
<option value="current">Current</option>
<option value="superseded">Superseded</option>
<option value="draft">Drafts</option>
<option value="">All statuses</option>
</select></label>
</form>
<noscript><p>Enable JavaScript to search and filter reports.</p></noscript>
<p id="count" role="status"></p>
<div class="table" tabindex="0" role="region" aria-label="Report editions">
<table>
<thead><tr><th scope="col">Edition</th><th scope="col">Report</th><th scope="col">Files</th><th scope="col">Evidence</th></tr></thead>
<tbody>
"""

PAGE_END = """
</tbody>
</table>
</div>
<script>
const search = document.querySelector("#search");
const filterFields = ["family", "topic", "month", "status"];
const filters = filterFields.map(field => document.getElementById(field));
const words = value => value.toLowerCase().split(/[^a-z0-9]+/).filter(Boolean);
const editions = Array.from(document.querySelectorAll("tbody tr"), row => ({
    row, text: words(row.dataset.search).join(" ")
}));
const count = document.querySelector("#count");

function filterReports() {
    const terms = words(search.value);
    let visible = 0;
    for (const {row, text} of editions) {
        const matches = filterFields.every((field, index) =>
            !filters[index].value || filters[index].value === row.dataset[field]);
        row.hidden = !matches || !terms.every(term => text.includes(term));
        if (!row.hidden) visible++;
    }
    count.textContent = visible === 0 ? "No matching editions" : visible + (visible === 1 ? " edition" : " editions");
}
search.addEventListener("input", filterReports);
filters.forEach(filter => filter.addEventListener("change", filterReports));
document.querySelector("form").addEventListener("submit", event => event.preventDefault());
filterReports();
</script>
</main>
</body>
</html>
"""
