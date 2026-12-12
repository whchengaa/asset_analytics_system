"""Reader catalog and read-only evidence discovery for archived backtests."""
from collections import defaultdict
import json
import os
from pathlib import Path
import tomllib
from urllib.parse import quote

from ..paths import PROJECT_DIR, find_run

CATALOG = "backtests/README.md"
ROLES = {
    "Summary": ("summary.csv", "summary-statistics.csv", "strategy-aggregates.csv"),
    "Variants": ("scenario-summary.csv", "comparison-results.csv", "allocation-grid.csv", "finalists.csv"),
    "Windows": ("all-window-results.csv", "window-results.csv", "four-year-results.csv", "all_windows.csv"),
    "Trades": ("trades.csv", "base-trades.csv", "audited-trades.csv", "momentum_leader_trades.csv"),
    "Fills": ("fills.csv", "execution-log.csv", "base-fills.csv"),
    "Daily NAV": ("daily_reconciliation.csv", "daily-nav.csv", "base-daily-nav.csv", "equity.csv"),
    "Coverage": ("coverage.json", "coverage-by-year.csv", "cap-coverage.csv", "weekly-coverage.csv"),
    "Events": ("events.csv",),
    "Outcomes": ("outcomes.csv",),
}
LEGACY_METADATA = ("manifest.json", "run.json", "run-details.json", "study-results.json", "results.json")
FORMATS = ("pdf", "html", "md", "xlsx", "csv")


def archived_run(folder):
    """Describe an archived run from recognizable tables without rewriting its evidence."""
    artifacts = {p.name: p for p in folder.iterdir() if p.is_file()}
    roles = {label: path for label, names in ROLES.items() if
             (path := next((name for name in names if name in artifacts), None))}
    metadata = next((name for name in LEGACY_METADATA if name in artifacts), None)
    try:
        raw = json.loads(artifacts[metadata].read_bytes()) if metadata else {}
    except (OSError, ValueError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    return {"schema": 1, "mode": "archived", "workflow": "archived-backtest", "run_id": folder.name,
            "status": "archived", "artifact_roles": roles, "metadata_path": metadata,
            "metadata": raw, "config": raw.get("config", {}), "artifacts": {}}


def report_metadata(folder):
    path = folder / "manifest.json"
    if path.is_file():
        try:
            data = json.loads(path.read_bytes())
        except (OSError, ValueError):
            data = {}
        if isinstance(data, dict) and data.get("artifact_roles"):
            return data
    return archived_run(folder)


def study_names(root):
    config = root / "config/backtests/catalog.toml"
    if not config.is_file():
        config = PROJECT_DIR / "config/backtests/catalog.toml"
    return tomllib.loads(config.read_text(encoding="utf-8"))["studies"]


def catalog_text(directory, rows, records):
    root = directory.parent.parent
    target = directory / CATALOG
    names = study_names(root)
    provenance = {r["path"]: r.get("provenance", {}) for r in records}
    available = {}
    updates = defaultdict(list)

    def link(label, path):
        return f"[{label}]({quote(os.path.relpath(path, target.parent))})"

    for row in rows:
        if row["family"] == "backtests" and row["status"] == "current" and row["format"] == "pdf":
            title = row["title"]
            _, display = names.get(title, ("", title.replace("-", " ").capitalize()))
            for parent in provenance[row["path"]].get("parent_runs", ()):
                if parent != row["run_id"]:
                    updates[parent].append(link(display, root / row["path"]))

    def evidence(row):
        identity = row["run_id"]
        if identity not in available:
            folder = find_run("backtests", identity, root) if Path(identity).name == identity and identity != ".." else None
            available[identity] = (folder, report_metadata(folder)) if folder and folder.is_dir() else (None, {})
        folder, metadata = available[identity]
        if folder:
            links = [link("Run", folder)]
            links.extend(link(label, folder / name) for label, name in metadata["artifact_roles"].items()
                         if (folder / name).is_file())
            companions = updates.get(identity, [])
            return " · ".join(links) + ("<br>Related updates · " + " · ".join(companions) if companions else "")
        original = provenance[row["path"]].get("source")
        if original and Path(original).is_relative_to("output") and ".." not in Path(original).parts:
            source = root / "output/runs/published-sources" / Path(original).relative_to("output")
            if source.is_file():
                return link("Archived original", source)
        return "Run evidence unavailable"

    groups = defaultdict(list)
    editions = defaultdict(list)
    for row in rows:
        if row["family"] == "backtests":
            editions[(row["edition"], row["title"])].append(row)
    for (date, slug), entries in sorted(editions.items(), reverse=True):
        current = [r for r in entries if r["status"] == "current"]
        groups_for_status = {"current": defaultdict(list), "draft": defaultdict(list), "superseded": defaultdict(list)}
        for row in entries:
            groups_for_status[row["status"]][row["view"], row["revision"], row["draft"], row["run_id"]].append(row)
        if current:
            main = next((row for row in current if not row["view"]), current[0])
            evidence(main)
            manifest = available[main["run_id"]][1]
            metadata = manifest.get("catalog") or manifest.get("config", {}).get("catalog", {})
            topic, title = names.get(slug, ("Other backtests", slug.replace("-", " ")))
            topic, title = metadata.get("topic", topic), metadata.get("title", title)
        else:
            topic, title = names.get(slug, ("Other backtests", slug.replace("-", " ")))
        for state, variants in groups_for_status.items():
            ordered = sorted(variants.items(), key=lambda v: (v[0][0], -int(v[0][1]), -int(v[0][2])))
            sections = []
            for (view, revision, draft, _), files in ordered:
                label = (view.replace("-", " ").capitalize() + " " if view else "")
                label += f"draft {int(draft):02}" if draft != "0" else f"r{int(revision):02}"
                files = sorted(files, key=lambda f: FORMATS.index(f["format"]))
                formats = " · ".join(link(f["format"].upper(), root / f["path"]) for f in files)
                sections.append((f"{label.strip()} · {formats}", evidence(files[0])))
            if state == "current" and sections:
                # Views are independent editions. Preserve each source when revisions use different runs.
                groups[topic].append((date, title, "<br>".join(s[0] for s in sections),
                                      "<br>".join(dict.fromkeys(s[1] for s in sections))))
            elif sections:
                groups[{"superseded": "Revision history", "draft": "Drafts"}[state]].extend(
                    (date, title, publications, sources) for publications, sources in sections
                )

    lines = ["# Backtest results catalog", "", "Browse current reports by topic. Revision history and drafts appear below.",
             f"{link('Publication index', directory / 'index.csv')}", ""]
    for topic in sorted(groups, key=lambda name: (name in {"Revision history", "Drafts"}, name)):
        lines.extend([f"## {topic}", "", "| Edition | Study | Editions and files | Evidence |",
                      "| --- | --- | --- | --- |"])
        for entry in groups[topic]:
            lines.append("| " + " | ".join(str(value).replace("|", "\\|").replace("\n", " ") for value in entry) + " |")
        lines.append("")
    return "\n".join(lines)
