"""Rebuildable archive index and append-only, analyst-authored research records."""

from contextlib import contextmanager
from datetime import date, datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3

REVIEW_STATUSES = ("reviewed", "no_material_claim", "needs_verification")

CLAIM_MENTIONS_VIEW = """
CREATE VIEW IF NOT EXISTS publication_claim_mentions AS
    SELECT DISTINCT publication_id, claim_key FROM publication_active_claim_observations
"""

INDEXED_ACTIVE_CLAIMS = """
CREATE VIEW publication_active_claim_observations AS
    SELECT o.publication_id, o.recorded_at, o.import_sha, o.claim_key, o.origin, o.evidence_type, o.location
    FROM publication_claim_rows o
    WHERE NOT EXISTS (
        SELECT 1 FROM publication_claim_retractions r
        WHERE r.publication_id = o.publication_id AND r.claim_key = o.claim_key
          AND r.recorded_at > o.recorded_at
    )
"""

CLAIM_ROW_FIELDS = """json_extract(j.value,'$.claim_key'), json_extract(j.value,'$.origin'),
    json_extract(j.value,'$.evidence_type'), json_extract(j.value,'$.location'),
    json_extract(j.value,'$.claim_kind'), json_extract(j.value,'$.attributed_to'),
    json_extract(j.value,'$.evidence_origin_id'), j.value"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS archive_runs (
    id INTEGER PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT, receipt TEXT
);
CREATE TABLE IF NOT EXISTS files (
    id INTEGER PRIMARY KEY, path TEXT NOT NULL, archive TEXT NOT NULL, sha256 TEXT NOT NULL,
    size INTEGER NOT NULL, kind TEXT NOT NULL, status TEXT NOT NULL, detail TEXT,
    first_run INTEGER REFERENCES archive_runs(id), active INTEGER NOT NULL,
    UNIQUE(path, sha256)
);
CREATE UNIQUE INDEX IF NOT EXISTS current_file ON files(path) WHERE active=1;
CREATE TABLE IF NOT EXISTS publications (
    id TEXT PRIMARY KEY, url TEXT, title TEXT, author TEXT, publication_date TEXT
);
CREATE TABLE IF NOT EXISTS appearances (
    id INTEGER PRIMARY KEY, file_id INTEGER NOT NULL REFERENCES files(id),
    publication_id TEXT REFERENCES publications(id), loc_type TEXT NOT NULL,
    start INTEGER NOT NULL, end INTEGER NOT NULL, access TEXT NOT NULL,
    UNIQUE(file_id, loc_type, start, end)
);
CREATE TABLE IF NOT EXISTS pdf_links (
    appearance_id INTEGER NOT NULL REFERENCES appearances(id), path TEXT NOT NULL,
    publication_id TEXT NOT NULL REFERENCES publications(id), PRIMARY KEY(appearance_id,path)
);
CREATE INDEX IF NOT EXISTS appearances_publication ON appearances(publication_id, file_id);
CREATE TABLE IF NOT EXISTS passages (
    id INTEGER PRIMARY KEY, scope TEXT NOT NULL, digest TEXT NOT NULL, UNIQUE(scope, digest)
);
CREATE TABLE IF NOT EXISTS passage_locations (
    passage_id INTEGER NOT NULL REFERENCES passages(id),
    appearance_id INTEGER NOT NULL REFERENCES appearances(id),
    start INTEGER NOT NULL, end INTEGER NOT NULL,
    PRIMARY KEY(passage_id, appearance_id, start, end)
);
CREATE INDEX IF NOT EXISTS locations_appearance ON passage_locations(appearance_id);
CREATE VIRTUAL TABLE IF NOT EXISTS passage_terms USING fts5(terms, content='');
CREATE TABLE IF NOT EXISTS review_events (
    publication_id TEXT NOT NULL REFERENCES publications(id), recorded_at TEXT NOT NULL,
    status TEXT NOT NULL, note TEXT NOT NULL,
    PRIMARY KEY(publication_id, recorded_at)
);
CREATE TABLE IF NOT EXISTS research_imports (
    sha256 TEXT PRIMARY KEY, path TEXT NOT NULL, decision_date TEXT NOT NULL, imported_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS publication_review_details (
    publication_id TEXT NOT NULL, recorded_at TEXT NOT NULL,
    import_sha TEXT NOT NULL REFERENCES research_imports(sha256), payload TEXT NOT NULL,
    PRIMARY KEY(import_sha, publication_id),
    FOREIGN KEY(publication_id, recorded_at) REFERENCES review_events(publication_id, recorded_at)
);
CREATE INDEX IF NOT EXISTS review_details_publication ON publication_review_details(publication_id, recorded_at);
CREATE VIEW IF NOT EXISTS publication_content_reviews AS
    SELECT e.rowid AS event_id,e.publication_id,e.recorded_at,e.status,e.note
    FROM review_events e
    WHERE NOT EXISTS (
        SELECT 1 FROM publication_review_details d
        WHERE d.publication_id=e.publication_id AND d.recorded_at=e.recorded_at
          AND (json_extract(d.payload,'$.review_scope')='numeric_screening'
               OR json_type(d.payload,'$.startup_screening')='object'
               OR json_extract(d.payload,'$.review_kind')='startup_metric_verification')
    );
CREATE VIEW IF NOT EXISTS publication_claim_observations AS
    SELECT r.publication_id, r.recorded_at, r.import_sha,
           json_extract(o.value, '$.claim_key') AS claim_key,
           json_extract(o.value, '$.origin') AS origin,
           json_extract(o.value, '$.evidence_type') AS evidence_type,
           json_extract(o.value, '$.location') AS location
    FROM publication_review_details r JOIN json_each(r.payload, '$.claim_observations') o;
CREATE VIEW IF NOT EXISTS publication_active_claim_observations AS
    SELECT observation.*
    FROM publication_claim_observations observation
    WHERE NOT EXISTS (
        SELECT 1
        FROM publication_review_details correction
        JOIN json_each(correction.payload, '$.retracted_claim_keys') retraction
        WHERE correction.publication_id = observation.publication_id
          AND correction.recorded_at > observation.recorded_at
          AND retraction.value = observation.claim_key
    );
CREATE TABLE IF NOT EXISTS research_sources (
    id TEXT NOT NULL, digest TEXT NOT NULL, author TEXT, origin_id TEXT, url TEXT, payload TEXT NOT NULL,
    PRIMARY KEY(id, digest)
);
CREATE TABLE IF NOT EXISTS hypotheses (
    id TEXT NOT NULL, decision_date TEXT NOT NULL, ticker TEXT, status TEXT, payload TEXT NOT NULL,
    import_sha TEXT NOT NULL REFERENCES research_imports(sha256), PRIMARY KEY(id, decision_date)
);
CREATE TABLE IF NOT EXISTS claims (
    id TEXT NOT NULL, digest TEXT NOT NULL, kind TEXT, status TEXT, payload TEXT NOT NULL,
    PRIMARY KEY(id, digest)
);
CREATE TABLE IF NOT EXISTS hypothesis_claims (
    hypothesis_id TEXT NOT NULL, decision_date TEXT NOT NULL, claim_id TEXT NOT NULL, claim_digest TEXT NOT NULL,
    PRIMARY KEY(hypothesis_id, decision_date, claim_id),
    FOREIGN KEY(hypothesis_id, decision_date) REFERENCES hypotheses(id, decision_date),
    FOREIGN KEY(claim_id, claim_digest) REFERENCES claims(id, digest)
);
CREATE TABLE IF NOT EXISTS hypothesis_sources (
    hypothesis_id TEXT NOT NULL, decision_date TEXT NOT NULL, source_id TEXT NOT NULL, source_digest TEXT NOT NULL,
    PRIMARY KEY(hypothesis_id, decision_date, source_id),
    FOREIGN KEY(hypothesis_id, decision_date) REFERENCES hypotheses(id, decision_date),
    FOREIGN KEY(source_id, source_digest) REFERENCES research_sources(id, digest)
);
CREATE TABLE IF NOT EXISTS evidence_links (
    hypothesis_id TEXT NOT NULL, decision_date TEXT NOT NULL, from_id TEXT NOT NULL,
    relation TEXT NOT NULL, to_id TEXT NOT NULL,
    PRIMARY KEY(hypothesis_id, decision_date, from_id, relation, to_id),
    FOREIGN KEY(hypothesis_id, decision_date) REFERENCES hypotheses(id, decision_date)
);
CREATE TABLE IF NOT EXISTS weekly_decisions (
    id TEXT PRIMARY KEY, hypothesis_id TEXT NOT NULL, hypothesis_date TEXT NOT NULL,
    published_at TEXT NOT NULL, payload TEXT NOT NULL,
    FOREIGN KEY(hypothesis_id, hypothesis_date) REFERENCES hypotheses(id, decision_date)
);
CREATE TABLE IF NOT EXISTS outcome_events (
    id TEXT PRIMARY KEY, decision_id TEXT NOT NULL REFERENCES weekly_decisions(id),
    observed_at TEXT NOT NULL, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS claim_resolutions (
    id TEXT PRIMARY KEY, claim_id TEXT NOT NULL, claim_digest TEXT NOT NULL,
    observed_at TEXT NOT NULL, payload TEXT NOT NULL,
    FOREIGN KEY(claim_id, claim_digest) REFERENCES claims(id, digest)
);
CREATE TABLE IF NOT EXISTS claim_rechecks (
    hypothesis_id TEXT NOT NULL, hypothesis_date TEXT NOT NULL,
    claim_id TEXT NOT NULL, claim_digest TEXT NOT NULL, checked_at TEXT NOT NULL,
    recheck_on TEXT, import_sha TEXT NOT NULL REFERENCES research_imports(sha256), payload TEXT NOT NULL,
    PRIMARY KEY(hypothesis_id, claim_id, claim_digest, checked_at),
    FOREIGN KEY(hypothesis_id, hypothesis_date, claim_id)
        REFERENCES hypothesis_claims(hypothesis_id, decision_date, claim_id),
    FOREIGN KEY(claim_id, claim_digest) REFERENCES claims(id, digest)
);
""" + CLAIM_MENTIONS_VIEW + ";"


def now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(text):
    if isinstance(text, str):
        text = text.encode("utf-8")
    return hashlib.sha256(text).hexdigest()


def open_store(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    _index_claim_rows(conn)
    mentions_sql = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='view' AND name='publication_claim_mentions'"
    ).fetchone()[0]
    if "publication_active_claim_observations" not in mentions_sql:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DROP VIEW publication_claim_mentions")
            conn.execute(CLAIM_MENTIONS_VIEW)
    for table in (
        "research_imports", "research_sources", "hypotheses", "claims", "hypothesis_claims",
        "hypothesis_sources", "evidence_links", "weekly_decisions", "outcome_events",
        "claim_resolutions", "claim_rechecks", "review_events", "publication_review_details",
        "publication_claim_rows", "publication_claim_retractions",
    ):
        for operation in ("UPDATE", "DELETE"):
            conn.execute(f"""
                CREATE TRIGGER IF NOT EXISTS {table}_{operation.lower()}
                BEFORE {operation} ON {table}
                BEGIN SELECT raise(ABORT, 'Research history is append-only'); END
            """)
    return conn


@contextmanager
def transaction(conn):
    conn.execute("BEGIN IMMEDIATE")
    with conn:
        yield


def _index_claim_rows(conn):
    def installed():
        view = conn.execute("SELECT sql FROM sqlite_master WHERE name='publication_active_claim_observations'")
        return "publication_claim_rows" in view.fetchone()[0]

    if installed():
        return
    with transaction(conn):
        if installed():
            return
        conn.execute("""
            CREATE TABLE publication_claim_rows (
                publication_id TEXT NOT NULL, recorded_at TEXT NOT NULL, import_sha TEXT NOT NULL,
                ordinal INTEGER NOT NULL, claim_key TEXT, origin, evidence_type TEXT, location,
                kind TEXT, attributed_to TEXT, evidence_origin_id TEXT, payload TEXT NOT NULL,
                PRIMARY KEY(import_sha,publication_id,ordinal),
                FOREIGN KEY(import_sha,publication_id) REFERENCES publication_review_details(import_sha,publication_id)
            )
        """)
        conn.execute("""
            CREATE TABLE publication_claim_retractions (
                publication_id TEXT NOT NULL, recorded_at TEXT NOT NULL, import_sha TEXT NOT NULL,
                ordinal INTEGER NOT NULL, claim_key,
                PRIMARY KEY(import_sha,publication_id,ordinal),
                FOREIGN KEY(import_sha,publication_id) REFERENCES publication_review_details(import_sha,publication_id)
            )
        """)
        conn.execute("CREATE INDEX claim_rows_key ON publication_claim_rows(claim_key,publication_id,recorded_at)")
        conn.execute("CREATE INDEX claim_rows_publication ON publication_claim_rows(publication_id,recorded_at)")
        conn.execute("CREATE INDEX claim_retraction_lookup ON publication_claim_retractions(publication_id,claim_key,recorded_at)")
        conn.execute(f"""
            INSERT INTO publication_claim_rows
            SELECT r.publication_id,r.recorded_at,r.import_sha,j.key,{CLAIM_ROW_FIELDS}
            FROM publication_review_details r JOIN json_each(r.payload,'$.claim_observations') j
        """)
        conn.execute("""
            INSERT INTO publication_claim_retractions
            SELECT r.publication_id,r.recorded_at,r.import_sha,j.key,j.value
            FROM publication_review_details r JOIN json_each(r.payload,'$.retracted_claim_keys') j
        """)
        conn.execute(f"""
            CREATE TRIGGER publication_review_index_claims AFTER INSERT ON publication_review_details
            BEGIN
                INSERT INTO publication_claim_rows
                SELECT NEW.publication_id,NEW.recorded_at,NEW.import_sha,j.key,{CLAIM_ROW_FIELDS}
                FROM json_each(NEW.payload,'$.claim_observations') j;
                INSERT INTO publication_claim_retractions
                SELECT NEW.publication_id,NEW.recorded_at,NEW.import_sha,j.key,j.value
                FROM json_each(NEW.payload,'$.retracted_claim_keys') j;
            END
        """)
        conn.execute("DROP VIEW publication_claim_mentions")
        conn.execute("DROP VIEW publication_active_claim_observations")
        conn.execute("DROP VIEW publication_claim_observations")
        conn.execute("""
            CREATE VIEW publication_claim_observations AS
            SELECT publication_id, recorded_at, import_sha, claim_key, origin, evidence_type, location
            FROM publication_claim_rows
        """)
        conn.execute(INDEXED_ACTIVE_CLAIMS)
        conn.execute(CLAIM_MENTIONS_VIEW)


def _source_refs(value, key=None):
    if isinstance(value, dict):
        for item_key, item in value.items():
            yield from _source_refs(item, item_key)
    elif isinstance(value, list):
        for item in value:
            yield from _source_refs(item, key)
    elif isinstance(value, str) and key in ("source_id", "source_ids"):
        yield value


def _import_publication_reviews(conn, reviews, batch_hash, link_existing_reviews):
    if len({review["publication_id"] for review in reviews}) != len(reviews):
        raise ValueError("Duplicate publication review")
    added = 0
    stamp = now()
    for review in reviews:
        publication_id, status, note = (review[key] for key in ("publication_id", "status", "note"))
        if status not in REVIEW_STATUSES:
            raise ValueError(f"Unknown review status for {publication_id}")
        if conn.execute("""
            SELECT 1 FROM publication_review_details WHERE import_sha=? AND publication_id=?
        """, (batch_hash, publication_id)).fetchone():
            continue
        if link_existing_reviews:
            event = conn.execute("""
                SELECT recorded_at FROM review_events WHERE publication_id=? AND status=? AND note=?
                ORDER BY rowid DESC LIMIT 1
            """, (publication_id, status, note)).fetchone()
            if event is None:
                raise ValueError(f"Missing existing review event for {publication_id}")
            recorded_at = event[0]
        else:
            recorded_at = stamp
            conn.execute("INSERT INTO review_events VALUES (?,?,?,?)", (publication_id, recorded_at, status, note))
        conn.execute("INSERT INTO publication_review_details VALUES (?,?,?,?)",
                     (publication_id, recorded_at, batch_hash, canonical(review)))
        added += 1
    return added


def _import_claim_rechecks(conn, entries, batch_hash):
    added = 0
    for entry in entries:
        hypothesis = entry["hypothesis_id"]
        version = date.fromisoformat(entry["hypothesis_date"]).isoformat()
        claim = entry["claim_id"]
        checked_at = datetime.fromisoformat(entry["checked_at"])
        if checked_at.utcoffset() is None:
            raise ValueError("Claim recheck checked_at needs a timezone offset")
        stamp = checked_at.astimezone(timezone.utc).isoformat(timespec="microseconds")
        due = entry["recheck_on"]
        if due is not None:
            due = date.fromisoformat(due).isoformat()
        if not isinstance(entry["reason"], str) or not entry["reason"].strip():
            raise ValueError("Claim recheck needs a reason naming the next evidence to check")
        keys = entry.get("publication_claim_keys", [])
        if (not isinstance(keys, list) or any(not isinstance(key, str) or not key.strip() for key in keys)
                or len(keys) != len(set(keys))):
            raise ValueError("Claim recheck publication_claim_keys must contain distinct, non-empty strings")
        link = conn.execute("""
            SELECT claim_digest FROM hypothesis_claims
            WHERE hypothesis_id=? AND decision_date=? AND claim_id=?
        """, (hypothesis, version, claim)).fetchone()
        if link is None:
            raise ValueError(f"No linked claim {claim} for {hypothesis} on {version}")
        identity = (hypothesis, claim, link["claim_digest"], stamp)
        payload = canonical(entry)
        prior = conn.execute("""
            SELECT payload FROM claim_rechecks
            WHERE hypothesis_id=? AND claim_id=? AND claim_digest=? AND checked_at=?
        """, identity).fetchone()
        if prior:
            if prior["payload"] != payload:
                raise ValueError(f"An immutable recheck already exists for {hypothesis}/{claim} at {stamp}")
            continue
        conn.execute("""
            INSERT INTO claim_rechecks
                (hypothesis_id,claim_id,claim_digest,checked_at,hypothesis_date,recheck_on,import_sha,payload)
            VALUES (?,?,?,?,?,?,?,?)
        """, (*identity, version, due, batch_hash, payload))
        added += 1
    return added


def import_register(conn, path, *, link_existing_reviews=False):
    path = Path(path)
    data = json.loads(path.read_bytes())
    if data["schema_version"] != 1:
        raise ValueError("Unsupported register version")
    batch_date = date.fromisoformat(data["as_of_date"]).isoformat()
    batch_hash = digest(canonical(data))
    sources = {src["id"]: src for src in data["sources"]}
    if len(sources) != len(data["sources"]):
        raise ValueError("Duplicate source ID")
    reviews = data.get("publication_reviews", [])
    new = 0
    with transaction(conn):
        if conn.execute("SELECT 1 FROM research_imports WHERE sha256=?", (batch_hash,)).fetchone():
            added = _import_publication_reviews(conn, reviews, batch_hash, link_existing_reviews)
            receipt = {"imported": False, "added_hypotheses": 0, "added_publication_reviews": added, "sha256": batch_hash}
            if "claim_rechecks" in data:
                receipt["added_claim_rechecks"] = 0
            return receipt
        conn.execute("INSERT INTO research_imports VALUES (?,?,?,?)", (batch_hash, str(path.resolve()), batch_date, now()))
        if len({case["id"] for case in data["hypotheses"]}) != len(data["hypotheses"]):
            raise ValueError("Duplicate hypothesis ID")
        for case in data["hypotheses"]:
            case_id = case["id"]
            as_of = date.fromisoformat(case.get("decision_as_of", batch_date)).isoformat()
            if as_of > batch_date:
                raise ValueError(f"Decision date is after register date for {case_id}")
            case_data = {key: value for key, value in case.items() if key not in {"atoms", "links"}}
            current = conn.execute("SELECT import_sha FROM hypotheses WHERE id=? AND decision_date=?", (case_id, as_of)).fetchone()
            if current:
                raise ValueError(f"Historical decision already exists for {case_id} on {as_of}")
            conn.execute("INSERT INTO hypotheses VALUES (?,?,?,?,?,?)", (
                case_id, as_of, case.get("asset", {}).get("ticker"), case["status"], canonical(case_data), batch_hash,
            ))
            atoms = case.get("atoms", [])
            atom_ids = {atom["id"] for atom in atoms}
            if len(atom_ids) != len(atoms) or atom_ids.intersection(sources):
                raise ValueError(f"Duplicate claim or source/claim ID overlap for {case_id}")
            refs = set(_source_refs(case))
            for edge in case.get("links", []):
                for endpoint in (edge["from"], edge["to"]):
                    if endpoint not in atom_ids:
                        refs.add(endpoint)
                conn.execute("INSERT INTO evidence_links VALUES (?,?,?,?,?)", (
                    case_id, as_of, edge["from"], edge["relation"], edge["to"],
                ))
            for source_id in sorted(refs):
                src = sources[source_id]
                payload = canonical(src)
                key = digest(payload)
                conn.execute("INSERT OR IGNORE INTO research_sources VALUES (?,?,?,?,?,?)", (
                    source_id, key, src.get("author"), src.get("origin_id"), src.get("url"), payload,
                ))
                conn.execute("INSERT INTO hypothesis_sources VALUES (?,?,?,?)", (case_id, as_of, source_id, key))
            for atom in atoms:
                payload = canonical(atom)
                key = digest(payload)
                conn.execute("INSERT OR IGNORE INTO claims VALUES (?,?,?,?,?)",
                             (atom["id"], key, atom.get("kind"), atom.get("status"), payload))
                conn.execute("INSERT INTO hypothesis_claims VALUES (?,?,?,?)", (case_id, as_of, atom["id"], key))
            new += 1
        added = _import_publication_reviews(conn, reviews, batch_hash, link_existing_reviews)
        receipt = {"imported": True, "added_hypotheses": new, "added_publication_reviews": added, "sha256": batch_hash}
        if "claim_rechecks" in data:
            receipt["added_claim_rechecks"] = _import_claim_rechecks(conn, data["claim_rechecks"], batch_hash)
    return receipt


def packet(conn, case_id, as_of=None):
    row = conn.execute("""
        SELECT * FROM hypotheses WHERE id=? AND decision_date<=? ORDER BY decision_date DESC LIMIT 1
    """, (case_id, date.fromisoformat(as_of).isoformat() if as_of else "9999-12-31")).fetchone()
    if not row:
        raise ValueError(f"No hypothesis version for {case_id} at the requested cutoff")
    params = (case_id, row["decision_date"])
    case = json.loads(row["payload"])
    case["atoms"] = [json.loads(x[0]) for x in conn.execute("""
        SELECT c.payload FROM hypothesis_claims h JOIN claims c ON (h.claim_id,h.claim_digest)=(c.id,c.digest)
        WHERE h.hypothesis_id=? AND h.decision_date=? ORDER BY c.id
    """, params)]
    case["links"] = [dict(edge) for edge in conn.execute("""
        SELECT from_id AS "from", relation, to_id AS "to" FROM evidence_links
        WHERE hypothesis_id=? AND decision_date=? ORDER BY from_id,relation,to_id
    """, params)]
    sources = [json.loads(x[0]) for x in conn.execute("""
        SELECT s.payload FROM hypothesis_sources h JOIN research_sources s
        ON (h.source_id,h.source_digest)=(s.id,s.digest)
        WHERE h.hypothesis_id=? AND h.decision_date=? ORDER BY s.id
    """, params)]
    return {"decision_date": row["decision_date"], "register_sha256": row["import_sha"], "hypothesis": case, "sources": sources}
