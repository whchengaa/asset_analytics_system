"""Stock and ETF listing adapters for Taiwan, Korea and Japan."""

from html.parser import HTMLParser
import json
import re


class _TableRows(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows = []
        self.row = None
        self.cell = None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.row = []
        elif tag in {"td", "th"} and self.row is not None:
            self.cell = []

    def handle_endtag(self, tag):
        if tag in {"td", "th"} and self.cell is not None:
            self.row.append("".join(self.cell).strip())
            self.cell = None
        elif tag == "tr" and self.row is not None:
            if any(self.row):
                self.rows.append(self.row)
            self.row = None

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)


def _html_rows(content, encoding):
    table = _TableRows()
    table.feed(content.decode(encoding))
    table.close()
    return table.rows


def _listing(code, name, market, currency, exchange, source, kind, suffix):
    unresolved = suffix is None
    return dict(
        symbol=f"{code}.{suffix or exchange}", source_symbol=code, name=name, market=market,
        exchange=exchange, source=source, currency=currency, kind="unresolved" if unresolved else kind,
        unresolved_reason="symbol_mapping" if unresolved else None,
    )


def parse_taiwan(content, source):
    rows = _html_rows(content, "cp950")
    header = ["Security Code & Security Name", "ISIN Code", "Date Listed", "Market"]
    sections = {"Stocks": "equity", "ETF": "etf", "Preferred Stocks": "preferred"}
    listings, kinds = [], set()
    kind = None
    for row in rows:
        if row[:4] == header:
            continue
        if len(row) == 1:
            kind = sections.get(row[0])
            continue
        if kind:
            code, name = row[0].split("\u3000", 1)
            if not re.fullmatch(r"[0-9][0-9A-Z]{3,5}", code) or len(row) < 6:
                raise ValueError(f"Invalid {source} security: {row!r}")
            exchange, suffix = ("TWSE", "TW") if source == "twse" else ("TPEx", "TWO")
            listings.append({
                **_listing(code, name, "TW", "TWD", exchange, source, kind, suffix),
                "board": row[3], "isin": row[1], "listed_at": row[2],
            })
            kinds.add(kind)
    if not {"equity", "etf"} <= kinds or not any(row[:4] == header for row in rows):
        raise ValueError(f"Incomplete {source} stock and ETF directory")
    return listings


def parse_korea_stocks(content):
    rows = _html_rows(content, "cp949")
    boards = {"유가": ("KOSPI", "KS"), "코스닥": ("KOSDAQ", "KQ"), "코넥스": ("KONEX", None)}
    if not rows or rows[0][:3] != ["회사명", "시장구분", "종목코드"]:
        raise ValueError("Changed KRX KIND listing schema")
    listings = []
    seen_boards = set()
    for name, board, code, _, _, listed_at, *_ in rows[1:]:
        exchange, suffix = boards[board]
        if not re.fullmatch(r"[0-9][0-9A-Z]{5}", code):
            raise ValueError(f"Invalid KRX stock code: {code!r}")
        listings.append({
            **_listing(code, name, "KR", "KRW", exchange, "krx_kind", "equity", suffix),
            "listed_at": listed_at,
        })
        seen_boards.add(board)
    if seen_boards != boards.keys():
        raise ValueError("Incomplete KRX KIND board coverage")
    return listings


def parse_korea_etfs(content):
    payload = json.loads(content.decode("cp949"))
    if payload.get("resultCode") != "success":
        raise ValueError("Korean ETF directory request failed")
    listings = []
    for row in payload["result"]["etfItemList"]:
        code = row["itemcode"]
        if not re.fullmatch(r"[0-9][0-9A-Z]{5}", code):
            raise ValueError(f"Invalid Korean ETF code: {code!r}")
        listings.append(_listing(code, row["itemname"], "KR", "KRW", "KOSPI", "naver_kr_etfs", "etf", "KS"))
    return listings


def parse_japan(rows):
    rows = iter(rows)
    if list(next(rows, {}).values())[:4] != ["Effective Date", "Local Code", "Name (English)", "Section/Products"]:
        raise ValueError("Changed JPX listing workbook schema")
    listings, kinds = [], set()
    for row in rows:
        date, code, name, board = (row[key].strip() for key in "ABCD")
        if board == "ETFs/ ETNs":
            if re.search(r"\bETN\b|exchange.traded note", name, re.I):
                continue
            kind = "etf"
        elif re.fullmatch(r"(Prime|Standard|Growth) Market\s*\((Domestic|Foreign)\)", board) or board == "PRO Market":
            kind = "equity"
        else:
            continue
        if not re.fullmatch(r"[0-9][0-9A-Z]{3,4}", code):
            raise ValueError(f"Invalid JPX stock or ETF code: {code!r}")
        suffix = "T" if len(code) == 4 and board != "PRO Market" else None
        listings.append({
            **_listing(code, name, "JP", "JPY", "TSE", "jpx", kind, suffix),
            "board": board, "effective_date": date,
        })
        kinds.add(kind)
    if kinds != {"equity", "etf"}:
        raise ValueError("Incomplete JPX stock and ETF directory")
    return listings
