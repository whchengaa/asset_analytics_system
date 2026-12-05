"""Supplemental topic evidence for issuer and industry claims."""

import re


def _pattern(text):
    return re.compile(text, re.IGNORECASE)


# These patterns are applied to the cited clause. The archive claim key can
# corroborate ambiguous financial shorthand, but cannot supply a missing fact.
_LIMITATION_ONLY = _pattern(
    r"^\s*(?:[“\"(]*\s*)?(?:(?:the )?(?:archived |linked |visible |captured |cited |retained |clipped |local )?"
    r"(?:article|body|chart|excerpt|filing|headline|image|post|preview|screenshot|source|text|title|transcript) "
    r"(?:gives? no|has no|supplies no|lacks?|omits?|does not (?:give|provide|show|state|specify|disclose|quantify)|"
    r"did not (?:give|provide|show|state|specify|disclose|quantify)|is (?:absent|unavailable|truncated))|"
    r"(?:the )?clipped portion (?:supplies no|has no|omits|lacks)|"
    r"(?:there (?:is|are) )?no (?:direct |original |primary |exact |full |public |verified |official )?"
    r"(?:confirmation|documentation|evidence|source|figures|dates|details|numbers|methods?|terms of|"
    r"subpoena text|company results)\b|"
    r"(?:the )?(?:full|original|primary) (?:filing|release|report|transcript|terms) (?:is |are |remains? )?"
    r"(?:missing|unavailable|not included|not given)|"
    r"(?:原文|原帖|原始文件|截圖|截图|帖文|圖表|图表|本地引句|本地摘錄|可見內容|來源)"
    r"(?:沒有|没有|未|無法|无法)(?:提供|列出|披露|說明|说明|量化|確認|确认|顯示|显示))"
)
_NEGATIVE_ONLY = _pattern(
    r"^\s*(?:(?:no|without) (?:final |binding |signed |named |reported |disclosed |comparable |"
    r"identified |attributed |actual |complete |numerical |verified |original )*"
    r"(?:costs?|margins?|financials?|volumes?|price|quantity|counterpart(?:y|ies)|"
    r"orders?|agreements?|targets?|shipments?|numbers?|values?|results?|customer announcement|"
    r"release date|attachment)"
    r"(?:[^.。]{0,50})?(?: (?:provided|included|shown|given|reported|disclosed|available))?[.。;；]?\s*$|"
    r"未(?:提供|披露|列出|交代)(?:具體|具体|原始|實際|实际)?(?:數據|数据|數字|数字|價格|价格|細節|细节))"
)
_REGULATORY = _pattern(
    r"\b(?:attorney general|competition authority|trade commission)\b.{0,55}"
    r"\b(?:subpoena|probe|investigation|complaint|order|approv\w*|su(?:es|ed))\b|"
    r"\b(?:subpoena(?:ed|s)?|civil investigative demand|consent decree|export licen[cs]e|"
    r"competition probe|administrative proceeding|regulatory waiver|customs clearance)\b|"
    r"(?:監管|监管|主管機關|主管机关|檢察長|检察长|監委|反壟斷|反垄断|出口管制|交易所)"
    r".{0,30}(?:傳票|传票|調查|调查|受理|立案|豁免|許可|许可|裁決|裁决|核准)|"
    r"(?:傳票|传票|司法調查|司法调查|出口許可證|出口许可证|撤銷許可|撤销许可)"
)
_CORPORATE = _pattern(
    r"\b(?:sole |interim |acting |new )?(?:CEO|CFO|CTO|COO|chief (?:executive|financial|technology|"
    r"operating) officer)\s+(?:role|succession|tenure|transition|departure|replacement)\b|"
    r"\b(?:left|leaves?|depart(?:s|ed)|resign\w*|replac\w*|oust\w*|(?:stepp?(?:ing|ed|s)|step) down|"
    r"out as|succeed(?:s|ed|ing)|succeeds as)\b.{0,45}"
    r"\b(?:CEO|CFO|CTO|COO|chief executive|board seat|director(?:s|ship)?|founder role)\b|"
    r"\b(?:replace|appoint|nominate)\w*\b.{0,22}\b(?:directors?|board members?|chair(?:man|woman)?)\b|"
    r"\b(?:proxy fight|tender offer|scheme of arrangement|solicited buyers?|definitive agreement)\b|"
    r"\b(?:signed|entered into|announced)\b.{0,45}\b(?:definitive agreement|asset sale|business sale)\b|"
    r"(?:簽(?:署|訂|订|下)|签(?:署|订|下)).{0,24}(?:最終協議|最终协议|出售|收購|收购)|"
    r"(?:行政總裁|行政总裁|執行長|执行长|技術長|技术长|財務總監|财务总监|董事長|董事长|CEO|CFO|CTO)"
    r".{0,18}(?:接任|留任|卸任|辭任|辞任|離職|离职|接班|調整|调整)|"
    r"(?:售予.{0,20}集團|售予.{0,20}集团|董事會席位|董事会席位|退市計劃|退市计划)"
)
_FINANCING = _pattern(
    r"\b(?:underwrit\w*|oversubscri\w*|fully subscrib\w*)\b.{0,55}"
    r"\b(?:financ\w*|issuance|debt|equity|notes?|convertible|offering|loan|facility)\b|"
    r"\b(?:debt balance|face value of debt|net debt|gross debt)\s*(?:was\s+|of\s+|[:=]\s*)?[$€£¥]?\s*\d|"
    r"\b(?:bank|lender|creditor)\b.{0,45}\b(?:discussions?|talks?|syndicat\w*|commit\w*)\b"
    r".{0,42}\b(?:loan|funding|borrow\w*|purchase)\b|"
    r"\b(?:borrowing base|loan collateral|secured note|debt maturit(?:y|ies)|"
    r"liquidity runway|net cash proceeds from|bookbuilding|over-allotment option|"
    r"directed share issue|equity commitment|syndicated loan|preferred equity|structured debt)\b|"
    r"(?:股票|股份|債券|债券|票據|票据)(?:新?發行|新?发行).{0,30}(?:認購|认购|承銷|承销|定價|定价|籌資|筹资)|"
    r"(?:債務|债务)(?:餘額|余额|賬面|账面|到期|融資|融资)|(?:超額認購|超额认购|承銷團|承销团|發債|发债)"
)
_COMMERCIAL = _pattern(
    r"\b(?:purchas\w* commitments?|binding purchase|customer rollout|paid deployment|"
    r"commercial launch agreement|distribution rights|distribution network|supply deal|"
    r"multiyear deal|offtakers?|sales channel|design wins?|preferred supplier status|"
    r"tabulated deal values|listed deal values|booked revenue from signed deals|"
    r"relationship announcement|distribution footprint|advertising relationship)\b|"
    r"\b(?:announc\w*|confirm\w*|sign\w*|formaliz\w*|launch\w*)\b.{0,38}"
    r"\b(?:relationship|collaboration|alliance with|vendor tie-up|distribution tie-up)\b|"
    r"\b(?:collaboration|alliance with)\b.{0,55}\b(?:deploy\w*|partner|integrat\w*|distribut\w*)\b|"
    r"(?:簽下|签下|取得|獲得|获得|拿下|新簽|新签).{0,20}(?:長約|长约|客戶訂單|客户订单|合作案)|"
    r"(?:長約|长约|短約|短约).{0,20}(?:價格|价格|金額|金额|租金|\$\s*\d)|"
    r"(?:通路上架|客戶導入|客户导入|設計導入|设计导入|進入供應商名單|进入供应商名单)"
)
_SUPPLY = _pattern(
    r"\b(?:mass production|volume build|sourcing shift|made in-house|plant capacity|"
    r"yield ramp|assembly site|supplier lead time|scaling up output|wafer starts|volume shipments|"
    r"installed base of equipment|equipment deliveries?|unit shipments?|"
    r"(?:physical|compute|material|production|delivery|supplier|sourcing) bottlenecks?|"
    r"constructed data centers?|manufacturing footprint)\b|"
    r"\b(?:energiz\w*|commission\w*|grid-connected|installed|built|finishing)\b"
    r".{0,38}\b(?:data cent(?:er|re)s?|\d+(?:\.\d+)?\s*(?:MW|GW)|plant|factory|fab)\b|"
    r"(?:全面量產|全面量产|進入量產|进入量产|投產|投产|送製|送制|訂產|搶產|搶料|出貨量|出货量|"
    r"交付週期|交付周期|改在.{0,12}生產|改在.{0,12}生产|供應瓶頸|供应瓶颈|良率爬坡)"
)
_PRODUCT = _pattern(
    r"\b(?:chip-to-chip|copper-to-copper|hybrid bonding|microbumps?|underfill|silicon interposer|"
    r"interconnect density|thermal (?:path|interface|packaging)|stack height|rack-scale|"
    r"engineering sample|AI accelerator|data pins|floorplan|memory bandwidth|token throughput|"
    r"first silicon|demonstrator|technical feasibility|therapeutic candidate|"
    r"trial readout|progression-free survival|overall survival|training data|"
    r"performance evaluation|technical levels of integration|custom silicon|liquid-cooled rack|"
    r"chip package|package size|per-pin data rates?|per-lane data rates?|node shrink|"
    r"direct[- ]to[- ]phone (?:service|systems?)|single-pair ethernet)\b|"
    r"\b(?:CoWoS|EMIB|Foveros|HBM[2-9]E?|LPDDR[2-9]X?|PCIe\s*[4-8]|"
    r"RX\d{3,4}|MI\d{3,4}[a-z]?|Zen\s*[3-9]|NVLink(?:\s*\d+)?)\b"
    r".{0,36}\b(?:pins?|nodes?|nodes per|chassis|interfaces?|memory|stack\w*|densi\w*|"
    r"techni\w*|integrat\w*|rack\w*|logic|fabric|bridges?|current)\b|"
    r"\b(?:introduces?|unveil\w*|debuts?|preview\w*)\b.{0,42}"
    r"\b(?:Grok|Claude|Gemini|DeepSeek|GPT[- ]?\d|Llama|Qwen|Kimi|"
    r"GPU|CPU|ASIC|TPU|chip|robot|new version)\b|"
    r"(?:混合鍵合|混合键合|熱路徑|热路径|互連密度|互连密度|全雙工|全双工|堆疊高度|堆叠高度|"
    r"工程驗證|工程验证|性能測試|性能测试|實機示範|实机示范|實機展示|"
    r"早期組合|早期组合|存活率|試驗讀數|试验读数|晶片架構|芯片架构)"
)
_VALUATION = _pattern(
    r"\b(?:WACC|discounted at|discount factor|discount margin|terminal growth|"
    r"target multiple|multiple implied by|sensitivity table|fully diluted valuation)\b|"
    r"\b(?:discounted|rerated|re-rated|valuing)\b.{0,27}\b\d+(?:\.\d+)?\s*[x×]\b|"
    r"(?:前瞻|預期|预期|本益)(?:本益比|盈餘倍數|盈余倍数|收益率|倍數|倍数)|"
    r"(?:終值|终值|折現率|折现率|資本成本|资本成本).{0,15}(?:假設|假设|敏感|%)"
)
_FINANCIAL_METRIC = _pattern(
    r"\b(?:cRPO|RPO|AFFO|ARPU|ARPA|net adds?|postpaid net|comparable sales|"
    r"comps|subscription ACV|net retention|revenue retention|subscriber churn|cash conversion)\b|"
    r"\b(?:margin|bookings|subscriber base|revenue|net profit|EBITDA|EPS|FCF|ARR)\b"
    r"\s*(?:[=：:]|vs\.?|compared with|of\s*[$€£¥])|"
    r"(?:收入|銷售|销售|營收|营收|利潤率|利润率|毛利率|營益率|营益率|淨利|净利|"
    r"調整後利潤|调整后利润|流失率|續約率|续约率|後付費淨賬戶|后付费净账户|訂閱指引|订阅指引|"
    r"全年指引|本季指引|每股(?:盈餘|盈余|利潤|利润)|獲利率|获利率)"
)
_DIGIT = re.compile(r"\d")
_BENCHMARK = _pattern(
    r"\b(?:Q[1-4]|FY\s*\d{2,4}|YoY|QoQ|consensus|reported|actual|earlier quarter|"
    r"last quarter|prior year|guidance|outlook|vs\.?)\b|按年|同比|按季|環比|环比|"
    r"對比|对比|上季|去年|市場共識|市场共识|指引|期內|期内|本季|單季|单季|全年|\b(?:cRPO|AFFO|ARPA|ARPU)\b"
)
_EARNINGS_KEY = _pattern(
    r"(?:^|-)(?:announced-results|q[1-4]-results|fy\d{2,4}-results|q[1-4]|earnings|"
    r"reported-results|net-income|eps|earnings-results|fy\d{2,4}-guidance)(?:-|$)"
)
_AUTHOR_ESTIMATE = _pattern(
    r"\b(?:model(?:ed|led|s| assumptions?)|illustration|sensitivity table|my estimate|"
    r"base case|bull case|bear case|scenario|if (?:it|the company|they) (?:achieves?|attains?|hits?))\b|"
    r"\b(?:author['’]?s?|analysts?|investors?|broker)\b.{0,24}\b"
    r"(?:assumes?|estimates?|projects?|forecasts?)\b|"
    r"(?:作者|分析師|分析师|第三方).{0,12}(?:估算|估計|估计|預測|预测|預計|预计)|"
    r"(?:自行估計|自行估计|情境|情景|模擬|模拟|假設|假设)"
)
_RESULTS_SOURCE = _pattern(
    r"\b(?:management|company|issuer|financial release|reported|actual|guidance)\b|"
    r"公司|管理層|管理层|公告|實際|实际|已公布|指引"
)
_KIND_REPORT = {"reported_fact", "reported_claim", "observation", "firsthand_observation"}


_RULES = (
    ("regulatory", _REGULATORY, "Specific regulatory, legal, or trade-control action in the clause."),
    ("corporate_event", _CORPORATE, "Specific governance change, asset sale, or issuer transaction in the clause."),
    ("financing", _FINANCING, "Specific balance-sheet, underwriting, or capital-raising terms in the clause."),
    ("commercial", _COMMERCIAL, "Specific customer, distribution, purchase, or supplier relationship in the clause."),
    ("capacity_supply", _SUPPLY, "Specific manufacturing, delivery, or physical capacity development in the clause."),
    ("product_technology", _PRODUCT, "Specific product, engineering, or clinical-development evidence in the clause."),
    ("valuation", _VALUATION, "Specific valuation inputs, discount assumptions, or a pricing model in the clause."),
)


def company_topic(body, claim_key, kind):
    """Return a text-supported archive topic and review reason, or abstain."""
    if not isinstance(body, str) or _LIMITATION_ONLY.search(body) or _NEGATIVE_ONLY.search(body):
        return None
    for topic, evidence, reason in _RULES:
        if evidence.search(body):
            return topic, reason
    if not _DIGIT.search(body) or not _FINANCIAL_METRIC.search(body):
        return None
    if _AUTHOR_ESTIMATE.search(body):
        if _RESULTS_SOURCE.search(body) and _BENCHMARK.search(body):
            return "operating_results", "The cited figures are company results or guidance reported by an intermediary."
        return "company_research", "A third-party operating model or scenario is distinguished from issuer results."
    if _BENCHMARK.search(body) or (kind in _KIND_REPORT and _EARNINGS_KEY.search(claim_key or "")):
        return "operating_results", "The cited operating metric is tied to a period, comparison, or issuer results."
    return None
