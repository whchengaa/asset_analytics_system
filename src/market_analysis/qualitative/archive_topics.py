"""Classify cited archive observations without rewriting their source wording."""

from collections import namedtuple
import re

from .findings import CALENDAR, CAPITAL_ACTION, TOPICS


TopicRule = namedtuple("TopicRule", ("topic", "reason", "pattern"))


def _rule(topic, reason, pattern):
    return TopicRule(topic, reason, re.compile(pattern, re.I))


LEGACY_TOPIC = {
    "financing": "company_research",
    "valuation": "market",
    "product_technology": "company_research",
    "capacity_supply": "company_research",
    "commercial": "company_research",
    "filing": "corporate_event",
    "portfolio": "market",
    "credit_market": "market",
    "labor": "other_catalyst",
    "industry": "company_research",
    "macro": "market",
    "commodity": "market",
}

EARNINGS_SCHEDULE = re.compile(
    r"\b(?:earnings (?:announcement|release|report|call)|(?:results|earnings)[- ]reporting)"
    r"(?:\s+(?:is|are|was|will be))?\s+(?:scheduled|set|due|expected|on|after|before|tomorrow|next)\b|"
    r"\b(?:will|expects? to|is set to|scheduled to)\s+(?:announce|release|report|publish)\s+"
    r"(?:[\w-]+\s+){0,4}(?:earnings|(?:financial|quarterly) results)\b|"
    r"\b(?:reports?|posts?|releases?)\s+(?:[\w-]+\s+){0,2}(?:earnings|results)\s+"
    r"(?:after|before)\s+(?:the )?(?:close|open)\b|"
    r"(?:即將|將於|預計|安排).{0,20}(?:公佈|公布|發布|發佈|披露).{0,9}(?:業績|財報)|"
    r"(?:公佈|公布|披露)(?:業績|財報).{0,13}(?:日程|日曆|日期)|業績日曆|財報日曆|"
    r"(?:本(?:週|周)|下(?:週|周)|明天|餘下時間).{0,30}(?:公布|公佈|發布|發佈)(?:業績|財報)",
    re.I,
)
EARNINGS_RESULTS = re.compile(
    r"\b(?:earnings|financial results|revenue|sales|EPS|EBITDA|EBIT|free cash flow|FCF|ARR|"
    r"gross margin|operating margin|operating income|net income|net (?:profit|loss))"
    r"(?:\s*\([^)]+\))?\s+(?:(?:guidance|forecast)\s+)?"
    r"(?:(?:was|were|fell|grew|rose|surged|declined|increased|decreased|missed|beat|totaled|came in|of|"
    r"at|guidance|forecast|outlook|exceeded|doubled|tripled|quadrupled)\b|[$€£]?\d)|"
    r"\b(?:Q[1-4]|FY(?:\s*\d{2,4})?|full[- ]year|quarterly|year[- ]on[- ]year|YoY)\b"
    r".{0,35}\b(?:earnings|results|revenue|sales|EPS|profit|income|EBITDA|FCF|ARR|margin|guidance|loss)\b|"
    r"\b(?:earnings|profit|revenue|sales|EPS|EBITDA|gross margin|FCF)\s+(?:beat|miss|guide|guidance)|"
    r"\b(?:EPS|EBITDA|RPO|FCF/sales)\b\s*(?:[:=]|[+−-]?[$€£]?\s*\d)|"
    r"\b(?:earnings|quarterly results)\s+(?:beat|miss|results|exceeded|disappointed|were)\b|"
    r"\b(?:reported|posted|booked|generated)\s+(?:[\w-]+\s+){0,3}"
    r"(?:revenue|earnings|EPS|results|sales|operating income|net (?:income|profit|loss))\b|"
    r"\b(?:raises?|raised|cuts?|reduced|reiterated|reaffirmed|updates?|updated|maintains?|maintained)"
    r"\s+(?:[\w-]+\s+){0,6}(?:earnings|revenue|sales|EPS|margin|profit)\s+(?:guidance|outlook|forecast)\b|"
    r"\b(?:operating loss|ad impressions|payments volume|paid subscribers?)\s*[:=]?"
    r"\s*(?:(?:[+−-]?[$€£]?\s*\d)|(?:grew|increased|decreased|fell|climbed)\b)|"
    r"財報(?:顯示|勝預期|遜預期)|業績(?:好壞參半|超(?:出|過)?預期|遜(?:於|預期)|勝預期)|"
    r"(?:每股(?:盈利|收益|虧損)|調整後?\s*EPS|EBITDA|毛利率|淨利潤|淨利|純利|營業利潤|營運利潤)|"
    r"(?:營收|營業收入|營業額|收入|銷售).{0,10}(?:指引|同比|按年|年增|年減|勝預期|遜預期)|"
    r"(?:第[一二三四1-4]季|全年|本季|上季|半年|Q[1-4]|FY\d{2,4}).{0,22}(?:EPS|業績|盈利|營收|收入|銷售|毛利|虧損)",
    re.I,
)
GUIDANCE = re.compile(
    r"\b(?:company|issuer|management|said|projects?|targets?|guided|guidance|earnings release|"
    r"raised|cut|withdrew|reaffirmed)\b.{0,35}\b(?:guidance|EPS|earnings outlook|revenue outlook)\b|"
    r"(?:公司|管理層|發行人|上調|下調|重申|撤回).{0,16}(?:盈利指引|收入指引|業績指引|營收指引)",
    re.I,
)
COUNTERFACTUAL_MODEL = re.compile(
    r"\b(?:author(?:’s|'s)?|analyst(?:’s|'s)?|broker|base case|bull case|bear case|model)"
    r".{0,34}\b(?:models?|scenario|forecasts?|assumes?|conditional|assumption)\b|"
    r"\b(?:sensitivity|scenario analysis|modeled|modelled|my forecast)\b|"
    r"\bmodels?\s+(?:(?:a|an|the)\s+)?(?:valuation|price|range|bull case|bear case)\b|"
    r"作者.{0,8}(?:預計|假設|模型)|"
    r"(?:估值|看好|看淡|基準)(?:情境|情景)|估值情境|敏感度分析",
    re.I,
)

DECISION_RULES = (
    _rule("regulatory", "regulatory, court or government action",
          r"\b(?:court|judge|ruling|injunction|appeal hearing|lawsuit|antitrust|CFIUS|FTC|FCC|FDA|EMA|CHMP|"
          r"PDUFA|(?:SEC|DOJ) (?:investigat\w*|approv\w*|reject\w*|denied)|"
          r"regulatory (?:approval|clearance|filing|change|decision)|"
          r"export (?:restrictions?|controls?|licen[cs]e|ban)|licen[cs]e (?:award|approval|denial|renewal)|"
          r"price controls?|tariff exemption|stock exchange (?:hearing|approval|suspension)|"
          r"preliminary determination|entity list|sanctions?|(?:competition|customs) authority)\b|"
          r"監管|監理|法院|法庭|裁決|反壟斷|反垄断|出口管制|出口許可|上市許可|禁令|上訴|"
          r"關稅豁免|司法部調查|獲批|獲准|獲發牌照|許可證|審批"),
    _rule("corporate_event", "corporate transaction, governance decision or listing event",
          r"\b(?:merger|takeover|acquisition|acquires?|acquired|to buy (?:the company|its rival)|"
          r"cash[- ]and[- ]stock deal|all[- ]stock (?:deal|transaction|offer)|deal talks|spin[- ]?off|"
          r"divest(?:iture|s|ed)|joint venture|going private|buyout|reverse (?:stock )?split|stock split|"
          r"appoint(?:s|ed|ment)|(?:CEO|CFO)\s+(?:resigns?|resigned|steps? down|departure)|"
          r"shareholder (?:vote|meeting)|proxy contest|board (?:seat|nomination)|investor day|"
          r"index (?:inclusion|deletion|rebalanc(?:e|ing))|(?:joins?|added to|removed from) (?:the )?S&P|"
          r"(?:filed|files|plans|applies) for (?:an? )?IPO|goes public|initial public offering|"
          r"follow[- ]on offering terms|stock lockup|lockup (?:expires?|expiration))\b|"
          r"收[購购]|併[購购]|[合併并]{2}|要約收購|私有化|分拆|更換.{0,5}(?:董事|行政總裁)|"
          r"任命|委任|董事會改組|股東會|股東表決|(?:調入|調出|剔出|納入|移出)"
          r"(?:標普|富時|納斯達克|指數)|股份(?:合併|拆細)|首次公開(?:發售|招股)|"
          r"(?:申請|籌備)上市|股票解禁"),
    _rule("labor", "labor action or workforce change",
          r"\b(?:union|strike authorization|layoffs?|job cuts?|workforce reduction|collective bargaining|"
          r"staff reductions?|worker strike|labor dispute|headcount reductions?)\b|工會|罷工|裁員|遣散|減員|勞資"),
    _rule("financing", "funding, capital structure or security issuance",
          r"\b(?:raises?|raised|seeking|secured|closes?|closed)\s+(?:[\w$€£,.\d-]+\s+){0,7}"
          r"(?:financing|funding|private placement|debt|bonds?|notes|credit facility|credit line|capital|"
          r"round|share offering)\b|"
          r"\b(?:fundrais(?:es?|ing)|bond issuance|corporate bond offering|share issuance|cash raise|"
          r"refinanc(?:es?|ed|ing)|capital raise|private placement|equity offering|funding round|"
          r"at-the-market offering|ATM offering|convertible notes?|revolving credit|equity rais\w+|"
          r"senior notes?|structured financing|project financing|credit (?:facility|line))\b|"
          r"融資|募資|集資|配售|可轉(?:換)?(?:股)?債|信貸額度|循環信貸|(?:發行|增發|發售|擬售).{0,14}"
          r"(?:普通股|優先股|股份|票據|債券)|再融資"),
    _rule("filing", "filing, disclosure or reporting requirement outside an earnings calendar",
          r"\b(?:10[- ]K|10[- ]Q|8[- ]K|6[- ]K|13[- ]?[DFG]|S[- ]1|F[- ]1|Form 4|"
          r"proxy (?:statement|filing)|beneficial ownership filing|prospectus|regulatory disclosure|"
          r"document filed with|filings? (?:with the SEC|deadline))\b|"
          r"招股(?:書|文件)|披露(?:文件|持股)|備案文件|監管文件|向.{0,10}(?:提交|呈交)"),
)

MARKET_RULES = (
    _rule("valuation", "valuation benchmark, price target or valuation scenario",
          r"\b(?:valuation|valued at|enterprise value|fair price|fair value|target price|price target|"
          r"target (?:to|from) \$|price[- ]to[- ](?:earnings|sales|book)|book value|discounted cash flow|"
          r"DCF|NAV|EV\s*/\s*(?:sales|EBITDA|revenue)|(?:forward|trailing)\s+(?:P/E|earnings multiple)|"
          r"earnings multiple|valuation multiple|(?:bull|bear|base)[- ]case (?:value|price)|"
          r"multiple compression|reverse DCF|sum[- ]of[- ]the[- ]parts|ROIC hurdle|"
          r"(?:earnings|revenue|cash flow) multiples?|[\d/]+x (?:marks?|multiples?|EBITDA|FCF|revenue))\b|"
          r"估值|合理價|公平價|目標價|市盈率|市銷率|市賬率|市帳率|市淨率|企業價值|內在價值|"
          r"現金流貼現|股價(?:目標|上望)",
          ),
    _rule("credit_market", "credit, interest-rate or counterparty-risk market measure",
          r"\b(?:CDS|credit default swaps?|credit spreads?|yield spreads?|bond spreads?|"
          r"counterparty risk|default probability|bond yield|bond price|debt ratings?|"
          r"credit ratings?|ratings? (?:watch|downgrade)|Treasury yield|duration exposure)\b|"
          r"信貸利差|信用利差|信用違約掉期|債券利差|債券收益率|信用評級|信貸評級|違約概率|違約風險"),
    _rule("macro", "economic release, government policy or macroeconomic expectation",
          r"\b(?:GDP|CPI|PCE|PPI|PMI|JOLTS|FOMC|NFP|nonfarm payrolls?|"
          r"inflation|disinflation|recession|unemployment|jobs report|jobless claims|consumer confidence|"
          r"central bank|(?:federal funds|policy|fed funds) rate|monetary policy|fiscal policy|"
          r"rate (?:cuts?|hikes?|decision)|Treasury auctions?|budget deficit|yield curve control|"
          r"tax rates?|tariffs?|bank reserves?|market liquidity|balance of payments|"
          r"fiscal stimulus|retail sales (?:release|data)|(?:economic|industrial) output)\b|"
          r"失業率|通脹|通膨|消費物價|就業報告|央行|聯儲局|美聯儲|利率決議|加息|減息|"
          r"降息|升息|貨幣政策|財政政策|國內生產總值|非農|關稅|財政赤字|國債拍賣|"
          r"工業企業利潤|消費者信心|經濟衰退|零售銷售數據"),
    _rule("commodity", "commodity price, inventory, refining spread or supply balance",
          r"\b(?:Brent|WTI|COMEX|OPEC|diesel|unleaded|refining spreads?|crack spreads?|"
          r"(?:oil|crude|gold|silver|copper|uranium|lithium|gas|commodity)"
          r"\s+(?:futures?|prices?|inventory|inventories|production|suppl(?:y|ies)|demand|shortage)|"
          r"mineral supply|barrels? per day)\b|原油|油價|油期|金價|銀價|銅價|天然氣價格|"
          r"金屬庫存|石油供應|大宗商品"),
    _rule("portfolio", "position, allocation or portfolio performance",
          r"\b(?:portfolio|position sizing|allocation|opened (?:an? )?(?:equity|long|short) position|"
          r"added to (?:his|her|their|my) position|took (?:an? )?(?:new )?position|"
          r"size of the position|holdings|invested capital|realized gains?|watchlist|"
          r"author[- ]reported (?:allocation|weights?)|basket (?:weights?|returns?))\b|"
          r"投資組合|投資配置|建倉|開倉|加倉|平倉|減倉|重倉|持倉|持股比重|持股比例|倉位|"
          r"觀察組合|出入場|止賺|止蝕"),
    _rule("market", "price, market move, trading or technical indicator",
          r"\b(?:share price|stock price|(?:price|stock|shares?) (?:rally|fell|jumped|advanced|"
          r"declined|rose|traded|closed|printed)|share performance|share[- ]price (?:movers?|move)|"
          r"trading|pre[- ]?market|after[- ]hours|stock|short interest|short squeeze|volatility|VIX|"
          r"call options?|put options?|futures?|drawdown|total returns?|momentum|seasonality|RSI|YTD|"
          r"bullish|bearish|market sentiment|market indices|index levels|stocks? (?:rallies|rallied)|"
          r"market cap(?:italization)?|relative strength|moving averages?|market breadth|"
          r"breakout|resistance|EMA\d+|SMA\d+|Bollinger|ETF|basis points|[A-Z]{2,6} options)\b|"
          r"\b(?-i:[A-Z]{2,6})\s+(?:rose|declined|fell|closed)\s+(?:by\s+)?[>$€£−-]*\s*\d|"
          r"股價|盤前|盤後|收市|收盤|開盤|期權|認購期權|期貨|成交額|換手率|牛熊證|"
          r"波幅|波動率|移動平均|均線|技術走勢|阻力位|支撐位|回報率|市值"),
)

COMPANY_RULES = (
    _rule("commercial", "order, supply agreement, customer or distribution relationship",
          r"\b(?:orders?|purchase orders?|contract awards?|contract cancellations?|binding contracts?|"
          r"contracts?|backlog|bookings|customer wins?|customer commitments?|pre[- ]?orders?|of[f]?take|"
          r"dealership|customer concentrations?|sales pipeline|supply agreements?|commercial agreements?|"
          r"strategic partnerships?|partnerships?|commercial deployments?|distribution agreement|"
          r"customer acquisition|license agreements?|licensing revenue|retail shelf space|customers?)\b|"
          r"訂單|订单|合約|合同|客戶(?:合作|承諾|集中度|群)|商業協議|供應協議|採購協議|"
          r"分銷協議|配銷|渠道合作|戰略合作|戰略夥伴|戰略伙伴|合作協議"),
    _rule("capacity_supply", "capex, production capacity, sourcing or physical supply",
          r"\b(?:capex|capital expendit(?:ure|ures)|production|capacity|supply chain|shortages?|"
          r"output (?:increased|decreased|expansion|target)|manufactur(?:ing|er|ers)|"
          r"construction|factory|foundry|fab(?:s|[- ]?\d+)?|facility expansions?|computing infrastructure|"
          r"ramp(?:s|ed|ing)?|utilization|lead times?|inventory|"
          r"shipment(?:s| volumes?)|logistics|inventory days|deployment capacity|warehous(?:e|ing))\b|"
          r"資本(?:開支|支出)|廠房|晶圓廠|產能|生產|出貨|供應鏈|供應量|供應短缺|稼動率|"
          r"庫存|交期|擴產|新工廠|設施建設|物流|供貨"),
    _rule("product_technology", "product launch, engineering milestone or technology benchmark",
          r"\b(?:product|prototype|roadmap|launch(?:es|ed)?|architecture|benchmark|release date|"
          r"throughput|latency|wafer|tape[- ]?out|qualification|speed grade|generation|"
          r"firmware|engine test|productivity test|model release|model weights?|compute efficiency|"
          r"token cost|AI (?:models?|inference|training)|performance (?:metric|comparison|test|target)|"
          r"CPO|optical engines?|photonics|EML|inference|pretraining|transceivers?|in orbit|clinical trial|"
          r"API tokens?|active users|process capabilities|film deposition|selective etch|metrology)\b|"
          r"新產品|產品發布|產品推出|工程樣品|產品路線圖|技術規格|製程|架構|流片|技術測試|"
          r"模型(?:發布|發佈|訓練|推理)|推理|算力|光模組|矽光|臨床試驗|產品測試"),
    _rule("industry", "industry structure, sector demand or competition",
          r"\b(?:supply[- ]demand|demand|competition|market share|addressable market|competitive position|"
          r"ecosystem|industry (?:growth|trend|forecast)|competitive advantage|moat|customer mix|"
          r"adoption rates?|penetration rate|replacement cycle|pricing power|industry|sector)\b|"
          r"產業|競爭|需求|市佔|市場份額|市場滲透|護城河|市場規模|議價能力|定價能力|行業"),
    _rule("company_research", "company economics or strategy",
          r"\b(?:company strategy|strategy|business model|unit economics|capital efficiency|"
          r"management commentary|cost structure|profitability|cash burn|cash runway|TAM|"
          r"incremental margins?|asset base|business segment|pricing model|run[- ]rate|"
          r"royalt(?:y|ies)|variable costs?|annualized revenue|free cash flow assumptions)\b|"
          r"商業模式|經營策略|公司策略|成本結構|盈利能力|現金消耗|現金流假設|管理層評論|"
          r"業務分部|年化收入|版稅|權利金|經常性收入"),
    _rule("other_catalyst", "specified prospective event or milestone",
          r"\b(?:catalyst|milestone|deadline|event risk|launch event|conference (?:appearance|presentation)|"
          r"announcement date|public unveiling|investor conference|scheduled statement|planned address|"
          r"scheduled vote|enter(?:s|ed|ing) (?:an? )?new market|entry into (?:an? )?new market)\b|"
          r"催化劑|催化事件|里程碑|截止日期|發佈會|記者會|大會開幕|重要公告|進入新市場"),
)

EXPLICIT_CAPITAL_ACTION = re.compile(
    r"\b(?:dividend|distribution|repurchase|buyback)\s+(?:of\s+)?[$€£]?\s*\d|"
    r"[$€£]\s*\d+(?:[.,]\d+)?(?:[BMK]|bn|mm)?\s*(?:quarterly |annual |cash |"
    r"ordinary |stock |share )?(?:dividend|distribution|buyback|repurchase)\b|"
    r"\b(?:dividend|distribution|repurchase|buyback)\s+(?:approved|announced|authorized|increased|"
    r"cut|initiated|reinstated|payable|per share|yield|authorization)\b|"
    r"\bannounce[ds]?\b|\b(?:shelv\w+|pause\w+|omit\w+|set\w*|reaffirm\w+|"
    r"cancel\w+|maintain\w+|suspend\w+|reduc\w+)\b|"
    r"每股.{0,10}(?:股息|派息|季息)|股息.{0,11}(?:指引|比率|每股|收益率)|"
    r"(?:建議|維持|維持原有|暫停|恢復|削減|調升|削息|削減|取消).{0,9}(?:派息|股息|回購|回购)",
    re.I,
)
_SENTENCE = re.compile(r"[;；。！？\n]|[.!?](?=\s+(?:[A-Z$“‘\"(]|[^\x00-\x7F]))|[!?](?=\s)")
_ABBREVIATION = re.compile(
    r"(?:\b(?:Inc|Corp|Co|Ltd|PLC|Mr|Mrs|Ms|Dr|St|vs|etc|No|approx|est|"
    r"Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)|\b(?:[A-Za-z]\.)+[A-Za-z])\.$",
    re.I,
)
_CONJUNCTION = re.compile(
    r"[,，]?\s+\b(?:and|also|but|while|separately|alongside)\b\s+|"
    r"[,，]\s*(?=(?:announc|declar|approv|authori[sz]|rais|receiv|secur|fil|appoint|launch|"
    r"sign|clos|complet|reiterat|acquir|得|獲|宣佈|宣布|授權|批准|調升|派發)|$)|"
    r"[，,、]?\s*(?:同時|另外|另稱|另有|並且|並|以及|而)\s*(?="
    r"(?:宣布|宣佈|授權|批准|獲(?:批|准|發)|上調|下調|增加|調高|減少|降低|縮減|"
    r"派發|發放|維持|恢復|暫停|取消|簽署|簽訂|推出|上市|收購|出售|籌備|裁員|報告|公司|管理層))",
    re.I,
)
_ACTION = re.compile(
    r"^(?:(?:and|also|but|while|separately|alongside)\s+)*"
    r"(?:(?:its?|they|the issuer|the company|management|the board|it also|also|independently)\s+)*"
    r"(?:(?:a|an|the|new|additional|cash|share|stock|ordinary)\s+|[$€£]?[\d.]+(?:[BMK]|bn|mm)?\s+)*"
    r"(?:announce\w*|declar\w*|approv\w*|authori[sz]\w*|rais\w*|increas\w*|"
    r"receiv\w*|won|secur\w*|fil\w*|appoint\w*|launch\w*|sign\w*|"
    r"clos\w*|complet\w*|establish\w*|cut\w*|lower\w*|introduc\w*|renew\w*|"
    r"suspend\w*|initiat\w*|reinstat\w*|reduc\w*|report\w*|reiterat\w*|"
    r"acquir\w*|licen[cs]\w*|open\w*|dividend\b|(?:buy[- ]?back|repurchase)\b)|"
    r"^(?:(?:同時|另外|另稱|另有|並且|並|以及|而)|(?:公司|管理層|董事會))*"
    r"(?:宣布|宣佈|授權|批准|獲(?:批|准|發)|上調|下調|增加|調高|減少|降低|縮減|"
    r"派發|發放|維持|恢復|暫停|取消|簽署|簽訂|推出|上市|收購|出售|籌備|裁員|報告)",
    re.I,
)
_FINANCIAL_SUBJECT = re.compile(
    r"^(?:(?:and|but|also|while|separately)\s+)*(?:(?:its|reported|quarterly|full[- ]year)\s+)*"
    r"(?:revenue|earnings|sales|EPS|net income|gross margin|operating income)\b",
    re.I,
)
_SUPPLEMENT = re.compile(
    r"^(?:No\s+(?:(?:extrapolation|confirmation|comparison|disclosure|confirmation|issuer verification|"
    r"issuer validation|primary evidence|evidence|indication|assertion)\b|"
    r"[^.;]{0,95}\b(?:shown|provided|supplied|listed|stated|identified|visible|released|"
    r"available|documented|given|specified|included)|(?:separate |independent |underlying |"
    r"matched |precise |exact |verified |primary |comparable |complete )[^.]{0,85}(?:\.|$))|"
    r"(?:The (?:Reddit |X |local |available |archived |original )?"
    r"(?:post|excerpt|crop|screenshot|chart|source|capture|summary|register|archive|report|text)"
    r"\s+(?:does not|did not|lacks|contains no)|Not independently|Unverified|"
    r"These (?:are|figures are) conditional|Units (?:are|were) unclear|"
    r"The counterfactual is (?:his|her|their)|Timing (?:still under discussion|remains unclear)|"
    r"(?:Date|Timing|Context|Details|Units|Figures|The precise figures)\s+(?:is|are|was|were)\s+"
    r"(?:unclear|unavailable|not (?:supplied|given|visible|shown|stated|identified|clear)))|"
    r"未見|未附|未列|未有|未能確認|無法確認|僅屬|暫無|報告未|文中未|文章未|公告沒有)",
    re.I,
)


def continues_subject(part):
    """Identify an action clause that can continue an unambiguous issuer subject."""
    return _ACTION.match(part.lstrip(" ,，;；—–")) is not None


def _topic(text, kind):
    if CALENDAR.search(text) or EARNINGS_SCHEDULE.search(text):
        return "earnings_calendar", "explicit earnings report schedule"
    decision = next((r for r in DECISION_RULES if r.pattern.search(text)), None)
    market = next((r for r in MARKET_RULES if r.pattern.search(text)), None)
    company = next((r for r in COMPANY_RULES if r.pattern.search(text)), None)
    modeled = COUNTERFACTUAL_MODEL.search(text) is not None
    has_results = EARNINGS_RESULTS.search(text) is not None or GUIDANCE.search(text) is not None
    if has_results and not (modeled and market and market.topic == "valuation"):
        return "operating_results", "reported operating figures or formal earnings guidance"
    for topic in ("dividend", "buyback"):
        if TOPICS[topic].search(text) and (CAPITAL_ACTION.search(text) or EXPLICIT_CAPITAL_ACTION.search(text)):
            return topic, "independently stated capital return action"
    if decision:
        return decision.topic, decision.reason
    if market and market.topic in {"valuation", "macro", "credit_market", "commodity", "portfolio"}:
        return market.topic, market.reason
    if kind in {"market_price", "market_snapshot", "market_odds", "reported_market_metric"}:
        return "market", "structured market observation with price or trading context"
    if kind in {"management_guidance", "reported_operating_metric"} and not company:
        return "operating_results", "structured issuer guidance or operating metric"
    if company or market:
        chosen = company or market
        return chosen.topic, chosen.reason
    if kind in {"valuation", "market_implied_expectation", "author_position"}:
        return {
            "valuation": ("valuation", "source observation is identified as a valuation"),
            "market_implied_expectation": ("market", "source observation is identified as market-implied"),
            "author_position": ("portfolio", "source observation is identified as an author position"),
        }[kind]
    return "unclassified", "no specific topic supported by the claim text or kind"


def _sentence_spans(body):
    start = 0
    depth = 0
    scanned = 0
    for match in _SENTENCE.finditer(body):
        for char in body[scanned:match.start()]:
            if char in "([{（【":
                depth += 1
            elif char in ")]}）】":
                depth = max(0, depth - 1)
        scanned = match.end()
        if depth or (match[0] == "." and _ABBREVIATION.search(body[max(start, match.start() - 14):match.end()])):
            continue
        if body[start:match.end()].strip():
            yield start, match.end()
        start = match.end()
    if body[start:].strip():
        yield start, len(body)


def _independent_spans(body, start, end, kind):
    text = body[start:end]
    for match in _CONJUNCTION.finditer(text):
        cut = start + match.start()
        suffix = body[cut:end].lstrip(" ,，;；—–")
        if not (continues_subject(suffix) or _FINANCIAL_SUBJECT.match(suffix)):
            continue
        left = _topic(body[start:cut], kind)[0]
        right = _topic(suffix, kind)[0]
        if right != left and left != "unclassified" and right != "unclassified":
            yield start, cut
            yield from _independent_spans(body, cut, end, kind)
            return
    yield start, end


def classify_components(body, claim_kind=None):
    """Return exact source-text parts with a topic and the classification rationale."""
    if not isinstance(body, str) or not body.strip():
        return []
    components = []
    for start, end in _sentence_spans(body):
        for left, right in _independent_spans(body, start, end, claim_kind):
            part = body[left:right].strip()
            if components and _SUPPLEMENT.match(part):
                previous, _, topic, reason = components[-1]
                components[-1] = (previous, right, topic, reason)
                continue
            topic, reason = _topic(part, claim_kind)
            components.append((left, right, topic, reason))
    return [(body[start:end].strip(), topic, reason) for start, end, topic, reason in components]


COVERAGE_CONTEXT = re.compile(
    r"^(?:(?:however,?\s+)?(?:no|without)\s+(?:a\s+|an\s+|the\s+)?"
    r"(?:[\w-]+\s+){0,5}(?:evidence|source|citation|sample|timestamp|denominator|"
    r"documentation|schedule|confirmation|breakdown|definition|period|filing|contract|"
    r"data|figures?|numbers?|time frame|price|disclosure|measurement|assumption|detail)\b|"
    r"(?:the (?:capture|archive|excerpt|post|chart|source|image|summary)|the cited [\w ]{1,22})"
    r"\s+(?:does not|did not|doesn't|didn't|lacks?|omits?|is missing|is truncated|is incomplete)\b|"
    r"(?:neither\s+|(?:the\s+)?(?:currency|date range|currency basis|sample|denominator|timestamp)\b)"
    r".{0,110}\b(?:documented|given|shown|specified|stated|provided|visible|absent|evidenced|missing)\b|"
    r"(?:原文|原帖|附件|報告|截圖|圖表|摘要|摘錄)(?:未|並未|沒有|欠缺|未見)\s*(?:披露|列出|提供|交代|說明|提及)|"
    r"(?:未|沒有|並無)(?:附|提供|公佈|披露|列出|註明)(?:明確|具體|完整|獨立)?"
    r"(?:數字|數據|文件|來源|時間|日期|口徑|價格|詳情|合約|證據))",
    re.I,
)
SECONDARY_TOPIC_RULES = (
    _rule("valuation", "valuation scenarios or values stated in the observation",
          r"\b(?:(?:bear|bull|base)[- ]case\b.{0,45}(?:[$€£]|\d+\s*x\b)|"
          r"(?:terminal value|discount rate|intrinsic value|sum of the parts|discount to book))\b|"
          r"估值情境|估值情景|終值|折現率"),
    _rule("financing", "ownership financing terms or a funding commitment in the statement",
          r"\b(?:cash on hand is being raised|equity issuance|capital injection|secured debt|"
          r"unsecured debt|debt[- ]funded|balance sheet funding|borrowing facility|surplus cash sweep)\b|"
          r"擔保.{0,18}(?:債券|票據|集資|融資)|(?:承銷|擔保).{0,12}出資"),
    _rule("commercial", "orders, sales commitments, or commercial adoption in the statement",
          r"\b(?:production award|first shipment|first order|multi-year deal|license agreement|"
          r"contracted (?:orders|backlog)|confirmed customer|no firm orders yet|"
          r"(?:expected|prospective|potential) orders|supplies .{4,42} to (?:its )?(?:customer|rival))\b|"
          r"試單|有條件訂單|訂單(?:金額|數量|落地)|(?:客戶|供應商)獲訂單"),
    _rule("product_technology", "product specification, benchmark, rollout, or engineering capability",
          r"\b(?:open[- ]weight|token price|technical benchmark|model architecture|"
          r"technical paper|agent count|key engineering metric|model API|chiplet architecture|"
          r"repository and technical|training throughput|reasoning mode)\b|"
          r"技術規格|公開權重|開源模型|推理性能|量產工藝"),
    _rule("capacity_supply", "production, delivery, or supply timing in the statement",
          r"\b(?:shipment timing|delivery schedule|supply bottleneck|supply tightness|"
          r"contract capacity|booking capacity|manufacturing yield|capacity buildout|"
          r"supplier constraints|supplier bottleneck|supply constraints|wafer volume|"
          r"capacity expansion|commercial ramp)\b|"
          r"投產(?:計劃|時程|時間)|良率|交付排程|供應缺口|供不應求"),
    _rule("market", "price, return, trading, re-rating, or reported index movement",
          r"\b(?:shares?|stock|index|futures)\s+(?:(?:was|were|then)\s+)?"
          r"(?:fell|gained|rose|dropped|closed|rallied|traded|outperformed|underperformed|sold off)\b|"
          r"\b(?:drew down|drawdown|sold off|rebounded|fell around|gained about|closed at|price move|risk[- ]off)\b.{0,55}"
          r"(?:\d|shares|stocks?|index|equities|futures)|盤[中後前](?:升|跌|回吐)|收市(?:升|跌)|"
          r"股價.{0,8}(?:升|跌|反彈)"),
)

KEY_TOPICS = (
    ("earnings_calendar", re.compile(r"\b(?:earnings calendar|earnings date|reports after close)\b")),
    ("buyback", re.compile(r"\b(?:buyback authorization|share buyback|share repurchase)\b")),
    ("dividend", re.compile(r"\b(?:cash dividend|quarterly dividend|dividend increase|dividend cut)\b")),
    ("regulatory", re.compile(r"\b(?:pdufa|injunction|antitrust|export controls?|court ruling|fda approval)\b")),
    ("valuation", re.compile(r"\b(?:dcf|price target|fair value|valuation scenarios?|valuation multiple)\b")),
    ("portfolio", re.compile(r"\b(?:13f|portfolio weights?|position sizing)\b")),
    ("macro", re.compile(r"\b(?:cpi|pce|fomc|pmi|payrolls|jobless claims|gdp forecast)\b")),
)

CLAIM_CONTEXT = re.compile(
    r"^(?:(?:and |also |while )?(?:it|they|management|the (?:company|issuer|author|model|plan|"
    r"report|statement|announcement|release|forecast|guidance|chart|file|table|figure)|"
    r"(?:the )?(?:bear|base|bull)(?:[- ]case)?|expects?|estimates?|"
    r"guides?|assumes?|targets?|reports?|announced|supplied|showed|shows|models?|projects?)\b|"
    r"(?:該(?:公司|報告|模型)|管理層|公司|作者|表內|報告|同時|此外|並|另|稱|預期|預計|模型))",
    re.I,
)


def contextual_topic(body, claim_key, adjacent_topics):
    """Resolve dependent text or a specific topic missed by the first pass."""
    if COVERAGE_CONTEXT.search(body):
        return "evidence_context", "source coverage, evidence limitation, or measurement qualification"
    for rule in SECONDARY_TOPIC_RULES:
        if rule.pattern.search(body):
            return rule.topic, rule.reason
    inherited = set(adjacent_topics) - {"unclassified", "evidence_context"}
    if CLAIM_CONTEXT.search(body) and len(inherited) == 1:
        return inherited.pop(), "dependent text from the same cited observation and a single supported topic"
    key_text = re.sub(r"[^a-z0-9]+", " ", (claim_key or "").casefold())
    key_matches = {topic for topic, expression in KEY_TOPICS if expression.search(key_text)}
    if CLAIM_CONTEXT.search(body) and len(key_matches) == 1 and (not inherited or key_matches == inherited):
        return key_matches.pop(), "dependent text corroborated by a specific topic in the existing claim key"
    return None
