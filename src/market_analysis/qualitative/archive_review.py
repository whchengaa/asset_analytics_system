"""Review the full active archive and retain cited, revisioned assignments."""

from collections import Counter, defaultdict
from itertools import groupby
import json
from pathlib import Path

from ..paths import REPOSITORY_DIR
from .archive_issuer_match import ArchiveIssuerMatcher
from .store import canonical, digest, now, transaction

SCHEMA = """
CREATE TABLE IF NOT EXISTS archive_finding_runs (
    id TEXT PRIMARY KEY, cutoff TEXT NOT NULL, indexed_through INTEGER,
    directory_receipt TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS archive_finding_publications (
    run_id TEXT NOT NULL REFERENCES archive_finding_runs(id),
    publication_id TEXT NOT NULL REFERENCES publications(id),
    coverage TEXT NOT NULL, observations INTEGER NOT NULL, parse_status TEXT,
    PRIMARY KEY(run_id,publication_id)
);
CREATE TABLE IF NOT EXISTS archive_finding_directory (
    run_id TEXT NOT NULL REFERENCES archive_finding_runs(id), listing_id TEXT NOT NULL,
    issuer_id TEXT, name TEXT NOT NULL, payload TEXT NOT NULL,
    PRIMARY KEY(run_id,listing_id)
);
CREATE INDEX IF NOT EXISTS archive_directory_issuer ON archive_finding_directory(run_id,issuer_id);
CREATE TABLE IF NOT EXISTS archive_finding_components (
    run_id TEXT NOT NULL, import_sha TEXT NOT NULL, publication_id TEXT NOT NULL, ordinal INTEGER NOT NULL,
    component INTEGER NOT NULL, body TEXT, citation TEXT NOT NULL,
    PRIMARY KEY(run_id,import_sha,publication_id,ordinal,component),
    FOREIGN KEY(run_id,publication_id) REFERENCES archive_finding_publications(run_id,publication_id),
    FOREIGN KEY(import_sha,publication_id,ordinal) REFERENCES publication_claim_rows(import_sha,publication_id,ordinal)
);
CREATE TABLE IF NOT EXISTS archive_finding_decisions (
    run_id TEXT NOT NULL, import_sha TEXT NOT NULL, publication_id TEXT NOT NULL, ordinal INTEGER NOT NULL,
    component INTEGER NOT NULL, revision INTEGER NOT NULL, recorded_at TEXT NOT NULL, method TEXT NOT NULL,
    issuer_status TEXT NOT NULL, topic TEXT NOT NULL, rationale TEXT NOT NULL,
    PRIMARY KEY(run_id,import_sha,publication_id,ordinal,component,revision),
    FOREIGN KEY(run_id,import_sha,publication_id,ordinal,component)
        REFERENCES archive_finding_components(run_id,import_sha,publication_id,ordinal,component)
);
CREATE TABLE IF NOT EXISTS archive_finding_issuers (
    run_id TEXT NOT NULL, import_sha TEXT NOT NULL, publication_id TEXT NOT NULL, ordinal INTEGER NOT NULL,
    component INTEGER NOT NULL, revision INTEGER NOT NULL, issuer_id TEXT NOT NULL,
    PRIMARY KEY(run_id,import_sha,publication_id,ordinal,component,revision,issuer_id),
    FOREIGN KEY(run_id,import_sha,publication_id,ordinal,component,revision)
        REFERENCES archive_finding_decisions(run_id,import_sha,publication_id,ordinal,component,revision)
);
CREATE INDEX IF NOT EXISTS archive_finding_by_issuer ON archive_finding_issuers(run_id,issuer_id);
CREATE TABLE IF NOT EXISTS archive_finding_review_imports (
    run_id TEXT NOT NULL REFERENCES archive_finding_runs(id), sha256 TEXT NOT NULL, recorded_at TEXT NOT NULL,
    path TEXT NOT NULL, payload TEXT NOT NULL, applied INTEGER NOT NULL,
    PRIMARY KEY(run_id,sha256)
);
CREATE VIEW IF NOT EXISTS archive_current_finding_decisions AS
 SELECT d.* FROM archive_finding_decisions d
 WHERE NOT EXISTS (
     SELECT 1 FROM archive_finding_decisions newer
     WHERE (newer.run_id,newer.import_sha,newer.publication_id,newer.ordinal,newer.component)
       = (d.run_id,d.import_sha,d.publication_id,d.ordinal,d.component) AND newer.revision>d.revision
 );
CREATE VIEW IF NOT EXISTS archive_current_finding_issuers AS
 SELECT i.* FROM archive_finding_issuers i JOIN archive_current_finding_decisions d
 USING(run_id,import_sha,publication_id,ordinal,component,revision);
"""


def initialize(conn):
    conn.executescript(SCHEMA)
    for table in ("archive_finding_runs", "archive_finding_publications", "archive_finding_directory",
                  "archive_finding_components", "archive_finding_decisions", "archive_finding_issuers",
                  "archive_finding_review_imports"):
        for operation in ("UPDATE", "DELETE"):
            conn.execute(f"""CREATE TRIGGER IF NOT EXISTS {table}_{operation.lower()}
                BEFORE {operation} ON {table}
                BEGIN SELECT raise(ABORT,'Archive finding history is append-only'); END""")


def _read_scope(conn):
    conn.execute("BEGIN")
    with conn:
        stamp = now()
        index_run = conn.execute("SELECT max(id) FROM archive_runs WHERE finished_at IS NOT NULL").fetchone()[0]
        pubs = {r["publication_id"]: r["status"] for r in conn.execute("""
            SELECT a.publication_id,r.status FROM (
                SELECT DISTINCT a.publication_id FROM appearances a JOIN files f ON f.id=a.file_id
                WHERE f.active=1 AND a.publication_id IS NOT NULL
            ) a LEFT JOIN publication_content_reviews r ON r.event_id=(
                SELECT max(event_id) FROM publication_content_reviews WHERE publication_id=a.publication_id AND recorded_at<=?
            )
        """, (stamp,))}
        rows = [dict(row) for row in conn.execute("""
            SELECT c.*,p.url,p.title,coalesce(p.publication_date,
                json_extract(v.payload,'$.publication_date')) AS publication_date
            FROM publication_claim_rows c JOIN publications p ON p.id=c.publication_id
            JOIN publication_review_details v USING(import_sha,publication_id)
            WHERE c.recorded_at<=? AND NOT EXISTS (
                SELECT 1 FROM publication_claim_retractions r
                WHERE r.publication_id=c.publication_id AND r.claim_key=c.claim_key
                  AND r.recorded_at>c.recorded_at AND r.recorded_at<=?
            )
            ORDER BY c.publication_id,c.recorded_at,c.ordinal
        """, (stamp, stamp)) if row["publication_id"] in pubs]
    return stamp, index_run, pubs, rows


def _citation(row, observation):
    return {
        "publication_id": row["publication_id"], "title": row["title"], "source_url": row["url"],
        "publication_date": row["publication_date"], "claim_key": row["claim_key"], "claim_kind": row["kind"],
        "author": row["attributed_to"], "evidence_origin_id": row["evidence_origin_id"], "origin": observation.get("origin"),
        "location": observation.get("location"), "additional_locations": observation.get("additional_locations", []),
        "observation_recorded_at": row["recorded_at"],
    }


def _auto_components(row, matcher):
    from .archive_topics import classify_components, continues_subject

    observation = json.loads(row["payload"])
    body = observation.get("claim_text")
    citation = _citation(row, observation)
    if not isinstance(body, str) or not body.strip():
        yield None, citation, "unreadable", "unclassified", {"topic_basis": "claim text field is missing or malformed"}, set()
        return
    components = classify_components(body, row["kind"]) or [(body, "unclassified", "no classification rule matched")]
    previous = set()
    for text, topic, reason in components:
        confirmed, possible, unknown, evidence = matcher.match(text)
        if not (confirmed or possible or unknown) and len(previous) == 1 and continues_subject(text):
            confirmed.update(previous)
            evidence.append({"kind": "continuing_subject", "issuer_ids": sorted(previous)})
        previous = confirmed
        if unknown or possible:
            disposition = "partial" if confirmed else "needs_review"
        elif confirmed:
            disposition = "confirmed"
        else:
            disposition = "no_issuer_identified"
        rationale = {"topic_basis": reason, "issuer_evidence": evidence, "possible_issuer_ids": sorted(possible),
                     "unmatched_listing_references": unknown}
        yield text, citation, disposition, topic, rationale, confirmed


def review_archive(conn, run_id, *, progress=None):
    from .archive_issuer_directory import load_archive_issuer_directory

    initialize(conn)
    if conn.execute("SELECT 1 FROM archive_finding_runs WHERE id=?", (run_id,)).fetchone():
        refined = refine_archive_topics(conn, run_id)
        return {**archive_review_status(conn, run_id), "inserted": False, "topic_refinements": refined}
    stamp, index_run, publications, observations = _read_scope(conn)
    listings, directory_receipt = load_archive_issuer_directory(conn, cutoff=stamp)
    matcher = ArchiveIssuerMatcher(listings)
    counts = Counter(row["publication_id"] for row in observations)
    pieces, decisions, issuer_links = [], [], []
    for index, row in enumerate(observations, 1):
        identity = run_id, row["import_sha"], row["publication_id"], row["ordinal"]
        for ordinal, (body, citation, issuer_status, topic, rationale, confirmed) in enumerate(_auto_components(row, matcher)):
            key = (*identity, ordinal)
            pieces.append((*key, body, canonical(citation)))
            decisions.append((*key, 0, stamp, "directory_and_topic_rules", issuer_status, topic, canonical(rationale)))
            issuer_links.extend((*key, 0, issuer) for issuer in sorted(confirmed))
        if progress and index % 5000 == 0:
            progress(f"Reviewed {index:,} of {len(observations):,} extracted observations")

    def coverage(publication, status):
        if counts[publication]:
            return "has_observations"
        return {"no_material_claim": "no_material_claim", "needs_verification": "source_gap",
                None: "parse_pending"}.get(status, "no_active_observations")

    with transaction(conn):
        already = conn.execute("SELECT 1 FROM archive_finding_runs WHERE id=?", (run_id,)).fetchone()
        if not already:
            conn.execute("INSERT INTO archive_finding_runs VALUES (?,?,?,?)",
                         (run_id, stamp, index_run, canonical(directory_receipt)))
            conn.executemany("INSERT INTO archive_finding_publications VALUES (?,?,?,?,?)",
                             ((run_id, pid, coverage(pid, status), counts[pid], status)
                              for pid, status in publications.items()))
            conn.executemany("INSERT INTO archive_finding_directory VALUES (?,?,?,?,?)",
                             ((run_id, r["listing_id"], r.get("issuer_id"), r["name"], canonical(r)) for r in listings))
            conn.executemany("INSERT INTO archive_finding_components VALUES (?,?,?,?,?,?,?)", pieces)
            conn.executemany("INSERT INTO archive_finding_decisions VALUES (?,?,?,?,?,?,?,?,?,?,?)", decisions)
            conn.executemany("INSERT INTO archive_finding_issuers VALUES (?,?,?,?,?,?,?)", issuer_links)
    refined = refine_archive_topics(conn, run_id)
    return {**archive_review_status(conn, run_id), "inserted": not already, "topic_refinements": refined}


def refine_archive_topics(conn, run_id):
    """Classify dependent text and coverage qualifiers with their original claim context."""
    from .archive_topics import contextual_topic

    rows = conn.execute("""
        SELECT c.import_sha,c.publication_id,c.ordinal,c.component,c.body,d.topic,d.issuer_status,d.rationale,
               json_extract(c.citation,'$.claim_key') AS claim_key, current.revision
        FROM archive_finding_components c
        JOIN archive_finding_decisions d USING(run_id,import_sha,publication_id,ordinal,component)
        JOIN archive_current_finding_decisions current USING(run_id,import_sha,publication_id,ordinal,component)
        WHERE c.run_id=? AND d.revision=0
        ORDER BY c.import_sha,c.publication_id,c.ordinal,c.component
    """, (run_id,)).fetchall()
    stamp = now()
    amendments = []
    for source, group in groupby(rows, key=lambda row: (row["import_sha"], row["publication_id"], row["ordinal"])):
        pieces = list(group)
        adjacent = {row["topic"] for row in pieces}
        for row in pieces:
            if row["revision"] or row["topic"] != "unclassified" or not row["body"]:
                continue
            found = contextual_topic(row["body"], row["claim_key"], adjacent)
            if found:
                topic, reason = found
                rationale = json.loads(row["rationale"])
                rationale["topic_basis"] = reason
                amendments.append((run_id, *source, row["component"], 1, stamp, "claim_context_rules",
                                   row["issuer_status"], topic, canonical(rationale)))
    with transaction(conn):
        conn.executemany("INSERT OR IGNORE INTO archive_finding_decisions VALUES (?,?,?,?,?,?,?,?,?,?,?)", amendments)
        conn.execute("""
            INSERT OR IGNORE INTO archive_finding_issuers
            SELECT d.run_id,d.import_sha,d.publication_id,d.ordinal,d.component,d.revision,i.issuer_id
            FROM archive_finding_decisions d JOIN archive_finding_issuers i
                USING(run_id,import_sha,publication_id,ordinal,component)
            WHERE d.run_id=? AND d.recorded_at=? AND d.method='claim_context_rules' AND i.revision=0
        """, (run_id, stamp))
    return dict(Counter(row[-2] for row in amendments))


def archive_review_status(conn, run_id=None):
    if run_id is None:
        latest = conn.execute("SELECT id FROM archive_finding_runs ORDER BY cutoff DESC LIMIT 1").fetchone()
        if not latest:
            raise ValueError("No archive finding review has been recorded")
        run_id = latest[0]
    row = conn.execute("SELECT * FROM archive_finding_runs WHERE id=?", (run_id,)).fetchone()
    if not row:
        raise ValueError(f"Unknown archive finding review {run_id}")

    def counts(sql):
        return dict(conn.execute(sql, (run_id,)))

    pubs = counts("""SELECT coverage,count(*) FROM archive_finding_publications
                     WHERE run_id=? GROUP BY coverage ORDER BY coverage""")
    status = counts("""SELECT issuer_status,count(*) FROM archive_current_finding_decisions
                       WHERE run_id=? GROUP BY issuer_status ORDER BY issuer_status""")
    directory = conn.execute("""SELECT count(*),count(DISTINCT issuer_id) FROM archive_finding_directory
                                WHERE run_id=?""", (run_id,)).fetchone()
    return {
        "run_id": run_id, "cutoff": row["cutoff"], "indexed_through": row["indexed_through"],
        "publications": sum(pubs.values()), "publication_coverage": pubs,
        "observations": conn.execute("SELECT sum(observations) FROM archive_finding_publications WHERE run_id=?",
                                     (run_id,)).fetchone()[0],
        "components": sum(status.values()), "issuer_status": status,
        "topics": counts("""SELECT topic,count(*) FROM archive_current_finding_decisions WHERE run_id=?
                            GROUP BY topic ORDER BY topic"""),
        "review_methods": counts("""SELECT method,count(*) FROM archive_current_finding_decisions WHERE run_id=?
                                    GROUP BY method ORDER BY method"""),
        "pending_components": conn.execute("""
            SELECT count(*) FROM archive_current_finding_decisions WHERE run_id=?
            AND (topic='unclassified' OR issuer_status IN ('partial','needs_review','unreadable'))
        """, (run_id,)).fetchone()[0],
        "directory_listings": directory[0], "directory_issuer_ids": directory[1],
        "issuers_with_findings": conn.execute("SELECT count(DISTINCT issuer_id) FROM archive_current_finding_issuers "
                                              "WHERE run_id=?", (run_id,)).fetchone()[0],
        "directory_sources": json.loads(row["directory_receipt"]),
    }


def archive_findings(conn, run_id, *, issuer=None, topic=None, issuer_status=None, needs_review=False, limit=25):
    if issuer:
        resolved = conn.execute("SELECT issuer_id FROM archive_finding_directory WHERE run_id=? AND listing_id=?",
                                (run_id, issuer)).fetchone()
        if resolved and resolved[0]:
            issuer = resolved[0]
    return [{**dict(row), **{key: json.loads(row[key]) for key in ("citation", "rationale", "issuer_ids")}}
            for row in conn.execute("""
        SELECT c.*,d.issuer_status,d.topic,d.method,d.rationale,
               (SELECT json_group_array(i.issuer_id) FROM archive_finding_issuers i
                WHERE (i.run_id,i.import_sha,i.publication_id,i.ordinal,i.component,i.revision)
                    = (d.run_id,d.import_sha,d.publication_id,d.ordinal,d.component,d.revision)) AS issuer_ids
        FROM archive_finding_components c JOIN archive_current_finding_decisions d
            USING(run_id,import_sha,publication_id,ordinal,component)
        WHERE c.run_id=? AND (? IS NULL OR d.topic=?) AND (? IS NULL OR d.issuer_status=?)
          AND (NOT ? OR d.issuer_status IN ('partial','needs_review','unreadable') OR d.topic='unclassified')
          AND (? IS NULL OR EXISTS (
            SELECT 1 FROM archive_finding_issuers i
            WHERE (i.run_id,i.import_sha,i.publication_id,i.ordinal,i.component,i.revision)
                = (d.run_id,d.import_sha,d.publication_id,d.ordinal,d.component,d.revision)
              AND i.issuer_id=?
          ))
        ORDER BY json_extract(c.citation,'$.publication_date') DESC,c.publication_id,c.import_sha,c.ordinal,c.component
        LIMIT ?
    """, (run_id, topic, topic, issuer_status, issuer_status, bool(needs_review), issuer, issuer, limit))]


def archive_screen_findings(conn, run_id, issuer_ids, research_cutoff, limit=4):
    from .findings import EXCLUDED

    if not conn.execute("SELECT 1 FROM archive_finding_runs WHERE id=?", (run_id,)).fetchone():
        raise ValueError(f"Unknown archive finding review {run_id}")
    grouped, seen = defaultdict(list), set()
    rows = conn.execute("""
        SELECT i.issuer_id,d.topic,c.body,c.citation
        FROM archive_current_finding_issuers i
        JOIN archive_current_finding_decisions d USING(run_id,import_sha,publication_id,ordinal,component,revision)
        JOIN archive_finding_components c USING(run_id,import_sha,publication_id,ordinal,component)
        WHERE i.run_id=? AND i.issuer_id IN (SELECT value FROM json_each(?))
          AND d.topic NOT IN (SELECT value FROM json_each(?))
          AND json_extract(c.citation,'$.observation_recorded_at')<=?
          AND substr(json_extract(c.citation,'$.publication_date'),1,10)<=substr(?,1,10)
          AND NOT EXISTS (
              SELECT 1 FROM publication_claim_retractions r
              WHERE r.publication_id=c.publication_id AND r.claim_key=json_extract(c.citation,'$.claim_key')
                AND r.recorded_at>json_extract(c.citation,'$.observation_recorded_at') AND r.recorded_at<=?
          )
        ORDER BY CASE d.topic WHEN 'buyback' THEN 0 WHEN 'dividend' THEN 0 WHEN 'regulatory' THEN 0
                 WHEN 'corporate_event' THEN 0 WHEN 'commercial' THEN 1 ELSE 2 END,
                 json_extract(c.citation,'$.publication_date') DESC,c.publication_id,c.ordinal,c.component
    """, (run_id, canonical(sorted(issuer_ids)), canonical([*EXCLUDED, "evidence_context", "no_specific_topic"]),
          research_cutoff, research_cutoff, research_cutoff))
    for row in rows:
        issuer = row["issuer_id"]
        if len(grouped[issuer]) >= limit:
            continue
        citation = json.loads(row["citation"])
        claim = issuer, citation["claim_key"], row["topic"]
        if claim not in seen:
            seen.add(claim)
            grouped[issuer].append({"topic": row["topic"], "text": row["body"], **citation})
    return dict(grouped)


def apply_archive_reviews(conn, run_id, file, *, root=REPOSITORY_DIR):
    """Append source-checked decisions to exact claim components."""
    from .archive_topics import LEGACY_TOPIC
    from .findings import TOPICS

    initialize(conn)
    file = Path(file)
    packet = json.loads(file.read_bytes())
    payload = canonical(packet)
    checksum = digest(payload)
    archive = conn.execute("SELECT 1 FROM archive_finding_runs WHERE id=?", (run_id,)).fetchone()
    if not archive:
        raise ValueError(f"Unknown archive finding review {run_id}")
    listings = [json.loads(row[0]) for row in conn.execute(
        "SELECT payload FROM archive_finding_directory WHERE run_id=?", (run_id,))]
    matcher = ArchiveIssuerMatcher(listings)
    allowed_topics = set(LEGACY_TOPIC) | set(TOPICS) | {
        "evidence_context", "unclassified", "no_specific_topic", "earnings_calendar", "operating_results"
    }
    stamp = now()
    counts, seen, files = Counter(), set(), {}
    with transaction(conn):
        previous = conn.execute("SELECT applied FROM archive_finding_review_imports WHERE run_id=? AND sha256=?",
                                (run_id, checksum)).fetchone()
        if previous:
            return {"applied": 0, "previously_applied": previous[0], "sha256": checksum}
        for review in packet["decisions"]:
            key = run_id, *(review[k] for k in ("import_sha", "publication_id", "ordinal"))
            anchor = review.get("body_contains")
            excerpt = review.get("excerpt")
            if not anchor:
                raise ValueError(f"Source review requires an exact component anchor for {key[2]}")
            candidates = [row for row in conn.execute("""
                SELECT c.body,c.citation,d.component,d.revision,d.issuer_status,d.topic,d.rationale
                FROM archive_finding_components c JOIN archive_current_finding_decisions d
                    USING(run_id,import_sha,publication_id,ordinal,component)
                WHERE c.run_id=? AND c.import_sha=? AND c.publication_id=? AND c.ordinal=?
                  AND (? IS NULL OR json_extract(c.citation,'$.excerpt_of_component') IS NULL)
            """, (*key, excerpt)) if row["body"] and anchor in row["body"]]
            if len(candidates) != 1:
                raise ValueError(f"Review anchor matches {len(candidates)} components for {key[2]} ordinal {key[3]}: {anchor!r}")
            prior = candidates[0]
            component_id = (*key, prior["component"])
            if (component_id, excerpt) in seen:
                raise ValueError(f"Duplicate component in one review import: {key[2]} ordinal {key[3]}")
            seen.add((component_id, excerpt))
            topic = review.get("topic", prior["topic"])
            issuer_status = review.get("issuer_status", prior["issuer_status"])
            reason = review["reason"]
            if (topic not in allowed_topics or issuer_status not in {
                    "confirmed", "confirmed_with_unassigned_references", "partial", "needs_review", "no_company",
                    "no_issuer_identified", "no_issuer_assigned"}
                    or not isinstance(reason, str) or not reason.strip()):
                raise ValueError(f"Invalid assignment for {key[2]} ordinal {key[3]}")
            citation = json.loads(prior["citation"])
            location = review.get("source_location") or citation.get("location")
            location_path = location and (root / location["path"]).resolve()
            if not location_path or not location_path.is_relative_to(root.resolve()) or not location.get("sha256"):
                raise ValueError(f"Source review needs a project citation with SHA-256 for {key[2]}")
            if location_path not in files:
                files[location_path] = digest(location_path.read_bytes())
            if files[location_path] != location["sha256"]:
                raise ValueError(f"Archive citation changed on disk for {key[2]}: {location['path']}")
            issuers = set()
            if "issuer_symbols" in review:
                for symbol in review["issuer_symbols"]:
                    found = matcher.resolve_listing(symbol)
                    if len(found) != 1:
                        raise ValueError(f"Unresolved issuer directory reference {symbol} in {key[2]}")
                    issuers.update(found)
            else:
                issuers.update(row[0] for row in conn.execute("""
                    SELECT issuer_id FROM archive_finding_issuers
                    WHERE (run_id,import_sha,publication_id,ordinal,component,revision)=(?,?,?,?,?,?)
                """, (*component_id, prior["revision"])))
            for symbol in review.get("exclude_issuer_symbols", []):
                found = matcher.resolve_listing(symbol)
                if len(found) != 1 or not found.issubset(issuers):
                    raise ValueError(f"Excluded issuer {symbol} was unresolved or absent in {key[2]}")
                issuers.difference_update(found)
            if bool(issuers) != (issuer_status in {"confirmed", "confirmed_with_unassigned_references", "partial"}):
                raise ValueError(f"Review issuer disposition conflicts with its confirmed IDs for {key[2]}")
            if excerpt:
                if not isinstance(excerpt, str) or excerpt not in prior["body"] or excerpt == prior["body"]:
                    raise ValueError(f"Catalyst excerpt must be a distinct exact span of {key[2]} ordinal {key[3]}")
                if topic == prior["topic"]:
                    raise ValueError(f"Catalyst excerpt must have an independently classified topic for {key[2]}")
                source_component = prior["component"]
                duplicate = conn.execute("""
                    SELECT 1 FROM archive_finding_components
                    WHERE (run_id,import_sha,publication_id,ordinal)=(?,?,?,?) AND body=? AND
                        json_extract(citation,'$.excerpt_of_component')=?
                """, (*key, excerpt, source_component)).fetchone()
                if duplicate:
                    raise ValueError(f"Catalyst excerpt is already recorded for {key[2]}")
                next_component = conn.execute("""
                    SELECT max(component)+1 FROM archive_finding_components
                    WHERE (run_id,import_sha,publication_id,ordinal)=(?,?,?,?)
                """, key).fetchone()[0]
                citation["excerpt_of_component"] = source_component
                revision = (*key, next_component, 0)
                conn.execute("INSERT INTO archive_finding_components VALUES (?,?,?,?,?,?,?)",
                             (*revision[:-1], excerpt, canonical(citation)))
            else:
                revision = (*component_id, prior["revision"] + 1)
            rationale = {"source_review_reason": reason, "source_review_location": location,
                         "previous_revision": prior["revision"]}
            conn.execute("INSERT INTO archive_finding_decisions VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                         (*revision, stamp, "source_checked", issuer_status, topic, canonical(rationale)))
            conn.executemany("INSERT INTO archive_finding_issuers VALUES (?,?,?,?,?,?,?)",
                             ((*revision, issuer) for issuer in sorted(issuers)))
            counts[issuer_status] += 1
        total = sum(counts.values())
        conn.execute("INSERT INTO archive_finding_review_imports VALUES (?,?,?,?,?,?)",
                     (run_id, checksum, stamp, str(file), payload, total))
    return {"applied": total, "issuer_status": dict(counts), "sha256": checksum}
