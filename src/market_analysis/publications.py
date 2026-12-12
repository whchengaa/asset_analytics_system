"""Report editions and their rebuildable, reader-facing index."""
from contextlib import nullcontext
import csv
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import re
import tempfile

from filelock import FileLock

from .assets import sha256
from .paths import PROJECT_DIR, output_reference
from .publication_catalog import TARGET, catalog_html
from .storage import atomic_text, copy_artifact
from .utils import atomic_json

FAMILIES = ("daily", "weekly", "screens", "investment-research", "backtests", "portfolio")
FORMATS = {".pdf", ".md", ".html", ".xlsx", ".csv"}
FIELDS = ("family", "edition", "title", "view", "draft", "revision", "status",
          "format", "path", "run_id", "sha256")


def slug(value):
    text = re.sub(r"[^a-z0-9]+", "-", str(value).lower()).strip("-")
    if not text:
        raise ValueError("A report name must contain letters or digits")
    return text


def _edition(value):
    text = str(value)
    if re.fullmatch(r"\d{4}-\d{2}", text):
        date.fromisoformat(text + "-01")
    elif date.fromisoformat(text).isoformat() != text:
        raise ValueError("Use an ISO edition date")
    return text


def _records(directory):
    return [json.loads(p.read_bytes()) for p in sorted(directory.glob(".catalog/*/*.json"))]


def _index_rows(records):
    records = sorted(records, key=lambda r: (r["edition"], r["family"], r["title"], r["view"],
                                             r["revision"], r["format"]))
    newest = {}
    for row in records:
        key = (row["family"], row["edition"], row["title"], row["view"])
        if not row["draft"]:
            newest[key] = max(newest.get(key, 0), row["revision"])
    for row in records:
        key = (row["family"], row["edition"], row["title"], row["view"])
        status = "draft" if row["draft"] else "current" if newest[key] == row["revision"] else "superseded"
        yield {field: str(status if field == "status" else row[field]) for field in FIELDS}


def _write_index(directory):
    records = _records(directory)
    rows = list(_index_rows(records))
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="", dir=directory, delete=False) as out:
        tmp = Path(out.name)
        try:
            writer = csv.DictWriter(out, fieldnames=FIELDS)
            writer.writeheader()
            writer.writerows(rows)
            out.flush()
            os.replace(tmp, directory / "index.csv")
        finally:
            tmp.unlink(missing_ok=True)
    return records


def _write_catalog(directory, records):
    from .backtesting.catalog import CATALOG, catalog_text

    atomic_text(directory / CATALOG, catalog_text(directory, list(_index_rows(records)), records))


def _refresh_index(directory, family):
    records = _write_index(directory)
    output = directory.parent
    atomic_text(output / TARGET, catalog_html(output, list(_index_rows(records)), records))
    if family == "backtests":
        _write_catalog(directory, records)
    return records


def _inspect_format(source, ext):
    if not source.stat().st_size:
        raise ValueError("Cannot publish an empty file")
    if ext == ".pdf":
        from pypdf import PdfReader
        pages = len(PdfReader(source).pages)
        if not pages:
            raise ValueError("Cannot publish a PDF with zero pages")
        return {"pages": pages}
    if ext == ".xlsx":
        from zipfile import ZipFile
        with ZipFile(source) as workbook:
            if not {"[Content_Types].xml", "xl/workbook.xml"}.issubset(workbook.namelist()):
                raise ValueError("Missing required workbook parts")
    return {}


def publish_file(source_path, *, family, edition, title, run_id, view="", draft=0, revision=None,
                 revise=False, replace_existing=False, root=PROJECT_DIR, provenance=None, portable=False,
                 redirects=None, _locked=False):
    """Install the file, commit its receipt, then refresh the index under a writer lock.

    Replaying identical content repairs an interrupted receipt/index write. Explicit
    replacement is restricted to an existing edition owned by the supplied run.
    """
    source = Path(source_path).absolute()
    requested_root = Path(root).absolute()
    root = requested_root.resolve()
    if source.is_relative_to(requested_root):
        source = root / source.relative_to(requested_root)
    directory = root / "output/reports"
    directory.mkdir(parents=True, exist_ok=True)
    ext = source.suffix.lower()
    if family not in FAMILIES or ext not in FORMATS or not run_id or not str(run_id).strip():
        raise ValueError("Supply a valid report family, supported format and source run ID")
    if type(draft) is not int or draft < 0 or (revision is not None and (type(revision) is not int or revision < 1)):
        raise ValueError("Invalid draft or revision number")
    if draft and revision not in (None, 1):
        raise ValueError("Draft number identifies the draft edition")
    if revise and replace_existing:
        raise ValueError("Choose a new revision or an in-place replacement")
    edition = _edition(edition)
    title = slug(title)
    view = slug(view) if view else ""
    base = "_".join(filter(None, (edition, title, view)))
    folder = directory / family / edition[:4]
    if portable and ext in {".md", ".html"}:
        from .report_links import portable_text

        with tempfile.TemporaryDirectory() as scratch:
            rendered = Path(scratch) / source.name
            rendered.write_text(portable_text(source, folder, redirects), encoding="utf-8")
            return publish_file(rendered, family=family, edition=edition, title=title, run_id=run_id,
                                view=view, draft=draft, revision=revision, revise=revise, root=root,
                                replace_existing=replace_existing,
                                provenance={**(provenance or {}), "source_sha256": sha256(source),
                                            "original_links_relative_to": os.path.relpath(source.parent, root)},
                                _locked=_locked)
    digest = sha256(source)
    with (nullcontext() if _locked else FileLock(str(directory / ".publication.lock"))):
        records = [r for r in _records(directory) if (r["family"], r["edition"], r["title"], r["view"], r["draft"])
                   == (family, edition, title, view, draft)]
        editions = [r for r in records if r["format"] == ext[1:]]
        if revision is None:
            siblings = [r["revision"] for r in records if r["run_id"] == str(run_id)]
            revision = max(siblings or [r["revision"] for r in records], default=1)
            occupied = next((r for r in editions if r["revision"] == revision), None)
            if occupied and occupied["sha256"] != digest and revise and not draft:
                revision = max(r["revision"] for r in records) + 1
        previous = next((r for r in editions if r["revision"] == revision), None)
        if replace_existing and (previous is None or previous["run_id"] != str(run_id)):
            raise ValueError("In-place replacement requires a publication from the specified run")
        if previous and previous["sha256"] == digest:
            dest = root / previous["path"]
            if not dest.is_file() or sha256(dest) != digest:
                raise ValueError(f"Publication checksum mismatch: {dest}")
            if previous["run_id"] == str(run_id):
                references = {key: provenance[key] for key in ("run_path", "checks_path")
                              if provenance and provenance.get(key)}
                metadata = {**previous.get("provenance", {}), **references}
                if metadata != previous.get("provenance", {}):
                    receipt = directory / ".catalog" / family / (dest.name + ".json")
                    atomic_json(receipt, {**previous, "provenance": metadata})
            if not _locked:
                _refresh_index(directory, family)
            return dest
        suffix = f"_draft-{draft:02d}" if draft else f"_r{revision:02d}" if revision > 1 else ""
        name = base + suffix + ext
        dest = folder / name
        receipt = directory / ".catalog" / family / (name + ".json")
        if replace_existing:
            if previous["path"] != dest.relative_to(root).as_posix() or not dest.is_file():
                raise ValueError(f"Missing or unexpected publication destination: {dest}")
            current = sha256(dest)
            if current not in {previous["sha256"], digest}:
                raise ValueError(f"Publication has changed outside the catalog: {dest}")
            details = _inspect_format(source, ext)
            if current != digest:
                copy_artifact(source, dest)
            if sha256(dest) != digest:
                raise ValueError(f"Source changed while replacing {source}")
            atomic_json(receipt, {**previous, "sha256": digest, "details": details,
                                  "updated_at": datetime.now(timezone.utc).isoformat(),
                                  "provenance": {**previous.get("provenance", {}), **(provenance or {}),
                                                 "replaced_sha256": previous["sha256"]}})
            if not _locked:
                _refresh_index(directory, family)
            return dest
        if receipt.exists() or (dest.exists() and sha256(dest) != digest):
            raise FileExistsError(f"Different content already owns {dest}. Select a view or revision.")
        format_details = _inspect_format(source, ext)
        if not dest.exists():
            copy_artifact(source, dest)
        if sha256(dest) != digest:
            raise ValueError(f"Source changed while publishing {source}")
        record = dict(family=family, edition=edition, title=title, view=view, draft=draft, revision=revision,
                      format=ext[1:], path=dest.relative_to(root).as_posix(), run_id=str(run_id), sha256=digest,
                      recorded_at=datetime.now(timezone.utc).isoformat(), details=format_details, provenance=provenance or {})
        atomic_json(receipt, record)
        if not _locked:
            _refresh_index(directory, family)
    return dest


def publish_formats(paths, *, family, edition, title, run_id, root=PROJECT_DIR, provenance=None):
    """Publish a report's companion formats under one revision, regardless of input order."""
    from .report_links import portable_text

    root = Path(root).resolve()
    directory = root / "output/reports"
    edition, title = _edition(edition), slug(title)
    folder = directory / family / edition[:4]
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp, FileLock(str(directory / ".publication.lock")):
        records = [r for r in _records(directory)
                   if (r["family"], r["edition"], r["title"], r["view"], r["draft"])
                   == (family, edition, title, "", 0)]
        latest = max((r["revision"] for r in records), default=1)
        current = {r["format"]: r for r in records if r["revision"] == latest}
        prepared = {}
        for index, (key, value) in enumerate(paths.items()):
            original = Path(value).resolve()
            ext = original.suffix.lower()
            if ext not in FORMATS:
                raise ValueError(f"Unsupported report format: {ext}")
            source = Path(tmp) / f"{index}{ext}"
            details = dict(provenance or {})
            if ext in {".md", ".html"}:
                source.write_text(portable_text(original, folder), encoding="utf-8")
                details.update(source_sha256=sha256(original),
                               original_links_relative_to=os.path.relpath(original.parent, root))
            else:
                copy_artifact(original, source)
            _inspect_format(source, ext)
            prepared[key] = source, details
        digests = {source.suffix[1:]: sha256(source) for source, _ in prepared.values()}
        if len(digests) != len(prepared):
            raise ValueError("A report can have only one file per format")
        change = any(fmt in current and digest != current[fmt]["sha256"] for fmt, digest in digests.items())
        revision = latest + int(change)
        published = {key: publish_file(source, family=family, edition=edition, title=title, run_id=run_id,
                                       root=root, revision=revision, provenance=details, _locked=True)
                     for key, (source, details) in prepared.items()}
        _refresh_index(directory, family)
        return published


def archived_publication(relative, root=PROJECT_DIR):
    """Find the exact imported edition by its legacy path, including superseded editions."""
    root = Path(root).resolve()
    directory = root / "output/reports"
    for record in _records(directory):
        if record.get("provenance", {}).get("source") == relative:
            return root / record["path"]
    return root / relative


def verify_publications(root=PROJECT_DIR, *, rebuild=False):
    root = Path(root).resolve()
    directory = root / "output/reports"
    directory.mkdir(parents=True, exist_ok=True)
    with FileLock(str(directory / ".publication.lock")):
        records = _refresh_index(directory, "backtests") if rebuild else _records(directory)
        problems = []
        index = directory / "index.csv"
        if index.exists():
            with index.open(encoding="utf-8", newline="") as handle:
                indexed = list(csv.DictReader(handle))
            if indexed != list(_index_rows(records)):
                problems.append("Publication index does not match receipts")
        elif records:
            problems.append("Publication index missing")
        if records:
            start = directory.parent / TARGET
            if (not start.is_file()
                    or start.read_text(encoding="utf-8") != catalog_html(directory.parent, list(_index_rows(records)), records)):
                problems.append("Report catalog is missing or stale. Run outputs reindex.")
        if any(r["family"] == "backtests" for r in records):
            from .backtesting.catalog import CATALOG, catalog_text

            catalog = directory / CATALOG
            if (not catalog.is_file()
                    or catalog.read_text(encoding="utf-8") != catalog_text(directory, list(_index_rows(records)), records)):
                problems.append("Backtest catalog is missing or stale. Run outputs reindex.")
        for row in records:
            path = root / row["path"]
            if not path.is_file() or sha256(path) != row["sha256"]:
                problems.append(f"Missing or modified: {row['path']}")
        registered = {root / r["path"] for r in records}
        for family in FAMILIES:
            for file in (directory / family).glob("[0-9][0-9][0-9][0-9]/*"):
                if file.is_symlink() and file.resolve() in registered:
                    continue
                if file.is_file() and file.suffix in FORMATS and file not in registered:
                    problems.append(f"Publication has no receipt: {file.relative_to(root)}")
    return {"files": len(records), "errors": problems}


def add_commands(commands):
    parser = commands.add_parser("outputs", help="Publish, index and verify report editions")
    actions = parser.add_subparsers(dest="action", required=True)
    publish = actions.add_parser("publish")
    publish.add_argument("file", type=Path)
    publish.add_argument("--family", choices=FAMILIES, required=True)
    publish.add_argument("--edition", required=True)
    publish.add_argument("--title", required=True)
    publish.add_argument("--run-id", required=True)
    publish.add_argument("--run-path", type=Path, help="Existing source directory under output/runs")
    publish.add_argument("--checks-path", type=Path, help="Existing verification directory or file under output/checks")
    publish.add_argument("--view", default="")
    publish.add_argument("--revision", type=int)
    publish.add_argument("--draft", type=int, default=0)
    publish.add_argument("--replace-existing", action="store_true",
                         help="Replace a publication owned by the specified run at its existing path")
    for name in ("verify", "reindex"):
        actions.add_parser(name)


def run(args):
    if args.action == "publish":
        evidence = {}
        for key, kind in (("run_path", "runs"), ("checks_path", "checks")):
            if path := getattr(args, key, None):
                location = output_reference(path.expanduser().absolute(), kind)
                if not location or (kind == "runs" and not path.expanduser().is_dir()):
                    raise ValueError(f"Provide an existing path under output/{kind}: {path}")
                evidence[key] = location
        print(publish_file(args.file, family=args.family, edition=args.edition, title=args.title,
                           run_id=args.run_id, view=args.view, revision=args.revision, draft=args.draft, portable=True,
                           replace_existing=args.replace_existing, provenance=evidence))
        return 0
    result = verify_publications(rebuild=args.action == "reindex")
    print(json.dumps(result, indent=2))
    return int(bool(result["errors"]))
