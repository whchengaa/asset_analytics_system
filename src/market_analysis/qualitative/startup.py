"""Extract dated startup metrics from indexed captures and retain exact evidence."""

from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

from source_ingestion.evidence import approved_ocr, social_record, text_pointer
from source_ingestion.paths import within
from source_ingestion.records import parse_time

from .archive import source_identity
from .store import digest, now

ARCHIVE = "startup_tweets"
METHOD = "business_numeric_evidence_v3"
NUMBER = r"[+−-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
SCALE = r"(?:trillion|billion|million|thousand|tn|bn|mm|mn|[tbmk])\b"
COUNT = rf"{NUMBER}(?:[ \t]*{SCALE})?"
CODE = r"(?:US\$|CA\$|C\$|AU\$|A\$|HK\$|S\$|NZ\$|USD|CAD|AUD|NZD|HKD|SGD|EUR|GBP|JPY|CNY|INR|[$€£¥₹])"
MONEY = rf"(?:{CODE}[ \t]*{COUNT}|{COUNT}[ \t]+(?:USD|CAD|AUD|NZD|HKD|SGD|EUR|GBP|JPY|CNY|INR)\b)"
PCT = rf"{NUMBER}[ \t]*%"
LINK = re.compile(r"https?://[^\s<>\x60]+")
MARKETPLACE = re.compile(r"https?://(?:www\.)?trustmrr\.com/startup/(?P<slug>[a-z0-9-]+)", re.I)
LISTING = re.compile(r"^(.{2,100}?)\s+(?:is now listed for sale|is up for sale)\b", re.I | re.M)
MARKETPLACE_NAME = re.compile(r"^(?P<name>[\w][\w.&' /-]{1,75}?)\s+"
                              r"(?:by[ \t]*(?:\n[ \t]*)?@[\w]+[ \t]+is verified on TrustMRR|"
                              r"just got acquired on TrustMRR)", re.I | re.M)
MARKETPLACE_APPOSITIVE = re.compile(r"^(?P<name>[\w][\w.&' /-]{1,75}),\s+(?:a|an)\s+.{0,100}?"
                                     r"got acquired on TrustMRR", re.I | re.M)
FOUNDER_PRODUCT = re.compile(r"\b(?:an? (?:[\w-]+ ){0,4}(?:app|tool|product|startup|platform|"
                             r"extension|service|site|job board|SaaS) called|"
                             r"built(?: the (?:app|tool|startup))?)\s+"
                             r"(?P<product>[A-Z][\w.&-]{1,40}(?:[ \t]+[A-Z][\w.&-]{1,26}){0,2})"
                             r"(?=\s*(?:[,.!?]|\bto\b|\bthat\b|\bor\b|\bwith\b))")
YC_RECIPIENT = re.compile(r"\bCongrats to\s+(?P<handles>(?:@[\w]+\s*(?:,|and)?\s*){1,5})"
                          r"(?:\([WFSP]\d{2}\)\s*)?on (?:their|the)\b", re.I)
EXPLICIT_SOURCE_EVIDENCE = re.compile(r"\b(?:we|our|my|i|us)\b", re.I)
INSUFFICIENT = re.compile(r"\b(?:hypothetical|example|scenario|if you|how to|imagine|"
                          r"sell your|pricing strategy|ad spend|salary|market size|market cap|TAM|gigawatt)\b", re.I)
METRICS = (
    ("mrr", r"(?:MRR|monthly recurring revenue)", MONEY, "per_month"),
    ("arr", r"(?:ARR|annual rec(?:urring)? revenue|annualized recurring revenue)", MONEY, "annual_run_rate"),
    ("revenue_30d", r"(?:revenue\s*\(30\s*d(?:ays)?\)|(?:last|past) 30[- ]days? revenue|30[- ]day revenue|revenue (?:over the |in the )?(?:last|past) 30[- ]days?)", MONEY, "trailing_30_days"),
    ("lifetime_revenue", r"(?:total revenue|lifetime (?:revenue|sales)|all-time (?:revenue|sales))", MONEY, "reported_lifetime"),
    ("revenue", r"(?:monthly revenue|(?:last month|this month)(?:'s)? revenue|(?:net |gross )?revenue|sales)", MONEY, None),
    ("paying_customers", r"(?:paying customers?|paid customers?|paying users?|paid users?|paid accounts?|paid (?:companies|teams|subs(?:cribers)?)|paying subs(?:cribers)?|paying (?:companies|team accounts?))", COUNT, None),
    ("active_subscriptions", r"(?:active subs(?:criptions|cribers)?|active paying subscriptions?)", COUNT, None),
    ("active_users", r"(?:monthly active users?|daily active users?|weekly active users?|active users?|MAUs?|DAUs?|WAUs?)", COUNT, None),
    ("customers", r"(?:customers?|paying companies|client companies|clients?)", COUNT, None),
    ("customer_organizations", r"(?:works?|working|worked) with(?=[ \t]+(?:more than[ \t]+)?\d[\d,.]*[ \t]+(?:health systems|healthcare systems|companies|employers|businesses)\b)", COUNT, None),
    ("trainees", r"(?:trained|training)(?=[ \t]+\d[\d,.]*[ \t]+(?:participants|students|workers|learners)\b)", COUNT, None),
    ("signups", r"(?:sign[- ]?ups|registered users|waitlist signups|people on (?:the |our )?waitlist|waitlist)", COUNT, None),
    ("pilots", r"(?:paid pilots?|pilot customers?|pilot programs?|design partners?)", COUNT, None),
    ("users", r"(?:users?|accounts?|downloads?|installs?)", COUNT, None),
    ("profit_margin", r"(?:net profit margin|profit margin|gross margin)", PCT, None),
    ("retention", r"(?:net revenue retention|gross revenue retention|(?:customer )?retention(?: rate)?|(?:customer )?churn(?: rate)?|NRR|GRR)", PCT, None),
    ("customer_lifetime_value", r"(?:customer lifetime value|LTV)", MONEY, None),
    ("growth_30d", r"(?:growth\s*\(30\s*d(?:ays)?\)|30[- ]day growth)", PCT, "trailing_30_days"),
    ("revenue_growth", r"(?:(?:revenue|sales|ARR|MRR) growth|year-over-year revenue growth)", PCT, None),
    ("total_funding", r"(?:total (?:funding|financing|capital raised)(?: to)?|cumulative funding)", MONEY, "reported_lifetime"),
    ("listing_price", r"(?:asking price|listed (?:at|for))", MONEY, None),
    ("contract_value", r"(?:signed contract(?:s| value)?|customer (?:contract|commitment)|contract value|annual contract value)", MONEY, None),
)
FUND = re.compile(rf"\b(?:raised|raising|secured|closed|announced|landed|bagged|pulled in)\b"
                  rf"(?:[ \t]+(?:an?|another|its|our|over|under|about|approximately|crossing|up to|more than|less than))*"
                  rf"[ \t]*(?P<value>{MONEY})(?P<tail>.{{0,110}})", re.I)
FUNDING = re.compile(r"\b(?:round|funding|financ\w*|seed|Series\s+[A-H]\b|equity|debt|capital|led by|investors?|backed by)\b", re.I)
ROUND = re.compile(r"\b(?:pre[- ]seed|seed|series[- ]+[a-h]|series[- ]+[a-h] extension|growth round|bridge round|debt financing|venture debt)\b", re.I)
COMPANY_SUBJECT = re.compile(r"^(?P<subject>[A-Z][\w.'& -]{1,45}?)\s+(?:(?:just|has|recently|reportedly|successfully)\s+)*"
                             r"(?:raised|raising|secured|closed|announced|landed)\b", re.M)
GENERIC_SUBJECT = re.compile(r"^(?:i|we(?:['’]ve)?|they|it|this|there|firm|team|"
                             r"(?:the|our|a|an|another)\s+.+)$", re.I)
COUNT_ATTRIBUTE = re.compile(r"^[ \t]+(?:experience|service|support|questions?|feedback|interviews?|"
                             r"calls?|requests?|behavior|satisfaction|data|success|traffic|growth)\b", re.I)
FUNDING_LABEL = re.compile(rf"(?P<value>{MONEY})[ \t]+(?:(?:in|of|a|an)[ \t]+){{0,2}}"
                           r"(?P<round>pre[- ]seed|seed funding|seed round|Series[ -]+[A-H](?:\s+round)?|"
                           r"funding round|equity raise|venture debt|debt financing)\b", re.I)
MONTHLY_PROCEEDS = re.compile(rf"\b(?:makes?|made|earns?|brings? in|generated|generates?)\s+"
                              rf"(?P<value>{MONEY})\s*(?:/\s*(?:mo|month)\b|per month\b|a month\b)", re.I)
SALE_CLOSED = re.compile(rf"\bsold for\s+(?P<value>{MONEY})", re.I)
AGGREGATE = re.compile(r"\b(?:companies|firms|startups|funds|businesses)\s+(?:raised|received|returned|reportedly raised)"
                       r"|\b(?:in aggregate|combined (?:revenue|sales)|fund size|market cap)\b", re.I)
INVESTMENT_FUND = re.compile(r"^[ \t]*(?:(?:venture|investments?|private equity)[ \t]+)?fund\b", re.I)
STARTUP_CONTEXT = re.compile(
    r"\b(?:bootstrapp(?:ed|ing)|solopreneur|indie hacker|(?:early[- ]stage|new|their|our|his|her|a) startup|"
    r"YC (?:demo day|[WFS]\d{2})|Y Combinator (?:batch|demo day))\b", re.I,
)
PUBLIC_COMPANY = re.compile(
    r"\b(?:Nasdaq|NYSE|HKEX|TSX|LSE|ASX)\s*:\s*[A-Z0-9.]+\b|"
    r"\b(?:publicly traded|exchange-listed|S&P 500 constituent)\b", re.I,
)
AGGREGATE_METRIC = re.compile(
    r"\b(?:industry|sector|pharma) (?:revenue|sales)\s*:|"
    r"\b(?:industry[- ]wide|sector[- ]wide|across (?:his|her|our|their|the) portfolio|"
    r"(?:run|handle) (?:my|our|his|her|their) [^\n]{1,38} portfolio)\b", re.I,
)
MARKETPLACE_EVENT = re.compile(r"\b(?:acquired on TrustMRR|verified on TrustMRR|listed for sale)\b", re.I)
MARKETPLACE_FIELD = re.compile(
    rf"^[^\w$€£¥₹]*\s*(?:{MONEY}|sold for\b|MRR\b|users?\s*:|revenue\b|"
    r"total revenue\b|asking price\b|growth\b|profit margin\b|active subs\b)", re.I,
)
HYPOTHESIS = re.compile(r"\b(?:aims? to|plans? to|hope to|trying to|would|wants? to|"
                        r"target(?:ing|s)?|goal|project(?:ed|s|ion)|forecast|expect(?:s|ed)?|on track to|if)\b", re.I)
APPROX = re.compile(r"(?i)(?:approximately|around|about|roughly|nearly|at least|over|more than|under|less than|up to|[~≈<>≥≤])\s*$")
NON_REPORTED_MONEY = re.compile(r"(?i)\b(?:examples? of|if you had|hypothetic\w*|market sizing|"
                                r"market cap|opportunity|investment lesson|for every|how to get to)\b")
POST_ID = re.compile(r"^URL:\s*(https?://\S+)", re.M)
HEADER = re.compile(r"^## #\d+\s*$", re.M)
STAMP = re.compile(r"^Datetime:\s*([^\n]+)", re.M)
CAPTURE = re.compile(r"^Capture status:\s*(\w+)(?:\.?\s*([^\n]*))", re.M)
QUOTE_CAPTURE = re.compile(r"^Quote capture status:\s*([a-z_]+)", re.M)
IMAGE = re.compile(r"!\[[^\]]*\]\(<?(images/[^)>]+)>?\)")
BLOCK = re.compile(r"^(?:Post Text|Quoted / Crossposted Post):[ \t]*\n"
                   r"\x60{3}[^\n]*\n(?P<body>.*?)^\x60{3}[ \t]*$", re.M | re.S)
FORMAT_LINK = re.compile(r"^https?://(?:www\.)?(?:x\.com|twitter\.com)/(?P<author>[\w_.-]+)/status/")
CURRENCY = {"US$": "USD", "CA$": "CAD", "C$": "CAD", "AU$": "AUD", "A$": "AUD",
            "HK$": "HKD", "S$": "SGD", "NZ$": "NZD", "€": "EUR", "£": "GBP", "₹": "INR"}
SCALES = {"k": 10**3, "thousand": 10**3, "m": 10**6, "mm": 10**6, "mn": 10**6, "million": 10**6,
          "b": 10**9, "bn": 10**9, "billion": 10**9, "t": 10**12, "tn": 10**12, "trillion": 10**12}


def _metric_patterns():
    for metric, label, value, period in METRICS:
        yield metric, period, re.compile(
            rf"(?<![\w-])(?P<label>{label})(?![\w-])"
            rf"(?:[ \t]*(?:[:=]|\bof\b|\bwas\b|\breached\b|\bhit\b|\bat\b|\breported\b))*"
            rf"[ \t]*(?P<qualifier>at least|more than|less than|up to|about|over|under|around|roughly|[~≈<>≥≤])?"
            rf"[ \t]*(?P<value>{value})(?![\w%,])", re.I
        )
        yield metric, period, re.compile(
            rf"(?<![\w.$])(?P<value>{value})(?![\w%,])[ \t]*\+?[ \t]*(?:/mo(?:nth)?[ \t]*)?"
            rf"(?:[ \t]+(?:in|of|in net|in gross|new|total|currently|paying|active)[ \t]+)?"
            rf"(?P<label>{label})(?![\w-])", re.I
        )


PATTERNS = tuple(_metric_patterns())


def _amount(raw):
    number = re.search(NUMBER, raw)
    if not number:
        raise ValueError(f"Missing numeric token: {raw}")
    value = Decimal(number[0].replace(",", "").replace("−", "-"))
    suffix = re.match(rf"[ \t]*(?P<scale>{SCALE})", raw[number.end():], re.I)
    if suffix:
        value *= SCALES[suffix["scale"].casefold()]
    symbol = re.search(CODE, raw, re.I)
    code = symbol[0].upper() if symbol else None
    currency = CURRENCY.get(code, code if code and code.isalpha() else None)
    return {"value": format(value, "f"), "currency": currency, "currency_token": symbol[0] if symbol else None,
            "unit": "currency" if symbol else "percent" if "%" in raw else "count"}


def _window(text, start, end):
    left = text.rfind("\n", 0, start) + 1
    right = text.find("\n", end)
    return text[left:right if right >= 0 else len(text)]


def _entity(text):
    matches = {m["slug"].casefold() for m in MARKETPLACE.finditer(text)
               if not text[m.end():].lstrip().startswith(("…", "..."))}
    title = LISTING.search(text) or MARKETPLACE_NAME.search(text) or MARKETPLACE_APPOSITIVE.search(text)
    if title:
        subject = title[1].strip()
        if subject.casefold().startswith(("a ", "an ", "the ", "it ")):
            return None, None, None
        if len(matches) == 1:
            slug = matches.pop()
            return subject, f"startup:trustmrr:{slug}", f"https://trustmrr.com/startup/{slug}"
        return subject, f"startup:marketplace-name:{digest(subject.casefold())[:20]}", None
    product = FOUNDER_PRODUCT.search(text)
    if product:
        return product["product"], None, None
    if congratulation := YC_RECIPIENT.search(text.replace("\n", " ")):
        handles = re.findall(r"@([\w]+)", congratulation["handles"])
        if len(handles) == 1:
            return "@" + handles[0], f"startup:x-profile:{handles[0].casefold()}", None
    subject = COMPANY_SUBJECT.search(text)
    if subject:
        name = subject["subject"].strip()
        if not GENERIC_SUBJECT.fullmatch(name) and len(name.split()) <= 5:
            return name, None, None
    return None, None, None


def _business_scope(material, body, metric, entity):
    """Assign scope from the statement and its source block."""
    from .archive_topics import classify_components

    if PUBLIC_COMPANY.search(material):
        return "other_topic", "The metric statement identifies a listed company."
    if AGGREGATE_METRIC.search(material):
        return "other_topic", "The metric describes an industry or an aggregate portfolio."
    if metric["metric"] in {"funding", "total_funding"} and ROUND.search(material):
        return "venture_financing", "The metric statement identifies a venture financing round."
    marketplace_listing = (entity and entity.startswith("startup:trustmrr:")) or (
            (LISTING.search(body) or MARKETPLACE_NAME.search(body) or MARKETPLACE_APPOSITIVE.search(body))
            and MARKETPLACE_EVENT.search(body))
    if marketplace_listing and (MARKETPLACE_FIELD.match(material) or MARKETPLACE_EVENT.search(material)):
        return "startup_or_small_business", "The source block identifies a named product in a small-business listing or sale."
    if STARTUP_CONTEXT.search(material) or FOUNDER_PRODUCT.search(material):
        return "startup_or_small_business", "The metric statement describes a startup, bootstrapped business, or founder-built product."
    topics = {topic for _, topic, _ in classify_components(material)}
    if topics.intersection({"macro", "credit_market", "commodity", "earnings_calendar"}):
        return "other_topic", "The metric statement has a market, economic, or earnings-calendar topic."
    return "needs_context", "The saved statement supports the metric but leaves its business stage or subject context open."


def metrics_in(text):
    """Extract exact spans with a stated startup KPI and value."""
    found = []
    occupied = []
    for metric, period, pattern in PATTERNS:
        for match in pattern.finditer(text):
            first, last = match.span("value")
            if any(first < end and last > start for start, end in occupied):
                continue
            window = _window(text, first, last)
            if NON_REPORTED_MONEY.search(window) or (metric in {"users", "customers"} and INSUFFICIENT.search(window)):
                continue
            if metric in {"users", "customers", "signups"} and re.search(
                r"\baccounts? (?:at least |at most )?\d+\s+(?:minutes?|hours?|days?|weeks?|months?)\b", window, re.I
            ):
                continue
            if metric in {"users", "customers", "active_users", "paying_customers"} and (
                    re.search(r"\d:$", text[max(0, first - 6):first]) or
                    COUNT_ATTRIBUTE.match(text[match.end("label"):])):
                continue
            start, end = match.span()
            qualifier = match.groupdict().get("qualifier")
            qualifier = qualifier or ((qual[0].strip()) if (qual := APPROX.search(text[max(0, first - 18):first])) else None)
            qualifier = qualifier or ("at least" if text[last:last+1] == "+" else None)
            timing = ("threshold_or_target" if re.search(r"\b(?:only consider|requires? at least|at least .{0,25}to qualify)\b", window, re.I)
                      else "planned_or_forecast" if HYPOTHESIS.search(window) else "reported")
            found.append((start, end, {"metric": metric, "metric_text": match["label"], "amount_text": match["value"],
                                      "reporting_period": period, "qualifier": qualifier, "value_status": timing,
                                      **_amount(match["value"])}))
            occupied.append((first, last))
    for metric, period, pattern in (("monthly_proceeds", "per_month", MONTHLY_PROCEEDS),
                                    ("acquisition_price", None, SALE_CLOSED)):
        if metric == "acquisition_price" and not re.search(r"\bacquired on TrustMRR\b", text, re.I):
            continue
        for match in pattern.finditer(text):
            first, last = match.span("value")
            if any(first < end and last > start for start, end in occupied):
                continue
            window = _window(text, first, last)
            if NON_REPORTED_MONEY.search(window):
                continue
            found.append((*match.span(), {"metric": metric, "metric_text": metric.replace("_", " "),
                         "amount_text": match["value"], "reporting_period": period, "qualifier": None,
                         "value_status": "planned_or_forecast" if HYPOTHESIS.search(window) else "reported",
                         **_amount(match["value"])}))
            occupied.append((first, last))
    for pattern in (FUND, FUNDING_LABEL):
        for match in pattern.finditer(text):
            first, last = match.span("value")
            if any(first < end and last > start for start, end in occupied):
                continue
            window = _window(text, first, last)
            action = match[0].split(maxsplit=1)[0].casefold()
            fund_size = pattern is FUNDING_LABEL and INVESTMENT_FUND.match(text[match.end():])
            if fund_size or AGGREGATE.search(window) or (pattern is FUND and (
                    not FUNDING.search(window) or re.search(r"\b(?:donations?|charity|crowdfundraiser)\b", window, re.I))):
                continue
            if HYPOTHESIS.search(window):
                stage = "target"
            elif action == "raising" and re.search(r"\b(?:is|are|currently|still)\s+raising\b", window, re.I):
                stage = "in_progress"
            elif action in {"closed", "raised", "secured", "landed", "bagged"} or (
                    action == "raising" and re.search(r"\bon\s+raising\b", window, re.I)):
                stage = "reported_raised"
            else:
                stage = "announced_or_unspecified"
            found.append((*match.span(), {"metric": "funding", "metric_text": "funding amount", "amount_text": match["value"],
                         "funding_stage": stage, "value_status": "planned_or_forecast" if stage in {"target", "in_progress"} else "reported",
                         "round": round_type[0] if (round_type := ROUND.search(window)) else None, **_amount(match["value"])}))
            occupied.append((first, last))
    return sorted(found, key=lambda entry: (entry[0], entry[1]))


def _boundary(day):
    return datetime.combine(date.fromisoformat(str(day)) + timedelta(days=1), time.min, timezone.utc)


def _before(value, boundary):
    try:
        return parse_time(value) < boundary
    except (ValueError, TypeError):
        return False


def _available_files(conn, root, boundary):
    eligible = {}
    excluded = Counter()
    for path, checksum, active, finished in conn.execute("""
        SELECT f.path,f.sha256,f.active,r.finished_at FROM files f
        LEFT JOIN archive_runs r ON r.id=f.first_run WHERE f.archive=?
    """, (ARCHIVE,)):
        if not _before(finished, boundary):
            excluded["revision_late_or_unknown"] += 1
        elif not active:
            excluded["superseded_revision_unavailable"] += 1
        else:
            eligible[root / path] = checksum
    return eligible, excluded


def _capture_records(root, eligible):
    records = {}
    paths = sorted((*root.glob("data/input_*.json"), *root.glob("data/latest_*.json")))
    for path in paths:
        if path not in eligible:
            continue
        raw = path.read_bytes()
        checksum = digest(raw)
        if checksum != eligible[path]:
            raise ValueError(f"Reindex changed capture {path}")
        for index, item in enumerate(json.loads(raw)["records"]):
            key, _ = source_identity(item.get("url"), "twitter")
            if key:
                records[key] = item, path, checksum, index
    return records


def _ocr_records(root, eligible):
    records = {}
    for path in sorted(root.glob("data/ocr_reviewed_*.json")):
        if path not in eligible:
            continue
        raw = path.read_bytes()
        checksum = digest(raw)
        if checksum != eligible[path]:
            raise ValueError(f"Reindex changed OCR {path}")
        for name, item in json.loads(raw).get("images", {}).items():
            image = within(root, name)
            if image.is_file() and (approved := approved_ocr(item, digest(image.read_bytes()), numeric=True)):
                field, text = approved
                records[name] = (text, field, path, checksum, image, item["sha256"])
    return records


def _sections(text):
    headings = [m.start() for m in HEADER.finditer(text)] + [len(text)]
    line = text.count("\n", 0, headings[0]) + 1
    for start, end in zip(headings, headings[1:]):
        section = text[start:end]
        yield line, section
        line += section.count("\n")


def _handle(url):
    return hit["author"] if (hit := FORMAT_LINK.search(url or "")) else None


def _sources(section, line_start, root, record, reviewed_ocr):
    item, capture, capture_sha, index = record if record else ({}, None, None, None)
    canonical = social_record(item, "twitter") if record else {}
    for block in BLOCK.finditer(section):
        body = block["body"].rstrip("\n")
        quoted = block[0].startswith("Quoted")
        evidence = canonical.get("quote", {}) if quoted else canonical
        origin = evidence.get("url")
        state = QUOTE_CAPTURE.search(section) if quoted else CAPTURE.search(section)
        cap = state[1].casefold() if state else "unknown"
        field = text_pointer(item, evidence.get("text", ""), quote=quoted)
        line = line_start + section.count("\n", 0, block.start("body"))
        if field and evidence.get("verification", {}).get("status") == "verified":
            if evidence["text"].strip() != body.strip():
                body, line = evidence["text"], None
            cap = "verified"
        extras = []
        if field and evidence["text"].strip() == body.strip():
            extras.append({"path": capture.relative_to(root).as_posix(), "sha256": capture_sha,
                           "json_pointer": f"/records/{index}{field}"})
        source_date = evidence.get("published_at") or (item.get("quoteDate") if quoted else item.get("datetime"))
        yield body, line, origin, source_date, cap, "quote" if quoted else "post", extras
    for name in dict.fromkeys(IMAGE.findall(section)):
        if name not in reviewed_ocr:
            continue
        body, field, ocr_path, ocr_sha, image_path, image_sha = reviewed_ocr[name]
        origin = item.get("url")
        yield (body, None, origin, item.get("datetime"), "reviewed_ocr", "image", [
            {"path": ocr_path.relative_to(root).as_posix(), "sha256": ocr_sha,
             "json_pointer": "/images/" + name.replace("~", "~0").replace("/", "~1") + "/" + field},
            {"path": image_path.relative_to(root).as_posix(), "sha256": image_sha},
        ])


def extract_archive(conn, root, decision_date, *, incremental=False):
    """Screen a configured archive for business figures and assess scope from the saved text."""
    root = Path(root).resolve()
    folder = root / ARCHIVE
    boundary = _boundary(decision_date)
    eligible, coverage = _available_files(conn, root, boundary)
    captures, ocr = _capture_records(folder, eligible), _ocr_records(folder, eligible)
    appearances = dict(conn.execute("""
        SELECT DISTINCT f.path,f.sha256 FROM files f JOIN appearances a ON a.file_id=f.id
        WHERE f.active=1 AND f.archive=? AND f.kind='.md'
    """, (ARCHIVE,)))
    reviewed = {}
    for path, checksum in sorted(appearances.items()):
        if root / path not in eligible:
            continue
        raw = (root / path).read_bytes()
        if digest(raw) != checksum:
            raise ValueError(f"Reindex changed startup capture {path}")
        # Match the archive index's line convention, including Unicode line separators.
        indexed_text = "\n".join(raw.decode("utf-8-sig").splitlines()) + "\n"
        for line, section in _sections(indexed_text):
            url = POST_ID.search(section)
            if not url:
                continue
            url = url[1]
            publication, _ = source_identity(url, "twitter")
            capture = captures.get(publication)
            date = STAMP.search(section)
            stage = CAPTURE.search(section)
            cap = stage[1].casefold() if stage else "unknown"
            day = date[1].strip() if date else None
            if not _before(day, boundary):
                coverage["publication_late_or_undated"] += 1
                continue
            quote_status = QUOTE_CAPTURE.search(section)
            picture_count = len(set(IMAGE.findall(section)))
            row = reviewed.setdefault(publication, {
                "publication_id": publication, "publication_date": day, "review_scope": "numeric_screening", "startup_screening": {
                    "method": METHOD, "body_capture": cap, "quote_capture": quote_status[1] if quote_status else "unknown",
                    "image_references": picture_count, "ocr_sources_screened": 0},
                "reviewed_location": {"path": path, "sha256": checksum, "line": line,
                                      "line_end": line + max(section.count("\n") - 1, 0)},
                "claim_observations": [],
            })
            existing = {ob["claim_key"] for ob in row["claim_observations"]}
            for body, line_start, source_url, source_date, source_capture, kind, extra in _sources(
                section, line, root, capture, ocr
            ):
                if source_date and not _before(source_date, boundary):
                    coverage["source_late_or_undated"] += 1
                    continue
                if kind == "image":
                    row["startup_screening"]["ocr_sources_screened"] += 1
                company, entity, reference = _entity(body)
                source_id, clean = source_identity(source_url, "twitter")
                handle = _handle(source_url) or (_handle(url) if kind == "post" else None)
                origin = source_id or (publication if kind == "post" else None)
                for start, end, metric in metrics_in(body):
                    material = _window(body, start, end).strip()
                    evidence = origin or (f"marketplace:{entity}" if entity else
                                          ("quote-text:" + digest(f"{kind}|{material.casefold()}|{body[:100].casefold()}")[:24]))
                    key = digest("|".join((evidence, metric["metric"], metric["value"], metric["unit"],
                                           metric.get("currency_token") or "", metric["value_status"])))[:28]
                    key = f"startup-{metric['metric']}-{key}"
                    if key in existing:
                        continue
                    existing.add(key)
                    if line_start is None:
                        location, secondary = extra[0], extra[1:]
                    else:
                        location = {"path": path, "sha256": checksum,
                                    "line": line_start + body.count("\n", 0, start),
                                    "line_end": line_start + body.count("\n", 0, max(end - 1, start))}
                        secondary = extra
                    scope, basis = _business_scope(material, body, metric, entity)
                    row["claim_observations"].append({
                        "claim_key": key, "claim_kind": "forecast" if metric["value_status"] != "reported" else "reported_fact",
                        "claim_text": material, "attributed_to": handle or ("TrustMRR listing (quoted)" if company and LISTING.search(body)
                                                                           else f"unidentified {kind} source"),
                        "evidence_type": f"business_metric_{kind}", "origin": kind == "post" and bool(origin),
                        "evidence_origin_id": evidence, "location": location, "additional_locations": secondary,
                        "business_metric": {**metric, "subject_display_name": company, "subject_candidate_id": entity,
                                           "scope": scope, "scope_basis": basis,
                                           "reference_url": reference, "origin_url": clean, "observed_post_date": source_date or (day if kind == "post" else None),
                                           "capture_status": source_capture, "extraction_method": METHOD,
                                           "reporting_basis": ("marketplace_post" if (handle or "").casefold() == "trust_mrr" or reference
                                                               else "first_person_report" if EXPLICIT_SOURCE_EVIDENCE.search(material)
                                                               else "attributed_report")},
                    })
    counts = Counter()
    for row in reviewed.values():
        check = row["startup_screening"]
        gap = check["body_capture"] != "verified" or check["quote_capture"] in {"unresolved", "rendered_card"} or (
            check["image_references"] > check["ocr_sources_screened"])
        check["numeric_observations"] = len(row["claim_observations"])
        check["coverage_gap"] = gap
        check["outcome"] = "metrics_extracted" if row["claim_observations"] else "no_supported_numeric_match"
        row["status"] = "needs_verification" if gap else "reviewed"
        row["note"] = ("Numeric screening of the saved post, captured quote, and approved OCR where available. "
                       + ("Capture or attachment coverage is partial." if gap else "The saved text coverage passed its capture checks."))
        counts[check["outcome"]] += 1
        counts["coverage_gaps"] += gap
        counts["metric_observations"] += len(row["claim_observations"])
        counts.update(item["business_metric"]["scope"] for item in row["claim_observations"])
    reviews = _new_extractions(conn, reviewed.values(), boundary) if incremental else list(reviewed.values())
    return {"schema_version": 1, "as_of_date": decision_date, "sources": [], "hypotheses": [],
            "publication_reviews": reviews, "startup_screening": dict(counts),
            "availability": {"method": METHOD, "before_utc": boundary.isoformat(), "excluded": dict(coverage)}}


def _active_observations(conn, boundary):
    return conn.execute("""
        SELECT c.publication_id,c.claim_key,c.import_sha,c.recorded_at,c.payload
        FROM publication_claim_rows c
        WHERE (json_type(c.payload,'$.startup_metric')='object' OR json_type(c.payload,'$.business_metric')='object')
        AND c.recorded_at < ?
        AND NOT EXISTS (
            SELECT 1 FROM publication_claim_retractions r
            WHERE r.publication_id=c.publication_id AND r.claim_key=c.claim_key AND r.recorded_at>c.recorded_at AND r.recorded_at < ?
        )
        ORDER BY c.publication_id,c.claim_key,c.recorded_at
    """, (boundary.isoformat(), boundary.isoformat()))


def _new_extractions(conn, reviews, boundary):
    previous = {}
    for publication, payload in conn.execute("""
        SELECT publication_id,payload FROM publication_review_details
        WHERE json_type(payload,'$.startup_screening')='object' AND recorded_at < ? ORDER BY recorded_at
    """, (boundary.isoformat(),)):
        previous[publication] = json.loads(payload)
    active = defaultdict(dict)
    for publication, key, _, _, payload in _active_observations(conn, boundary):
        active[publication][key] = json.loads(payload)
    changes = []
    for review in reviews:
        publication = review["publication_id"]
        earlier = previous.get(publication, {})
        before = active[publication]
        after = {entry["claim_key"]: entry for entry in review["claim_observations"]}
        changed = [entry for key, entry in after.items() if entry != before.get(key)]
        withdrawn = (before.keys() - after.keys()) | {entry["claim_key"] for entry in changed if entry["claim_key"] in before}
        if changed or withdrawn or any(review[field] != earlier.get(field) for field in (
                "status", "reviewed_location", "startup_screening")):
            changes.append({**review, "claim_observations": changed, "retracted_claim_keys": sorted(withdrawn)})
    return changes


class ArchiveEvidence:
    def __init__(self, root):
        self.root = root.resolve()
        self.cache = {}

    def text(self, reference):
        target = (self.root / reference["path"]).resolve()
        if not target.is_relative_to(self.root):
            raise ValueError("Citation is outside the archive")
        if target not in self.cache:
            raw = target.read_bytes()
            body = (json.loads(raw) if target.suffix == ".json" else
                    raw.decode("utf-8-sig").splitlines() if target.suffix in (".md", ".txt") else None)
            self.cache[target] = digest(raw), body
        checksum, body = self.cache[target]
        if checksum != reference["sha256"]:
            raise ValueError("Citation checksum differs from the indexed capture")
        if "json_pointer" in reference:
            for segment in reference["json_pointer"].split("/")[1:]:
                segment = segment.replace("~1", "/").replace("~0", "~")
                body = body[int(segment)] if isinstance(body, list) else body[segment]
        if "line" in reference:
            start, end = reference["line"], reference.get("line_end", reference["line"])
            if not 1 <= start <= end <= len(body):
                raise ValueError("Citation is outside the archived text")
            body = "\n".join(body[start - 1:end])
        return body if isinstance(body, str) else None


def verify_archive(conn, root, decision_date, external):
    """Check each observation from the business metrics screen against exact saved captures."""
    root = Path(root).resolve()
    extras = {}
    for item in external:
        key = item["publication_id"], item["claim_key"]
        reserved = {"checked_at", "archive_observation", "startup_metric_type", "business_metric_type", "business_scope"}
        if key in extras or reserved.intersection(item) or not item["sources"] or not item["finding"].strip():
            raise ValueError(f"Invalid or duplicate startup verification for {key}")
        for source in item["sources"]:
            url = urlsplit(source["url"])
            if url.scheme != "https" or not url.hostname or not source["role"].strip() or not source["locator"].strip():
                raise ValueError(f"External evidence must cite a specific HTTPS source for {key}")
        if item["outcome"] not in {"confirmed", "partial", "unresolved", "contradicted"}:
            raise ValueError(f"Unknown verification outcome for {key}")
        extras[key] = {k: value for k, value in item.items() if k not in {"publication_id", "claim_key"}}

    boundary = _boundary(decision_date)
    eligible, coverage = _available_files(conn, root, boundary)
    dates = dict(conn.execute("SELECT id,publication_date FROM publications"))
    files = ArchiveEvidence(root)
    grouped = defaultdict(list)
    counts = Counter()
    stamp = now()
    for publication, claim_key, imported, recorded, payload in _active_observations(conn, boundary):
        observation = json.loads(payload)
        metric = observation.get("business_metric") or observation["startup_metric"]
        location = observation["location"]
        if not _before(dates.get(publication), boundary) or (metric.get("observed_post_date") and
                                                            not _before(metric["observed_post_date"], boundary)):
            coverage["publication_late_or_undated"] += 1
            continue
        if eligible.get(root / location["path"]) != location["sha256"]:
            coverage["observation_revision_unavailable"] += 1
            continue
        status, outcome = "saved_excerpt_only", "unresolved"
        finding = "The value and metric match the saved excerpt. The publication capture is limited and the underlying figure has no external corroboration in this check."
        supported = []
        try:
            if metric["capture_status"] == "reviewed_ocr":
                field = location.get("json_pointer", "").rsplit("/", 1)[-1]
                if field not in {"publication_text", "numeric_transcription"}:
                    raise ValueError("Raw OCR requires re-extraction from a reviewed field")
                pointer = location["json_pointer"].split("/")
                name = pointer[2].replace("~1", "/").replace("~0", "~")
                image = within(root / ARCHIVE, name)
                item = json.loads((root / location["path"]).read_bytes())["images"][name]
                approved = approved_ocr(item, digest(image.read_bytes()), numeric=True)
                if not approved or approved[0] != field:
                    raise ValueError("The cited OCR field or image checksum lacks review evidence")
            snippet = files.text(location)
            if not snippet or metric["amount_text"] not in snippet or metric["metric_text"].casefold() not in snippet.casefold() and (
                    observation["claim_text"].strip() not in snippet):
                raise ValueError("The extracted metric or amount is absent at the cited location")
            for reference in observation.get("additional_locations", []):
                if "json_pointer" in reference or "line" in reference:
                    if eligible.get(root / reference["path"]) != reference["sha256"]:
                        continue
                alternate = files.text(reference)
                if alternate is None or (metric["amount_text"] in alternate and observation["claim_text"] in alternate):
                    supported.append(reference)
            if metric["capture_status"] == "verified":
                status, outcome = "archived_detail_checked", "partial"
                finding = "The verified archived post detail supports what was stated. Independent validation of the numerical claim remains open."
            elif metric["capture_status"] == "reviewed_ocr":
                status, outcome = "reviewed_attachment_checked", "partial"
                finding = "The reviewed transcription and attachment checksum support what was displayed. Independent validation of the numerical claim remains open."
        except (ValueError, OSError, KeyError, IndexError, TypeError) as exc:
            outcome, status, finding = "unresolved", "citation_needs_repair", str(exc)

        verification = {"claim_key": claim_key, "checked_at": stamp, "outcome": outcome, "evidence_status": status,
                        "finding": finding, "sources": [], "archive_observation": {
                            "publication_id": publication, "import_sha": imported, "recorded_at": recorded, "location": location,
                            "supporting_locations_checked": supported, "local_checksum_match": status != "citation_needs_repair"},
                        "business_metric_type": metric["metric"], "business_scope": metric.get("scope", "needs_context")}
        if (verified := extras.pop((publication, claim_key), None)) and status != "citation_needs_repair":
            if all(_before(source.get("available_at") or stamp, boundary) for source in verified["sources"]):
                verification.update(verified)
            else:
                coverage["external_evidence_after_cutoff"] += 1
        grouped[publication].append(verification)
        counts[verification["evidence_status"]] += 1

    if extras:
        raise ValueError(f"External reviews refer to inactive or absent startup claims: {sorted(extras)}")
    reviews = []
    for publication, findings in grouped.items():
        status, citation = conn.execute("""
            SELECT e.status,json_extract(d.payload,'$.reviewed_location')
            FROM review_events e LEFT JOIN publication_review_details d USING(publication_id,recorded_at)
            WHERE e.publication_id=? AND e.recorded_at < ? ORDER BY e.recorded_at DESC LIMIT 1
        """, (publication, boundary.isoformat())).fetchone()
        reviews.append({"publication_id": publication, "status": status,
                        "note": "Business metric verification of captured source wording and externally checked figures where available.",
                        "review_kind": "startup_metric_verification",
                        "reviewed_location": json.loads(citation) if citation else findings[0]["archive_observation"]["location"],
                        "claim_verifications": findings})
    return {"schema_version": 1, "as_of_date": decision_date, "sources": [], "hypotheses": [],
            "publication_reviews": reviews, "startup_verification": dict(counts),
            "availability": {"method": METHOD, "before_utc": boundary.isoformat(), "excluded": dict(coverage)}}
