"""CLI for the independent Codex archive-processing workflow."""

import argparse
from contextlib import closing
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import re
import sqlite3
import sys

from filelock import FileLock, Timeout

from ..paths import CONFIG_DIR, PROJECT_DIR, REPOSITORY_DIR, project_output
from ..utils import atomic_json
from .archive import HAN, index_archives, terms
from .recheck import claim_rechecks
from .store import REVIEW_STATUSES, canonical, import_register, now, open_store, packet, transaction

DEFAULT_DB = PROJECT_DIR / "data/qualitative/research.sqlite3"


def add_commands(commands):
    parser = commands.add_parser("knowledge", help="Search and update the local qualitative research store")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    actions = parser.add_subparsers(dest="knowledge_action", required=True)
    actions.add_parser("index", help="Index the research archives and record a run receipt")
    actions.add_parser("status", help="Show coverage and research counts")
    arg = actions.add_parser("hypotheses", help="List the latest hypothesis versions at a date")
    arg.add_argument("--as-of")
    arg = actions.add_parser("rechecks", help="List due claim rechecks and new evidence for open hypotheses")
    arg.add_argument("--on", help="Date to evaluate scheduled checkpoints (default: today in Hong Kong)")
    arg.add_argument("--hypothesis", help="Show claims for this hypothesis ID only")
    arg.add_argument("--include-untracked", action="store_true", help="Include open claims without a checkpoint")
    arg.add_argument("--limit", type=_limit, default=25)
    arg = actions.add_parser("weekly", help="Read published weekly decisions with later outcomes attached")
    arg.add_argument("--id")
    arg.add_argument("--limit", type=_limit, default=10)
    arg = actions.add_parser("unlinked-pdfs", help="List indexed PDFs still missing an established source identity")
    arg.add_argument("--limit", type=_limit, default=25)
    for name in ("import-register", "record-decision", "record-outcome", "record-resolution"):
        arg = actions.add_parser(name)
        arg.add_argument("file", type=Path)
    arg = actions.add_parser("packet", help="Export a reviewed hypothesis, claims and evidence")
    arg.add_argument("id")
    arg.add_argument("--as-of")
    arg.add_argument("--output", type=Path)
    arg = actions.add_parser("search", help="Search indexed text, returning archive citations")
    arg.add_argument("query")
    arg.add_argument("--archive")
    arg.add_argument("--limit", type=_limit, default=10)
    arg = actions.add_parser("queue", help="List publications awaiting Codex review")
    arg.add_argument("--archive")
    arg.add_argument("--limit", type=_limit, default=25)
    arg.add_argument("--since-run", type=int)
    arg.add_argument("--parse-only", action="store_true", help="Exclude source versions with a recorded parse review")
    arg = actions.add_parser("review", help="Record a Codex review of a publication")
    arg.add_argument("id")
    arg.add_argument("status", choices=REVIEW_STATUSES)
    arg.add_argument("note")
    arg = actions.add_parser("author", help="Count independently resolved, attributed claims")
    arg.add_argument("name")
    arg = actions.add_parser("capture-screens", help="Record a frozen multi-screen snapshot")
    source = arg.add_mutually_exclusive_group(required=True)
    source.add_argument("--manifest", type=Path)
    source.add_argument("--november-30", action="store_true", help="Replay the November 30, 2026 US stock books")
    arg.add_argument("--research-from", help="Earliest publication date to consider (YYYY-MM-DD)")
    arg = actions.add_parser("screen-report", help="Write a dated sector-ranked HTML or PDF intersection")
    arg.add_argument("snapshot")
    arg.add_argument("--screen", action="append", required=True)
    arg.add_argument("--archive-review", help="Use findings from a recorded archive-wide review")
    arg.add_argument("--output", type=Path, required=True)
    arg = actions.add_parser("review-finding", help="Record an issuer and topic decision with its reason")
    arg.add_argument("snapshot")
    arg.add_argument("file", type=Path)
    arg = actions.add_parser("finding-queue", help="Inspect findings requiring issuer or topic review")
    arg.add_argument("snapshot")
    arg.add_argument("--limit", type=_limit, default=25)
    arg = actions.add_parser("archive-review", help="Classify issuer and topic findings across the active archive")
    arg.add_argument("run_id")
    arg = actions.add_parser("archive-review-status", help="Show coverage of the archive-wide issuer and topic review")
    arg.add_argument("run_id", nargs="?")
    arg = actions.add_parser("archive-findings", help="Read cited archive finding assignments")
    arg.add_argument("run_id")
    arg.add_argument("--issuer")
    arg.add_argument("--issuer-status", help="Filter by the recorded issuer disposition")
    arg.add_argument("--topic")
    arg.add_argument("--needs-review", action="store_true")
    arg.add_argument("--limit", type=_limit, default=25)
    arg = actions.add_parser("archive-review-import", help="Append source-checked issuer and topic assignments")
    arg.add_argument("run_id")
    arg.add_argument("file", type=Path)
    arg = actions.add_parser("archive-resolve", help="Resolve an archive review queue using cited claim context")
    arg.add_argument("run_id")
    arg.add_argument("resolution_id")
    arg.add_argument("--preview", action="store_true", help="Show dispositions without appending decisions")
    arg = actions.add_parser("startup-parse", help="Extract dated numeric startup observations into a research register")
    arg.add_argument("--as-of", required=True)
    arg.add_argument("--output", type=Path, required=True)
    arg = actions.add_parser("startup-verify", help="Check saved startup claims and record sourced verification")
    arg.add_argument("--as-of", required=True)
    arg.add_argument("--external", type=Path, help="JSON array of manually checked external observations")
    arg.add_argument("--output", type=Path, required=True)


def _limit(raw):
    limit = int(raw)
    if not 1 <= limit <= 200:
        raise argparse.ArgumentTypeError("limit must be between 1 and 200")
    return limit


def status(conn):
    summary = {name: conn.execute(f"SELECT count(*) FROM {name}").fetchone()[0] for name in (
        "publications", "passages", "hypotheses", "claims", "review_events",
        "weekly_decisions", "outcome_events", "claim_resolutions",
    )}
    pending = conn.execute("""
        SELECT count(DISTINCT a.publication_id) FROM appearances a JOIN files f ON a.file_id=f.id
        WHERE f.active=1 AND NOT EXISTS (SELECT 1 FROM publication_content_reviews r WHERE r.publication_id=a.publication_id
          AND r.status IN ('reviewed','no_material_claim')
          AND r.event_id=(SELECT max(r2.event_id) FROM publication_content_reviews r2 WHERE r2.publication_id=r.publication_id)
          AND r.recorded_at >= (SELECT started_at FROM archive_runs WHERE id=f.first_run))
    """).fetchone()[0]
    parse_pending, verification_pending = conn.execute("""
        WITH latest_file AS (
            SELECT a.publication_id,max(f.first_run) AS last_run
            FROM appearances a JOIN files f ON f.id=a.file_id
            WHERE f.active=1 AND a.publication_id IS NOT NULL GROUP BY a.publication_id
        )
        SELECT count(*) FILTER (WHERE r.recorded_at IS NULL OR r.recorded_at<i.started_at),
               count(*) FILTER (WHERE r.status='needs_verification')
        FROM latest_file f JOIN archive_runs i ON i.id=f.last_run
        LEFT JOIN publication_content_reviews r ON r.event_id=(
            SELECT max(event_id) FROM publication_content_reviews WHERE publication_id=f.publication_id
        )
    """).fetchone()
    cross_format = conn.execute("""
        SELECT count(*) FROM (SELECT a.publication_id FROM appearances a JOIN files f ON a.file_id=f.id
        WHERE f.active=1 AND a.publication_id IS NOT NULL GROUP BY a.publication_id
        HAVING sum(f.kind IN ('.md','.txt'))>0 AND sum(f.kind='.pdf')>0)
    """).fetchone()[0]
    matched_passages = conn.execute("""
        SELECT count(*) FROM (SELECT pl.passage_id FROM passage_locations pl JOIN appearances a ON a.id=pl.appearance_id
        JOIN files f ON f.id=a.file_id WHERE f.active=1 GROUP BY pl.passage_id
        HAVING sum(f.kind='.pdf')>0 AND sum(f.kind IN ('.md','.txt'))>0)
    """).fetchone()[0]
    quality = [dict(row) for row in conn.execute("""
        SELECT archive,kind,status,count(*) AS files FROM files WHERE active=1
        GROUP BY archive,kind,status ORDER BY archive,kind,status
    """)]
    run = conn.execute("SELECT id,started_at,finished_at,receipt FROM archive_runs ORDER BY id DESC LIMIT 1").fetchone()
    last = dict(run) if run else None
    if last and last["receipt"]:
        last["receipt"] = json.loads(last["receipt"])
    unresolved_pdfs = conn.execute("""
        SELECT count(*) FROM appearances a JOIN files f ON f.id=a.file_id
        WHERE f.active=1 AND f.kind='.pdf' AND a.publication_id IS NULL
    """).fetchone()[0]
    errors = [dict(row) for row in conn.execute("""
        SELECT path,detail FROM files WHERE active=1 AND status='error' ORDER BY path
    """)]
    return {**summary, "identified_publications_pending_review": pending,
            "identified_publications_pending_parse": parse_pending,
            "identified_publications_pending_verification": verification_pending,
            "unlinked_pdf_files": unresolved_pdfs, "errors": errors,
            "publication_pdf_text_pairs": cross_format, "passages_shared_by_pdf_and_text": matched_passages,
            "files": quality, "latest_index": last}


def search(conn, query, archive, limit):
    tokens = re.findall(r"[^\W_]+", terms(query))
    if not tokens or len(tokens) > 30:
        raise ValueError("Use between 1 and 30 searchable terms")
    # Quote user text as a phrase per word, including consecutive Han characters as one phrase.
    segments = re.findall(rf"{HAN}+|(?:(?!{HAN})[^\W_])+", query)
    match = " AND ".join('"' + terms(segment).strip() + '"' for segment in segments)
    scored = conn.execute("""
        SELECT rowid FROM passage_terms WHERE passage_terms MATCH ?
        ORDER BY rank
    """, (match,))
    out = []
    groups = set()
    for (passage_id,) in scored:
        rows = conn.execute("""
            SELECT f.path,f.sha256,f.kind,f.archive,a.publication_id,a.loc_type,a.access,pl.start,pl.end,
                   p.title,p.url,p.author,p.publication_date
            FROM passage_locations pl JOIN appearances a ON a.id=pl.appearance_id
            JOIN files f ON f.id=a.file_id LEFT JOIN publications p ON p.id=a.publication_id
            WHERE pl.passage_id=? AND f.active=1 AND (? IS NULL OR f.archive=?)
            ORDER BY CASE f.kind WHEN '.md' THEN 0 WHEN '.txt' THEN 1 ELSE 2 END, f.path, pl.start
        """, (passage_id, archive, archive)).fetchall()
        if not rows:
            continue
        group = rows[0]["publication_id"] or rows[0]["sha256"]
        if group in groups:
            continue
        groups.add(group)
        out.append({"passage_id": passage_id, "locations": [dict(x) for x in rows[:8]], "location_count": len(rows)})
        if len(out) == limit:
            break
    return {"query": query, "kind": "archive_passage_references", "matches": out}


def queue(conn, archive, limit, since_run=None, *, parse_only=False):
    return [dict(row) for row in conn.execute("""
        WITH distinct_publications AS (
            SELECT a.*,f.path,f.archive,max(f.first_run) OVER (PARTITION BY a.publication_id) AS last_run,row_number() OVER (
                PARTITION BY a.publication_id ORDER BY
                CASE a.access WHEN 'archive_text' THEN 0 WHEN 'pdf_text_layer' THEN 1 WHEN 'preview_or_summary' THEN 2 ELSE 3 END,
                a.end-a.start DESC, f.path,a.start
            ) AS preference
            FROM appearances a JOIN files f ON f.id=a.file_id
            WHERE f.active=1 AND a.publication_id IS NOT NULL AND (? IS NULL OR f.archive=?)
        )
        SELECT p.*,d.path,d.archive,d.loc_type,d.start,d.end,d.access
        FROM distinct_publications d JOIN publications p ON d.publication_id=p.id
        WHERE d.preference=1 AND (? IS NULL OR d.last_run>?) AND NOT EXISTS (
            SELECT 1 FROM publication_content_reviews r WHERE r.publication_id=p.id
            AND (? OR r.status IN ('reviewed','no_material_claim'))
            AND r.event_id=(SELECT max(r2.event_id) FROM publication_content_reviews r2 WHERE r2.publication_id=r.publication_id)
            AND r.recorded_at >= (SELECT started_at FROM archive_runs WHERE id=d.last_run)
        )
        ORDER BY p.publication_date IS NULL, p.publication_date DESC,p.id LIMIT ?
    """, (archive, archive, since_run, since_run, parse_only, limit))]


def _record_event(conn, action, path):
    row = json.loads(path.read_bytes())
    tables = {
        "record-decision": ("weekly_decisions", ("id", "hypothesis_id", "hypothesis_date", "published_at")),
        "record-outcome": ("outcome_events", ("id", "decision_id", "observed_at")),
        "record-resolution": ("claim_resolutions", ("id", "claim_id", "claim_digest", "observed_at")),
    }
    table, fields = tables[action]
    stamp = datetime.fromisoformat(row[fields[-1]])
    if stamp.utcoffset() is None:
        raise ValueError(f"{fields[-1]} needs a timezone offset")
    if action == "record-decision":
        for field in ("rank", "probability", "reference_price", "action", "entry_rule", "exit_rule", "expiry"):
            if field not in row:
                raise ValueError(f"Weekly decision is missing {field}")
    if action == "record-resolution":
        for field in ("author", "topic", "outcome", "source_ids"):
            if not row.get(field):
                raise ValueError(f"Claim resolution is missing {field}")
        if row["outcome"] not in {"confirmed", "partially_correct", "contradicted", "unresolved"}:
            raise ValueError("Invalid claim resolution outcome")
    payload = canonical(row)
    with transaction(conn):
        prior = conn.execute(f"SELECT payload FROM {table} WHERE id=?", (row["id"],)).fetchone()
        if prior and prior[0] != payload:
            raise ValueError(f"An immutable record already exists for {row['id']}")
        if not prior:
            placeholders = ",".join("?" for _ in (*fields, "payload"))
            conn.execute(f"INSERT INTO {table} VALUES ({placeholders})",
                         (*[row[key] for key in fields], payload))
    return {"id": row["id"], "inserted": prior is None}


def author(conn, name):
    return [dict(row) for row in conn.execute("""
        WITH ranked AS (
            SELECT c.payload, row_number() OVER (
                PARTITION BY c.claim_id,json_extract(c.payload,'$.author')
                ORDER BY julianday(c.observed_at) DESC,c.id DESC
            ) AS priority
            FROM claim_resolutions c WHERE lower(json_extract(c.payload,'$.author'))=lower(?)
        )
        SELECT json_extract(payload,'$.topic') AS topic,json_extract(payload,'$.outcome') AS outcome,
               count(*) AS claims FROM ranked WHERE priority=1 GROUP BY topic,outcome ORDER BY topic,outcome
    """, (name,))]


def run(args):
    action = args.knowledge_action
    try:
        database = project_output(args.db).resolve()
        with closing(open_store(database)) as conn:
            if action == "index":
                with FileLock(str(database) + ".index.lock", timeout=0):
                    result = index_archives(conn, REPOSITORY_DIR, CONFIG_DIR / "sources.toml",
                                            lambda message: print(message, file=sys.stderr, flush=True))
            elif action == "status":
                result = status(conn)
            elif action == "hypotheses":
                cutoff = date.fromisoformat(args.as_of).isoformat() if args.as_of else "9999-12-31"
                result = [dict(row) for row in conn.execute("""
                    SELECT h.id,h.ticker,h.decision_date,h.status,json_extract(h.payload,'$.claim') AS claim
                    FROM hypotheses h WHERE h.decision_date=(
                        SELECT max(prior.decision_date) FROM hypotheses prior
                        WHERE prior.id=h.id AND prior.decision_date<=?
                    ) ORDER BY h.decision_date DESC,h.ticker,h.id
                """, (cutoff,))]
            elif action == "rechecks":
                conn.execute("BEGIN")
                result = claim_rechecks(conn, on=args.on, hypothesis_id=args.hypothesis,
                                        include_untracked=args.include_untracked, limit=args.limit)
            elif action == "weekly":
                published = conn.execute("""
                    SELECT id,payload FROM weekly_decisions WHERE (? IS NULL OR id=?)
                    ORDER BY julianday(published_at) DESC,id LIMIT ?
                """, (args.id, args.id, args.limit)).fetchall()
                result = [{"decision": json.loads(row["payload"]), "outcomes": [
                    json.loads(event[0]) for event in conn.execute("""
                        SELECT payload FROM outcome_events WHERE decision_id=?
                        ORDER BY julianday(observed_at),id
                    """, (row["id"],))
                ]} for row in published]
            elif action == "unlinked-pdfs":
                result = [dict(row) for row in conn.execute("""
                    SELECT f.path,f.archive,f.sha256,a.start,a.end,f.detail FROM appearances a
                    JOIN files f ON f.id=a.file_id
                    WHERE f.active=1 AND f.kind='.pdf' AND a.publication_id IS NULL
                    ORDER BY f.first_run DESC,f.path LIMIT ?
                """, (args.limit,))]
            elif action == "import-register":
                result = import_register(conn, args.file)
            elif action == "packet":
                result = packet(conn, args.id, args.as_of)
                if args.output:
                    atomic_json(project_output(args.output), result)
            elif action == "search":
                result = search(conn, args.query, args.archive, args.limit)
            elif action == "queue":
                result = queue(conn, args.archive, args.limit, args.since_run, parse_only=args.parse_only)
            elif action == "review":
                with transaction(conn):
                    conn.execute("INSERT INTO review_events VALUES (?,?,?,?)", (args.id, now(), args.status, args.note))
                result = {"publication_id": args.id, "status": args.status}
            elif action == "author":
                result = author(conn, args.name)
            elif action == "capture-screens":
                from .findings import automate_findings
                from .screen_snapshots import capture_snapshot

                if args.november_30:
                    from .screen_replay import replay_november_30

                    manifest = replay_november_30(PROJECT_DIR)
                else:
                    manifest = json.loads(args.manifest.read_bytes())
                research_from = args.research_from
                if research_from is None:
                    research_from = ("2026-10-01" if args.november_30 else
                                     (date.fromisoformat(manifest["report_date"]) - timedelta(days=60)).isoformat())
                added = capture_snapshot(conn, manifest)
                findings = automate_findings(conn, manifest["id"], manifest["listings"], research_from)
                result = {"snapshot_id": manifest["id"], "inserted": added,
                          "research_cutoff": manifest["research_cutoff"], "new_finding_reviews": findings}
            elif action == "screen-report":
                from .screen_reports import report_data, write_html, write_pdf

                destination = project_output(args.output)
                render = {".html": write_html, ".pdf": write_pdf}.get(destination.suffix.lower())
                if render is None:
                    raise ValueError("Screen reports require a .html or .pdf destination")
                data = report_data(conn, args.snapshot, args.screen, archive_review=args.archive_review)
                render(PROJECT_DIR, data, destination)
                result = {"output": str(destination), "listings": len(data["listings"]),
                          "with_findings": sum(bool(stock["findings"]) for stock in data["listings"]),
                          "research_cutoff": data["research_cutoff"]}
            elif action in {"review-finding", "finding-queue"}:
                from .findings import finding_queue, manual_finding_review

                if action == "review-finding":
                    manual_finding_review(conn, args.snapshot, json.loads(args.file.read_bytes()))
                    result = {"snapshot_id": args.snapshot, "recorded": True}
                else:
                    result = finding_queue(conn, args.snapshot, args.limit)
            elif action == "archive-resolve":
                from .archive_resolution import resolve_pending

                result = resolve_pending(conn, args.resolution_id, args.run_id, preview=args.preview,
                                         progress=lambda message: print(message, file=sys.stderr, flush=True))
            elif action in {"startup-parse", "startup-verify"}:
                from .startup import METHOD, extract_archive, verify_archive

                decision_date = date.fromisoformat(args.as_of).isoformat()
                destination = project_output(args.output)
                key = "startup_screening" if action == "startup-parse" else "startup_verification"
                if destination.exists():
                    register = json.loads(destination.read_bytes())
                    if (register.get("as_of_date") != decision_date or key not in register or
                            register.get("availability", {}).get("method") != METHOD):
                        raise ValueError(f"Existing path has a different date or methodology. Choose a new register path: {destination}")
                else:
                    if action == "startup-parse":
                        register = extract_archive(conn, REPOSITORY_DIR, decision_date, incremental=True)
                    else:
                        external = json.loads(args.external.read_bytes()) if args.external else []
                        register = verify_archive(conn, REPOSITORY_DIR, decision_date, external)
                    atomic_json(destination, register)
                result = {"register": str(destination), **register[key], "availability": register["availability"],
                          **import_register(conn, destination)}
            elif action in {"archive-review", "archive-review-status", "archive-findings", "archive-review-import"}:
                from .archive_review import apply_archive_reviews, archive_findings, archive_review_status, initialize, review_archive

                if action == "archive-review":
                    result = review_archive(conn, args.run_id,
                                            progress=lambda message: print(message, file=sys.stderr, flush=True))
                elif action == "archive-review-import":
                    result = apply_archive_reviews(conn, args.run_id, args.file)
                else:
                    initialize(conn)
                    if action == "archive-findings":
                        result = archive_findings(conn, args.run_id, issuer=args.issuer, topic=args.topic,
                                                  issuer_status=args.issuer_status, needs_review=args.needs_review,
                                                  limit=args.limit)
                    else:
                        result = archive_review_status(conn, args.run_id)
            else:
                result = _record_event(conn, action, args.file)
    except Timeout:
        print("The archive index is already being updated.", file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, sqlite3.Error) as exc:
        print(f"Knowledge {action}: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0
