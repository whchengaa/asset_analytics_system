"""Import complete evidence files, or discover filings using official SEC indexes."""

from pathlib import Path
import json
import os
from urllib.error import HTTPError
from urllib.parse import urljoin

import pandas as pd

from source_ingestion.fund_files import capture, endpoints, archive_links
from ..calendars import utc_timestamp
from ..paths import run_root
from ..utils import atomic_json
from .analysis import quarter
from .issuers import daily_frames
from .store import commit, receipts


def bulk_file(source, q):
    if source == "sec-nport":
        return str(q).lower() + "_nport.zip"
    start = q.end_time.normalize().replace(day=1)
    end = start + pd.offsets.MonthEnd(3)
    if q < pd.Period("2024Q1"):
        return str(q).lower() + "_form13f.zip"
    return (start.strftime("%d%b%Y") + "-" + end.strftime("%d%b%Y")).lower() + "_form13f.zip"


def index_records(path, source, start, through, managers):
    forms = {"13F-HR", "13F-NT", "13F-HR/A", "13F-NT/A"} if source == "sec-13f" else {"NPORT-P", "NPORT-P/A"}
    with path.open(encoding="latin1") as stream:
        if not any(line.startswith("CIK|Company Name|Form Type|Date Filed|Filename") for line in stream):
            raise ValueError("Invalid EDGAR master index")
        for line in stream:
            parts = line.rstrip().split("|")
            if len(parts) == 5:
                cik, _, form, filed, location = parts
                if (
                    form in forms
                    and start <= filed <= through
                    and (not managers or cik.zfill(10) in managers)
                ):
                    if not location.startswith("edgar/data/") or ".." in location:
                        raise ValueError("Invalid EDGAR index location")
                    yield location


def run_update(args, project):
    source = args.source
    root = project / "data/fund_activity"
    settings = endpoints(project / "config/sources.toml")[source]
    now = utc_timestamp()
    run = run_root("fund-activity", project) / ("update-" + now.strftime("%Y%m%dT%H%M%S%fZ"))
    done, gaps, index_reads = [], [], []
    contact = os.environ.get("SEC_USER_AGENT")
    captured = receipts(root, source)
    stored_urls = {r["evidence"]["url"]: r["id"] for r in captured}

    def take(location, *, origin=None, fund=None):
        # An immutable accession can be resumed from its committed batch.
        if str(location).endswith(".txt") and str(location) in stored_urls and not args.force:
            done.append(stored_urls[str(location)])
            return
        f, receipt = capture(root / "raw", location, origin=origin, user_agent=contact)
        frames = daily_frames(f, source, fund, receipt) if source in {"ark", "ishares"} else None
        saved = commit(root, source, f, receipt, frames)
        done.append(saved["id"])

    try:
        if args.manifest or args.input:
            entries = (
                json.loads(args.manifest.read_bytes()) if args.manifest else [{"path": p} for p in args.input]
            )
            if not entries:
                raise ValueError("No inputs in manifest")
            for entry in entries:
                path = entry.get("path")
                if path and args.manifest and not Path(path).is_absolute():
                    path = args.manifest.parent / path
                try:
                    take(path or entry["url"], origin=entry.get("url"), fund=entry.get("fund", args.fund))
                except (ValueError, KeyError, OSError) as exc:
                    gaps.append(f"{path or entry.get('url')}: {exc}")
        elif source in {"ark", "ishares"}:
            if source == "ark":
                take(settings["url"])
            else:
                for fund in [args.fund] if args.fund else sorted(settings):
                    try:
                        take(settings[fund], fund=fund)
                    except (ValueError, KeyError, OSError) as exc:
                        gaps.append(f"{fund}: {exc}")
        else:
            if not args.from_quarter:
                raise ValueError("Supply --from-quarter or an input manifest for an SEC update")
            start_q = quarter(args.from_quarter)
            today = now.date().isoformat()
            high = pd.Timestamp(today).to_period("Q")
            if start_q > high or start_q.end_time.date() > now.date():
                raise ValueError("The requested holdings quarter has not closed")
            start = (start_q.start_time if source == "sec-nport" else start_q.end_time).date().isoformat()
            managers = {c.zfill(10) for c in (args.manager_cik or [])}
            if not managers:
                page, catalog_receipt = capture(root / "raw", settings["catalog"], user_agent=contact)
                index_reads.append(catalog_receipt)
                published = archive_links(page, settings["catalog"])
                for q in pd.period_range(start_q, high, freq="Q"):
                    # Future filing windows cannot yet have a published archive.
                    last = (
                        q.end_time.normalize().replace(day=1) + pd.offsets.MonthEnd(3)
                        if source == "sec-13f" and q >= pd.Period("2024Q1")
                        else q.end_time
                    )
                    if last.date() >= now.date():
                        break
                    location = published.get(bulk_file(source, q))
                    if not location:
                        break
                    take(location)
                    # Bulk sets cover filing dates, with the last day's late filings rolling
                    # into the following set. Include the boundary in the EDGAR overlap.
                    first = (
                        q.end_time.normalize().replace(day=1)
                        if source == "sec-13f" and q >= pd.Period("2024Q1")
                        else q.start_time.normalize()
                    )
                    if first - pd.Timedelta(days=1) <= pd.Timestamp(start) <= last:
                        start = last.date().isoformat()
            index = endpoints(project / "config/sources.toml")["sec-13f"]
            for q in pd.period_range(pd.Timestamp(start).to_period("Q"), high, freq="Q"):
                url = f"{index['index']}{q.year}/QTR{q.quarter}/master.idx"
                f, receipt = capture(root / "raw", url, user_agent=contact)
                index_reads.append(receipt)
                for item in index_records(f, source, start, today, managers):
                    location = urljoin(index["archives"], item)
                    try:
                        take(location)
                    except HTTPError as exc:
                        if exc.code != 404:
                            raise
                        gaps.append(f"{location}: {exc}")
                    except ValueError as exc:
                        gaps.append(f"{location}: {exc}")
    except Exception as exc:
        gaps.append(str(exc))
    result = dict(
        source=source,
        batches=sorted(set(done)),
        indexes=index_reads,
        errors=gaps,
        status="partial" if gaps else "complete_for_inputs",
        scope="manifest"
        if args.manifest or args.input
        else "issuer"
        if source in {"ark", "ishares"}
        else "filing windows",
        from_quarter=args.from_quarter,
        requested_manager_ciks=args.manager_cik or [],
        started_at=now.isoformat(),
        finished_at=utc_timestamp().isoformat(),
    )
    atomic_json(run / "update.json", result)
    return dict(run=str(run), **result)
