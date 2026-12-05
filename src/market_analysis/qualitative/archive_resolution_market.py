"""Resolve market and economic topics missed in the initial archive pass."""

import re

from .archive_topics import COVERAGE_CONTEXT


_CURRENCY_AMOUNT = r"(?:[\$£€¥]|(?:US|HK|C|A)\$|(?:USD|EUR|JPY|GBP|CNY|HKD|KRW)\s*)\s*\d"
_PERCENT = r"[+−–-]?\s*\d+(?:\.\d+)?\s*(?:%|(?:percentage\s+)?points?\b|pp\b|bps?\b)"
_MARKET_MOVEMENT = (
    r"\b(?:fell|falls?|declined?|dropped?|gained?|rose|risen|closed|close|opened|open|settled?|"
    r"climbed?|ended?|down|up|advanced?|rall(?:ied|y)|sold off|rebound(?:ed)?|lower|higher|"
    r"hit|reached|retest(?:ed)?|approached|above|below|record|low|high|"
    r"intraday(?: low)?|near|priced?|pricing|target|median|weighted|unchanged|flat|peaks?)\b|"
    r"企穩|企稳|走高|走低|升|漲|涨|跌|下挫|回落|破位|反彈|反弹|點|点|低位|高位"
)
_FIGURE = re.compile(rf"{_CURRENCY_AMOUNT}|{_PERCENT}|\b\d{{1,3}}(?:,\d{{3}})+(?:\.\d+)?\b|\b\d+\.\d+\b", re.I)
_MOVE = re.compile(_MARKET_MOVEMENT, re.I)

# Numeric levels, dates, and the words "rate" and "yield" alone also occur in product records.
_MACRO_SERIES = re.compile(
    r"\b(?:advance|initial|continuing) (?:unemployment|jobless) claims\b|"
    r"\b(?:manufacturing|services|composite) (?:purchasing managers[’']? index|PMI)\b|"
    r"\b(?:housing starts|building permits|existing home sales|durable goods orders|"
    r"industrial production|industrial output|consumer spending|personal spending|personal income|"
    r"consumer prices|producer prices|labor participation|employment[- ]population ratio|"
    r"employment gains?|non[- ]farm jobs|payroll gains?|trade (?:balance|surplus|deficit)|"
    r"(?:national|federal|government|public|sovereign) debt|"
    r"(?:economy|economic) (?:growth|contraction|slowdown))\b|"
    r"\b(?:China|Chinese|US|U\.S\.|Japan|Japanese|UK|U\.K\.|"
    r"eurozone|euro area|national|official)\s+(?:nominal\s+|real\s+|seasonally adjusted\s+)?"
    r"(?:retail sales|exports|imports|tax receipts|price level|retail activity)\b|"
    r"\bretail sales\b.{0,85}\b(?:MoM|YoY|month over month|year over year|previous month|"
    r"consensus|economists|ex[- ]auto(?:s|motive)?|control group|headline estimate)\b|"
    r"零售[銷销]售|社会消费品零售|社會消費品零售|失業[率人数]|失业[率人数]|"
    r"經濟增[長速]|经济增[长速]|工[業业]生[產产]|工[業业]增加值|"
    r"新增(?:非農|非农|就業|就业)|[貿贸]易(?:逆差|[順顺]差)|"
    r"[進进]出口(?:增[長长]|下滑|[總总][額额])|耐用品(?:[訂订][單单]|支出)|"
    r"居民消費支出|居民消费支出|居民消[費费][價价]格|新屋開工|新屋开工|"
    r"(?:政府|聯邦|联邦|公共)[債债][務务]",
    re.I,
)
_POLICY = re.compile(
    r"\b(?:quantitative (?:tightening|easing)|asset purchase program|reserve requirement ratio|"
    r"policy corridor|effective fed funds|bank rate decision|deposit facility rate|"
    r"monetary tightening|monetary easing|FedWatch|"
    r"(?:rate|policy|monetary)\s+(?:pricing|tightening|easing)|"
    r"(?:December|January|February|March|April|June|July|August|September|October|November)\s+"
    r"(?:tightening|easing)|"
    r"(?:rate|policy) (?:path|cycle|hold|pause)|(?:insurance|quarter[- ]point) cuts?|"
    r"(?:quarter|half)[- ]point (?:hikes?|moves?|tightening)|"
    r"(?:Waller|Powell|Lagarde|Ueda|Miran|central bankers?)\b.{0,75}"
    r"\b(?:interest rates|basis points|bps?|inflation|labor market|hikes?|cuts?|tightening|easing))\b|"
    r"量化(?:寬鬆|宽松|緊縮|紧缩)|政策利率|聯邦基金利率|联邦基金利率|"
    r"存款準備金率|存款准备金率|點陣圖|点阵图|政策(?:緊縮|紧缩|轉向|转向)",
    re.I,
)
_DATA_ACTION = re.compile(
    r"\b(?:rose|grew|fell|declined|increased|decreased|contracted|expanded|hit|was|were|came in|"
    r"printed|reported|revised|forecast|projected|forecasting|expects?|estimated?|pricing|"
    r"estimates?|projects?|beat|missed|slowed?|accelerated|held|cites|current|updated)\b|"
    r"同比|按年|環比|环比|按月|增長|增长|升|降|跌|走弱|強於|高於|低於|高于|低于|減少|减少|"
    r"達到|达到|預期|预期|預測|预测|公佈|公布|修訂|修订|回落",
    re.I,
)
_INDEX = re.compile(
    r"\b(?:S\s*&\s*P\s*500|(?-i:SPX(?:W|AD)?)|NASDAQ(?:[- ](?:100|Composite))?|"
    r"Dow(?: Jones)?(?: Industrial Average)?|DJI|Russell\s*2000|RUT|STOXX\s*600|"
    r"FTSE(?:\s*100)?|DAX|Nikkei(?:\s*(?:225|Average))?|KOSPI|KOSDAQ|"
    r"Hang Seng(?: TECH)?(?: Index)?|HSI|TOPIX|ASX\s*200|CSI\s*300|"
    r"Shanghai Composite|Shenzhen Component|TAIEX|SOX index|VIX|"
    r"(?-i:SPY|QQQ|IWM|VOO|RSP)|advance[- /]decline(?: (?:ratio|spread|line))?)\b|"
    r"標普(?:500)?|标普(?:500)?|納指|纳指|納斯達克|纳斯达克|道指|恒生(?:科技)?指[數数]|"
    r"恆生(?:科技)?指[數数]|恒指|恆指|日經(?:225)?|日经(?:225)?|羅素2000|罗素2000|"
    r"滬深300|沪深300|上證(?:綜指|指数)?|上证(?:综指|指数)?|深證(?:成指|指数)?|深证(?:成指|指数)?|"
    r"[漲涨]跌家[數数]|成分股(?:新高|新低|上[漲涨]|下跌)",
    re.I,
)
_INDEX_STATS = re.compile(
    rf"(?:{_PERCENT}).{{0,38}}\b(?:members|constituents|above|below|fewer|"
    r"seven sessions|four-week lows|one-month low|gainers|decliners)\b|"
    rf"\b(?:advance[- /]decline|new highs|new lows|index weight|share of constituents|"
    rf"year[- ]end forecast|forward P/E)\b.{{0,38}}(?:{_PERCENT}|[−-]\d{{2,}}|\d+\.\d+)|"
    r"成分股.{0,16}(?:新低|新高|熊市|牛市|均線|均线)",
    re.I,
)
_INDEX_VALUATION = re.compile(r"\b(?:P\s*/\s*E|EV\s*/\s*(?:EBITDA|sales|revenue)|EPS multiple)"
                              r"\s*(?:=|of|at|[:])?\s*\d|市盈率\s*\d", re.I)
_FX = re.compile(
    r"\b(?:USD\s*/?\s*(?:JPY|CNH|CNY|KRW|CAD|CHF)|EUR\s*/?\s*(?:USD|GBP|JPY)|"
    r"GBP\s*/?\s*USD|AUD\s*/?\s*USD|NZD\s*/?\s*USD|DXY|UUP|"
    r"(?:trade[- ]weighted|US|U\.S\.) dollar index|foreign exchange rate|FX exchange rate|"
    r"(?:dollar|yuan|euro|yen|sterling|won|renminbi) (?:versus|against) (?:the )?"
    r"(?:dollar|yuan|euro|yen|sterling|won|renminbi))\b|"
    r"美元(?:指[數数]|[兌兑][日人歐欧英韓韩])|人民[幣币](?:[匯汇]率|[兌兑]美元)|"
    r"港[幣币][兌兑]美元|美[匯汇]指[數数]|離岸人民幣|离岸人民币",
    re.I,
)
_CREDIT = re.compile(
    r"\b(?:Treasur(?:y|ies)\s+(?:curve|(?:\d+|two|five|ten|thirty)[- ](?:y(?:r)?|years?)|"
    r"(?:rates?|yields?)|auction tail)|(?:\d+|two|five|ten|thirty)[- ](?:y(?:r)?|years?)\s+"
    r"(?:Treasur(?:y|ies)|bunds?|gilts?|JGBs?|yields?))\b|"
    r"\b(?:(?:10Y|2Y|30Y|5Y)\s+(?:real\s+)?yields?|"
    r"(?:US|U\.S\.)\s+(?:\d+|two|five|ten|thirty)[- ]years?\s+yield|"
    r"(?:contractual|bond|note) coupon|cents on the dollar|"
    r"(?:high[- ]yield|investment[- ]grade|sovereign|corporate)\s+(?:yields?|bonds? spreads?|OAS)|"
    r"(?:yield|curve) (?:steepened|flattened|inverted)|"
    r"2s10s|5s30s|option[- ]adjusted spreads?|breakeven inflation rate)\b|"
    r"(?:(?:美|日本|德|英|中)[國国]?)?[債债](?:息|收益率|殖利率)|"
    r"(?:國債|国债|公債|公债|美債|美债|收益率曲[線线])",
    re.I,
)
_COMMODITY = re.compile(
    r"\b(?:spot (?:gold|silver|copper|crude|uranium)|"
    r"(?:gold|silver|copper|crude|oil|uranium|lithium|diesel)\b"
    r"\s+(?:(?:has|was|had|is|were|roughly|nearly|about)\s+){0,3}"
    r"(?:prices?|futures?|bullion|inventory|inventories|production|shipments?|supply|demand|"
    r"down|up|above|below|fell|rose|dropped|held|gained|reached|settled|target|"
    rf"(?:near|around|at)\s*\$?\s*\d+(?:[,.]\d+)*|{_CURRENCY_AMOUNT}\d*(?:[,.]\d+)*|{_PERCENT})|"
    r"barrels? (?:a|per) day|(?:troy\s+)?(?:oz|ounces?) of (?:gold|silver)|"
    r"tonnes of (?:gold|silver|copper|uranium)|gold[- /]to[- /]silver ratio|"
    r"XAUXAG|XAUUSD|XAGUSD)\b|"
    r"(?:黃金|黄金|白銀|白银|鈾|铀|布倫特|布伦特|原油|銅價|铜价)"
    r".{0,16}(?:美元|噸|吨|盎司|期[貨货]|價格|价格|庫存|库存|上漲|上涨|下跌|震盪|震荡|%)",
    re.I,
)
_PORTFOLIO = re.compile(
    r"\b(?:account (?:weights?|value|balance|equity|exposure|P&L)|"
    r"position (?:weights?|sizing|size|entry|exit|cost basis|trim)|"
    r"(?:portfolio|account|strategy|basket|fund|long book|short book)\s+"
    r"(?:weights?|performance|gain|loss|P&L|exposure|NAV|allocation|return)|"
    r"(?:reported|self[- ]reported|net|gross|long|short)\s+"
    r"(?:equity\s+|sector\s+|fund\s+|portfolio\s+)?(?:exposure|weights)|"
    r"(?:hedge fund|long-only)\s+(?:book|flow|outflows?|inflows?|net buying|net selling)|"
    r"realized (?:profits?|P&L|returns?|losses?)|unrealized (?:profits?|P&L|returns?|losses?)|"
    r"top (?:long|short) positions?|"
    r"(?:hedge funds?|long[- ]only)\s+(?:net\s+)?(?:short|long|underweight|overweight)|"
    r"(?:put|call) (?:contract|spread|strike|collar)s?|strike prices?)\b|"
    r"基金(?:淨|净)(?:買入|买入|沽出|卖出|流入|流出)|組合(?:比重|淨值|损益|損益)|"
    r"已實現盈虧|已实现盈亏|未實現盈虧|未实现盈亏|"
    r"(?:買入|买入|沽出|卖出|增持|減持|减持).{0,12}(?:\d+股|[倉仓]位|止損|止损)",
    re.I,
)
_PRICE_ROW = re.compile(
    rf"(?<![\w/])(?P<cashtag>\$)?(?P<symbol>(?-i:[A-Z]{{1,6}}(?:[.-][A-Z])?))"
    rf"\s*(?:[:=]\s*)?(?:{_CURRENCY_AMOUNT}\d*(?:\.\d+)?\s*[/,(]?\s*)?"
    r"[+−–-]\s*\d+(?:\.\d+)?\s*%",
    re.I,
)
_PRICE_ONLY = re.compile(
    r"\b(?:share[- ]price|equity[- ]price|quoted price|price action|last traded|"
    r"52[- ]week (?:high|low)|at a fresh (?:\d+[- ]month|record) (?:high|low)|"
    r"(?:bitcoin|BTC|ETH|Ethereum)\b.{0,16}(?:under|over|above|below|trades?|"
    r"near|down|up|surged|gained|fell|hit|reached|support|retest)|"
    r"(?:above|below) (?:their|its|the) \d+[- ]day average)\b|"
    r"創(?:月[內内]|歷史|历史|年[內内])新(?:高|低)|回測(?:支撐|支撑)|均線之(?:上|下)|"
    r"均线之(?:上|下)|突破(?:歷史|历史|年[內内])(?:高位|高點|高点)",
    re.I,
)
_QUALIFIER_ONLY = re.compile(
    r"^(?:\W*(?:neither|without|no)\b|"
    r"\W*(?:the )?(?:capture|message|document|post|excerpt|record|body|attachment|"
    r"screenshot|chart|figure|table|report)\s+(?:names?|gives?|includes?|lists?|states?|"
    r"shows?|notes?|supplies?|mentions?)\s+no\b|"
    r"\W*(?:the )?(?:chart|figure|image|screenshot|clip|excerpt|source)\s+"
    r"(?:is|was)\s+(?:a\s+)?(?:historical|illustrative|undated|unreadable|incomplete|"
    r"unclear|unlabel(?:l)?ed)|"
    r"\W*(?:本|此)?(?:附件|圖片|图表|圖表|原文|原帖|數據|数据)(?:並|并)?(?:未|沒有|没有|不能))",
    re.I,
)
_QUALIFIER_MORE = re.compile(
    r"\b(?:but|while|yet|although)\s+\b|但|不過|不过|然而",
    re.I,
)
_TRAILING_QUALIFIER = re.compile(r"(?<=[.!?])\s+(?=(?:no|neither|without)\s)", re.I)
_RESTRICTION = re.compile(
    r"\b(?:restriction|ban|licen[cs]e|sanction|prohibition) (?:on|against|to|of)\s+"
    r"(?:[\w.]+\s+){0,3}(?:imports?|exports?|shipments?)\b|"
    r"(?:進口|进口|出口)(?:限制|禁令|許可|许可)|限制(?:進口|进口|出口)",
    re.I,
)
_INDEX_MEMBERSHIP = re.compile(
    r"\b(?:index (?:inclusion|addition|removal|deletion|membership|eligibility)|"
    r"(?:inclusion|eligibility|addition|removal) (?:in|to|from|for)\b|"
    r"(?:S\s*&\s*P\s*500|NASDAQ[- ]100|KOSPI)\s+(?:inclusion|addition|removal|deletion))\b|"
    r"(?:獲納入|获纳入|剔出|納入|纳入)(?:標普|标普|納斯達克|纳斯达克|指數|指数)",
    re.I,
)
_NON_PRICE_SYMBOLS = frozenset({
    "AI", "ARR", "ASP", "CAGR", "COGS", "CPU", "CPI", "DPU", "EBIT", "EBITDA", "EPS",
    "FCF", "GDP", "GM", "GMV", "GP", "GPU", "HBM", "KPI", "MoM", "NIM", "NPU", "NRR",
    "OPEX", "PCE", "PMI", "PPI", "ROA", "ROE", "ROIC", "RPO", "TAM", "WACC", "YOY",
})
_OPERATING_SERIES = re.compile(
    r"\b(?:EBITDA|EPS|revenue|gross margin|non[- ]GAAP|operating profit|QoQ|YoY|"
    r"MWh|MW|throughput)\b|[營营]收|毛利率|[淨净]利[潤润]",
    re.I,
)
_CONCRETE_PRICE = re.compile(
    rf"{_CURRENCY_AMOUNT}|\b\d{{1,3}}(?:,\d{{3}})+|"
    r"\b\d+(?:\.\d+)?\s*[-–]\s*\d+(?:\.\d+)?\b|"
    r"\b\d+(?:\.\d+)?\s*[kK]\b",
    re.I,
)


def market_topic(body, claim_key, kind):
    """Retain a market topic only where the observation text supplies evidence."""
    if not isinstance(body, str) or not body.strip():
        return None
    # Deliberately ignore a claim key as sole evidence. A key may name the parent
    # topic while the component only describes a missing date or unsupported figure.
    if (COVERAGE_CONTEXT.search(body) or _QUALIFIER_ONLY.search(body)) and not _QUALIFIER_MORE.search(body):
        return None
    body = _TRAILING_QUALIFIER.split(body, maxsplit=1)[0]

    figure = _FIGURE.search(body)
    move = _MOVE.search(body)
    macro = _MACRO_SERIES.search(body) or _POLICY.search(body)
    if macro and not _RESTRICTION.search(body) and (figure or _DATA_ACTION.search(body)):
        return "macro", "economic series, sovereign aggregate, or policy path stated in the component"

    if _PORTFOLIO.search(body) and (figure or _DATA_ACTION.search(body) or move):
        return "portfolio", "account, position, or owned exposure stated in the component"
    if _INDEX.search(body) and _INDEX_VALUATION.search(body):
        return "valuation", "index-level valuation multiple stated in the component"

    index = _INDEX.search(body) and not _INDEX_MEMBERSHIP.search(body) and (move or _INDEX_STATS.search(body) or figure)
    fx = _FX.search(body) and (move or figure)
    credit = _CREDIT.search(body) and (move or figure)
    commodity = _COMMODITY.search(body) and (move or figure or _CONCRETE_PRICE.search(body))
    if sum(bool(item) for item in (index, fx, credit, commodity)) > 1:
        return "market", "market readings stated for multiple asset classes"
    if credit:
        return "credit_market", "bond, yield, coupon, or credit-market reading stated in the component"
    if commodity:
        return "commodity", "commodity price, movement, inventory, or physical quantity stated in the component"
    quotes = [match for match in _PRICE_ROW.finditer(body)
              if match["cashtag"] or match["symbol"] not in _NON_PRICE_SYMBOLS and len(match["symbol"]) >= 2]
    quote = bool(quotes) and (not _OPERATING_SERIES.search(body) or any(match["cashtag"] for match in quotes))
    if index or fx or (_PRICE_ONLY.search(body) and (move or figure)) or quote:
        return "market", "quoted equity, index, foreign-exchange, or traded-asset price or movement"
    return None
