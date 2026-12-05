"""Record explicit issuer and topic dispositions for an existing review queue."""

from collections import Counter
from itertools import groupby
import json
import re

from .archive_issuer_match import ArchiveIssuerMatcher
from .archive_review import initialize
from .archive_topics import contextual_topic
from .store import canonical, now, transaction

PENDING_ISSUER = frozenset({"needs_review", "partial", "unreadable"})
NON_SPECIFIC_TOPICS = frozenset({"unclassified", "evidence_context", "no_specific_topic"})
NON_COMPANY_TOPICS = frozenset({"macro", "commodity", "credit_market", "evidence_context"})
GENERIC_ALIASES = frozenset("""
    action basis billion capital central close core daily deep dividend early federal finance forward future futures
    group growth high horizon income index industry interest inverse key large level limit long market metal
    national nasdaq new next oil open options pilot power price profit public real return risk shift short silver small
    smart stock supply target technology token union united value volume yield
""".split())
COVERAGE_EVIDENCE = re.compile(
    r"^(?:(?:the )?(?:figure|table|chart|image|numbers?|quotes?|prices?|figures?|reading) (?:is|was|are|were) "
    r"(?:a |an )?(?:historical |dated |illustrative |market |point[- ]in[- ]time )*"
    r"(?:snapshot|example|approximation)\b|(?:neither|none of)\b.{1,150}\b"
    r"(?:appears?|visible|stated|given|provided|documented|present|shown|evidenced|"
    r"in (?:the |attached |available |either )?(?:files|exhibits?|image|source|archives?|capture)|"
    r"gives?|quantif\w*|establish\w*)\b|"
    r"(?:no|without)\s+(?:[\w-]+\s+){0,3}"
    r"(?:details?|methodology|calculation|primary source|denominator|separate confirmation|"
    r"original filing|sample size|numerical inputs?|claim verification|"
    r"market-wide prevalence|estimated probability|source wording)\b|"
    r"(?:the )?(?:methodology|measurement basis|sample design|timing and scope)\b.{0,90}"
    r"(?:unspecified|undocumented|unclear|not (?:specified|provided|stated))\b|"
    r"(?:he|she|it|they|the source|the article|the question|the post)\s+"
    r"(?:gives?|shows?|suppl(?:ies|ied)|provides?|specifies?)\s+no\s+(?:[\w-]+\s+){0,4}"
    r"(?:numbers?|figures?|evidence|data|period|sample|probability|source|timestamp|denominator)\b|"
    r"(?:數據|數字|圖表|報告|資料|截圖)(?:僅|只)(?:供|代表|反映|為|是)|"
    r"(?:未有|未見|沒有|未提供)完整(?:數據|資料|來源|報告|圖表))",
    re.I,
)
DEPENDENT = re.compile(
    r"^(?:(?:and |but |also |while |however[, ]+)?(?:it|its|they|their|"
    r"(?:this|these|those) (?:estimate|figure|values?|points?|scenario|position|reading|range|"
    r"assumptions?|consumer|comparison|account|forecast)|"
    r"the (?:company|issuer|author|report|model|estimate|projection|range|outlook|guidance|scenario|case|reading)|"
    r"(?:base|bull|bear)(?:[- ]case)?|expects?|projects?|estimated?|guides?|predicts?|"
    r"models?|assumes?|compares?|includes?|reaches?|rises?|falls?|grew|increased?|declined?|"
    r"(?:could|would|may|might|should) (?:raise|reach|cut|take|fall|represent|improve|hit))\b|"
    r"(?:另|並|同時|此外|但|惟|該公司|該報告|作者|管理層|其|這|預計|估計|預測|推算|按此|其中))",
    re.I,
)
SUPPLEMENTAL_TOPICS = (
    ("buyback", r"\b(?:restart|resume|expand|authorize|approve|announce)\w* (?:[\w-]+ ){0,4}"
                r"(?:buybacks?|repurchases?)\b|\b(?:expanded|existing|increased) repurchase program\b"),
    ("regulatory", r"\b(?:referred?|send|submit|report)\w* .{0,42}\b(?:to regulators|to a regulator|for regulatory review)"
                   r"\b|\b(?:regulators?|government panel)\b.{0,34}\b(?:considers?|reviews?|warns?|seeks?)\b"),
    ("portfolio", r"\b(?:proposes?|takes?|holds?|adds?|covers?|retains?|closes?)\b.{0,22}\b"
                  r"(?:long positions?|short positions?|shorts|longs|equity exposure)\b|"
                  r"\b(?:hedge funds?|asset managers?|institutional investors?)\b.{0,28}\b"
                  r"(?:net sold|net bought|net selling|net buying|trimmed)\b"),
    ("operating_results", r"\b(?:posted|reported|relays|showed|said|recorded)\b.{0,26}\b"
                          r"(?:\d+(?:\.\d+)?%|year[-– ]over[-– ]year|quarter[-– ]over[-– ]quarter)\b.{0,30}"
                          r"\b(?:revenue|sales|operating income|gross profit) (?:growth|decline|rise|drop)\b"),
    ("capacity_supply", r"\b(?:grid|utility|power|electricity)\b.{0,30}\b"
                        r"(?:capacity reservation|expected availability|energization|availability window)\b|"
                        r"\b(?:power|cooling) and permits?\b|\b(?:delivery|energization) expected in 20\d{2}\b"),
    ("financing", r"\b(?:debt[- ]to[- ]equity|debt/equity|interest coverage|outstanding obligations|"
                  r"bonds? due in 20\d{2}|long-term lease obligations)\b"),
    ("commercial", r"\b(?:signed|active|pending|upcoming)\s+(?:\d+\s+)?(?:LTAs?|supply contracts?|"
                   r"long-term agreements?|distribution agreements?)\b"),
)
SUPPLEMENTAL_TOPICS = tuple((topic, re.compile(pattern, re.I)) for topic, pattern in SUPPLEMENTAL_TOPICS)
CLAIM_TOPICS = (
    ("macro", r"\b(?:cpi|pce|pmi|ppi|jolts|fedwatch|fomc|nonfarm payrolls|retail sales|gdp|"
              r"jobless claims|consumer confidence|unemployment rate|consumer spending|inflation expectations)\b"),
    ("regulatory", r"\b(?:pdufa|fda approval|fda clearance|injunction|antitrust|court ruling|regulatory approval|"
                    r"export controls|permit application|regulatory referral|government investigation)\b"),
    ("corporate_event", r"\b(?:takeover|merger|acquisition|spinoff|spin off|reverse stock split|new ceo|"
                        r"index inclusion|ipo filing|change of control|board appointment)\b"),
    ("valuation", r"\b(?:dcf|discounted cash flow|fair value|fair price|price target|valuations?|"
                   r"terminal value|enterprise value|peer multiples|risk reward|price to earnings)\b"),
    ("portfolio", r"\b(?:portfolio|fund holdings|13f|position weights?|position sizing|"
                   r"added shares|net exposure|sell short|starter position|trimming positions?)\b"),
    ("financing", r"\b(?:debt equity|bond issuance|funding round|senior notes|convertible notes|"
                   r"credit facility|capital raise|debt financing| equity raise|private placement)\b"),
    ("capacity_supply", r"\b(?:capex|fab utilization|foundry yield|wafer volumes?|factory capacity|capacity reservation|"
                         r"capacity targets?|capacity expansion|chip shortage|supply shortage|delivery ramp|production ramp)\b"),
    ("commercial", r"\b(?:backlog|purchase orders?|signed orders?|contract awards?|distribution deal|"
                    r"supply agreement|commercial contract|term supply)\b"),
    ("product_technology", r"\b(?:benchmark|model launch|open weight|reasoning model|chip architecture|"
                            r"inference efficiency|first tapeout|interconnect roadmap|gpu roadmap|"
                            r"product demonstration|prototype|model release)\b"),
    ("operating_results", r"\b(?:reported eps|earnings release|result[s]? earnings|revenue growth|same store sales|"
                           r"adjusted eps|earnings miss|earnings beat|revenue miss|revenue beat|"
                           r"gross margins?|operating margin|formally raised guidance)\b"),
    ("market", r"\b(?:share price|price snapshot|stocks? selloff|stocks? rebound|equity selloff|tape market|"
                 r"index close|daily close|premarket|after hours|price move|market breadth|market close|technical levels)\b"),
    ("dividend", r"\b(?:cash dividend|quarterly dividend|announced dividend|dividend raise|dividends declared|dividend cut)\b"),
    ("buyback", r"\b(?:buybacks?|share repurchases?|repurchase authorization)\b"),
    ("credit_market", r"\b(?:credit spreads?|credit default swaps?|treasury yields?|sovereign yield|bond yields?|cds quotes?)\b"),
    ("commodity", r"\b(?:gold spot|silver spot|spot crude|gold futures|crude prices|commodity prices|"
                  r"commodity futures|copper futures|oil futures)\b"),
)
CLAIM_TOPICS = tuple((topic, re.compile(pattern, re.I)) for topic, pattern in CLAIM_TOPICS)
SUPPORTING_CONTEXT = re.compile(
    r"^(?:[\d$€£¥₩][\d\s,.%+$€£¥₩×x:–-]*$|"
    r"(?:(?:the|a|an|its|their)\s+)?(?:source|archive|excerpt|caption|screenshot|plot|figure|"
    r"panel|context|time frame|details?|figures?|number|reference|baseline|series|source-level|"
    r"range|estimate|comparison|assumptions?|same-author)\s+(?:did|does|is|lists?|show|puts?|"
    r"uses?|shows?|reads?|gives?|was|are|covers?|includes?|shows?|cites?|keeps?)\b|"
    r"(?:no|without)\s+(?:a |any )?(?:completed|confirmed|disclosed|displayed|executable|"
    r"recorded|separate|verified)\s+\w+|"
    r"(?:這組|上述|表內|文中|圖中|當時|當日|數據|未見|暫未|並未|並無|報告沒有))",
    re.I,
)
HAS_SUBSTANCE = re.compile(r"[\d%$€£¥₩×]|\b(?:said|expects?|showed|grew|rose|falls?|"
                           r"report\w*|declin\w*|announc\w*|higher|lower|rolled|extends?)\b|"
                           r"表示|增加|下跌|上升|指出|披露|預計|預測|延後|推算|升|跌", re.I)
COMPANY_CONTINUATION = re.compile(
    r"^(?:and |also |while )?(?:(?:the (?:company|issuer)|it|its|management|"
    r"公司|該公司|管理層|其)(?:\b|(?=[\u3400-\u9fff]))|"
    r"(?:announced|plans?|expects?|reported|raised|lowered|authorized|authorised|declared|filed|"
    r"並(?:宣布|宣佈|表示|預計)|另(?:宣布|宣佈|表示|預計)))",
    re.I,
)
RESOLUTION_METHOD = "archive_context_resolution"

SCHEMA = """
CREATE TABLE IF NOT EXISTS archive_finding_resolutions (
    id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES archive_finding_runs(id),
    opened_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS archive_finding_resolution_scope (
    resolution_id TEXT NOT NULL REFERENCES archive_finding_resolutions(id),
    run_id TEXT NOT NULL, import_sha TEXT NOT NULL, publication_id TEXT NOT NULL, ordinal INTEGER NOT NULL,
    component INTEGER NOT NULL, original_revision INTEGER NOT NULL,
    PRIMARY KEY(resolution_id,run_id,import_sha,publication_id,ordinal,component),
    FOREIGN KEY(run_id,import_sha,publication_id,ordinal,component,original_revision)
        REFERENCES archive_finding_decisions(run_id,import_sha,publication_id,ordinal,component,revision)
);
CREATE TABLE IF NOT EXISTS archive_finding_resolution_receipts (
    resolution_id TEXT PRIMARY KEY REFERENCES archive_finding_resolutions(id),
    closed_at TEXT NOT NULL, receipt TEXT NOT NULL
);
"""


def initialize_resolution(conn):
    initialize(conn)
    conn.executescript(SCHEMA)
    for table in ("archive_finding_resolutions", "archive_finding_resolution_scope",
                  "archive_finding_resolution_receipts"):
        for operation in ("UPDATE", "DELETE"):
            conn.execute(f"""CREATE TRIGGER IF NOT EXISTS {table}_{operation.lower()}
                BEFORE {operation} ON {table}
                BEGIN SELECT raise(ABORT,'Archive resolution history is append-only'); END""")


def prepare_resolution(conn, resolution_id, run_id):
    """Record exact keys from the open queue before workers append corrections."""
    initialize_resolution(conn)
    with transaction(conn):
        existing = conn.execute("SELECT run_id FROM archive_finding_resolutions WHERE id=?", (resolution_id,)).fetchone()
        if existing and existing[0] != run_id:
            raise ValueError(f"Resolution {resolution_id} belongs to another archive review")
        if not existing:
            conn.execute("INSERT INTO archive_finding_resolutions VALUES (?,?,?)", (resolution_id, run_id, now()))
            conn.execute("""
                INSERT INTO archive_finding_resolution_scope
                SELECT ?,run_id,import_sha,publication_id,ordinal,component,revision
                FROM archive_current_finding_decisions WHERE run_id=?
                  AND (topic='unclassified' OR issuer_status IN ('partial','needs_review','unreadable'))
            """, (resolution_id, run_id))
    return conn.execute("SELECT count(*) FROM archive_finding_resolution_scope WHERE resolution_id=?",
                        (resolution_id,)).fetchone()[0]


def _pending(topic, issuer_status):
    return topic == "unclassified" or issuer_status in PENDING_ISSUER


def _topic(body, citation, topics):
    from .archive_resolution_company import company_topic
    from .archive_resolution_market import market_topic

    if not body:
        return "no_specific_topic", "No usable claim text in this component."
    key, kind = citation.get("claim_key"), citation.get("claim_kind")
    if COVERAGE_EVIDENCE.search(body):
        return "evidence_context", "The wording describes source coverage or how to interpret a cited figure."
    for classifier in (company_topic, market_topic):
        result = classifier(body, key, kind)
        if result:
            return result
    for label, pattern in SUPPLEMENTAL_TOPICS:
        if pattern.search(body):
            return label, "The component contains explicit language for this topic."
    result = contextual_topic(body, key, topics)
    if result:
        return result
    if len(topics) == 1 and (DEPENDENT.search(body) or SUPPORTING_CONTEXT.search(body)):
        return next(iter(topics)), "The component continues the only specific topic in the same cited observation."
    key_text = re.sub(r"[^a-z0-9]+", " ", (key or "").casefold())
    explicit = {label for label, pattern in CLAIM_TOPICS if pattern.search(key_text)}
    if len(explicit) == 1 and not topics.difference(explicit) and HAS_SUBSTANCE.search(body):
        return explicit.pop(), "The parent observation identifies one explicit subject and the component adds a figure or statement."
    if SUPPORTING_CONTEXT.search(body) and not HAS_SUBSTANCE.search(body):
        return "evidence_context", "The component is a source or comparison reference without a separately stated claim."
    return "no_specific_topic", "Available text and its claim context support no distinct topic assignment."


def _distinct_evidence(evidence):
    return [entry for entry in evidence
            if not (entry["kind"] == "company_name_or_alias" and entry["mention"] in GENERIC_ALIASES)]


def _issuer(body, existing, original, siblings, matcher, topic):
    body = body or ""
    matched, _, unknown, evidence = matcher.match(body)
    evidence = _distinct_evidence(evidence)
    possible = {issuer for entry in evidence if entry["certainty"] == "candidate" for issuer in entry["issuer_ids"]}
    claimed = {issuer for entry in evidence if entry["certainty"] == "confirmed" and
               entry["kind"] != "bare_listing_symbol_in_context" for issuer in entry["issuer_ids"]}
    original_evidence = original.get("issuer_evidence", ())
    appearances = [item for item in original_evidence if item["kind"] == "company_name_or_alias"]
    common = bool(appearances) and all(item["mention"] in GENERIC_ALIASES for item in appearances)
    conflict = bool(original.get("source_review_reason")) or bool(re.search(r"\b(?:DGX|MOD)\b", body))
    retained = set(existing)
    if topic != "evidence_context" and not original.get("source_review_reason"):
        retained.update(claimed & matched)
        if not retained and len(siblings) == 1 and COMPANY_CONTINUATION.search(body) and not unknown and not conflict:
            if not possible or possible == siblings:
                retained.update(siblings)
                evidence.append({"kind": "continuing_subject", "mention": "same observation",
                                 "issuer_ids": sorted(siblings), "certainty": "confirmed"})
    unmatched = set(unknown) | set(original.get("unmatched_listing_references", ()))
    candidates = possible | {issuer for item in _distinct_evidence(original_evidence)
                             if item["certainty"] == "candidate" for issuer in item["issuer_ids"]}
    candidates.difference_update(retained)
    if retained and (candidates or unmatched or conflict and original.get("source_review_reason")):
        status = "confirmed_with_unassigned_references"
        reason = "Supported issuer links retained. Other references lack sufficient identity evidence."
    elif retained:
        status = "confirmed"
        reason = "An exact directory match or an unambiguous continuing company subject supports the issuer link."
    elif (topic in NON_COMPANY_TOPICS or common or not (body or existing)) and not (candidates or unmatched or conflict):
        status = "no_company"
        reason = "The text contains no supported company subject. Ordinary financial words do not identify an issuer."
    else:
        status = "no_issuer_assigned"
        reason = "No sufficiently supported issuer identity. Candidate names and documented conflicts remain in the audit trail."
    details = {"issuer_resolution_reason": reason, "issuer_evidence": evidence,
               "possible_issuer_ids": sorted(candidates), "unmatched_listing_references": sorted(unmatched)}
    return status, retained, details


def resolve_pending(conn, resolution_id, run_id, *, preview=False, progress=None):
    """Append decisions only for outstanding components in the recorded scope."""
    total = prepare_resolution(conn, resolution_id, run_id)
    published = conn.execute("SELECT receipt FROM archive_finding_resolution_receipts WHERE resolution_id=?",
                             (resolution_id,)).fetchone()
    if published:
        return {**json.loads(published[0]), "already_completed": True}
    directory = [json.loads(row[0]) for row in conn.execute(
        "SELECT payload FROM archive_finding_directory WHERE run_id=?", (run_id,))]
    matcher = ArchiveIssuerMatcher(directory)
    rows = conn.execute("""
        WITH scoped_observations AS (
            SELECT DISTINCT run_id,import_sha,publication_id,ordinal FROM archive_finding_resolution_scope
            WHERE resolution_id=?
        )
        SELECT c.import_sha,c.publication_id,c.ordinal,c.component,c.body,c.citation,d.revision,
               d.method,d.issuer_status,d.topic,d.rationale,s.original_revision,
               (SELECT json_group_array(i.issuer_id) FROM archive_finding_issuers i WHERE
                (i.run_id,i.import_sha,i.publication_id,i.ordinal,i.component,i.revision)
                = (d.run_id,d.import_sha,d.publication_id,d.ordinal,d.component,d.revision)) AS issuer_ids
        FROM scoped_observations o JOIN archive_finding_components c USING(run_id,import_sha,publication_id,ordinal)
        JOIN archive_current_finding_decisions d USING(run_id,import_sha,publication_id,ordinal,component)
        LEFT JOIN archive_finding_resolution_scope s ON s.resolution_id=? AND
            (s.run_id,s.import_sha,s.publication_id,s.ordinal,s.component)
            = (c.run_id,c.import_sha,c.publication_id,c.ordinal,c.component)
        ORDER BY c.import_sha,c.publication_id,c.ordinal,c.component
    """, (resolution_id, resolution_id)).fetchall()

    stamp = now()
    decisions, links = [], []
    issuer_counts, topic_counts, refinements = Counter(), Counter(), Counter()
    preclosed_methods = Counter()
    reopened = 0
    for observation, group in groupby(rows, lambda r: (r["import_sha"], r["publication_id"], r["ordinal"])):
        pieces = list(group)
        parent_topics = {r["topic"] for r in pieces} - NON_SPECIFIC_TOPICS
        sibling_links = {issuer for r in pieces if r["topic"] != "evidence_context"
                         for issuer in json.loads(r["issuer_ids"])}
        for row in pieces:
            if row["original_revision"] is None:
                continue
            issuer_status, topic = row["issuer_status"], row["topic"]
            old = json.loads(row["rationale"])
            issuer_ids = set(json.loads(row["issuer_ids"]))
            if not _pending(topic, issuer_status):
                preclosed_methods[row["method"]] += 1
            else:
                citation = json.loads(row["citation"])
                basis = old.get("topic_basis")
                if topic == "unclassified":
                    topic, basis = _topic(row["body"], citation, parent_topics)
                    refinements[topic] += 1
                rationale = {"topic_basis": basis or "Topic was already supported by the prior decision.",
                             "prior_revision": row["revision"], "resolution_id": resolution_id}
                if issuer_status in PENDING_ISSUER or issuer_status == "no_issuer_identified":
                    issuer_status, issuer_ids, evidence = _issuer(
                        row["body"], issuer_ids, old, sibling_links, matcher, topic
                    )
                    rationale.update(evidence)
                else:
                    rationale["issuer_resolution_reason"] = "Existing source-checked or confirmed issuer decision retained."
                revision_key = (run_id, *observation, row["component"], row["revision"] + 1)
                decisions.append((*revision_key, stamp, RESOLUTION_METHOD, issuer_status, topic, canonical(rationale)))
                links.extend((*revision_key, issuer) for issuer in sorted(issuer_ids))
            issuer_counts[issuer_status] += 1
            topic_counts[topic] += 1
            reopened += _pending(topic, issuer_status)
            if progress and decisions and len(decisions) % 10000 == 0:
                progress(f"Evaluated {len(decisions):,} of {total:,} flagged components")

    already_closed = sum(preclosed_methods.values())
    if total != len(decisions) + already_closed or reopened:
        raise ValueError("Archive resolution did not account for the entire recorded scope")
    result = {
        "resolution_id": resolution_id, "run_id": run_id, "scope": total,
        "closed_with_new_decision": len(decisions), "closed_before_final_batch": already_closed,
        "closure_methods_before_final_batch": dict(preclosed_methods),
        "issuer_dispositions": dict(issuer_counts), "topic_dispositions": dict(topic_counts),
        "new_topic_assignments": dict(refinements), "remaining_in_scope": reopened,
    }
    if preview:
        return {**result, "preview": True}
    with transaction(conn):
        if conn.execute("SELECT 1 FROM archive_finding_resolution_receipts WHERE resolution_id=?",
                        (resolution_id,)).fetchone():
            raise ValueError(f"Resolution {resolution_id} was completed concurrently")
        conn.executemany("INSERT INTO archive_finding_decisions VALUES (?,?,?,?,?,?,?,?,?,?,?)", decisions)
        conn.executemany("INSERT INTO archive_finding_issuers VALUES (?,?,?,?,?,?,?)", links)
        remaining = conn.execute("""
             SELECT count(*) FROM archive_finding_resolution_scope s
             JOIN archive_current_finding_decisions d USING(run_id,import_sha,publication_id,ordinal,component)
             WHERE s.resolution_id=? AND (topic='unclassified' OR issuer_status IN ('partial','needs_review','unreadable'))
        """, (resolution_id,)).fetchone()[0]
        total_open = conn.execute("""
             SELECT count(*) FROM archive_current_finding_decisions WHERE run_id=?
             AND (topic='unclassified' OR issuer_status IN ('partial','needs_review','unreadable'))
        """, (run_id,)).fetchone()[0]
        if remaining:
            raise ValueError(f"{remaining} of the scoped decisions are still pending")
        result.update(closed_at=now(), remaining_in_archive_run=total_open)
        conn.execute("INSERT INTO archive_finding_resolution_receipts VALUES (?,?,?)",
                     (resolution_id, result["closed_at"], canonical(result)))
    return result
