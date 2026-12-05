"""Inventory archive files and index passages without storing source text."""

from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json
from html import unescape
import re
import subprocess
import unicodedata
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit

from source_ingestion.config import load_sources
from source_ingestion.evidence import social_record, text_pointer

from ..utils import external_program
from .store import digest, now, transaction

SOURCE_IDS = (
    "tech_investment", "tech_investment_2", "macro_investment", "startup", "general_substack", "citrini", "gaetano",
    "feedly", "lok_patreon", "semianalysis", "reddit_stocks",
)
URL = re.compile(r"https?://[^\s)\]>\x60]+", re.I)
HEADER = re.compile(r"^(#{1,6})\s+(.+?)\s*#*$")
META = re.compile(
    r"^(?:[-*]\s+)?(?:source(?: url| article| link)?|url|original(?: article| url)?|article url|Patreon 原帖|原文|原帖)\s*[:：]",
    re.I,
)
ID = re.compile(r"(?:\bpost\s*id|[貼帖]文\s*ID|文章\s*ID)\s*[:：]?\s*(\d{5,})", re.I)
REPORT_LINK = re.compile(r"\]\(<?([^>\n)]*?\.pdf)>?\)", re.I)
HAN = r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]"
HAN_RUN = re.compile(HAN + "+")
DATE = re.compile(r"\b20\d{2}-\d\d-\d\d(?:[T ]\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:?\d\d)?)?")
NATIVE = re.compile(r"/(?:status|comments)/([a-z0-9]+)(?:/|$)", re.I)
TRACKING = re.compile(r"^(?:utm_.+|fbclid|gclid|ref|ref_src|r|s|source)$", re.I)
ATTACHMENTS = {".png", ".jpeg", ".jpg", ".webp", ".svg", ".gif", ".avif", ".mp4"}
WINDOW = re.compile(r"^(?:article and access|coverage|pdf status|next cutoff|audit|verification|source overview)", re.I)
SOCIAL_HEADING = re.compile(r"^(?:#?\d+[.)]?\s|#?\d+$|@)", re.I)
QUOTE_HEADING = re.compile(r"^\s*(?:quoted(?: tweet| post)?|crossposted|linked URL)\b", re.I)
DIRECT_SOURCE_LINK = re.compile(
    r"\[(?:original source|open article|post detail page)\]\(<?(https?://[^\s)>]+)>?\)", re.I
)


def terms(text):
    text = unicodedata.normalize("NFC", text)
    return HAN_RUN.sub(lambda match: " " + " ".join(match[0]) + " ", text)


def normalized(text):
    text = unicodedata.normalize("NFC", text)
    text = re.sub(r"(?m)^#{1,6}\s+|(?m:^[ \t]*[-*]\s+)", "", text)
    text = re.sub(r"\[([^\]\n]+)\]\(<?https?://[^)]+\)", r"\1", text)
    text = re.sub(r"\[([^\]\n]+)\]\(<?[^)]+\)", r"\1", text)
    text = text.replace("**", "").replace("\u00ad", "")
    text = re.sub(r"(?<=[a-zA-Z])-\s*\n\s*(?=[a-z])", "", text)
    return " ".join(text.split())


def title_key(title):
    title = re.sub(r"^.*?20\d{4,6}[-_ ]+", "", title)
    title = re.sub(r"^(?:#?\d+[.)])\s*", "", title)
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", title.casefold()))


def source_identity(url, kind, explicit_id=None):
    if url:
        parsed = urlsplit(url.rstrip(".,;:"))
        host = (parsed.hostname or "").lower().removeprefix("www.")
        if not host or parsed.scheme not in {"http", "https"}:
            return None, None
        path = parsed.path.rstrip("/")
        query = urlencode(sorted((key, value) for key, value in parse_qsl(parsed.query) if not TRACKING.match(key)))
        clean = parsed._replace(netloc=host, query=query, fragment="", path=path).geturl()
        match = NATIVE.search(path)
        if host in {"x.com", "twitter.com", "mobile.twitter.com", "mobile.x.com"}:
            return (f"x:{match[1]}", clean) if match and match[1].isdecimal() else (None, None)
        if host in {"reddit.com", "old.reddit.com", "new.reddit.com"}:
            return (f"reddit:{match[1]}", clean) if match and "/comments/" in path else (None, None)
        if host == "patreon.com":
            match = re.search(r"/posts/(?:[^/]+-)?(\d+)$", path)
            return (f"patreon:{match[1]}", clean) if match else (None, None)
        if host == "feedly.com" or path in {"", "/"} or host.endswith("substackcdn.com"):
            return None, None
        if host == "substack.com" and re.match(r"/@[^/]+/(?:note/|p-)", path):
            return f"note:{path.rsplit('/', 1)[-1].removeprefix('p-')}", clean
        if (host.endswith("substack.com") or host == "newsletter.semianalysis.com") and not re.search(
            r"/(?:p|chat|note)/", path
        ):
            return None, None
        return f"article:{host}{path}" + (f"?{query}" if query else ""), clean
    if explicit_id and kind == "patreon":
        return f"patreon:{explicit_id}", None
    return None, None


def _metadata(lines, kind):
    url = author = published = found_id = None
    for line in lines[:24]:
        if QUOTE_HEADING.match(line):
            break
        plain = line.strip().replace("**", "")
        direct = DIRECT_SOURCE_LINK.search(plain)
        match = URL.search(plain)
        if found_id is None and (found := ID.search(plain)):
            found_id = found[1]
        accepted = META.match(plain)
        if not url and (direct or (match and (accepted or re.search(
            r"\[(?:source|post page|patreon 原帖|原文)\]", plain, re.I
        )))):
            key, clean = source_identity(direct[1] if direct else match[0], kind)
            if key and (kind not in {"twitter", "reddit", "patreon"} or key.startswith(
                {"twitter": "x:", "reddit": "reddit:", "patreon": "patreon:"}[kind]
            )):
                url = clean
        if author is None and re.match(r"^(?:authors?(?: as displayed)?|作者)[:：]", plain, re.I):
            author = re.split(r"[:：]", plain, maxsplit=1)[-1].strip() or None
        if published is None and re.match(r"^(?:[-*]\s+)?(?:datetime|card time|published(?: at)?|publication evidence|publication date|發佈時間|發布時間)[:：]", plain, re.I):
            if stamp := DATE.search(plain):
                published = stamp[0]
    key, url = source_identity(url, kind, found_id)
    return key, url, author, published


def _sections(lines, kind):
    headers = []
    fence = None
    for index, line in enumerate(lines):
        if marker := re.match(r"^\s*(`{3,}|~{3,})", line):
            if fence == marker[1][0]:
                fence = None
            elif fence is None:
                fence = marker[1][0]
        if fence is None and (match := HEADER.match(line)):
            headers.append((index, len(match[1]), match[2]))
    if kind == "feedly":
        candidates = [(i, title) for i, level, title in headers if level in (2, 3) and SOCIAL_HEADING.match(title)]
    else:
        candidates = [(i, title) for i, level, title in headers if level == 2 and (
            not headers or kind in {"twitter", "reddit", "patreon"} or _metadata(lines[i + 1:i + 9], kind)[0]
        )]
    top = next((title for _, level, title in headers if level == 1), None)
    for i, (start, title) in enumerate(candidates):
        end = candidates[i + 1][0] if i + 1 < len(candidates) else len(lines)
        if (end_header := next((j for j, level, label in headers if start < j < end and
                                level <= 2 and WINDOW.match(label)), None)) is not None:
            end = end_header
        if not WINDOW.match(title):
            yield start, end, title
    if not candidates:
        yield 0, len(lines), top
    elif candidates[0][0]:
        yield 0, candidates[0][0], None


def _eligible(line):
    return line and not (
        re.match(r"^\s*(?:!\[|`{3,}|~{3,})", line)
        or re.match(r"^\s*https?://[^\s]+\s*$", line)
        or re.match(r"^\s*(?:[-*_]+|\|[\s|:-]+)\s*$", line)
    )


def _line_passages(lines, lo, hi):
    start = None
    current = []
    length = 0
    for i in range(lo, hi + 1):
        line = lines[i] if i < hi else ""
        if current and (not _eligible(line) or length > 1800):
            yield start + 1, i, "\n".join(current)
            current, length = [], 0
        if _eligible(line):
            if not current:
                start = i
            current.append(line)
            length += len(line)


def _paragraphs(text):
    return re.split(r"\n\s*\n+", text)


def _file_receipt(path, archive, kind, root, known, pdf_tool):
    rel = path.relative_to(root).as_posix()
    try:
        data = path.read_bytes()
        checksum = digest(data)
        size = len(data)
        suffix = path.suffix.lower()
        if checksum == known.get(rel):
            return rel, archive, checksum, size, suffix, "unchanged", None, None
        if suffix in {".md", ".txt"}:
            return rel, archive, checksum, size, suffix, "indexed", None, (kind, data.decode("utf-8-sig"))
        if suffix == ".json":
            note = None
            try:
                payload = json.loads(data)
            except json.JSONDecodeError:
                # A legacy browser checkpoint ends with a literal backslash-n
                # after the closing brace. Only accept a complete JSON object.
                if not data.rstrip().endswith(b"\\n"):
                    raise
                payload = json.loads(data.rstrip()[:-2])
                if not isinstance(payload, dict) or not isinstance(payload.get("records"), list):
                    raise ValueError("Invalid legacy capture checkpoint")
                note = "Indexed after ignoring a trailing literal newline escape"
            return rel, archive, checksum, size, suffix, "sidecar", note, _capture(payload, kind)
        if suffix == ".pdf":
            if pdf_tool:
                result = subprocess.run((pdf_tool, "-enc", "UTF-8", "-layout", "-", "-"), input=data,
                                        capture_output=True, timeout=80, check=True)
                pages = result.stdout.decode("utf-8").split("\f")
                if pages and not pages[-1].strip():
                    pages.pop()
            else:
                from io import BytesIO
                from pypdf import PdfReader

                pages = [page.extract_text() or "" for page in PdfReader(BytesIO(data)).pages]
            if not any(p.strip() for p in pages):
                return rel, archive, checksum, size, suffix, "no_text", f"{len(pages)} pages need visual review", None
            empty = [i for i, p in enumerate(pages, 1) if not p.strip()]
            note = f"{len(pages)} pages" + (f", textless pages: {empty}" if empty else "")
            return rel, archive, checksum, size, suffix, "indexed" if not empty else "partial_text", note, pages
        return rel, archive, checksum, size, suffix, "sidecar", None, None
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return rel, archive, locals().get("checksum", ""), locals().get("size", 0), path.suffix.lower(), "error", str(exc), None


CAPTURE_DECODER = "social-evidence-v3"


def _capture(payload, kind):
    if isinstance(payload, dict):
        for field in ("records", "posts", "new_posts", "items"):
            if isinstance(payload.get(field), list):
                return _capture_rows(payload[field], kind, f"/{field}")
        if ID.search(f"post id {payload.get('post_id', '')}") and isinstance(payload.get("blocks"), list):
            return _capture_rows([payload], kind, None)
    if isinstance(payload, list):
        return _capture_rows(payload, kind, "")
    return []


def _capture_rows(rows, kind, prefix):
    results = []
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        social = social_record(row, kind) if kind in {"twitter", "reddit"} else None
        url = (social["url"] if social else None) or next((row[k] for k in ("url", "source_url", "post_url", "original_url", "permalink")
                    if isinstance(row.get(k), str)), None)
        if url and url.startswith("/"):
            url = "https://www.reddit.com" + url if kind == "reddit" else None
        try:
            key, clean = source_identity(url, kind)
        except ValueError:
            continue
        if not key:
            continue
        body = social["text"] if social else ""
        if not body and (not social or social["verification"]["status"] != "verified"):
            legacy_fields = ("mainText", "text", "body_text", "body", "summary", "post_text", "content_summary")
            body = next((row[k] for k in legacy_fields if isinstance(row.get(k), str) and row[k].strip()), "")
            if not body and isinstance(row.get("blocks"), list):
                body = "\n\n".join(b["text"] for b in row["blocks"]
                                   if isinstance(b, dict) and isinstance(b.get("text"), str))
        author = row.get("author")
        if author is None and isinstance(row.get("authors"), list):
            author = ", ".join(a for a in row["authors"] if isinstance(a, str)) or None
        title = row.get("title")
        stamp = next((row[k] for k in ("datetime", "published_at", "published_display")
                      if isinstance(row.get(k), str) and DATE.fullmatch(row[k])), None)
        pointer = f"{prefix}/{i}" if prefix is not None else ""
        if body:
            entry = (key, clean, title if isinstance(title, str) else None, author if isinstance(author, str) else None,
                     stamp, pointer + (text_pointer(row, body) or ""), body)
            results.append((*entry, social["verification"]["status"]) if social else entry)
        quote = social.get("quote") if social else None
        if quote and quote.get("text") and quote.get("url"):
            qkey, qurl = source_identity(quote["url"], kind)
            field = text_pointer(row, quote["text"], quote=True)
            if qkey and field:
                results.append((qkey, qurl, None, None, None, pointer + field, quote["text"],
                                quote.get("verification", {}).get("status", "unresolved")))
    return results


def _index_capture(conn, file_id, rows):
    count = 0
    for key, url, title, author, stamp, pointer, text, *status in rows:
        access = status[0] if status else "review_pending"
        _publication(conn, key, url, title, author, stamp)
        a = _appearance(conn, file_id, key, f"json:{pointer}", 1, 1, "saved_capture_" + access)
        for paragraph in _paragraphs(text):
            _passage(conn, key, a, 1, 1, paragraph)
        count += 1
    return count


def _publication(conn, key, url, title, author, published):
    if key:
        conn.execute("""
            INSERT INTO publications VALUES (?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET
                url=coalesce(publications.url,excluded.url), title=coalesce(publications.title,excluded.title),
                author=coalesce(publications.author,excluded.author),
                publication_date=coalesce(publications.publication_date,excluded.publication_date)
        """, (key, url, title, author, published))


def _appearance(conn, file_id, publication, loc_type, start, end, access):
    return conn.execute("INSERT INTO appearances VALUES (NULL,?,?,?,?,?,?)",
                        (file_id, publication, loc_type, start, end, access)).lastrowid


def _passage(conn, scope, appearance, start, end, text):
    text = normalized(text)
    if len(text) < 12 or not any(c.isalnum() for c in text):
        return
    key = digest(text)
    found = conn.execute("SELECT id FROM passages WHERE scope=? AND digest=?", (scope, key)).fetchone()
    if found is not None:
        row_id = found[0]
    else:
        row_id = conn.execute("INSERT INTO passages VALUES (NULL,?,?)", (scope, key)).lastrowid
        conn.execute("INSERT INTO passage_terms(rowid,terms) VALUES (?,?)", (row_id, terms(text)))
    conn.execute("INSERT OR IGNORE INTO passage_locations VALUES (?,?,?,?)", (row_id, appearance, start, end))


def _access(lines):
    head = " ".join(lines[:20]).lower()
    if "preview" in head or "paywall" in head or "付費" in head:
        return "preview_or_summary"
    if re.search(r"(?:capture status|verification)\s*:\s*(?:unverified|unresolved)|list.card.only|待下載", head):
        return "limited_capture"
    return "archive_text"


def _local_pdfs(lines, path, root):
    for line in lines:
        for match in REPORT_LINK.finditer(line):
            target = match[1]
            if urlsplit(target).scheme or target.startswith("/"):
                continue
            linked = (path.parent / unquote(unescape(target))).resolve()
            if linked.is_relative_to(root) and linked.is_file():
                yield linked.relative_to(root).as_posix()


def _markdown(conn, file_id, file_hash, text, kind, rel, root):
    lines = text.splitlines()
    for lo, hi, title in _sections(lines, kind):
        if hi <= lo:
            continue
        portion = lines[lo:hi]
        key, url, author, published = _metadata(portion, kind)
        usable_title = None if title and re.fullmatch(r"#?\d+", title) else title
        _publication(conn, key, url, usable_title, author, published)
        appearance = _appearance(conn, file_id, key, "lines", lo + 1, hi, _access(portion))
        scope = key or f"file:{file_hash}"
        local_pdfs = set(_local_pdfs(portion, root / rel, root)) if key else set()
        conn.executemany("INSERT OR IGNORE INTO pdf_links VALUES (?,?,?)",
                         ((appearance, target, key) for target in sorted(local_pdfs)))
        for start, end, passage in _line_passages(lines, lo, hi):
            _passage(conn, scope, appearance, start, end, unescape(passage))


def _titled(conn):
    titles = defaultdict(set)
    for row in conn.execute("""
        SELECT DISTINCT f.archive,p.id,p.title FROM publications p JOIN appearances a ON a.publication_id=p.id
        JOIN files f ON a.file_id=f.id WHERE f.active=1 AND f.kind IN ('.md','.txt') AND p.title IS NOT NULL
    """):
        if key := title_key(row["title"]):
            titles[row["archive"], key].add(row["id"])
    return titles


def _linked_pdfs(conn):
    links = defaultdict(set)
    for row in conn.execute("""
        SELECT l.path,l.publication_id FROM pdf_links l JOIN appearances a ON a.id=l.appearance_id
        JOIN files f ON f.id=a.file_id WHERE f.active=1
    """):
        links[row["path"]].add(row["publication_id"])
    return links


def _pdf_source(pages):
    candidates = set()
    for line in "\n".join(pages[:2]).splitlines():
        if footer := re.search(r"(?: · | • )(https?://[^\s]+)\s+\d+\s*/\s*\d+\s*$", line):
            url = footer[1]
            if "/p/" in url or "patreon.com/" in url:
                key, clean = source_identity(url, "substack")
                if key:
                    candidates.add((key, clean))
    return next(iter(candidates)) if len(candidates) == 1 else (None, None)


def _pdf(conn, file_id, checksum, pages, publication):
    scope = publication or f"file:{checksum}"
    appearance = _appearance(conn, file_id, publication, "pages", 1, len(pages), "pdf_text_layer")
    for number, page in enumerate(pages, 1):
        for paragraph in _paragraphs(page):
            _passage(conn, scope, appearance, number, number, paragraph)


def _current_file(conn, run, rel, archive, checksum, size, suffix, status, detail):
    conn.execute("UPDATE files SET active=0 WHERE path=? AND active=1", (rel,))
    previous = conn.execute("SELECT id FROM files WHERE path=? AND sha256=?", (rel, checksum)).fetchone()
    if previous:
        conn.execute("DELETE FROM pdf_links WHERE appearance_id IN (SELECT id FROM appearances WHERE file_id=?)", (previous[0],))
        conn.execute("DELETE FROM passage_locations WHERE appearance_id IN (SELECT id FROM appearances WHERE file_id=?)", (previous[0],))
        conn.execute("DELETE FROM appearances WHERE file_id=?", (previous[0],))
        conn.execute("UPDATE files SET active=1,status=?,detail=? WHERE id=?", (status, detail, previous[0]))
        return previous[0]
    return conn.execute("INSERT INTO files VALUES (NULL,?,?,?,?,?,?,?,?,1)",
                        (rel, archive, checksum, size, suffix, status, detail, run)).lastrowid


def index_archives(conn, root, config, progress=None):
    sources = load_sources(config)
    roots = {sources[key].root: sources[key].kind for key in SOURCE_IDS}
    social_archives = [p.relative_to(root).as_posix() for p, kind in roots.items() if kind in {"twitter", "reddit"}]
    slots = ",".join("?" for _ in social_archives)
    recent = {row["path"]: row["sha256"] for row in conn.execute(
        f"""SELECT path,sha256 FROM files WHERE active=1 AND status!='error'
        AND (kind!='.json' OR archive NOT IN ({slots}) OR coalesce(detail,'') LIKE ?)""",
        [*social_archives, CAPTURE_DECODER + "%"],
    )}
    try:
        pdf_tool = external_program("pdftotext")
    except FileNotFoundError:
        pdf_tool = None
    files = []
    inventory = Counter()
    for directory, kind in roots.items():
        if not directory.is_dir():
            raise FileNotFoundError(f"Missing archive directory: {directory}")
        archive = directory.relative_to(root).as_posix()
        for path in directory.rglob("*"):
            if (any(part.startswith(".") for part in path.relative_to(directory).parts) or path.is_symlink() or
                    not path.is_file() or path.name.lower() == "readme.md"):
                continue
            suffix = path.suffix.lower()
            inventory[archive, "media" if suffix in ATTACHMENTS else suffix or "other"] += 1
            if suffix in {".md", ".txt", ".pdf", ".json", ".tsv", ".csv", ".html"}:
                files.append((path, archive, kind))
    files.sort(key=lambda entry: ({".md": 0, ".txt": 0, ".json": 1, ".pdf": 2}.get(
        entry[0].suffix.lower(), 1), entry[1], str(entry[0])))
    with transaction(conn):
        run = conn.execute("INSERT INTO archive_runs(started_at) VALUES (?)", (now(),)).lastrowid
    seen = set()
    activity = Counter()
    titles = None
    pdf_links = None
    with ThreadPoolExecutor(max_workers=5) as pool:
        # Bounded batches keep PDF extraction parallel without holding the archive's text in memory.
        for offset in range(0, len(files), 30):
            batch = files[offset:offset + 30]
            results = pool.map(lambda args: _file_receipt(*args, root, recent, pdf_tool), batch)
            with transaction(conn):
                for rel, archive, checksum, size, suffix, status, detail, body in results:
                    seen.add(rel)
                    activity[status] += 1
                    if status == "unchanged":
                        continue
                    file_id = _current_file(conn, run, rel, archive, checksum, size, suffix, status, detail)
                    if suffix == ".pdf" and body:
                        if titles is None:
                            titles = _titled(conn)
                            pdf_links = _linked_pdfs(conn)
                        native, origin = _pdf_source(body)
                        explicit = pdf_links.get(rel, set())
                        matches = explicit | ({native} if native else set())
                        if not matches:
                            matches = titles.get((archive, title_key(Path(rel).stem)), set())
                        publication = next(iter(matches)) if len(matches) == 1 else None
                        if publication:
                            _publication(conn, publication, origin, None, None, None)
                        _pdf(conn, file_id, checksum, body, publication)
                    elif suffix == ".json" and body is not None:
                        count = _index_capture(conn, file_id, body)
                        status = "capture_indexed" if count else "sidecar"
                        conn.execute("UPDATE files SET status=?,detail=? WHERE id=?", (
                            status, f"{CAPTURE_DECODER}: {count} recognizable records" + (f". {detail}" if detail else ""), file_id))
                        if count:
                            activity["sidecar"] -= 1
                            activity["capture_indexed"] += 1
                    elif body:
                        kind, text = body
                        _markdown(conn, file_id, checksum, text, kind, rel, root)
            if progress and (offset % 150 == 0 or offset + len(batch) == len(files)):
                progress(f"Archive index {offset + len(batch)}/{len(files)} files examined")
    with transaction(conn):
        conn.executemany("UPDATE files SET active=0 WHERE path=?", (
            (row[0],) for row in conn.execute("SELECT path FROM files WHERE active=1").fetchall() if row[0] not in seen
        ))
        # Reconcile PDF aliases discovered by a new Markdown capture on a later run.
        alias_pdf_passages(conn, titles if titles is not None else _titled(conn), _linked_pdfs(conn))
        receipt = {"run_id": run, "activity": dict(activity), "inventory": {
            archive: {kind: count for (folder, kind), count in inventory.items() if folder == archive}
            for archive in (directory.relative_to(root).as_posix() for directory in roots)
        }}
        conn.execute("UPDATE archive_runs SET finished_at=?,receipt=? WHERE id=?", (now(), json.dumps(receipt), run))
    return receipt


def alias_pdf_passages(conn, titles, links):
    for row in conn.execute("""
        SELECT a.id,f.archive,f.path,f.sha256 FROM appearances a JOIN files f ON a.file_id=f.id
        WHERE f.active=1 AND a.loc_type='pages' AND a.publication_id IS NULL
    """).fetchall():
        candidates = links.get(row["path"]) or titles.get((row["archive"], title_key(Path(row["path"]).stem)), set())
        if len(candidates) != 1:
            continue
        publication = next(iter(candidates))
        conn.execute("UPDATE appearances SET publication_id=? WHERE id=?", (publication, row["id"]))
        for hit in conn.execute("""
            SELECT p.id,p.digest,pl.start,pl.end FROM passage_locations pl JOIN passages p ON pl.passage_id=p.id
            WHERE pl.appearance_id=?
        """, (row["id"],)).fetchall():
            current = conn.execute("SELECT id FROM passages WHERE scope=? AND digest=?", (publication, hit["digest"])).fetchone()
            if current is None:
                # Contentless FTS cannot retrieve terms to clone an entry. An exact
                # duplicate backed by Markdown can merge, and other rows retain their PDF scope.
                continue
            conn.execute("INSERT OR IGNORE INTO passage_locations VALUES (?,?,?,?)",
                         (current["id"], row["id"], hit["start"], hit["end"]))
            if current["id"] != hit["id"]:
                conn.execute("DELETE FROM passage_locations WHERE passage_id=? AND appearance_id=? AND start=? AND end=?",
                             (hit["id"], row["id"], hit["start"], hit["end"]))
