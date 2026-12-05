"""Match dated, cited claim components to known issuers and topics."""

from collections import defaultdict
from datetime import date
import json
import re

from .screen_snapshots import utc_stamp
from .store import canonical, now, packet, transaction

SCHEMA = """
CREATE TABLE IF NOT EXISTS finding_reviews (
    snapshot_id TEXT NOT NULL REFERENCES screen_snapshots(id),
    import_sha TEXT NOT NULL, publication_id TEXT NOT NULL, ordinal INTEGER NOT NULL,
    component INTEGER NOT NULL, recorded_at TEXT NOT NULL, status TEXT NOT NULL,
    topic TEXT NOT NULL, body TEXT NOT NULL, citation TEXT NOT NULL, decision TEXT NOT NULL,
    PRIMARY KEY(snapshot_id,import_sha,publication_id,ordinal,component,recorded_at),
    FOREIGN KEY(import_sha,publication_id,ordinal) REFERENCES publication_claim_rows(import_sha,publication_id,ordinal)
);
CREATE TABLE IF NOT EXISTS finding_review_issuers (
    snapshot_id TEXT NOT NULL, import_sha TEXT NOT NULL, publication_id TEXT NOT NULL,
    ordinal INTEGER NOT NULL, component INTEGER NOT NULL, recorded_at TEXT NOT NULL, issuer_id TEXT NOT NULL,
    PRIMARY KEY(snapshot_id,import_sha,publication_id,ordinal,component,recorded_at,issuer_id),
    FOREIGN KEY(snapshot_id,import_sha,publication_id,ordinal,component,recorded_at)
        REFERENCES finding_reviews(snapshot_id,import_sha,publication_id,ordinal,component,recorded_at)
);
CREATE INDEX IF NOT EXISTS finding_issuer_lookup ON finding_review_issuers(snapshot_id,issuer_id);
CREATE INDEX IF NOT EXISTS reviewed_finding_lookup
    ON finding_reviews(import_sha,publication_id,ordinal,component,recorded_at DESC)
    WHERE json_extract(decision,'$.method')='reviewed';
CREATE TABLE IF NOT EXISTS screen_hypothesis_findings (
    snapshot_id TEXT NOT NULL REFERENCES screen_snapshots(id), issuer_id TEXT NOT NULL,
    hypothesis_id TEXT NOT NULL, decision_date TEXT NOT NULL, payload TEXT NOT NULL,
    PRIMARY KEY(snapshot_id,issuer_id,hypothesis_id,decision_date),
    FOREIGN KEY(hypothesis_id,decision_date) REFERENCES hypotheses(id,decision_date)
);
"""

EXCLUDED = ("earnings_calendar", "operating_results", "unclassified")
CAPITAL_ACTION = re.compile(r"\b(?:declare\w*|authori[zs]\w*|approv\w*|launch\w*|rais\w*|increas\w*|cut|"
                            r"paid|pays|will pay|reinstat\w*|suspend\w*|initiat\w*|repurchas\w*|return\w*)\b|"
                            r"宣布|宣佈|授權|批准|上調|調高|提高|下調|增加|發放|派發|擬回購", re.I)
INHERITED_SUBJECT = re.compile(r"^(?:it\s+|the company\s+|also\s+)?(?:declare\w*|announc\w*|"
                               r"approv\w*|authori[zs]\w*|rais\w*|increas\w*|renew\w*|cut\s|"
                               r"receiv\w*|won|secur\w*|fil\w*|appoint\w*|launch\w*|sign\w*|"
                               r"clos\w*|complet\w*|宣布|宣佈|授權|批准|派發)", re.I)
TOPICS = {
    "dividend": r"\b(?:dividend|distribution per share)s?\b|股息|派息|季息",
    "buyback": r"\b(?:repurchase|buy[- ]?back)s?\b|回購|回购",
    "regulatory": r"\b(?:court|injunction|regulat\w+|legislat\w+|antitrust|permit|lawsuit|sanctions|CFIUS|FTC|FCC|FDA|EMA)\b|監管|法院|許可",
    "corporate_event": r"\b(?:merg\w+|acqui(?:sition|r\w+)|investor day|appoint\w+|index inclusion|delet\w+ from (?:the )?index|spin[- ]?off|filed for IPO|shareholder vote)\b|收購|分拆|股東會|剔出指數|納入指數",
    "company_research": r"\b(?:contracts?|supply agreement|capacity|competition|market share|customers?|partnership|agreement|product|roadmap|valuation|fair value|fair price|financing|backlog|binding order|valuation)\b|合約|訂單|產能|合作|估值",
    "market": r"\b(?:stock|trading|price target|ticker|share price|shareholder|options|holdings|valuation multiple)\b|股價|持股",
    "other_catalyst": r"\b(?:launch\w*|expand\w*|appoint\w*|invest\w*|filed|approved|announc\w*)\b|公告|推出|擴張",
}
TOPICS = {name: re.compile(pattern, re.I) for name, pattern in TOPICS.items()}
CALENDAR = re.compile(r"\b(?:earnings calendar|report(?:s|ing)? (?:after|before) (?:the )?(?:close|open)|earnings dates?|reports? (?:earnings|results) (?:on|tomorrow|this week)|earnings scheduled)\b|財報日程|業績日程|業績日期", re.I)
RESULTS = re.compile(r"\b(?:EPS|EBITDA|quarterly revenue|reported (?:results|sales|revenue)|revenue (?:was|of|grew|fell)|operating (?:income|results|profit|margin)|earnings (?:results|beat|miss)|gross margin|fiscal \w+ guidance|guidance|net profit|FCF/sales|ARR (?:grew|rose|\+)|RPO (?:grew|rose|\+))\b|\b(?:Q[1-4]|FY\d{2,4})\b.{0,28}(?:revenue|sales|profit|results|margin)|業績|調整.{0,4}EPS|毛利率|營收指引|淨利", re.I)
SPLIT = re.compile(r"[;；。]\s*|(?<!Inc\.)(?<!Co\.)(?<!Ltd\.)(?<=[.?!])\s+(?=[A-Z$])|"
                   r"(?i:\s+(?:and|also|alongside)\s+(?=(?:(?:a|an|the|approv\w*|declar\w*|rais\w*|"
                   r"announc\w*|authori[zs]\w*|renew\w*|\$[\d.,]+[BMT]?)\s+){0,4}"
                   r"(?:cash dividend|dividend|share buyback|stock buyback|buyback|share repurchase|repurchase)|"
                   r"(?:also\s+)?(?:receiv\w*|won|secur\w*|fil\w*|appoint\w*|launch\w*|sign\w*|"
                   r"clos\w*|complet\w*)\s+))")
CORPORATE_TAIL = re.compile(r"(?:,?\s+(?:incorporated|inc\.?|corp(?:oration)?\.?|company|limited|ltd\.?|plc|p\.l\.c\.|class\s+[a-z]\s+(?:common|capital) stock))\s*$", re.I)
AMBIGUOUS = {"ON", "A", "AI", "NOW", "CAT", "ALL", "IT", "ARE", "BE", "NET", "OPEN", "TEAM", "DGX"}
COMMON_NAME_PARTS = {"target", "box", "progress", "eagle", "blue", "trust", "carrier", "consensus"}
PUNCT = re.compile(r"[\W_]+", re.UNICODE)


def folded(name):
    return PUNCT.sub(" ", name.casefold()).strip()


def issuer_directory(listings):
    aliases, symbols, venues = defaultdict(set), defaultdict(set), defaultdict(set)
    for item in listings:
        issuer = item.get("issuer_id")
        if not issuer:
            continue
        symbols[item["symbol"]].add(issuer)
        venues[item["exchange"], item["symbol"]].add(issuer)
        name = item["name"].strip()
        trimmed = CORPORATE_TAIL.sub("", name).strip(" ,.")
        for alias in {name, trimmed, trimmed.removeprefix("The "), *item.get("aliases", [])}:
            label = folded(alias)
            if len(label) >= 4 and label.upper() not in AMBIGUOUS and label not in COMMON_NAME_PARTS:
                aliases[label].add(issuer)
    return aliases, symbols, venues


class IssuerMatcher:
    def __init__(self, listings):
        self.aliases, self.symbols, self.venues = issuer_directory(listings)
        labels = sorted(self.aliases, key=lambda label: (-len(label), label))
        self.names = re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, labels)) + r")(?!\w)") if labels else None
        self.symbol_hints = re.compile(r"(?<!\w)(?:(?P<exchange>NASDAQ|NYSE|AMEX|NYSEARCA|NYSEAMERICAN|OTC):\s*|(?P<dollar>\$))"
                                       r"(?P<explicit>[A-Z][A-Z0-9.\-]{0,8})(?![\w.-])|"
                                       r"(?<![\w$])(?P<plain>[A-Z][A-Z0-9.\-]{1,7})(?![\w.-])")

    def match(self, text):
        norm = folded(text)
        confirmed, ambiguous, reasons = set(), set(), []
        if self.names:
            for match in self.names.finditer(norm):
                issuers = self.aliases[match[0]]
                (confirmed if len(issuers) == 1 else ambiguous).update(issuers)
                reasons.append(f"issuer name or alias {match[0]}")
        for match in self.symbol_hints.finditer(text):
            explicit = match["explicit"]
            symbol = explicit or match["plain"]
            venue = match["exchange"]
            if venue == "AMEX":
                venue = "NYSEAMERICAN"
            issuers = self.venues.get((venue, symbol), set()) if venue else self.symbols.get(symbol, set())
            if not issuers:
                continue
            if symbol == "DGX" and not match["exchange"] and "quest diagnostics" not in norm:
                if not re.search(r"\bnvidia\b.*\bdgx\b|\bdgx\s+(?:spark|station|systems?|cloud|superpod)\b", norm):
                    ambiguous.update(issuers)
                    reasons.append("DGX can refer to Quest Diagnostics or NVIDIA systems")
                continue
            if len(issuers) == 1 and (explicit or symbol not in AMBIGUOUS and issuers <= confirmed):
                confirmed.update(issuers)
                reasons.append(f"listing symbol {symbol}")
            elif explicit or symbol not in AMBIGUOUS:
                ambiguous.update(issuers)
                reasons.append(f"unqualified or conflicting symbol {symbol}")
        return sorted(confirmed), sorted(ambiguous - confirmed), sorted(set(reasons))


def components(body):
    """Keep independently stated capital returns when an earnings atom contains both."""
    parts = [part.strip(" ,;–—") for part in SPLIT.split(body) if part.strip(" ,;–—")]
    if not parts:
        return []
    values = []
    for part in parts:
        if CALENDAR.search(part):
            topic = "earnings_calendar"
        elif RESULTS.search(part):
            topic = "operating_results"
        else:
            topic = next((name for name, pattern in TOPICS.items() if pattern.search(part)), "unclassified")
            if topic in {"dividend", "buyback"} and not CAPITAL_ACTION.search(part):
                topic = "unclassified"
        values.append((part, topic))
    return values


def _eligible_rows(conn, lower_date, cutoff):
    return conn.execute("""
        SELECT c.*,p.publication_date,p.title,p.url
        FROM publication_claim_rows c JOIN publications p ON p.id=c.publication_id
        WHERE c.recorded_at<=? AND c.location IS NOT NULL
          AND substr(coalesce(p.publication_date,
              (SELECT json_extract(r.payload,'$.publication_date') FROM publication_review_details r
               WHERE r.import_sha=c.import_sha AND r.publication_id=c.publication_id)),1,10)>=?
          AND NOT EXISTS (
              SELECT 1 FROM publication_claim_retractions r
              WHERE r.publication_id=c.publication_id AND r.claim_key=c.claim_key
                AND r.recorded_at>c.recorded_at AND r.recorded_at<=?
          )
        ORDER BY c.recorded_at,c.publication_id,c.ordinal
    """, (cutoff, lower_date, cutoff))


def automate_findings(conn, snapshot_id, listing_manifest, lower_date):
    """Save explicit matching evidence and leave ambiguous text available for review."""
    conn.executescript(SCHEMA)
    snapshot = conn.execute("SELECT research_cutoff FROM screen_snapshots WHERE id=?", (snapshot_id,)).fetchone()
    if snapshot is None:
        raise ValueError(f"Unknown screen snapshot {snapshot_id}")
    lower_date = date.fromisoformat(lower_date).isoformat()
    matcher = IssuerMatcher(listing_manifest)
    known_issuers = {r.get("issuer_id") for r in listing_manifest}
    receipts = defaultdict(int)
    batch_stamp = now()
    with transaction(conn):
        for row in _eligible_rows(conn, lower_date, snapshot[0]):
            payload = json.loads(row["payload"])
            body = payload.get("claim_text")
            if not body:
                continue
            citation = {"source_url": row["url"], "publication_id": row["publication_id"],
                        "claim_key": row["claim_key"], "author": row["attributed_to"],
                        "evidence_origin_id": row["evidence_origin_id"], "claim_kind": row["kind"],
                        "publication_date": row["publication_date"], "location": json.loads(row["location"]),
                        "additional_locations": payload.get("additional_locations", [])}
            observation_id = snapshot_id, row["import_sha"], row["publication_id"], row["ordinal"]
            prior = {p["component"]: p for p in conn.execute("""
                SELECT * FROM finding_reviews v WHERE snapshot_id=? AND import_sha=? AND publication_id=? AND ordinal=?
                  AND NOT EXISTS (SELECT 1 FROM finding_reviews later
                    WHERE later.snapshot_id=v.snapshot_id AND later.import_sha=v.import_sha
                      AND later.publication_id=v.publication_id AND later.ordinal=v.ordinal
                      AND later.component=v.component AND later.recorded_at>v.recorded_at)
            """, observation_id)}
            results = {}
            previous_issuers = []
            for n, (component, topic) in enumerate(components(body)):
                matched, uncertainty, component_reasons = matcher.match(component)
                if not (matched or uncertainty) and len(previous_issuers) == 1 and INHERITED_SUBJECT.search(component):
                    matched = previous_issuers
                    component_reasons.append("unambiguous continuing issuer from previous clause")
                previous_issuers = matched
                state = "confirmed" if matched else "needs_review"
                if topic == "unclassified":
                    state = "needs_review"
                if not matched and not uncertainty:
                    continue
                decision = canonical({"method": "archived_listing_name_or_symbol", "evidence": component_reasons,
                                      "possible_issuers": uncertainty, "matched_issuers": matched,
                                      "requires_topic_review": topic == "unclassified"})
                results[n] = state, topic, component, decision, matched
            for n, old in prior.items():
                if n not in results:
                    results[n] = ("superseded", old["topic"], old["body"],
                                  canonical({"method": "archived_listing_name_or_symbol",
                                             "reason": "No defensible issuer for current segmentation"}), [])
            for n, (state, topic, component, decision, matched) in results.items():
                identity = (*observation_id, n)
                old = prior.get(n)
                if old and json.loads(old["decision"]).get("method") == "reviewed":
                    continue
                reusable = conn.execute("""
                    SELECT f.topic,f.status,f.decision,
                        (SELECT json_group_array(i.issuer_id) FROM finding_review_issuers i
                         WHERE i.snapshot_id=f.snapshot_id AND i.import_sha=f.import_sha
                           AND i.publication_id=f.publication_id AND i.ordinal=f.ordinal
                           AND i.component=f.component AND i.recorded_at=f.recorded_at) AS issuers
                    FROM finding_reviews f WHERE f.import_sha=? AND f.publication_id=? AND f.ordinal=?
                       AND f.component=? AND f.body=? AND json_extract(f.decision,'$.method')='reviewed'
                    ORDER BY f.recorded_at DESC LIMIT 1
                """, (*identity[1:], component)).fetchone()
                if reusable:
                    reusable_issuers = json.loads(reusable["issuers"])
                    if set(reusable_issuers).issubset(known_issuers):
                        state, topic = reusable["status"], reusable["topic"]
                        decision, matched = reusable["decision"], reusable_issuers
                if old and (old["status"], old["topic"], old["body"], old["decision"]) == (
                    state, topic, component, decision
                ):
                    continue
                conn.execute("INSERT INTO finding_reviews VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                             (*identity, batch_stamp, state, topic, component, canonical(citation), decision))
                conn.executemany("INSERT INTO finding_review_issuers VALUES (?,?,?,?,?,?,?)",
                                 ((*identity, batch_stamp, issuer) for issuer in matched if state == "confirmed"))
                receipts[state] += 1
        receipts["hypothesis"] += _record_hypotheses(conn, snapshot_id, snapshot[0], listing_manifest, lower_date)
        if not receipts["hypothesis"]:
            del receipts["hypothesis"]
    return dict(receipts)


def _record_hypotheses(conn, snapshot, cutoff, listings, lower_date):
    known = {(x["exchange"], x["symbol"]): x for x in listings if x.get("issuer_id")}
    added = 0
    rows = conn.execute("""
        WITH dated AS (
            SELECT h.*,row_number() OVER(PARTITION BY h.id ORDER BY h.decision_date DESC) AS position
            FROM hypotheses h JOIN research_imports r ON r.sha256=h.import_sha
            WHERE h.decision_date BETWEEN ? AND substr(?,1,10) AND r.imported_at<=?
        ) SELECT * FROM dated WHERE position=1
    """, (lower_date, cutoff, cutoff))
    for row in rows:
        case = json.loads(row["payload"])
        if row["status"] in {"withdrawn", "rejected", "closed"}:
            continue
        asset = case.get("asset", {})
        listing = known.get((asset.get("exchange"), asset.get("ticker")))
        body = case.get("claim")
        if not listing or not body or not isinstance(asset.get("issuer"), str):
            continue
        if folded(asset["issuer"]) not in issuer_directory([listing])[0]:
            continue
        parts = [(part, topic) for part, topic in components(body) if topic not in EXCLUDED]
        if not parts:
            continue
        evidence = packet(conn, row["id"], row["decision_date"])
        sources = {s["id"]: s for s in evidence["sources"]}
        relied_on = [sources[sid] for atom in evidence["hypothesis"].get("atoms", [])
                     if atom.get("status") in {"verified_primary", "primary_checked"}
                     for sid in atom.get("source_ids", []) if sid in sources and sources[sid].get("url")]
        if not relied_on:
            continue
        source = relied_on[0]
        valid_text = " ".join(part for part, _ in parts)
        finding = {"topic": parts[0][1], "claim_kind": "forecast", "text": f"Dated hypothesis · {valid_text}",
                   "claim_key": row["id"], "publication_id": row["id"], "source_url": source["url"],
                   "author": source.get("author"), "publication_date": row["decision_date"],
                   "location": {"source_id": source["id"]}, "additional_locations": relied_on[1:]}
        added += conn.execute("INSERT OR IGNORE INTO screen_hypothesis_findings VALUES (?,?,?,?,?)",
                              (snapshot, listing["issuer_id"], row["id"], row["decision_date"],
                               canonical(finding))).rowcount
    return added


def manual_finding_review(conn, snapshot_id, correction):
    """Append a reviewed assignment to an existing component, keeping the cited revision."""
    conn.executescript(SCHEMA)
    identity = (snapshot_id, *(correction[k] for k in ("import_sha", "publication_id", "ordinal", "component")))
    known = {r[0] for r in conn.execute(
        "SELECT issuer_id FROM screen_listings WHERE snapshot_id=? AND issuer_id IS NOT NULL", (snapshot_id,))}
    issuers = correction.get("issuer_ids", [])
    topic = correction["topic"]
    confirmed = bool(issuers and topic != "unclassified")
    if set(issuers).difference(known) or topic not in {*EXCLUDED, *TOPICS} or not correction["reason"].strip():
        raise ValueError("Invalid finding review")
    with transaction(conn):
        prior = conn.execute("""
            SELECT * FROM finding_reviews WHERE snapshot_id=? AND import_sha=? AND publication_id=?
                AND ordinal=? AND component=? ORDER BY recorded_at DESC LIMIT 1
        """, identity).fetchone()
        if prior is None:
            raise ValueError("Unknown finding component")
        stamp = utc_stamp(correction["reviewed_at"]) if correction.get("reviewed_at") else now()
        if stamp <= prior["recorded_at"]:
            raise ValueError("Reviewed assignment must have a later timestamp")
        conn.execute("INSERT INTO finding_reviews VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                     (*identity, stamp, "confirmed" if confirmed else "needs_review", topic, prior["body"],
                      prior["citation"], canonical({"method": "reviewed", "reason": correction["reason"]})))
        conn.executemany("INSERT INTO finding_review_issuers VALUES (?,?,?,?,?,?,?)",
                         ((*identity, stamp, issuer) for issuer in sorted(set(issuers)) if confirmed))


def findings_for_report(conn, snapshot_id, limit=4):
    conn.executescript(SCHEMA)
    by_issuer, seen = defaultdict(list), set()
    for row in conn.execute("""
        SELECT issuer_id,payload FROM screen_hypothesis_findings WHERE snapshot_id=?
        ORDER BY decision_date DESC,hypothesis_id
    """, (snapshot_id,)):
        if len(by_issuer[row["issuer_id"]]) < limit:
            by_issuer[row["issuer_id"]].append(json.loads(row["payload"]))
    rows = conn.execute("""
        SELECT f.*,i.issuer_id FROM finding_reviews f JOIN finding_review_issuers i
            USING(snapshot_id,import_sha,publication_id,ordinal,component,recorded_at)
        WHERE f.snapshot_id=? AND f.status='confirmed'
          AND f.topic NOT IN (SELECT value FROM json_each(?))
          AND NOT EXISTS (SELECT 1 FROM finding_reviews newer WHERE newer.snapshot_id=f.snapshot_id
              AND newer.import_sha=f.import_sha AND newer.publication_id=f.publication_id AND newer.ordinal=f.ordinal
              AND newer.component=f.component AND newer.recorded_at>f.recorded_at)
        ORDER BY CASE f.topic WHEN 'regulatory' THEN 0 WHEN 'corporate_event' THEN 0
                   WHEN 'dividend' THEN 0 WHEN 'buyback' THEN 0 WHEN 'company_research' THEN 1 ELSE 2 END,
                 json_extract(f.citation,'$.publication_date') DESC, f.publication_id, f.ordinal, f.component
    """, (snapshot_id, canonical(EXCLUDED)))
    for row in rows:
        citation = json.loads(row["citation"])
        identity = row["issuer_id"], citation["claim_key"], row["topic"]
        if identity not in seen and len(by_issuer[row["issuer_id"]]) < limit:
            seen.add(identity)
            by_issuer[row["issuer_id"]].append({"topic": row["topic"], "text": row["body"], **citation})
    return dict(by_issuer)


def finding_queue(conn, snapshot_id, limit):
    conn.executescript(SCHEMA)
    return [dict(row) for row in conn.execute("""
        SELECT import_sha,publication_id,ordinal,component,topic,body,citation,decision
        FROM finding_reviews f WHERE snapshot_id=? AND (status='needs_review' OR
            (status='confirmed' AND json_array_length(decision,'$.possible_issuers')>0))
          AND NOT EXISTS (SELECT 1 FROM finding_reviews newer WHERE newer.snapshot_id=f.snapshot_id
              AND newer.import_sha=f.import_sha AND newer.publication_id=f.publication_id AND newer.ordinal=f.ordinal
              AND newer.component=f.component AND newer.recorded_at>f.recorded_at)
        ORDER BY json_extract(citation,'$.publication_date') DESC,publication_id,ordinal,component LIMIT ?
    """, (snapshot_id, limit))]
