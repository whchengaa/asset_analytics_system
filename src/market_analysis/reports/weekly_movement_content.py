"""Source-attributed explanations for the completed November 6 weekly window.

Price and volume facts are interpolated from the specified frozen report export.
No trade recommendations are added here.
"""
from .weekly_cached_content_2026_11_08 import S as SAVED_SOURCES

SOURCES = {
    **SAVED_SOURCES,
    'hk': ('Bloomberg via The Edge · Hong Kong value rotation · Nov 5', 'https://theedgemalaysia.com/node/824701'),
    'hkpost': ('labubu_trader · HSTECH rally · Nov 5', 'https://x.com/labubu_trader/status/2118234314530075036'),
    'korea': ('Leoskie · Korea expectations gap · Nov 6', 'https://x.com/Leoskie_L/status/2118538878650822749'),
    'purr': ('Hyperliquid Strategies · Q3 release · Nov 5', 'https://www.sec.gov/Archives/edgar/data/2078856/000119312526450063/purr-ex99_1.htm'),
    'strc': ('Strategy · Q3 release · Oct 29 background', 'https://www.strategy.com/pl/press/strategy-announces-third-quarter-2026-financial-results_10-29-2026'),
    'fastly': ('Fastly · Q3 release · Nov 4', 'https://investors.fastly.com/news-releases/news-release-details/fastly-announces-third-quarter-2026-financial-results'),
    'fastlywhy': ('Kalkine · Fastly reaction analysis · Nov 5', 'https://kalkine.com/news/technology/why-is-fastly-nasdaqfsly-stock-down-14-pre-market-after-a-beat-and-raise-quarter'),
    'bentley': ('Bentley · Q3 release · Nov 5', 'https://investors.bentley.com/news-releases/news-release-details/bentley-systems-announces-third-quarter-2026-results'),
    'joby': ('Joby · Q3 release · Nov 4', 'https://ir.jobyaviation.com/news-events/press-releases/detail/197/joby-reports-third-quarter-2026-financial-results'),
    'veeco': ('Veeco · Q3 release · Nov 4', 'https://www.globenewswire.com/de/news-release/2026/11/04/3395788/0/en/veeco-reports-third-quarter-2026-financial-results.html'),
    'oktaindex': ('S&P Dow Jones Indices · OKTA inclusion effective Nov 4', 'https://press.spglobal.com/2026-10-30-Okta-Set-to-Join-S-P-500-Others-to-Join-S-P-MidCap-400-and-S-P-SmallCap-600'),
    'te': ('T1 Energy · Q2 release · Aug 12 background', 'https://ir.t1energy.com/news-releases/news-release-details/t1-energy-reports-second-quarter-2026-results'),
    'lokddog': ('投資唔講廢話 · 美股日報 · Nov 5', 'https://www.patreon.com/investnobullshit/posts/mei-gu-ri-bao-yu-174442887'),
    'loknvts': ('投資唔講廢話 · 美股盤前速報 · Nov 4', 'https://www.patreon.com/investnobullshit/posts/mei-gu-pan-qian-174367555'),
    'lokwolf': ('投資唔講廢話 · 美股盤前速報 · Nov 5', 'https://www.patreon.com/investnobullshit/posts/mei-gu-pan-qian-174461166'),
    'cyber': ('Ren · Cybersecurity expectations · Nov 4 preview', 'https://renstocks.substack.com/p/every-company-needs-cybersecurity'),
}


def cite(text, *keys):
    return text + ' ' + ' · '.join(f'[{SOURCES[k][0]}]({SOURCES[k][1]})' for k in keys)


def narratives(metrics, categories):
    m = {x['symbol']: x for x in metrics}

    def move(s):
        return f"**{s} {m[s]['weekly_return']:+.2f}%**"

    def vol(s):
        v = m[s]['week_volume_ratio']
        return f'{v:.2f}×' if v is not None else 'unavailable'

    def event(s, date):
        d = next(x for x in m[s]['daily'] if x['date'] == date)
        v = f" on {d['vol_ratio']:.2f}× volume" if d['vol_ratio'] is not None else ''
        return f"{s} **{d['return_pct']:+.2f}%{v}**"

    def pair(cat, a, b):
        q = next(x for x in categories[cat]['pairs'] if {x['a'], x['b']} == {a, b})
        return (f"{a}/{b}: correlation over the **prior {q['prior_n']} shared trading days** "
                f"is **{q['prior_corr']:.2f}**; correlation over the **recent {q['week_n']} shared trading days "
                f"(Nov 2-6)** is **{q['week_corr']:.2f}**; **weekly return difference is "
                f"{abs(q['gap_pp']):.2f} percentage points** "
                f"({a} {m[a]['weekly_return']:+.2f}% versus {b} {m[b]['weekly_return']:+.2f}%)")

    return {
    'Macro': [
        f"**Opposite direction:** {move('^HSI')} and {move('HSTECH.HK')} rose while {move('SPY')}, {move('QQQ')}, {move('SOXX')} and {move('^KS11')} fell. Thursday concentrated the US damage: {event('SPY','2026-11-05')}; {event('SOXX','2026-11-05')}. Friday SOXX rebounded {m['SOXX']['friday_return']:+.2f}% while KOSPI fell {m['^KS11']['friday_return']:+.2f}%. Asian and US closes occur at different times.",
        cite("**Attributed explanation — Hong Kong:** Bloomberg quotes analysts describing rotation from Korea/Taiwan AI hardware into cheaper Chinese consumer-internet shares. HSTECH's forward P/E had reached **13× in October**; Alibaba/Tencent gained **over 7% Thursday**. Short-selling turnover reached **32% Tuesday**; Hao Hong proposed an oversold/short-covering explanation. Turnover is not short interest or proof of covering. The article reports renewed mainland selling after Tuesday, so persistent southbound buying is not established. Saved tweets corroborate the rally, not its cause.", 'hk', 'hkpost'),
        cite("**Attributed explanation — US/Korea:** Saved authors connect supplier selling to data-center permitting restrictions and leveraged liquidation. Ren estimates **$57B** in leveraged-ETF rebalancing and a **5%** reduction in hedge-fund net bets; these are estimates. Leoskie frames Korea as an expectations gap rather than a collapse in demand; its quoted Samsung consensus figures have inconsistent quarter labels and are not treated as verified misses here.", 'crash', 'flow', 'korea'),
        f"**Correlation/volume check:** {pair('Macro','QQQ','SOXX')}: larger semiconductor losses with co-movement intact. {pair('Macro','QQQ','^HSI')}: an opposite-direction week, but the prior relationship was already weak. The latest export supplies HSI's Friday volume at {m['^HSI']['friday_volume_ratio']:.2f}× its pre-week average; its full-week volume averaged {vol('^HSI')}. HSTECH has insufficient history/volume for a reliable correlation or turnover comparison.",
    ],
    'Commodity': [
        f"**Split by exposure:** {move('CL=F')}, {move('XLE')} and {move('BWET')} fell together; {move('MGC=F')} and {move('SI=F')} rose. BWET underperformed crude by {abs(m['BWET']['weekly_return']-m['CL=F']['weekly_return']):.2f} percentage points, despite only {vol('BWET')} average volume versus XLE's {vol('XLE')}. Grain moves were mixed: rice positive, corn/wheat/soybeans negative.",
        cite("**Source explanation:** The November 3 article attributes lower energy prices to Iran–US dialogue and a lower geopolitical premium, reporting Monday WTI down as much as **8.6% to $95.15** and spot gold up **1.9%**. Iran also said there was no breakthrough. Citrini's BWET short is explicitly a peace-deal hedge. That thesis fits tanker weakness, but neither source quantifies why BWET lost more than crude; no grain-specific cause was established.", 'oil', 'citrini'),
        "**Data irregularity:** The specified export uses QC=F's corrected Nov 5 close **1.5708**, replacing the earlier **6.2380** discontinuity; its Oct 30→Nov 6 return is **+1.03%**. The newly reused chart reflects that correction. Quote scale/contract identity remains unverified, so the return stays provisional. Futures' Friday volume repeats Thursday and some series have sparse/near-zero volume; no futures flow or correlation claim is made from those records.",
    ],
    'Crypto': [
        f"**Unequal downside:** {move('PURR')} fell much more than {move('HYPE32196-USD')}, {move('BTC-USD')} or {move('MSTR')}; {move('STRC')} was the only positive member. PURR volume averaged {vol('PURR')}; {event('PURR','2026-11-05')}. Tokens include weekend sessions; equities do not.",
        cite("**Company facts / possible link:** PURR's Nov 5 release reports **$911M equity issuance**, **$785M HYPE purchases** and **38.5M tokens** at quarter-end. Its **$620.6M net income** included **$803M unrealized HYPE gains**. HYPE exposure and share issuance distinguish it from BTC or MSTR, but the release does not establish the cause of the full decline, which had already begun Monday.", 'purr'),
        cite("**Instrument difference:** STRC is preferred stock with a dividend/repurchase framework. Strategy's Oct 29 release described **$2.04B repurchases**, a **12% dividend rate** intended to support trading near **$100**, and daily dividends starting **Nov 1**. This is a concrete structural difference, not evidence that STRC should track bitcoin one-for-one. The saved Binance-theft coverage adds market liquidity context; it does not isolate PURR's extra loss.", 'strc', 'crypto'),
    ],
    'BigTech': [
        f"**Same news, different business exposure:** {move('AMZN')}, {move('GOOG')} and {move('MSFT')} rose; {move('NVDA')}, {move('AVGO')} and {move('TSM')} fell. AMZN volume was {vol('AMZN')}, NVDA {vol('NVDA')}, TSM {vol('TSM')}. This is a hyperscaler/supplier split rather than uniform selling of every large technology name.",
        cite("**Author's mechanism:** Singularity argues existing-capacity hyperscalers can benefit from slower cash spending while equipment suppliers face delayed orders. SemiAnalysis's TPUv7 tests show **1.2–2.7× tokens/$** versus selected FP8 GPU setups on GLM workloads; model/precision/latency matter. These sources offer differential exposure to the same AI spending debate, not proof of each weekly return.", 'roundup', 'tpu'),
        cite(f"**Residual outlier:** {move('TSLA')} was weakest. BlockTempo reports proposed Musk oversight/hearings, not enacted restrictions; attribution of the full loss remains unresolved. {pair('BigTech','AMZN','GOOG')}; the leading hyperscalers continued to move together. Citrini's NVDA/AMD and META/Alphabet pairs are competing relative-value views, not explanations that override the observed tape.", 'musk', 'citrini'),
    ],
    'Memory': [
        f"**Common selloff, uneven magnitude:** All 11 members fell. {move('285A.T')} (Kioxia; volume {vol('285A.T')}) was materially weaker than {move('005930.KS')} (Samsung; {vol('005930.KS')}) and {move('MU')} ({vol('MU')}). The four-session Japanese week still lost more than the five-session US/Korean weeks.",
        cite("**Source explanation:** Semi Doped reports Kioxia's guidance below expectations despite roughly **$8.7B profit** and **80.4% operating margin**. Citrini differentiates Samsung through an estimated **20–25% HBM4 premium**, while describing prospective Hynix/YMTC supply as a NAND concern. Earnings expectations and memory-product mix can therefore produce different reactions to AI demand; none of these sources establishes an industry-wide order collapse.", 'sd2', 'citrini', 'sd6'),
        f"**Possible correlation disruption:** {pair('Memory','005930.KS','285A.T')}. Only four paired weekly observations and different exchange hours make this exploratory. Friday MU {m['MU']['friday_return']:+.2f}% and SKHY {m['SKHY']['friday_return']:+.2f}% contrasted with local Hynix {m['000660.KS']['friday_return']:+.2f}%; asynchronous trading/FX prevent treating that listing gap as simultaneous repricing of identical information.",
    ],
    'Optic': [
        f"**Large relative gap without a correlation break:** {move('FN')} versus {move('LITE')}; {pair('Optic','LITE','FN')}. Both retained positively correlated daily moves, but very different cumulative returns. LITE's Monday loss occurred on {m['LITE']['daily'][0]['vol_ratio']:.2f}× volume; {event('FN','2026-11-03')}. Friday {event('COHR','2026-11-06')} sharply reduced its weekly loss.",
        cite("**Specific deal mechanism:** Ren describes **4.5 MRVL shares per LITE share**, with no cash floor/collar and H1 2028 targeted closing. Falling MRVL therefore reduces the floating consideration even when LITE's own results are strong. Gaetano reports FN revenue **$1.474B**, **$49M above the prior guide's high end**, and data-center revenue **+78%**. Different deal exposure and earnings surprises supply more specific explanations than the category label.", 'merger', 'strong'),
        cite(f"**Related but distinct catalysts:** {pair('Optic','MRVL','LITE')}, consistent with a tighter deal linkage. AEHR's **$33M revenue / $46.7M bookings** and COHR's **$20B five-year PhotonLink agreement** support their relative resilience, while Gaetano describes AAOI's delayed ramp separately from canceled demand. Neither the benchmarks nor contract totals prove the precise return gaps.", 'strong', 'cohr', 'aaoi'),
    ],
    'CPU/GPU': [
        f"**Opposite-direction outlier:** {move('QCOM')} versus {move('AMD')}, {move('INTC')}, {move('ARM')} and {move('CBRS')}. AMD volume averaged {vol('AMD')} and Friday gained {m['AMD']['friday_return']:+.2f}%; QCOM averaged {vol('QCOM')} and was almost flat for the week despite its Thursday selloff. {pair('CPU/GPU','ARM','QCOM')}: magnitude dispersion, not a broken daily relationship.",
        cite("**Source explanation:** Gaetano reports QCOM automotive sales **+89% to $1.99B** versus handsets **−26% to $5.14B**; its **$5B FY27 data-center target** offers a different earnings mix from GPU/CPU peers. Singularity reports current data-center revenue of **$650M** and next-quarter guidance above consensus, alongside weak handsets. The mixed report fits two-sided trading but does not isolate QCOM's full relative gain.", 'cohr', 'roundup'),
        cite("**Shared pressure / unresolved:** SemiAnalysis documents workload-specific TPU competition, while saved market coverage describes AI hardware de-risking. Those are common exposures, not proof of an order loss at CBRS. No sufficiently specific cause for CBRS's extra decline was established; the source calendar places its next report on **Nov 12 after close**, which cannot explain the prior week as an already-released result.", 'tpu', 'sd6', 'dates'),
    ],
    'AI Server': [
        f"**Same direction, different amplitude:** {move('SMCI')} lost least; {move('DELL')} lost most, followed by {move('PENG')} and {move('HPE')}. {pair('AI Server','DELL','SMCI')}: the daily relationship strengthened. DELL volume was {vol('DELL')}, SMCI {vol('SMCI')}, PENG only {vol('PENG')}; the weakest-volume name was not the biggest weekly loser.",
        cite("**Source mechanism:** Leoskie describes **$2.3B of SMCI deployment delays** linked to customers' land, power and buildings. This separates delivery timing from chip demand. Semi Doped relays forecasts of **3.83M AI servers in 2027 (+36%)** and **$1.52T cloud capex (+60%)**, made before the political shock. A strong long-term forecast can coexist with near-term site bottlenecks; it does not establish actual shipments.", 'smci', 'sd6'),
        "**Unresolved:** The evidence identifies shared deployment exposure and SMCI-specific timing, but does not establish why DELL lost 9.86 percentage points more than SMCI or why PENG fell on below-baseline volume. No company-specific cancellation is inferred.",
    ],
    'NeoCloud': [
        f"**Largest opposite-direction gap:** {move('RIOT')} versus {move('CLSK')}; {pair('NeoCloud','RIOT','CLSK')}. A strongly correlated prior pair separated in cumulative performance, though weekly daily correlation stayed positive. RIOT's mean volume was {vol('RIOT')}; {event('RIOT','2026-11-04')}, against {event('CLSK','2026-11-04')}.",
        cite("**Named contract versus financing uncertainty:** The saved roundup reports RIOT's **910MW Anthropic lease**, **$5.5B project cost**, and first rent in **June 2027**. It separately reports CRWV debt around **79.5 cents** and selected yields above **15%**. These distinguish a named customer contract from general concern about financing the buildout. The RIOT terms still entail construction/funding obligations; the source does not prove which buyers drove its advance or establish a CLSK-specific cancellation.", 'roundup', 'riot'),
        cite(f"**Friday reversal did not erase the week:** IREN gained {m['IREN']['friday_return']:+.2f}% Friday but finished {m['IREN']['weekly_return']:+.2f}%; CIFR gained {m['CIFR']['friday_return']:+.2f}% Friday but finished {m['CIFR']['weekly_return']:+.2f}%. Gaetano reports IREN's **$15B remaining FY27 capex** against **$9B identified funding**, a **$6B financing target**, and an ARR deployment milestone moving into January/possibly February. That Nov 8 retrospective supplies a timing/funding explanation, not proof that every neocloud had the same issue.", 'backlash', 'miners'),
    ],
    'Packaging': [
        f"**Relative resilience within a common decline:** {move('BESIY')} versus {move('AMKR')} and {move('ASX')}. Average volume: BESIY {vol('BESIY')}, AMKR {vol('AMKR')}, ASX {vol('ASX')}. The sharpest episode was {event('ASX','2026-11-05')}. {pair('Packaging','AMKR','BESIY')}: correlation remained high despite the return gap.",
        cite("**Evidence / counter-evidence:** Semi Doped reports Taiwan approving ASE's **NT$123.7B (~$3.7B)** investment and **3,553 jobs**, while distinguishing an unconfirmed claim of Nvidia funding SPIL. The source also describes broad Asian hardware selling. Expansion approval is positive operating context, but it neither establishes immediate revenue nor explains ASX's extra loss. The differing BESIY/AMKR/ASX returns cannot be attributed to a documented packaging-order cancellation from these readings.", 'ase', 'sd6'),
    ],
    'Power Semi': [
        f"**Two positive outliers:** {move('WOLF')} and {move('NVTS')} opposed {move('ON')}, {move('STM')} and {move('TXN')}. WOLF's Friday {m['WOLF']['friday_return']:+.2f}% rebound came on only {m['WOLF']['friday_volume_ratio']:.2f}× volume; its week averaged {vol('WOLF')}. NVTS averaged {vol('NVTS')}, with {event('NVTS','2026-11-04')}. {pair('Power Semi','ON','WOLF')}: opposite weekly signs do not require negative daily correlation.",
        cite("**來源事實／可能解釋：** NVTS Q3 收入 **$13.991M**（預期 **$13.2M**），Q4 指引 **$15.5M–$16.5M**（預期 **$14.74M**）；WOLF 下季收入指引 **$155M–$175M**（預期 **$153.55M**），但當季 adjusted 毛利率仍為 **−13%**、淨虧損 **$143.8M**。前瞻收入高於預期提供相對表現的可能線索；WOLF 週四下跌後才在週五反彈，不能把整週升幅直接等同業績日利好反應。", 'loknvts', 'lokwolf'),
        cite("**Why the same AI theme differs:** Gaetano reports ON AI revenue **$180M (+39% QoQ)**, but near-term auto sales expected to fall high-single-digits sequentially. Its **>$3B 2030 AI target** is distant and includes an acquisition. Current mix, guidance and financing differ across these names; the readings do not isolate every residual decline.", 'strong', 'sd3'),
    ],
    'Semi Equipment': [
        f"**Magnitude outlier:** {move('VECO')} lost much less than {move('TER')} or {move('LRCX')}; {pair('Semi Equipment','TER','VECO')}. VECO volume averaged {vol('VECO')}, TER {vol('TER')}. VECO still fell {m['VECO']['daily'][3]['return_pct']:+.2f}% Thursday on {m['VECO']['daily'][3]['vol_ratio']:.2f}× volume before Friday's {m['VECO']['friday_return']:+.2f}% rebound; results did not prevent the market-wide selloff.",
        cite("**Company-specific counterweight:** Veeco's Nov 4 release reports revenue **$209.4M vs $165.9M** a year earlier, Q4 guidance **$230M–$260M**, and management's expectation of **>$1B 2027 revenue**, citing AI logic/memory/packaging/optical orders. This differentiates its outlook from a generic tool-sector trade; the >$1B figure remains a forecast.", 'veeco'),
        cite("**Shared exposure / remaining gap:** Zorg flags a possible **Nov 10** trade-rule expiry and roughly one-third China sales for Lam/KLA; Leoskie relays **2028/2029 supply-contract** discussions. These are source-reported policy and demand contexts, not a verified cancellation at TER. **投資唔講廢話記錄 LRCX 的 $25B 回購授權；其盤前升幅不是收市回報。** The refreshed cache now records LRCX Friday **+8.23%**, with the week still negative.", 'trade_dates', 'tools', 'lokpreview'),
    ],
    'Semi Material': [
        f"**Broad Japanese selloff:** {move('4062.T')} (Ibiden), {move('5706.T')} (Mitsui Kinzoku), {move('6981.T')} (Murata) and {move('4004.T')} (Resonac) all fell. Ibiden volume averaged {vol('4062.T')} versus Mitsui {vol('5706.T')}: similar losses with different turnover intensity. {pair('Semi Material','4062.T','4004.T')}; co-movement strengthened. All have four trading sessions because of Japan's Nov 3 holiday.",
        cite("**Sources do not establish demand collapse:** Semi Doped reports Ibiden's record first half and H2 revenue guidance of **¥302.5B (+15% vs H1)**. Leoskie identifies low-Dk glass, HVLP foil and drilling bottlenecks. The Panasonic-fire note estimates exposure of **20% of its MEGTRON capacity / 4% of global high-end multilayer supply**, not confirmed lost output at these four companies. The material/AI factor selloff fits the common direction, but company-specific reasons for the final ranking remain unresolved.", 'sd3', 'materials', 'fire', 'sd6'),
    ],
    'SaaS': [
        f"**Results separated winners and losers:** {move('APP')} and {move('FROG')} contrasted with {move('DDOG')} and {move('FSLY')}. APP's Thursday advance was {m['APP']['daily'][3]['return_pct']:+.2f}% on {m['APP']['daily'][3]['vol_ratio']:.2f}× volume; {event('FSLY','2026-11-05')}. NET/FSLY retained high daily co-movement ({pair('SaaS','NET','FSLY')}); the bigger Fastly loss was not a complete correlation break.",
        cite("**Attributed APP explanation:** Kawz reports **55% revenue growth**, e-commerce spending more than doubling and **43–44% Q4 growth guidance**. FundaAI's channel checks proposed take-rate recovery and challenged an IAP rollback/short thesis. Those checks are the author's interpretation, while the cached price/volume surge is independently observed.", 'adtech', 'appcheck'),
        cite("**來源事實／相反反應：** FROG 收入 **$179.2M vs $165.9M 預期**、Q4 指引 **$183M–$185M vs $167.9M**，週五股價升 **35.33%**、成交量 **4.19×**。DDOG Q3 收入 **$1.197B vs $1.146B 預期**，但 Q4 指引 **$1.19B–$1.20B vs $1.202B**；週三跌 **14.42%**、成交量 **4.54×**。同樣是當季勝預期，前瞻指引差異提供更具體的可能解釋；並非已證明全部價格變動的原因。", 'lok', 'lokddog'),
        cite("**Supplemental FSLY evidence:** Fastly reported Q3 revenue **$190.2M (+20%)**, Q4 guidance **$198M–$202M**, and top-ten customers at **39% of revenue vs 32%**. Kalkine attributes the negative reaction to concentration, slower implied growth and an announced leadership transition. This is an analyst explanation of the reaction, not a company statement that these caused selling; Monday's earlier decline also predates the release.", 'fastly', 'fastlywhy'),
        cite(f"**Volume irregularity — OKTA:** {event('OKTA','2026-11-03')}, yet it finished {m['OKTA']['weekly_return']:+.2f}% for the week. S&P announced inclusion effective **Nov 4 before open**. Prior-session index rebalancing is therefore a plausible mechanical contributor to turnover; the data do not identify the actual orders. Large volume alone is not proof of bullish or bearish informed trading.", 'oktaindex'),
    ],
    'Power Equipment': [
        f"**All eight now negative:** Friday data puts {move('SIEGY')} below zero, though it remained most resilient. {move('VICR')} was the magnitude outlier versus {move('MPWR')}; {pair('Power Equipment','MPWR','VICR')}. VICR's average volume was only {vol('VICR')}, compared with MPWR {vol('MPWR')} and ABBNY {vol('ABBNY')}. A much larger loss did not require much larger relative turnover.",
        cite("**Source explanation / limit:** Saved authors link equipment selling to construction/permitting uncertainty; Citrini distinguishes GEV/Schneider from alternative power exposures. Semi Doped reports GEV's **$197B backlog** and Schneider's **MX$3.6B facility investment**, which are not current revenue. These support a common buildout-expectations mechanism but do not establish why VICR lost so much more than MPWR or why SIEGY held up.", 'roundup', 'citrini', 'sd3', 'sd2'),
        cite("**Separate event:** The ABB/SoftBank **$5.4B robotics-sale rejection** is available only as a saved Feedly preview. It is flagged as incomplete and cannot explain Siemens/Vicor movements or establish the cause of ABBNY's 2.52× turnover.", 'abb'),
    ],
    'Cell': [
        f"**Solar was not a uniform trade:** {move('CSIQ')}, {move('TOYO')} and {move('FSLR')} rose, but {move('TE')} fell. {pair('Cell','FSLR','TE')}: a candidate short-window correlation disruption. FSLR rose every session with {vol('FSLR')} mean volume; TE averaged {vol('TE')}. Fuel cells also split: {move('PLUG')} against {move('BE')}, {move('FCEL')} and {move('BLDP')}.",
        cite("**Source thesis:** Citrini favors solar economics, cites FSLR near **10× earnings**, and treats TE as more speculative. Their common political/solar exposure does not make their funding profiles identical. As background, T1's August release planned **$510M** G2 capex, first cells in **Q1 2027**, and further financing; that is not a newly announced November delay. It supplies a business-model distinction, but no verified in-week TE-specific cause for the full divergence was found.", 'citrini', 'te'),
        cite("**Same headline, different beneficiaries:** The saved update describes an NTT DATA/Bloom **900MW** fuel-cell program, with shipments from **2027**. It is BE-specific; it is not an order for PLUG, FCEL or BLDP. BE nevertheless fell, consistent with the broader data-center debate in the readings. The announcement alone does not establish why PLUG rose or explain every fuel-cell return.", 'sd6', 'backlash'),
    ],
    'Power Plant': [
        f"**Common factor retained:** {move('CEG')}, {move('OKLO')} and {move('VST')} all fell. {pair('Power Plant','CEG','VST')}. VST volume was {vol('VST')}, CEG {vol('CEG')}. OKLO's {m['OKLO']['friday_return']:+.2f}% Friday rebound changed the ranking: VST, not OKLO, had the largest completed-week decline.",
        cite("**Named explanation:** Singularity links VST's Wednesday weakness to KeyBanc's Sector Weight downgrade and Texas data-center concerns. Gaetano separates existing projects from future permits and cites Duke's **>5GW under construction** for next year. This explains why funding/timing concerns need not mean all generation demand disappears; the Duke figures are not CEG/VST orders. No OKLO-specific cancellation or quantitative CEG benefit was established.", 'roundup', 'backlash'),
    ],
    'RoboticC': [
        f"**Manufacturing-service split:** {move('XMTR')} versus {move('PRLB')}; {pair('RoboticC','XMTR','PRLB')}. The prior correlation was only 0.35, so calling this a broken tight relationship would overstate the history. XMTR volume was {vol('XMTR')}, PRLB {vol('PRLB')}. Sensor names {move('OUST')} and {move('HSAI')} also rose, while Japanese motion/machine-tool names declined.",
        cite("**Direct author comparison:** Citrini explicitly contrasts Xometry's beat-and-raise with Protolabs' weak Q4 guidance. Gaetano reports OUST revenue **$59.3M (+50%)** and **27,000 sensors**: about **7,000 lidar / 20,000 cameras**. Those are named company catalysts, rather than evidence that all robotics demand improved. OUST's headline unit count is not 27,000 lidar units.", 'citrini', 'cohr'),
        cite(f"**Unresolved relative moves:** {move('6324.T')} (Harmonic Drive) and {move('6103.T')} (Okuma) were the largest declines, on {vol('6324.T')} and {vol('6103.T')} volume. Broad Asian hardware selling is documented, but no sufficiently specific source explanation was established for those losses or HSAI/ADSK's positive exceptions. Do not transfer OUST's results to other sensor or robot vendors.", 'sd6'),
    ],
    'Robotic Data': [
        f"**Three different businesses under one label:** {move('U')} (ad technology), {move('BKSY')} (satellite data) and {move('INOD')} (data services) diverged. U's average volume was {vol('U')}; {event('BKSY','2026-11-05')}. {pair('Robotic Data','BKSY','SPIR')} is a candidate weakening in a formerly correlated pair, based on just five observations.",
        cite("**Specific evidence:** Kawz reports Unity Vector **+126%** and next-quarter core-ad guidance **+105–107%**. Gaetano reports BKSY revenue **$42.8M (+118%)** and adjusted EBITDA **$12.8M**; INOD lost a program worth about **$12M of Q4 revenue**, with its top two customers at **74% of sales** and gross margin down to **40% from ~49%**. These separate catalysts explain why a generic 'robotics data' narrative is incomplete; no SPIR-specific cause was established.", 'adtech', 'cohr', 'aaoi'),
        f"**Reversal / volume caution:** KDK gained {m['KDK']['friday_return']:+.2f}% Friday, turning the full week to {m['KDK']['weekly_return']:+.2f}%; it is no longer the worst member. {move('REKR')} was weakest on only {vol('REKR')} volume. Causes for KDK's reversal and REKR's weakness remain unresolved; low volume is not evidence of either a catalyst or its absence.",
    ],
    'Robotic': [
        f"**Opposite directions:** {move('BSY')}, {move('BB')} and {move('BOT')} against {move('BBAI')}, {move('AMBA')} and {move('KOID')}. BSY volume averaged {vol('BSY')}, with {event('BSY','2026-11-05')}. {pair('Robotic','BSY','BBAI')}: prior correlation was already weak, so the return gap is not a demonstrated regime break.",
        cite("**New primary-source explanation:** Bentley reported **$421.5M revenue (+12.2%)**, **13% constant-currency ARR growth** and NRR **110% vs 109%**. Management increased constant-currency ARR growth expectations to **12.5–13.5%**, excluding the Cohesive divestiture; profit/FCF guidance was unchanged. Those Nov 5 results coincide with BSY's heaviest-volume session. They concern infrastructure software, not newly identified robotics orders.", 'bentley'),
        cite("**Remaining uncertainty:** Citrini says physical AI remains concentrated in private/R&D activity, with its analog-heavy public basket detracting. That is broad context; no company-specific evidence was established for BBAI's extra loss or BB/BOT's gains. Category membership alone does not make their commercial exposures equivalent.", 'citrini', 'robotdata'),
    ],
    'Space': [
        f"**Different amplitude and selective gains:** {move('ASTS')} and {move('RDW')} lagged; {move('MDA')} and {move('HXL')} rose. {pair('Space','ASTS','LUNR')}: daily co-movement remained very high. Friday RKLB {m['RKLB']['friday_return']:+.2f}% and LUNR {m['LUNR']['friday_return']:+.2f}% rebounds reduced, but did not erase, their weekly losses. ASTS volume averaged {vol('ASTS')}, MDA {vol('MDA')}, HXL {vol('HXL')}.",
        cite("**Author's sector mechanism:** Citrini distinguishes funded defense-prime backlog from unapproved Golden Dome/launch/interceptor spending, including a **$1.5T proposed package**. This offers differential funding exposure, not proof of a canceled award at any named ticker. The saved new-low list independently flags ASTS; a price observation is not an explanation.", 'citrini', 'lows'),
        cite("**Unresolved:** No sufficiently specific evidence was established for MDA/HXL's gains or the exact ASTS/RDW underperformance. The source calendar's RKLB/ASTS **Nov 9** and LUNR **Nov 12** reports are future catalysts, not results already known during the measured week.", 'dates'),
    ],
    'Other AI': [
        f"**Equipment versus design software:** {move('VRT')} fell much more than {move('CDNS')} and {move('SNPS')}. Average volume: VRT {vol('VRT')}, CDNS {vol('CDNS')}, SNPS {vol('SNPS')}. {pair('Other AI','CDNS','VRT')}: the historical relationship was weak, so this is different exposure/return magnitude rather than demonstrated decoupling.",
        cite("**Source mechanism / limit:** The roundup describes selling in construction/equipment exposures while AI spending returns were questioned. SemiAnalysis's later China field report records an **800MW planned site**, **120MW delivered**, and **5MW transformer pilot**. That is useful physical-infrastructure context, not evidence of lost VRT orders or an explanation of Monday–Thursday trading from a Sunday publication. No source isolates the exact VRT-versus-EDA return gap.", 'roundup', 'china'),
    ],
    'Other': [
        f"**Both positive after Friday:** {move('JOBY')} and {move('IONQ')}; Friday gains were {m['JOBY']['friday_return']:+.2f}% and {m['IONQ']['friday_return']:+.2f}%. Both averaged about 1.2× volume. Their category contains only two unrelated businesses, so no sector-wide or stable-correlation inference is made.",
        cite("**JOBY company facts:** The Nov 4 release raised annual revenue guidance **15% to $135M–$140M**, reported **$55M Q3 revenue primarily from Blade**, and **17 aircraft in production**. Fifth/final-stage FAA testing is progress, not full certification. Thursday's gain/volume followed that release; the facts provide a specific possible catalyst without attributing all revenue to commercial eVTOL flights.", 'joby'),
        cite("**IONQ 來源事實／反應：** 投資唔講廢話記錄 Q3 收入 **$173.8M**（預期 **$141.9M**）、積壓訂單 **$1.2B**、全年指引 **$505M–$515M**，同時經營虧損 **$433.1M**。最新快取顯示週五升 **23.42%**、全週 **+8.59%**；此前截至週四的負回報已被取代。業績提供可能催化，但不能證明整段升幅的唯一原因。", 'lokpreview'),
    ],
    }
