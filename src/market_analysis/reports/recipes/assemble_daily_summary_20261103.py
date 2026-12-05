"""Assemble the November 3 daily briefing from saved research and audited prices."""
from __future__ import annotations
from market_analysis.reports.context import money, pct, records as read_csv
from market_analysis.storage import copy_artifact


from market_analysis.reports.recipe_replay import publish_recipe, replay_job


@replay_job('daily-2026-11-03', 'output/runs/daily/2026-11-03')
def main(work):
    import hashlib
    import json

    FOLDER = work
    OUTPUT = work / "daily_market_report_2026-11-03.md"
    prices = {r["symbol"]: r for r in read_csv(FOLDER / "price_snapshot.csv")}
    bench = {r["symbol"]: r for r in read_csv(FOLDER / "benchmark_snapshot.csv")}
    order = ["FN", "AEHR", "AMZN", "CNC", "LLY", "COHR", "ORCL", "XOM", "LITE", "MRVL"]
    assert set(prices) == set(order) - {"LITE"}
    assert all(r["date"] == "2026-11-02" for r in prices.values())
    copy_artifact(FOLDER / "lite_last_valid/charts/LITE_daily.png", FOLDER / "charts/LITE_daily.png")
    lite_bars = read_csv(FOLDER / "LITE_unvalidated_provider.csv")
    lite_closes = [float(r["Close"]) for r in lite_bars]
    lite_previous, lite_close = lite_closes[-2:]
    assert lite_bars[-1]["Date"].startswith("2026-11-02")
    prices["LITE"] = {
        "symbol": "LITE",
        "date": "2026-11-02",
        "close": lite_close,
        "day_change_pct": (lite_close / lite_previous - 1) * 100,
        "ma20": sum(lite_closes[-20:]) / 20,
        "ma200": sum(lite_closes[-200:]) / 200,
        "image": str(FOLDER / "charts/LITE_daily.png"),
    }

    def bclose(symbol):
        return float(bench[symbol]["close"])

    def bchange(symbol):
        return float(bench[symbol]["day_change_pct"])

    def ma(symbol, days):
        return float(prices[symbol][f"ma{days}"])

    def tech(symbol):
        row = prices[symbol]
        return (
            f"**Price facts - Nov 2:** {money(row['close'])} ({pct(row['day_change_pct'])}); "
            f"20-day SMA {money(row['ma20'])}; 200-day SMA {money(row['ma200'])}."
        )

    def bar_info(symbol):
        rows = read_csv(FOLDER / f"{symbol}_daily_source.csv")
        last = rows[-1]
        volume_average = sum(float(r["Volume"]) for r in rows[-21:-1]) / 20
        return dict(
            high=float(last["High"]),
            low=float(last["Low"]),
            volume_ratio=float(last["Volume"]) / volume_average,
        )

    bars = {symbol: bar_info(symbol) for symbol in order if symbol != "LITE"}
    qqq_ma200 = float(bench["QQQ"]["ma200"])
    soxx_ma200 = float(bench["SOXX"]["ma200"])
    qqq_distance = (bclose("QQQ") / qqq_ma200 - 1) * 100
    yield_change = (bclose("^TNX") - float(bench["^TNX"]["previous_close"])) * 100
    deal_value = 4.5 * float(prices["MRVL"]["close"])
    deal_discount = (1 - lite_close / deal_value) * 100
    sections = [
        f"""# Daily market report - 3 November 2026

**Next U.S. session:** Tuesday, November 3, 09:30-16:00 EST / November 3, 22:30-November 4, 05:00 HKT.  
**Research window:** November 2, 08:30-November 3, 08:30 HKT; latest saved export 08:25 HKT. Prices are November 2 regular-session closes, before that evening's earnings reactions.

**My judgment:** The broad AI trade remains weak. Prioritize post-earnings confirmation in FN/AEHR and AMZN's relative strength; keep healthcare alternatives ready. A low price alone is insufficient evidence of a turn.

## What the market cares about

| Market / proxy | Nov 2 close | Session change |
|---|---:|---:|
| S&P 500 | {bclose('^GSPC'):,.2f} | {pct(bchange('^GSPC'))} |
| Nasdaq-100 | {bclose('^NDX'):,.2f} | {pct(bchange('^NDX'))} |
| QQQ | {money(bclose('QQQ'))} | {pct(bchange('QQQ'))} |
| SOXX | {money(bclose('SOXX'))} | {pct(bchange('SOXX'))} |
| VIX | {bclose('^VIX'):.2f} | {pct(bchange('^VIX'))} |
| U.S. 10-year yield | {bclose('^TNX'):.3f}% | {yield_change:+.1f} basis points |
| XLK / technology | {money(bclose('XLK'))} | {pct(bchange('XLK'))} |

Price source: [Yahoo Finance historical data][yahoo]. QQQ finished only **{qqq_distance:.2f}% above its {money(qqq_ma200)} 200-day SMA**; SOXX remains below its **{money(soxx_ma200)}** 200-day SMA. A sustained technology recovery is unconfirmed.

**1. Financing and forced selling.** Oracle reportedly filed for **$10B of common-stock issuance**; a filing is not a completed raise. Invest No Bullshit says focus has shifted toward funding the buildout. Its cited Nomura model maps a hypothetical **1% / 2% S&P decline to $35.6B / $110.1B of mechanical outflows**; these are modeled sensitivities, not observed selling. Citrini's October 31 liquidity note remains useful background on crowded-factor unwinds. [Oracle headline][orcl-issue] | [INB, Nov 2][inb2] | [Citrini][cit-liquidity]

**2. Optics earnings are strong, but transaction terms dominate.** Saved sources report FN revenue **$1.475B, +51%**, and LITE revenue **$1.26B, +136.5%**. The announced exchange is **4.5 MRVL shares per LITE share**, with H1 2028 targeted closing. At MRVL's November 2 close, that implies **{money(deal_value)}** per LITE share, versus the original **$1,132** reference. This is floating stock consideration, not a cash floor. [Gaetano/FN][fn] | [Gaetano/LITE][lite-result] | [Semi Doped][semi-daily]

**3. Election, energy and permits can change the timing of returns.** The saved calendar has U.S. midterms on **November 3**. SemiAnalysis models **62.2 GW of U.S. additions in 2028**, mostly unstarted, with Texas nearly **30%**; these are forecasts. Meanwhile, XLE fell **{abs(bchange('XLE')):.2f}%** on November 2. Treat Iran diplomacy and any military escalation as competing scenarios, not a settled oil direction. [Election/earnings calendar][calendar] | [SemiAnalysis preview][semi-permits] | [Hansen's Nov 2 update][hansen]

**Next-session scenarios - my assessment, not measured probabilities:**

| Scenario | Qualitative likelihood | Evidence to require |
|---|---|---|
| Choppy trading with failed breakout attempts | Most likely; medium conviction | Weak SOXX and rising VIX persist; use smaller initial positions. |
| Tradable relief rally | Plausible; medium-low conviction | QQQ holds/reclaims {money(qqq_ma200)} and post-earnings leaders hold their opening ranges. |
| Further downside | Plausible; medium conviction | QQQ loses its 200-day average and bounces fail; cancel untriggered buys. |

## Sector priorities and proposed actions

| Priority sector | Hard evidence | What to do with it |
|---|---|---|
| **1. Healthcare / managed care** | XLV **{pct(bchange('XLV'))}**, versus XLK **{pct(bchange('XLK'))}**. INB highlights CNC and LLY. | Watch CNC for election-sensitive recovery and LLY for a pullback that holds. Neither is an automatic election bet. |
| **2. Optics / semiconductor test** | SOXX **{pct(bchange('SOXX'))}**. FN and AEHR reported after the cash close; LITE reported early alongside its deal. | Demand confirmation is stronger than the sector chart. Prioritize FN/AEHR opening-range tests; monitor COHR's independent-supplier thesis. |
| **3. Energy** | XLE **{pct(bchange('XLE'))}**; XOM **{pct(prices['XOM']['day_change_pct'])}**. INB cites XOM production around **4.5M boe/day**. | Keep XOM as a conditional geopolitical hedge. Falling energy shares weaken the immediate entry case. |

**Calendar to prepare for:** The saved P Equity calendar lists **AMD, ANET, ALAB and SMCI after Tuesday's close**, COHR on Wednesday and AAOI on Thursday. These are published-calendar claims, not freshly verified schedules. LITE already reported on Monday; its old Thursday slot is superseded. INB lists September JOLTS on Tuesday; **10:00 EST corresponds to 23:00 HKT**. Later-week payroll estimates differ across saved calendars (**63K vs 65K**); no consensus figure is assumed here. [Calendar][calendar] | [INB][inb2]

### Proposed actions for November 3

1. **First priority: FN and AEHR.** Let the first 30 minutes establish an opening range. Consider an initial entry only after a break and successful retest of that range's high while holding VWAP. If that support fails, abandon the setup.
2. **Second priority: AMZN, CNC and LLY.** Use the ticker-specific confirmation levels below. AMZN has the strongest immediate relative-price signal; CNC and LLY supply healthcare alternatives.
3. **Keep COHR, ORCL and XOM conditional.** Wait for price confirmation; account for COHR's approaching earnings, ORCL's financing overhang and XOM's dependence on oil headlines.
4. **Treat LITE/MRVL as one correlated deal exposure.** Wait for stabilization; the exchange ratio does not guarantee convergence. Reduce unresolved positions before carrying election exposure overnight.

## Top 10 stocks for the coming trading day

Ranked by usefulness for the next session. **Setup confidence concerns the evidence for the proposed setup; it is not a numerical probability that the stock rises.** Entry/failure conditions below are my rules. Charts sit immediately below each ticker.
"""
    ]
    profiles = {
        "FN": dict(
            name="Fabrinet",
            confidence="Medium",
            facts="Gaetano's saved earnings highlights report Q1 revenue **$1.475B (+51% YoY)**, adjusted EPS **$4.34**, and Q2 revenue guidance **$1.60-1.65B** versus **$1.48B** consensus. These are reported results and guidance, respectively. [Gaetano][fn]",
            judgment="My first post-earnings candidate: the beat and stronger guide create a fresh test of demand. Its pre-release chart remains in a downtrend, so buying a gap without support would front-run the evidence.",
            setup="Use the 30-minute opening-range break/retest and VWAP rule above. A break back below the new range invalidates the intraday setup; Monday's close is not a post-earnings entry quote.",
        ),
        "AEHR": dict(
            name="Aehr Test Systems",
            confidence="Medium-low",
            facts="The saved earnings card quoted by Damnang reports revenue **$33.0M vs $27.1M** expected, adjusted EPS **$0.28 vs $0.11**, bookings **$46.7M**, effective backlog **$109.3M**, and FY27 revenue guidance **$150M**. The card is incomplete; its remaining wording is not inferred. [Damnang's saved card][aehr]",
            judgment="A strong reported beat makes it worth preparing, but the price is far below its moving averages. This is a possible countertrend trade, with lower confidence than FN because the saved source is incomplete.",
            setup="Require the same opening-range/VWAP confirmation as FN. Reject a failed opening-range breakout; do not assume the earnings headline has repaired the longer downtrend.",
        ),
        "AMZN": dict(
            name="Amazon",
            confidence="Medium",
            facts="Gaetano reports AWS quarterly revenue **$46B (+39%)**, while trailing-year FCF was **-$42.4B**; management expects more 2027 capex. The cash-flow period differs from the AWS quarter. [Gaetano, Nov 2][gaetano-week]",
            judgment="The cleanest relative-strength candidate in this list: a positive session and a recovered 200-day average distinguish it from the semiconductor selloff. The funding burden still limits conviction.",
        ),
        "CNC": dict(
            name="Centene",
            confidence="Medium-low",
            facts="INB reports Q3 revenue **$50.65B**, adjusted EPS **$0.58**, health-benefits ratio **92.7%**, an FY adjusted-EPS floor raised above **$5.20**, and roughly **$1.1B** debt reduction since June. ACA-subsidy restoration is a political scenario. [INB, Nov 2][inb2]",
            judgment="A useful healthcare recovery candidate, although Monday's loss shows that defensive-sector status alone is insufficient. A favorable election result would not itself restore subsidies.",
        ),
        "LLY": dict(
            name="Eli Lilly",
            confidence="Medium",
            facts="INB reports Q3 revenue **$24.397B (+39%)**, volume **+53%**, realized prices **-15%**, and sales guidance raised to **$91-92B**. Its November 2 note keeps LLY among the weekly focus names. [INB results, Oct 30][inb30] | [INB, Nov 2][inb2]",
            judgment="The strongest underlying trend among these ten, but it remains extended above the 20-day average. Prefer a controlled pullback and successful hold rather than paying up for defensive momentum.",
        ),
        "COHR": dict(
            name="Coherent",
            confidence="Low before earnings",
            facts="Gaetano cites management's path toward a **$3B-plus quarter by June 2027**. Damnang thinks a prolonged MRVL/LITE review could lead customers to qualify COHR as an alternative; that customer-transfer thesis is speculation, not announced orders. [Gaetano][gaetano-week] | [Damnang][damnang-deal]",
            judgment="The most interesting alternative-supplier candidate, but both trend and near-term earnings timing argue for patience. New orders and margin improvement would be better evidence than takeover sympathy.",
        ),
        "ORCL": dict(
            name="Oracle",
            confidence="Low",
            facts="A saved headline says Oracle **filed to offer $10B of common stock**. Gaetano reports management targets positive FCF in H2 FY2028 and at least **$30B in FY2029**; those are targets. [Equity filing headline][orcl-issue] | [Gaetano][gaetano-week]",
            judgment="The stock has reached Gaetano's earlier $115-125 area, but the financing-driven decline has not stabilized. I would wait for a reversal to hold before treating the valuation argument as actionable.",
        ),
        "XOM": dict(
            name="Exxon Mobil",
            confidence="Low-medium",
            facts="INB reports approximately **4.5M boe/day** of Q3 production and highlights integrated upstream, refining, LNG and chemicals exposure. Hansen's November 2 update described oil easing while Iran diplomacy continued. [INB][inb2] | [Hansen][hansen]",
            judgment="A conditional hedge against renewed supply disruption, rather than my base-case long. Monday's sharp decline means a bullish geopolitical view still needs price confirmation.",
        ),
        "LITE": dict(
            name="Lumentum",
            confidence="Low",
            facts=f"Gaetano's saved card reports revenue **$1.26B (+136.5%)**, adjusted EPS **$4.57**, and adjusted operating margin **42.3%**. The deal offers **4.5 MRVL shares**, implying **{money(deal_value)}** at Monday's MRVL close; LITE's reported close is **{deal_discount:.2f}% below** that value. That discount is not a guaranteed return. [Gaetano][lite-result] | [Semi Doped][semi-daily]",
            judgment="The earnings case is strong, but the fixed exchange ratio makes MRVL's price and a long approval process central to valuation. I would not use the original $1,132 deal reference as a floor.",
            setup="Wait for both deal stocks to stabilize and for a valid price range to become available. No numeric intraday trigger or failure level is supplied from the inconsistent November 2 candle.",
        ),
        "MRVL": dict(
            name="Marvell Technology",
            confidence="Low",
            facts="Semi Doped reports an all-stock Lumentum deal, approximately **67% / 33%** ownership for existing MRVL/LITE holders, over **$1B** expected cost synergies and H1 **2028** targeted closing. Synergies and EPS accretion are company expectations. [Semi Doped][semi-daily]",
            judgment="Watch the acquirer to judge whether the market accepts the transaction. The loss of the 200-day average and renewed selling put stabilization ahead of immediate buying.",
        ),
    }
    for rank, symbol in enumerate(order, 1):
        p = profiles[symbol]
        sections.append(
            f"\n### {rank}. {symbol} - {p['name']}\n\n![{symbol} daily notebook chart]({FOLDER / 'charts' / (symbol + '_daily.png')})\n"
        )
        if symbol == "LITE":
            sections.append(
                "\n**Chart exception:** Candles and chart indicators end **October 30**. The November 2 bar failed OHLC validation (open $802.55 exceeded high $800.12); no values were altered. The close and SMA calculations below use the provider's closing-price series only.\n"
            )
        sections.append("\n" + tech(symbol) + "\n")
        if symbol != "LITE":
            info = bars[symbol]
            sections.append(
                f"\n**Range / activity:** November 2 low-high **{money(info['low'])}-{money(info['high'])}**; volume **{info['volume_ratio']:.2f}x** the preceding 20-session mean.\n"
            )
        sections.append(f"\n**Fundamentals - saved-source facts / forecasts:** {p['facts']}\n")
        sections.append(f"\n**My judgment - setup confidence: {p['confidence']}.** {p['judgment']}\n")
        setup = p.get("setup")
        if setup is None:
            info = bars[symbol]
            if symbol == "AMZN":
                setup = f"Require the {money(ma(symbol,200))} 200-day area to hold, then a break/retest of Monday's {money(info['high'])} high. Failure back through {money(info['low'])}, Monday's low, invalidates this setup."
            elif symbol == "CNC":
                setup = f"Require a reclaim of the {money(ma(symbol,20))} 20-day average that holds on a retest. Losing Monday's {money(info['low'])} low invalidates the recovery setup."
            elif symbol == "LLY":
                setup = f"Look for support above Monday's {money(info['low'])} low, followed by a reclaim of {money(info['high'])}. Failure below that low cancels the immediate continuation setup."
            elif symbol == "MRVL":
                setup = f"First require a reclaim and hold of the {money(ma(symbol,200))} 200-day average. A fresh break below {money(info['low'])} defeats the immediate stabilization case."
            else:
                setup = f"Require Monday's {money(info['high'])} high to be reclaimed and held before considering an entry. Failure below {money(info['low'])}, Monday's low, cancels that reversal setup."
                if symbol == "COHR":
                    setup += " Reassess after the scheduled Wednesday earnings; holding through results is a separate decision."
        sections.append("\n**Entry / failure - my conditional plan:** " + setup + "\n")
    sections.append(
        """
## Three priority readings

1. **[Invest No Bullshit - After the Scare, November 2][inb2].** Start with market structure, nonlinear Nomura flow estimates, healthcare and energy focus names. Its technical charts describe Friday, not Monday's close.
2. **[Semi Doped - Daily Update, November 2][semi-daily].** Read for the MRVL/LITE exchange ratio, closing timetable and optical supply-chain implications. Separate the company-announced terms from the authors' industry interpretation.
3. **[Gaetano - FN earnings highlights][fn].** The fastest route to the reported **51% revenue growth** and **$1.60-1.65B** next-quarter guide. The saved card is truncated after visible financial highlights; use the original URL for remaining context.

### Methodology, coverage and limits

**Research basis:** Saved Markdown from all nine requested folders; no new article/post content is included. New price history was fetched separately for the charts. Fundamental figures are source-reported, not independently audited. Older company results and Citrini/SemiAnalysis background are dated where used; a stale folder is not evidence that nothing happened.

**Coverage:** tech_investment_tweets through Nov 3, 08:17 HKT; general_substack through 08:25; Patreon through 08:17; Gaetano chat through 08:19. The latest tech_investment_2 export ends Nov 2, 21:13 HKT and macro export ends 21:21. Citrini's latest saved substantive notes are Oct 31; Feedly's latest summary export ends Oct 29, 07:15. The dedicated SemiAnalysis refresh found no new post; its newer permitting article was available in general_substack as a paid preview. No gated text was inferred.

**Incomplete captures:** Several tech-list detail pages were unresolved. For FN, AEHR and LITE, only visible financial figures preserved in Markdown are used; incomplete surrounding text is not reconstructed. AEHR's ambiguous last income-guidance line is omitted. The Oracle headline establishes a reported filing, not a completed issuance. The daily report does not assume an election winner or a confirmed Iran agreement.

**Prices and charts:** Nine unaltered notebook charts use completed November 2 OHLCV; LITE uses the last valid chart through October 30 and is prominently marked. Its November 2 close is reported separately, with closing-series SMAs, while invalid high/open data are excluded from entry rules. The benchmark 10-year series is already expressed in percent. Continuous Brent prices cross a contract roll, so no daily Brent percentage return is quoted. All stock prices and trade levels are USD; boe/day means barrels of oil equivalent per day.

**Execution and interpretation:** Report tickers use a separate CSV; the saved notebook and personal watchlist were not changed. Chart mode is standard: daily candles, moving averages, volume, latest completed close/date; no entry/failure lines. SMA means simple moving average; VWAP is volume-weighted average price. Opening-range triggers become known only after the session starts. Qualitative scenario likelihoods and setup confidence are my judgment, not calibrated odds. This is a preparation watchlist, not ten unconditional buy instructions; gaps can bypass a failure level.
"""
    )
    urls = {
        "yahoo": "https://finance.yahoo.com/quote/QQQ/history/",
        "orcl-issue": "https://x.com/negligible_cap/status/2117244742883041681",
        "inb2": "https://www.patreon.com/investnobullshit/posts/mei-gu-ri-bao-2-174155673",
        "inb30": "https://www.patreon.com/investnobullshit/posts/mei-gu-ri-bao-yi-173833476",
        "cit-liquidity": "https://substack.com/chat/group/a1354d9a-cddf-488d-933f-9d1f72b91927/post/5270ecb4-2b12-4c6e-8636-0c00c55ecc5c",
        "fn": "https://x.com/Gaetano2026/status/2117368625040662590",
        "aehr": "https://x.com/damnang2/status/2117368858520789102",
        "lite-result": "https://x.com/Gaetano2026/status/2117253406629007819",
        "semi-daily": "https://daily.semidoped.com/p/daily-update-november-2nd-2026",
        "calendar": "https://pequityresearch.substack.com/p/speedrun-upcoming-events-this-week-c0f",
        "semi-permits": "https://newsletter.semianalysis.com/p/the-datacenter-backlash-goes-bipartisan",
        "hansen": "https://x.com/Ole_S_Hansen/status/2117144450090549297",
        "gaetano-week": "https://gaetanoresearch.substack.com/p/optical-earnings-ai-spending-and",
        "damnang-deal": "https://x.com/damnang2/status/2117341135647752491",
    }
    sections.append("\n" + "\n".join(f"[{key}]: {value}" for key, value in urls.items()) + "\n")
    text = "".join(sections)
    OUTPUT.write_text(text)
    audit = dict(
        report=str(OUTPUT),
        session="2026-11-03",
        price_session="2026-11-02",
        research_window_hkt=["2026-11-02T08:30:00+08:00", "2026-11-03T08:30:00+08:00"],
        ranked_tickers=order,
        reading_list_count=3,
        original_source_urls=urls,
        chart_exception=json.loads((FOLDER / "price_data_exception.json").read_text()),
        charts={
            symbol: dict(
                path=str(FOLDER / f"charts/{symbol}_daily.png"),
                sha256=hashlib.sha256((FOLDER / f"charts/{symbol}_daily.png").read_bytes()).hexdigest(),
                last_ohlc_date="2026-10-30" if symbol == "LITE" else "2026-11-02",
            )
            for symbol in order
        },
        lite_implied_consideration=deal_value,
        lite_discount_to_implied_pct=deal_discount,
    )
    (FOLDER / "report_inputs.json").write_text(json.dumps(audit, indent=2) + "\n")
    print(publish_recipe(work, OUTPUT, family="daily", edition="2026-11-03", title="daily-market-report"))
    print(f"{len(text.split())} words; {len(order)} charts; {len(urls)} original web sources")


if __name__ == "__main__":
    raise SystemExit(main())
