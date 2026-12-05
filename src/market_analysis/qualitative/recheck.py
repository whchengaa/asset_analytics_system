"""Find evidence and scheduled checkpoints for the latest open hypothesis claims."""

from collections import defaultdict
from datetime import date, datetime
import json
from zoneinfo import ZoneInfo


OPEN_HYPOTHESIS_STATUSES = (
    "active", "open", "watch", "watch_only", "research_only", "monitor_incremental_content",
    "historical_review_due",
)
CLAIM_STATUSES_NEEDING_CHECK = {
    "attributed_unverified", "attributed_unverified_externally", "needs_primary_verification",
    "needs_verification", "unresolved", "unverified",
}


def _open_claims(conn, hypothesis_id):
    return conn.execute("""
        WITH latest AS (
            SELECT h.id,h.decision_date,h.ticker,h.status,
                row_number() OVER (PARTITION BY h.id ORDER BY h.decision_date DESC) AS position
            FROM hypotheses h WHERE (? IS NULL OR h.id=?)
        )
        SELECT h.id AS hypothesis_id,h.decision_date,h.ticker,h.status AS hypothesis_status,
            c.id AS claim_id,c.digest AS claim_digest,c.status AS claim_status,c.payload AS claim,
            r.payload AS checkpoint,r.checked_at,r.recheck_on,q.payload AS resolution,
            (SELECT min(i.imported_at)
                FROM hypothesis_claims previous
                JOIN hypotheses version ON (version.id,version.decision_date)=
                    (previous.hypothesis_id,previous.decision_date)
                JOIN research_imports i ON i.sha256=version.import_sha
                WHERE (previous.hypothesis_id,previous.claim_id,previous.claim_digest)=
                    (h.id,c.id,c.digest)) AS first_linked_at
        FROM latest h
        JOIN hypothesis_claims hc ON (hc.hypothesis_id,hc.decision_date)=(h.id,h.decision_date)
        JOIN claims c ON (c.id,c.digest)=(hc.claim_id,hc.claim_digest)
        LEFT JOIN claim_rechecks r ON r.rowid=(
            SELECT checkpoint.rowid FROM claim_rechecks checkpoint
            WHERE (checkpoint.hypothesis_id,checkpoint.claim_id,checkpoint.claim_digest)=(h.id,c.id,c.digest)
            ORDER BY checkpoint.checked_at DESC LIMIT 1
        )
        LEFT JOIN claim_resolutions q ON q.rowid=(
            SELECT resolution.rowid FROM claim_resolutions resolution
            WHERE (resolution.claim_id,resolution.claim_digest)=(c.id,c.digest)
            ORDER BY julianday(resolution.observed_at) DESC,resolution.id DESC LIMIT 1
        )
        WHERE h.position=1 AND h.status IN (SELECT value FROM json_each(?))
    """, (hypothesis_id, hypothesis_id, json.dumps(OPEN_HYPOTHESIS_STATUSES))).fetchall()


def _publication_evidence(conn, keys):
    if not keys:
        return {}
    evidence = defaultdict(list)
    for row in conn.execute("""
        WITH keys AS (
            SELECT value AS claim_key FROM json_each(?)
        ), checked AS (
            SELECT r.publication_id,json_extract(v.value,'$.claim_key') AS claim_key,
                max(r.recorded_at) AS checked_at
            FROM publication_review_details r
            JOIN json_each(r.payload,'$.claim_verifications') v
            WHERE json_extract(v.value,'$.claim_key') IN (SELECT claim_key FROM keys)
            GROUP BY r.publication_id,claim_key
        )
        SELECT a.claim_key,a.publication_id,a.import_sha,a.recorded_at,a.payload AS observation,c.checked_at
        FROM publication_claim_rows a
        LEFT JOIN checked c USING(publication_id,claim_key)
        WHERE a.claim_key IN (SELECT claim_key FROM keys)
          AND NOT EXISTS (
            SELECT 1 FROM publication_claim_retractions r
            WHERE r.publication_id=a.publication_id AND r.claim_key=a.claim_key AND r.recorded_at>a.recorded_at
          )
        ORDER BY a.recorded_at,a.publication_id,a.import_sha,a.ordinal
    """, (json.dumps(sorted(keys)),)):
        observation = json.loads(row["observation"])
        origin = observation.get("origin")
        original = origin is True or origin == 1
        origin_id = observation.get("evidence_origin_id")
        if isinstance(origin_id, str) and origin_id:
            identity = ("origin", origin_id)
        elif original:
            identity = ("publication", row["publication_id"])
        else:
            # Without an origin we cannot distinguish a new source from another relay.
            continue
        evidence[row["claim_key"]].append({
            "claim_key": row["claim_key"], "publication_id": row["publication_id"],
            "recorded_at": row["recorded_at"], "import_sha": row["import_sha"],
            "origin": origin, "evidence_origin_id": origin_id, "original": original,
            "evidence_type": observation.get("evidence_type"), "location": observation.get("location"),
            "claim_text": observation.get("claim_text"), "identity": identity,
            "assessed": bool(row["checked_at"] and row["checked_at"] >= row["recorded_at"]),
        })
    return evidence


def _new_evidence(observations, checked_at):
    consumed = {}
    for item in observations:
        if item["recorded_at"] <= checked_at or item["assessed"]:
            origin = item["identity"]
            consumed[origin] = consumed.get(origin, False) or item["original"]
    changes = {}
    for item in observations:
        if item["recorded_at"] <= checked_at or item["assessed"]:
            continue
        origin = item["identity"]
        if consumed.get(origin) or (origin in consumed and not item["original"]):
            continue
        if origin not in changes or (item["original"] and not changes[origin]["original"]):
            changes[origin] = item
    return [
        {key: value for key, value in item.items() if key not in {"identity", "assessed"}}
        for item in sorted(changes.values(), key=lambda item: (item["recorded_at"], item["publication_id"]))
    ]


def claim_rechecks(conn, *, on=None, hypothesis_id=None, include_untracked=False, limit=25):
    on = date.fromisoformat(on) if on is not None else datetime.now(ZoneInfo("Asia/Hong_Kong")).date()
    day = on.isoformat()
    linked = []
    all_keys = set()
    for row in _open_claims(conn, hypothesis_id):
        claim = json.loads(row["claim"])
        checkpoint = json.loads(row["checkpoint"]) if row["checkpoint"] else None
        keys = {row["claim_id"], *claim.get("publication_claim_keys", [])}
        if checkpoint:
            keys.update(checkpoint.get("publication_claim_keys", []))
        all_keys.update(keys)
        linked.append((row, claim, checkpoint, keys))
    publications = _publication_evidence(conn, all_keys)
    result = []
    for row, claim, checkpoint, keys in linked:
        cutoff = row["checked_at"] or row["first_linked_at"]
        new = _new_evidence([item for key in sorted(keys) for item in publications.get(key, ())], cutoff)
        resolution = json.loads(row["resolution"]) if row["resolution"] else None
        outcome = resolution.get("outcome") if resolution else None
        due = row["recheck_on"]
        reasons = []
        if new:
            reasons.append("new_evidence")
        if due and due <= day:
            reasons.append("due")
        if not checkpoint and (outcome == "unresolved" or
                               (outcome is None and row["claim_status"] in CLAIM_STATUSES_NEEDING_CHECK)):
            reasons.append("needs_verification")
        if include_untracked and not checkpoint and not reasons:
            reasons.append("untracked")
        if reasons:
            result.append({
                "hypothesis_id": row["hypothesis_id"], "hypothesis_date": row["decision_date"],
                "hypothesis_status": row["hypothesis_status"], "ticker": row["ticker"],
                "claim_id": row["claim_id"], "claim_digest": row["claim_digest"], "claim": claim,
                "claim_status": row["claim_status"], "checkpoint": checkpoint, "latest_resolution": resolution,
                "recheck_on": due,
                "publication_claim_keys": sorted(keys), "reasons": reasons, "new_evidence": new,
            })
    order = {"new_evidence": 0, "due": 1, "needs_verification": 2, "untracked": 3}
    result.sort(key=lambda item: (
        order[item["reasons"][0]],
        item["recheck_on"] or "9999-12-31",
        item["hypothesis_id"], item["claim_id"],
    ))
    return result[:limit]
