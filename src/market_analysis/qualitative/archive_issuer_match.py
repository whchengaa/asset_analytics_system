"""Resolve issuer mentions against the saved exchange-qualified listing directory."""

from collections import defaultdict
import re

from .findings import COMMON_NAME_PARTS, CORPORATE_TAIL, folded

CASHTAG = re.compile(r"(?<![\w$])\$(?P<symbol>[A-Z][A-Z0-9.-]{0,11})(?![\w.-])")
QUALIFIED = re.compile(r"(?<![\w$])(?P<venue>[A-Z][A-Z0-9]{1,12}):\s*"
                       r"(?P<symbol>[0-9]*[A-Z0-9][A-Z0-9.-]{0,11})(?![\w.-])")
DOTTED = re.compile(r"(?<![\w$.])(?P<symbol>[A-Z0-9]{1,10}\.[A-Z]{1,5})(?![\w.-])")
BARE = re.compile(r"(?<![\w$.])(?P<symbol>[A-Z][A-Z0-9.-]{1,9})(?![\w.-])")
WORDS = re.compile(r"\w+", re.UNICODE)
HAN = re.compile(r"[\u3400-\u9fff]")

VENUE_ALIASES = {"AMEX": "NYSEAMERICAN", "HK": "HKEX", "SEHK": "HKEX", "TPE": "TWSE", "JPX": "TSE",
                 "XNAS": "NASDAQ", "XNYS": "NYSE", "KRX": "KRX", "ASX": "ASX", "NASDAQGS": "NASDAQ",
                 "LSE": "LSE", "XETRA": "XETRA", "TSX": "TSX", "TSXV": "TSXV", "TASE": "TASE",
                 "EPA": "EURONEXT", "ETR": "XETRA", "BME": "BME", "OTC": "OTC"}
VENUE_ALIASES.update({"XSHG": "SSE", "XSHE": "SZSE", "XHKG": "HKEX", "XTAI": "TWSE", "XTKS": "TSE", "XKRX": "KRX"})

# Bare words and financial/technical abbreviations do not establish an issuer.
CONTEXTUAL = set(COMMON_NAME_PARTS) | {
    "meta", "arm", "on", "apple", "alphabet", "amazon", "square", "block", "visa", "unity", "shell",
    "oracle", "app", "open", "now", "s", "ai", "line", "circle", "cores", "delta", "spectrum",
    "capital one", "key", "first", "poster", "vertical", "solar", "target", "smart", "aster",
    "focus", "sun", "applied", "dominion", "citizens", "origin", "sound", "clean",
    "precision", "lumen", "landmark", "enterprise", "whirlpool", "continental", "concord",
    "expedia group", "original", "arm holdings", "accent", "best", "rush", "block inc",
}
DISTINCTIVE_BRANDS = {
    "adobe", "airbnb", "alibaba", "amd", "asml", "autodesk", "broadcom", "cloudflare", "cisco",
    "crowdstrike", "fedex", "google", "intel", "lam research", "marvell", "micron", "microsoft",
    "netflix", "nintendo", "nvidia", "palantir", "qualcomm", "salesforce", "servicenow",
    "snowflake", "softbank", "supermicro", "tesla", "toyota", "tsmc", "walmart",
}
GENERIC_NAME = re.compile(r"\b(?:capital|assets?|financial|technology|holdings?|investment|"
                          r"solutions?|bank|group|energy|health|industries|industrials)\b")
NONSYMBOL = set("""
    USD EUR GBP HKT UTC EST EDT JST GMT HKD CNH CNY JPY AUD CAD SEK NOK ZAR KRW CET CEST
    FY YTD WTD MTD TTM LTM NTM ATH ETF IPO EPS EBITDA ADJ EBIT FCF GAAP IFRS SEC FED FOMC
    FX CPI PCE GDP PMI UST BLS NFP NII AUM NAV ROIC ROA ROE DCF PEP GPM PE PS PB JV OEM ODM
    TAM SAM CAGR IRR ARR RPO ASP SKU GMV MA EMA SMA RSI SPX NDX DJIA VIX NASDAQ NYSE CBOE
    ETF ETFS IEA EIA OPEC WTO EU USA UK US PRC ROC GDP G7 G20 IT AI ML LLM GPU CPU TPU ASIC HBM
    DRAM NAND SSD HBM3E HBM4 CPO TFLN DAC AEC AOC ELS ELSFP LPO DSP DPU NIC NPU PCI PCIE
    PAM OFC PCB CCL THz RF GPU VDC HVAC AES PCIe OS HLS OTA SDK API RTL DAU SW HW OEM SI SNS
    FDA FCC FTC DOJ CMA FTC NIST ASML QQQ SPY
""".split()) - {"ASML", "QQQ", "SPY", "AES", "PEP", "AI"}
UNQUALIFIED = {"A", "AI", "AM", "AN", "ARE", "AT", "BE", "BY", "CAN", "DD", "DO", "FOR", "GO", "HE",
               "IN", "IT", "KEY", "LOW", "ME", "NOW", "ON", "OR", "S", "SO", "TEAM", "U", "UP",
               "VERY", "W", "WE", "YOU", "NET", "ALL", "OPEN", "CAT", "DGX", "IRS", "C"}
STOCK_HINT = re.compile(r"\b(?:shares?|stocks?|tickers?|priced|traded|trades|closed|gained|fell|"
                        r"holdings?|positions?|weights?|watchlist|portfolio|market[ -]?cap|shares outstanding)\b"
                        r"|股價|股本|持倉|持有|沽|買入|盤前|盤後|美股|港股", re.I)
ISSUER_VERB = re.compile(r"^\s*(?:['’]s\b|(?:said|says|expects?|reported|announced|will|is|has|plans?|"
                         r"raised|agreed|signed|filed|launched|awarded|closed|fell|rose|gained|rallied|"
                         r"estimates?|posted|guided|missed|beat)\b|[+−−-]?\s*\d+\.?\d*%|"
                         r"表示|宣布|宣佈|將|升|跌|擬|獲|推出|錄得)", re.I)
DGX_HARDWARE = re.compile(r"\bDGX\s+(?:Spark|Station|Superpod|Cloud|systems?|servers?|platform|"
                          r"GB\d+|NVL\d+|Rubin|clustering)\b"
                          r"|\bNVIDIA(?:['’]s)?\s+DGX\b", re.I)
ARM_ARCHITECTURE = re.compile(r"\bARM(?:['’]s)?\b.{0,42}\b(?:instruction|encoding|architecture|"
                              r"core design|ISA|Thumb|RISC)\b", re.I)
DATED_NAME_CONFLICTS = {"MOD"}


class ArchiveIssuerMatcher:
    def __init__(self, listings):
        self.listings = {row["listing_id"]: row for row in listings}
        self.aliases = defaultdict(set)
        self.symbols = defaultdict(set)
        self.qualified = defaultdict(set)
        self.dotted = defaultdict(set)
        for row in listings:
            issuer = row.get("issuer_id")
            if not issuer:
                continue
            symbol, exchange, name = row["symbol"], row["exchange"], row["name"]
            names = set(row.get("aliases", []))
            names.update((name, CORPORATE_TAIL.sub("", name).strip(" ,.")))
            for name in names:
                label = folded(name)
                if len(label) >= 2 and (HAN.search(label) or len(label) >= 4):
                    self.aliases[label].add(issuer)
            self.symbols[symbol.upper()].add(issuer)
            self.qualified[exchange.upper(), symbol.upper()].add(issuer)
            if symbol.isdigit():
                self.qualified[exchange.upper(), str(int(symbol))].add(issuer)
            for alias in row.get("symbol_aliases", []):
                token = alias.upper()
                if ":" in token:
                    venue, value = token.split(":", 1)
                    self.qualified[venue, value].add(issuer)
                else:
                    self.qualified[exchange.upper(), token].add(issuer)
                    if "." in token:
                        self.dotted[token].add(issuer)
            if "." in symbol:
                self.dotted[symbol.upper()].add(issuer)
        self.name_prefix = defaultdict(set)
        self.han_aliases = defaultdict(set)
        self.venues = {venue for venue, _ in self.qualified}
        for label in self.aliases:
            if HAN.search(label):
                self.han_aliases[label[:2]].add(label)
            else:
                words = tuple(label.split())
                self.name_prefix[words[0]].add(len(words))

    def _name_matches(self, body):
        norm = folded(body)
        seq = WORDS.findall(norm)
        for index, token in enumerate(seq):
            for length in sorted(self.name_prefix.get(token, ()), reverse=True):
                label = " ".join(seq[index:index + length])
                if label in self.aliases and len(seq[index:index + length]) == length:
                    yield label
                    break
        if HAN.search(norm):
            seen = set()
            for i in range(len(norm) - 1):
                for label in sorted(self.han_aliases.get(norm[i:i + 2], ()), key=len, reverse=True):
                    if len(label) >= 3 and label not in seen and norm.startswith(label, i):
                        seen.add(label)
                        yield label
                        break

    def resolve_listing(self, token):
        row = self.listings.get(token)
        if row:
            return {row["issuer_id"]} if row.get("issuer_id") else set()
        venue, _, symbol = token.partition(":")
        exchange = VENUE_ALIASES.get(venue, venue)
        return self.qualified.get((exchange, symbol), set())

    def match(self, body):
        confirmed, possible, evidence = set(), set(), []
        unknown = set()
        context = STOCK_HINT.search(body)
        qualifies = set()

        def record(candidates, match_kind, mention, confident=True):
            if candidates:
                strong = confident and len(candidates) == 1
                (confirmed if strong else possible).update(candidates)
                evidence.append({"kind": match_kind, "mention": mention, "issuer_ids": sorted(candidates),
                                 "certainty": "confirmed" if strong else "candidate"})

        for match in QUALIFIED.finditer(body):
            venue, symbol = match.group("venue", "symbol")
            symbol = symbol.rstrip(".")
            market = VENUE_ALIASES.get(venue, venue)
            direct = self.qualified.get((venue, symbol)) or self.qualified.get((market, symbol))
            if direct or venue in VENUE_ALIASES or market in self.venues:
                record(direct or set(), "qualified_listing", match[0])
                if direct:
                    qualifies.add(match.span("symbol"))
                elif symbol not in NONSYMBOL:
                    unknown.add(match[0])
        for match in DOTTED.finditer(body):
            direct = self.dotted.get(match["symbol"])
            if direct:
                record(direct, "exchange_suffix_listing", match[0])
                qualifies.add(match.span("symbol"))
        hardware = bool(DGX_HARDWARE.search(body))
        if hardware:
            record(self.aliases.get("nvidia corporation", set()) or self.symbols.get("NVDA", set()),
                   "nvidia_product_name", DGX_HARDWARE.search(body)[0])

        for label in self._name_matches(body):
            if label in CONTEXTUAL and not self._brand_context(label, body):
                continue
            if len(label) <= 4 and label not in DISTINCTIVE_BRANDS and not HAN.search(label) and not self._brand_context(label, body):
                continue
            has_specificity = (not GENERIC_NAME.fullmatch(label)) and (
                label in DISTINCTIVE_BRANDS or len(label) >= 8 or HAN.search(label) or self._brand_context(label, body))
            record(self.aliases[label], "company_name_or_alias", label, has_specificity)

        for match in CASHTAG.finditer(body):
            symbol = match["symbol"].rstrip(".")
            if symbol == "DGX" and hardware:
                continue
            direct = self.dotted.get(symbol) or self.symbols.get(symbol)
            if direct:
                confident = symbol not in DATED_NAME_CONFLICTS and (
                    symbol != "DGX" or bool(re.search(r"Quest Diagnostics", body, re.I))
                )
                record(direct, "cashtag", match[0], confident)
            elif symbol not in NONSYMBOL:
                unknown.add(f"${symbol}")

        for match in BARE.finditer(body):
            symbol = match["symbol"].rstrip(".")
            if match.span("symbol") in qualifies or symbol in NONSYMBOL or (symbol == "DGX" and hardware):
                continue
            direct = self.symbols.get(symbol)
            if not direct or direct <= confirmed:
                continue
            before, after = body[max(0, match.start() - 30):match.start()], body[match.end():match.end() + 40]
            equity = bool(STOCK_HINT.search(before + after))
            issuer_subject = bool(ISSUER_VERB.search(after))
            if symbol == "ARM" and ARM_ARCHITECTURE.search(body) and not context:
                continue
            if symbol in DATED_NAME_CONFLICTS:
                record(direct, "dated_company_name_conflicts_with_listing", symbol, False)
                continue
            if symbol in UNQUALIFIED:
                if symbol == "DGX" or equity:
                    record(direct, "ambiguous_bare_listing_symbol", symbol, False)
                continue
            plausible = issuer_subject or equity or (context and len(symbol) >= 4)
            if plausible or (len(symbol) >= 3 and body[:match.start()].strip(" ([•-*.,") == ""):
                record(direct, "bare_listing_symbol_in_context", symbol, plausible)
        return confirmed, possible - confirmed, sorted(unknown), evidence

    @staticmethod
    def _brand_context(label, body):
        return bool(re.search({
            "arm": r"\bARM Holdings\b|\bArm\s+(?:stock|shares|Holdings|CEO|IPO|license revenue)\b",
            "arm holdings": r"\bArm Holdings\b",
            "on": r"\b(?:ON Semiconductor|onsemi)\b",
            "meta": r"\bMeta\s+(?:Platforms|AI|stock|shares|Quest|announced|reported|plans|says|is|will|spending|capex)\b",
            "apple": r"\bApple(?:['’]s|\s+(?:Inc\.?|iPhone|iPad|Mac|stock|shares|said|announced|reported|"
                     r"will|expects|plans|device|launch|supplier|orders|rolled|acquired))\b",
            "alphabet": r"\bAlphabet\s+(?:Inc|shares|stock|class|reported|said|will|Google)\b",
            "amazon": r"\bAmazon(?:['’]s|\s+(?:com|AWS|Web Services|stock|shares|announced|reported|said|will|invest|"
                      r"expands|plans|cloud|retail))\b",
            "oracle": r"\bOracle(?:['’]s|\s+(?:Corp|Cloud|OCI|stock|shares|said|announced|reported|will|pledged|plans))\b",
            "visa": r"\bVisa\s+(?:Inc|shares|stock|payments|card network|network volumes|said|announced|reported)\b",
            "target": r"\bTarget\s+(?:Corp|shares|stock|stores|retailer|announced|reported)\b",
            "block": r"\bBlock\s+(?:Inc|shares|stock|Cash App|reported|said|announced)\b",
            "shell": r"\bShell\s+(?:PLC|shares|stock|LNG|reported|said|announced|acquire)\b",
            "circle": r"\bCircle\s+(?:Internet|shares|stock|USDC|reported|said|announced)\b",
        }.get(label, r"(?!)"), body, re.I))
