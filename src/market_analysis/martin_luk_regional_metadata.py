"""Point-in-time local sector and size evidence for the regional Luk screen."""

import json
import re

import pandas as pd

from .asia_listings import _html_rows
from .assets import sha256
from .calendars import utc_timestamp
from .discovery.inputs import classifications, latest_profile, valuation_snapshot
from .discovery.settings import load_settings
from .fundamentals.store import Store
from .listing_sources import xlsx_rows
from .paths import PROJECT_DIR
from .screen_history import frozen_instrument
from .valuations import cap_currency, positive_number

REFERENCE = PROJECT_DIR / "data/discovery/reference"
SOURCE_ROOT = PROJECT_DIR / "data/universe/sources"
VENUE_CURRENCY = {"US": "USD", "HK": "HKD", "SH": "CNY", "SZ": "CNY",
                  "KR": "KRW", "JP": "JPY", "TW": "TWD"}
CSRC = dict(zip("ABCDEFGHIJKLMNOPQRST", (
    "Agriculture, Forestry and Fisheries", "Mining", "Manufacturing", "Utilities", "Construction",
    "Wholesale and Retail", "Transportation and Logistics", "Hospitality and Food Service",
    "Information Technology and Communications", "Financials", "Real Estate", "Business Services",
    "Research and Technical Services", "Environmental and Public Facilities", "Consumer Services",
    "Education", "Health and Social Services", "Culture, Sports and Entertainment", "Conglomerates",
    "International Organizations",
)))
SECTOR_ALIASES = {
    "Finance": "Financials", "Financial": "Financials", "Financial Services": "Financials",
    "Health Care": "Health Care", "Healthcare": "Health Care", "Health Technology": "Health Care",
    "Health Services": "Health Care", "Technology Services": "Technology", "Electronic Technology": "Technology",
    "Information Technology": "Technology",
    "Consumer Cyclical": "Consumer Discretionary", "Consumer Defensive": "Consumer Staples",
    "Communication Services": "Communication Services", "Communications": "Communication Services",
    "Basic Materials": "Materials", "Process Industries": "Materials", "Non-Energy Minerals": "Materials",
    "Energy Minerals": "Energy", "Consumer Non-Durables": "Consumer Staples",
    "Consumer Durables": "Consumer Discretionary", "Retail Trade": "Consumer Discretionary",
    "Industrial Services": "Industrials", "Producer Manufacturing": "Industrials",
    "Miscellaneous": "Diversified",
}
# ETFs use their stated investment exposure. The patterns are used only when
# cached fund categories/benchmarks and names identify an exposure explicitly.
ETF_EXPOSURES = tuple((group, re.compile(regex, re.I)) for group, regex in (
    ("Volatility", r"\bVIX\b|volatility futures|volatility index|恐慌指数|변동성지수"),
    ("Digital Assets", r"\b(bitcoin|blockchain|ether(eum)?|solana|xrp|crypto)\b|比特幣|比特币|加密|以太|비트코인|이더리움"),
    ("Precious Metals and Miners", r"\b(gold|silver|platinum|palladium)\b|黃金|黄金|白银|白銀|금현물|금선물|은선물"),
    ("Shipping and Freight", r"\b(tanker shipping|dry bulk shipping|freight futures)\b"),
    ("Commodity Funds", r"\b(commodity|commodities|crude oil|natural gas|soybean|copper futures|agriculture futures)\b|原油|天然气|豆粕|商品期货|원유|천연가스"),
    ("Fixed Income and Cash", r"\b(bond|bonds|treasury|treasuries|income fund|money market|cash management|sukuk)\b|国债|國債|债券|債券|短债|货币市场|貨幣市場|채권|머니마켓|국고채|단기금리|\bCD금리|KOFR"),
    ("Real Estate", r"\b(real estate|reit|reits|property fund)\b|房地产|房地產|不动产|不動產|리츠|부동산"),
    ("Technology", r"\b(technology|technologies|software|semiconductor|semiconductors|cybersecurity|artificial intelligence|robotics|tech)\b|科技|半导体|半導體|芯片|晶片|人工智能|人工智慧|机器人|軟體|電子|电子|반도체|로봇|인공지능|테크|\bAI\b"),
    ("Health Care", r"\b(biotech|biotechnology|healthcare|health care|pharma|pharmaceuticals|medical)\b|医药|醫藥|医疗|醫療|生物科技|港股创新药|創新藥|创新药|바이오|헬스케어|제약"),
    ("Energy", r"\b(energy|oil services|exploration and production|solar|uranium|nuclear)\b|能源|光伏|煤炭|核能|原子力|원자력|태양광|에너지"),
    ("Financials", r"\b(financial|financials|bank|banks|banking|insurance|brokerage)\b|金融|銀行|银行|券商|证券|證券指數|은행|증권|보험|금융"),
    ("Materials", r"\b(materials|metals|mining|mineral|lithium|copper|steel|rare earth)\b|有色|金属|金屬|钢铁|稀土|锂|소재|철강|구리|리튬"),
    ("Industrials", r"\b(industrial|industrials|aerospace|defense|defence|infrastructure|shipping)\b|工業|工业|基建|軍工|军工|航空|航运|방산|조선|항공|인프라"),
    ("Consumer Staples", r"\b(consumer staples|food and beverage|food & beverage)\b|食品|白酒|必选消费|필수소비재"),
    ("Consumer Discretionary", r"\b(consumer discretionary|automobile|automotive|luxury|gaming|retail)\b|消费|消費|汽车|汽車|遊戲|游戏|소비재|자동차"),
    ("Utilities", r"\b(utilities|utility|power grid)\b|公用事业|电网|電力|전력|유틸리티"),
    ("Communication Services", r"\b(communication services|telecommunications|telecom|media|internet)\b|通信|通訊|互联网|互聯網|传媒|傳媒|미디어|통신"),
    ("Broad and Multi-Sector Equity", r"\b(S&P\s*500|SP500|S&P\s*400|Russell|Dow Jones|Nasdaq[- ]?100|MSCI|FTSE|TOPIX|Nikkei|KOSPI|KOSDAQ|total market|broad market|large cap blend|mid cap blend|small cap blend|dividend|market index)\b|沪深300|中证[0-9]+|中證[0-9]+|上证[0-9]+|深证[0-9]+|创业板|創業板|科创[0-9]|恒生|恆生|台灣[0-9]+|台灣加權|高股息|红利|紅利|배당|코스닥|코스피|나스닥|미국S&P|미국성장|미국가치|일본닛케이"),
))
# KRX KIND is a detailed industry directory rather than a common sector taxonomy.
# Map only recognized industrial descriptions and keep all original labels.
KR_GROUPS = tuple((group, re.compile(regex)) for group, regex in (
    ("Health Care", "의약|의료|보건|치료|바이오"),
    ("Financials", "보험|금융|은행|증권|투자회사"),
    ("Real Estate", "부동산"),
    ("Utilities", "전기업|발전업|가스 제조|수도|증기|열 공급|전기, 가스"),
    ("Energy", "석유|석탄|원유"),
    ("Technology", "통신 및 방송 장비|방송 및 통신 장비"),
    ("Communication Services", "방송|통신|영화|음악|게임|영상|공연|콘텐츠|녹음업|오디오물"),
    ("Technology", "전자부품|반도체|컴퓨터|소프트웨어|정보서비스|전자 |정밀 기기|측정|전기장비"),
    ("Materials", "화학|고무|플라스틱|금속|철강|비철|유리|제지|펄프|비금속|광업"),
    ("Consumer Staples", "식료품|음료|담배|농업|어업|축산|곡물"),
    ("Consumer Discretionary", "자동차|의복|섬유|가죽|신발|가구|소매|숙박|음식점|스포츠|여행|개인 서비스업"),
    ("Industrials", "기계|선박|조선|운송|운수|운송장비|건설|토목|엔지니어링|장비|물류|창고|절연선|케이블 제조|전동기"),
    ("Business Services", "도매|상품 중개|기술 서비스|사업 지원|전문 서비스|연구개발|임대|광고|교육"),
))
KR_INDUSTRIES = {
    "절연선 및 케이블 제조업": "Insulated Wire and Cable",
    "광고업": "Advertising",
    "그외 기타 개인 서비스업": "Other Personal Services",
    "오디오물 출판 및 원판 녹음업": "Sound Recording and Music Publishing",
    "전동기, 발전기 및 전기 변환 · 공급 · 제어 장치 제조업": "Motors, Generators and Power Controls",
    "전자부품 제조업": "Electronic Components",
    "특수 목적용 기계 제조업": "Special-Purpose Machinery",
    "기타 금융업": "Other Financial Services",
    "소프트웨어 개발 및 공급업": "Software Development and Publishing",
    "기타 화학제품 제조업": "Other Chemical Products",
    "통신 및 방송 장비 제조업": "Telecom and Broadcasting Equipment",
    "의료용 기기 제조업": "Medical Devices",
}
SHORT_INDUSTRIES = {
    "Biotechnology: Biological Products (No Diagnostic Substances)": "Biotech – Biological Products",
    "Biotechnology: Laboratory Analytical Instruments": "Biotech – Laboratory Instruments",
    "Biotechnology: Pharmaceutical Preparations": "Biotech – Pharmaceuticals",
    "Biotechnology: Electromedical & Electrotherapeutic Apparatus": "Biotech – Electromedical Devices",
    "Computer Software: Prepackaged Software": "Packaged Software",
    "Computer Software: Programming Data Processing": "Software and Data Processing",
    "General Bldg Contractors - Nonresidential Bldgs": "Nonresidential Construction",
}


def industry_headings(rows, cutoff, reviewed):
    """Get a narrower display label without altering the saved sector grouping."""
    settings = load_settings()
    cutoff = utc_timestamp(cutoff)
    headings = {}
    for row in rows.to_dict("records"):
        symbol = row["symbol"]
        label, source = "", None
        if symbol in reviewed:
            label, source = reviewed[symbol]["industry"], reviewed[symbol]["source"]
        elif row["asset_type"] == "stock" and row["market"] not in {"SH", "SZ"}:
            profile = latest_profile(settings, symbol, cutoff)
            if profile:
                label = profile["raw"].get("industry") or ""
                source = profile["source"]
            if not label and row["market"] in {"JP", "KR", "TW"} and pd.notna(row["original_sector"]):
                label, source = row["original_sector"], row["sector_source"]
        raw = " ".join(label.split())
        output = SHORT_INDUSTRIES.get(raw, KR_INDUSTRIES.get(raw, raw))
        comparison = re.sub(r"[^\w]+", "", output.casefold())
        sector = re.sub(r"[^\w]+", "", row["sector"].casefold())
        if comparison in {"", "na", "none", "notavailable", "unknown", "unclassified"}:
            display, status = "", "unavailable"
        elif comparison == sector:
            display, status = "", "same_as_sector"
        else:
            display, status = output, "shown"
        headings[symbol] = {"display": display, "status": status, "original": raw, "source": source}
    return headings


def _read_source(name, cutoff, receipts):
    folder = SOURCE_ROOT / name
    receipt = json.loads((folder / "latest.json").read_bytes())
    if utc_timestamp(receipt["captured_at"]) > cutoff:
        eligible = [json.loads(path.read_bytes()) for path in folder.glob("20*.json")
                    if path.stem[8:9] == "T"]
        receipt = max((r for r in eligible if utc_timestamp(r["captured_at"]) <= cutoff),
                      key=lambda r: r["captured_at"], default=None)
    if receipt is None:
        return None, None
    file = folder / receipt["file"]
    if sha256(file) != receipt["sha256"]:
        raise ValueError(f"Source checksum mismatch: {file}")
    receipts[name] = receipt
    return file.read_bytes(), receipt["captured_at"]


def _number(value):
    return positive_number(value.replace(",", "") if isinstance(value, str) else value)


def _directories(cutoff):
    sectors, names, fund_hint, sizes, receipts = {}, {}, {}, {}, {}
    for source in ("jpx", "krx_kind", "twse", "tpex", "szse_a", "szse_b", "szse_etfs",
                   "sse_main_a", "sse_main_b", "sse_star", "sse_etfs", "naver_kr_etfs"):
        blob, observed = _read_source(source, cutoff, receipts)
        if blob is None:
            continue
        if source == "jpx":
            for row in list(xlsx_rows(blob))[1:]:
                symbol = row["B"] + ".T"
                names[symbol] = row["C"]
                if row.get("H") not in {"-", "", None}:
                    sectors[symbol] = (row["H"].title().replace("It &", "IT &"), row["F"], "JPX TOPIX-17")
        elif source == "krx_kind":
            for name, board, code, industry, *_ in _html_rows(blob, "cp949")[1:]:
                if board not in {"유가", "코스닥"}:
                    continue
                symbol = code + (".KS" if board == "유가" else ".KQ")
                names[symbol] = name
                sector = next((label for label, rule in KR_GROUPS if rule.search(industry)), None)
                if industry:
                    sectors[symbol] = (sector or "Other Industries", industry, "KRX KIND industry")
        elif source in {"twse", "tpex"}:
            suffix = ".TW" if source == "twse" else ".TWO"
            for row in _html_rows(blob, "cp950"):
                if len(row) < 6 or "\u3000" not in row[0]:
                    continue
                code, name = row[0].split("\u3000", 1)
                symbol = code + suffix
                names[symbol] = name
                if row[4] not in {"", "-", "Industrial Group"}:
                    sectors[symbol] = (row[4], row[4], source.upper() + " Industrial Group")
                if row[6:] and row[6]:
                    fund_hint[symbol] = row[6]
        elif source in {"szse_a", "szse_b", "szse_etfs"}:
            for row in list(xlsx_rows(blob))[1:]:
                if source == "szse_etfs":
                    symbol = row.get("A", "") + ".SZ"
                    names[symbol] = row.get("B", "")
                    fund_hint[symbol] = row.get("D", "")
                    if (shares := _number(row.get("F"))) is not None:
                        sizes[symbol] = (shares, "CNY", observed, "SZSE cached listed shares", "shares")
                    continue
                code = row.get("E" if source == "szse_a" else "J", "")
                symbol = code + ".SZ"
                names[symbol] = row.get("C") or row.get("B", "")
                raw = row.get("R", "").strip()
                if raw:
                    sectors[symbol] = (CSRC.get(raw[0], raw), raw, "SZSE / CSRC")
        elif source == "naver_kr_etfs":
            for row in json.loads(blob.decode("cp949"))["result"]["etfItemList"]:
                symbol = row["itemcode"] + ".KS"
                names[symbol] = row["itemname"]
                if (cap := _number(row.get("marketSum"))) is not None:
                    # Naver's 시가총액 is quoted in 억원 (hundreds of millions of KRW).
                    sizes[symbol] = (cap * 100_000_000, "KRW", observed, "Naver cached ETF listing", "cap")
        else:
            for row in json.loads(blob)["result"]:
                if source == "sse_etfs":
                    symbol = row["fundCode"] + ".SS"
                    names[symbol] = row["secNameFull"]
                    fund_hint[symbol] = row.get("INDEX_NAME", "")
                    continue
                code = row.get("B_STOCK_CODE" if source == "sse_main_b" else "A_STOCK_CODE")
                if not code or not code.isdigit():
                    continue
                symbol = code + ".SS"
                names[symbol] = row.get("FULL_NAME_IN_ENGLISH") or row.get("SEC_NAME_CN", "")
                raw = row.get("CSRC_CODE_DESC")
                if raw:
                    sectors[symbol] = (CSRC.get(row.get("CSRC_CODE"), raw), raw, "SSE / CSRC")
    return sectors, names, fund_hint, sizes, receipts


def _clean(group):
    name = group.replace("_", " ").strip()
    return SECTOR_ALIASES.get(name, name.title()) if name else "Unclassified"


def _cached_reference(cutoff, receipts):
    groups = {}
    for basename in ("stock_sectors_2026-11-29.json", "us_sma_sector_review_2026-12-01.json"):
        path = REFERENCE / basename
        saved = json.loads(path.read_bytes())
        stamp = saved.get("available_at") or saved.get("review_date")
        if not stamp or utc_timestamp(pd.Timestamp(stamp, tz="UTC") if len(stamp) == 10 else stamp) > cutoff:
            continue
        receipts[basename] = {"sha256": sha256(path), "captured_at": stamp}
        for symbol, sector in saved.get("sectors", {}).items():
            if isinstance(sector, str) and sector.lower() not in {"", "unknown", "unclassified"}:
                groups[symbol] = (sector, sector, saved.get("source") or basename)
        for symbol, row in saved.get("records", {}).items():
            groups.setdefault(symbol, (row["sector"], row["sector"], row["source"]))
    return groups


def enrich(frame, summary, store):
    cutoff = utc_timestamp(summary["as_of"])
    settings = load_settings()
    directories, names, hints, exchange_sizes, receipts = _directories(cutoff)
    reference = _cached_reference(cutoff, receipts)
    funds = frame.loc[frame["asset_type"].eq("etf")]
    fundstore = Store(store.config.cache_dir)
    fundamentals = fundstore.latest({"funds"}, cutoff=cutoff, symbols=funds["symbol"].tolist(),
                                    markets=set(funds["market"]),
                                    fields={"Total Assets", "Net Assets", "Category", "Fund Category"})
    by_fund = ({} if fundamentals.empty else
               {s: f.to_dict("records") for s, f in fundamentals.groupby("symbol")})
    results = []
    for row in frame.to_dict("records"):
        symbol, kind = row["symbol"], row["asset_type"]
        item = frozen_instrument(row, store)
        profile = latest_profile(settings, symbol, cutoff)
        data = profile["raw"] if profile else {}
        provider = profile["source"] if profile else "cached Yahoo profile"
        profile_day = profile["available_at"] if profile else None
        cap = valuation_snapshot(settings, symbol, cutoff)
        size_label = "MCap"
        if kind == "stock":
            membership, _, _ = classifications(settings, item, cutoff, archived_cap=cap)
            sector = membership["sector"]
            if sector and sector != "unknown":
                sector, raw, source = _clean(sector), membership["source_sector"] or sector, membership["classification_source"]
            elif symbol in reference:
                sector, raw, source = reference[symbol]
                sector = _clean(sector)
            else:
                sector, raw, source = directories.get(symbol, ("Unclassified", None, None))
            snapshots = [
                (cap.get("market_cap"), cap.get("market_cap_currency"), cap.get("fetched_at"), "Cached Yahoo valuation"),
                (data.get("marketCap"), data.get("currency"), profile_day, provider),
            ]
            snapshots.sort(key=lambda snapshot: snapshot[2] or "", reverse=True)
        else:
            name = names.get(symbol) or item.name
            source_names = (str(data.get("category") or ""), hints.get(symbol, ""), name, item.name)
            sector, raw, source = "Unclassified", None, None
            for clue in source_names:
                if clue:
                    group = next((group for group, rule in ETF_EXPOSURES if rule.search(clue)), None)
                    if group:
                        sector, raw, source = group, clue, "Cached ETF category, benchmark or fund name"
                        break
            snapshots = [(cap.get("market_cap"), cap.get("market_cap_currency"),
                          cap.get("fetched_at"), "Cached Yahoo valuation", "MCap"),
                         (data.get("marketCap"), data.get("currency"), profile_day, provider, "MCap")]
            if symbol in exchange_sizes and row["currency"] == exchange_sizes[symbol][1]:
                units, currency, observed, label, unit = exchange_sizes[symbol]
                snapshots.append((units, currency, observed, label, "MCap") if unit == "cap" else
                                 (units * row["close"], currency, observed, label + " x closing price", "MCap est."))
            snapshots.extend((
                (cap.get("net_assets"), cap.get("fund_currency"), cap.get("fetched_at"), "Cached Yahoo fund quote", "AUM"),
                (cap.get("total_assets"), cap.get("fund_currency"), cap.get("fetched_at"), "Cached Yahoo fund quote", "Total assets"),
                (data.get("netAssets"), data.get("currency"), profile_day, provider, "AUM"),
                (data.get("totalAssets"), data.get("currency"), profile_day, provider, "Total assets"),
            ))
            facts = sorted(by_fund.get(symbol, ()), key=lambda f: f["available_at"], reverse=True)
            snapshots.extend((f["number"], f["currency"], str(f["observed_at"]), "Yahoo fundamentals",
                              "AUM" if f["field"] == "Net Assets" else "Total assets") for f in facts
                             if f["field"] in {"Net Assets", "Total Assets"})
            size_label = "MCap / AUM"
        size = {}
        for values in snapshots:
            amount, currency, observed, origin = values[:4]
            amount = _number(amount)
            if amount is None or not cap_currency(currency) or not observed:
                continue
            fx = summary["fx"].get(currency, {})
            if rate := fx.get("rate"):
                size_label = values[4] if len(values) > 4 else size_label
                size = {"size_local": amount, "size_currency": currency, "size_observed_at": observed,
                        "size_source": origin, "size_fx_date": fx["date"], "market_cap": amount / rate}
                break
        name = item.name or names.get(symbol) or symbol
        if name == symbol and names.get(symbol):
            name = names[symbol]
        results.append({**row, "name": name, "sector": sector, "original_sector": raw, "sector_source": source,
                        "size_label": size_label, "market_cap": None, **size})
    return pd.DataFrame(results), receipts
