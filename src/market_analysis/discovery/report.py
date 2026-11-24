"""Local report views, immutable chart annotations and prospective level tracking."""
from collections import defaultdict
import heapq
from html import escape
import json

import pandas as pd

from ..charts import plot_research_period, plotting
from .inputs import date, decode_price, identify, read_json
from .settings import HORIZONS
from .technical import technical_frame


FILTERS = ("market", "asset_type", "sector", "industry", "cap_band", "horizon", "setup", "window", "evidence_status")
PERCENT = {"coverage", "return", "relative_return", "median_return", "equal_weight_return", "cap_weight_return",
           "advancing", "outperforming", "sector_coverage", "industry_coverage", "cap_coverage", "breakout",
           "breakdown", "reclaim", "high_volume_advancing", "high_volume_declining", "top_three_absolute_contribution",
           "one_week_return", "one_month_return"}


def display(key, value):
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, (list, dict)):
        return ", ".join(str(x) for x in value) if isinstance(value, list) else json.dumps(value, ensure_ascii=False)
    if isinstance(value, float):
        return f"{value:+.1%}" if key in PERCENT else f"{value:.3f}"
    return str(value)


def _links(parent, links):
    return " ".join(f'<a href="{escape(prefix, quote=True)}">{escape(name)}</a>' for name, prefix in links)


def research_charts(settings, folder, queue, pinned, clock, calendars, plans=None):
    if not queue:
        return {}
    directory = folder / "charts"
    directory.mkdir()
    links = {}
    for candidate in queue:
        symbol, timeframe = candidate["symbol"], candidate["timeframe"]
        source = pinned[symbol]
        item = identify(symbol, source["metadata"])
        expected = pd.Timestamp(calendars[item.market]["latest_session"])
        raw = decode_price(settings, item, source)
        bars, _ = technical_frame(settings, item, raw, clock, expected, timeframe)
        event = pd.Timestamp(candidate["period"])
        if event not in bars.index:
            continue
        dates = bars.tail(100 if timeframe == "daily" else 65).index
        relevant = plans.get(candidate["id"], {}) if plans else {}
        factor = candidate["trigger_adjusted"] / candidate["entry_trigger"]
        level_data = [
            ("Trigger", candidate["trigger_adjusted"], "resistance"),
            ("Structural invalidation", candidate["invalidation_adjusted"], "support"),
        ]
        if relevant.get("status") == "ready":
            level_data.extend([("Protective stop", candidate["protective_stop"] * factor, "support"),
                               ("Reviewed objective", relevant["target"] * factor, "resistance")])
        marker_kind = "signal" if candidate["state"] == "confirmed" else "reference"
        request = {"symbol": symbol, "label": f"{candidate['horizon']} · {candidate['setup'].replace('_',' ')}",
                   "id": candidate["id"], "timezone": item.timezone, "basis": "adjusted structure",
                   "unit": item.currency, "display_start": date(dates[0]), "display_end": date(dates[-1]),
                   "measurement_label": f"{candidate['state']} on {candidate['event_date']}",
                   "overlays": [], "panels": ["Volume"], "thresholds": [],
                   "markers": [{"date": date(event), "y": bars.at[event, "Close"], "kind": marker_kind,
                                "text": "Frozen setup observation"}],
                   "price_levels": [{"label": label, "price": level, "side": side} for label, level, side in level_data]}
        figure = plot_research_period(bars, request, dates=dates)
        path = directory / f"{candidate['id']}.png"
        try:
            figure.savefig(path, dpi=120, facecolor=figure.get_facecolor())
        finally:
            plotting().close(figure)
        links[candidate["id"]] = path.relative_to(folder).as_posix()
    return links


def observe_plan(bars, plan):
    """Record daily level observations; all fills and intraday order stay unknown."""
    entered, latest = False, None
    for stamp, bar in bars.iterrows():
        entry = bar["Low"] <= plan["max_chase"] and bar["High"] >= plan["entry_trigger"]
        stop = bar["Low"] <= plan["protective_stop"]
        target = bar["High"] >= plan["target"]
        if (entered and stop and target) or (entry and (stop or target) and not entered):
            return {"status": "ambiguous_daily_order", "date": date(stamp), "entry_touched": entry,
                    "stop_touched": stop, "target_touched": target}
        if entered and (stop or target):
            return {"status": "stop_level_observed" if stop else "target_level_observed", "date": date(stamp)}
        if not entered and stop:
            return {"status": "invalidated_before_trigger", "date": date(stamp)}
        if not entered and entry:
            entered, latest = True, date(stamp)
    return {"status": "entry_range_observed" if entered else "pending", "date": latest}


def track_previous(settings, cutoff, pinned, previous, candidates, observations, alerts, relationships):
    result = {"new_candidates": [], "failed_candidates": [], "plan_observations": [],
              "new_divergences": [], "relationship_follow_through": []}
    if previous is None:
        return result
    old = read_json(previous / "candidates.json")
    before = {(c["symbol"], c["horizon"], c["setup"]) for c in old}
    result["new_candidates"] = [c["id"] for c in candidates if (c["symbol"], c["horizon"], c["setup"]) not in before]
    for c in old:
        current = observations.get(c["symbol"], {})
        if current.get("status") == "fresh" and current["close"] < c["structural_invalidation"]:
            result["failed_candidates"].append({"id": c["id"], "symbol": c["symbol"], "horizon": c["horizon"],
                                                 "reason": "Close below frozen invalidation; check subsequent split history"})
    old_alerts = {a["id"] for a in read_json(previous / "divergences.json")}
    result["new_divergences"] = [a["id"] for a in alerts if a["id"] not in old_alerts]
    prior_changes = read_json(previous / "relationship_changes.json")
    current = {(r["left"], r["right"], r["kind"]): r for r in relationships}
    for old_change in prior_changes:
        key = old_change["left"], old_change["right"], old_change["kind"]
        revised = current.get(key)
        if revised:
            advanced = revised["recent"]["end"] != old_change["recent"]["end"]
            status = ("alert_persists_in_overlapping_window" if advanced and
                      (revised["delta"] > 0) == (old_change["delta"] > 0) else "pending_or_reversed")
            revised["follow_through"] = status
            result["relationship_follow_through"].append({"left": key[0], "right": key[1], "status": status})
    revisions = sorted((path for run in settings.runs.glob("*/publications") for path in run.glob("*/manifest.json")
                        if not path.parent.name.startswith(".")), reverse=True)
    tracked, decoded = set(), {}
    from .run import rule_clock

    clock = rule_clock(settings, cutoff)
    for manifest_path in revisions:
        plan_path = manifest_path.parent / "plans.json"
        if not plan_path.exists():
            continue
        for p in read_json(plan_path):
            key = p["symbol"], p["horizon"]
            if key in tracked or p["status"] != "ready" or pd.Timestamp(p["published_at"]) >= cutoff:
                continue
            tracked.add(key)
            source = pinned.get(p["symbol"])
            if source is None:
                continue
            try:
                item = identify(p["symbol"], source["metadata"])
                last = clock.latest_completed(item.market)
                if item.symbol not in decoded:
                    decoded[item.symbol] = decode_price(settings, item, source)
                frame = decoded[item.symbol].loc[p["effective_session"]:min(date(last), p["expiry_session"])]
                eligible = clock.sessions(item.market, pd.Timestamp(p["effective_session"]),
                                          min(last, pd.Timestamp(p["expiry_session"])))
                if frame["Stock Splits"].gt(0).any() or len(eligible.difference(frame.index)):
                    outcome = {"status": "manual_review_split_or_missing_session"}
                else:
                    outcome = observe_plan(frame, p)
                    if outcome["status"] in {"pending", "entry_range_observed"} and date(last) > p["expiry_session"]:
                        outcome["status"] = "expired" if outcome["status"] == "pending" else "time_reassessment_due"
                result["plan_observations"].append({"symbol": p["symbol"], "horizon": p["horizon"],
                                                     "id": p["id"], **outcome})
            except (OSError, ValueError, KeyError, IndexError) as exc:
                result["plan_observations"].append({"symbol": p["symbol"], "horizon": p["horizon"],
                                                     "id": p["id"], "status": "unresolved", "reason": str(exc)})
    return result


def _section(title, rows, columns, link=None, colored=(), *, searchable=False):
    selected = []
    for row in rows:
        filters = [row.get(k) for k in FILTERS]
        values = [display(k, row.get(k)) for k in columns]
        heat = [row.get(k) if k in colored else None for k in columns]
        attachment = row.get("chart")
        selected.append([filters, values, heat, attachment])
    labels = [k.replace("_", " ").title() for k in columns]
    return {"title": title, "columns": labels, "rows": selected, "link": link, "searchable": searchable}


def render_html(folder, title, subtitle, sections, links=()):
    data = json.dumps(sections, ensure_ascii=False, allow_nan=False).replace("<", "\\u003c")
    filters = json.dumps(FILTERS)
    navigation = _links(folder, links)
    html = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
:root{color-scheme:dark;--bg:#111820;--panel:#19232e;--line:#354555;--ink:#eef3f8;--muted:#b4c2cf;--link:#9ed5ff}
*{box-sizing:border-box}body{font:15px system-ui,sans-serif;color:var(--ink);background:var(--bg);margin:0}
main{max-width:1560px;margin:auto;padding:28px clamp(14px,3vw,45px)}h1{font-size:clamp(26px,4vw,40px);margin:0 0 8px}h2{font-size:20px;margin:0}
p{color:var(--muted)}a{color:var(--link)}nav{display:flex;flex-wrap:wrap;gap:16px}
#filters{display:flex;flex-wrap:wrap;gap:10px;margin:24px 0}label{display:grid;gap:4px;font-size:12px;color:var(--muted)}
select,button,input{background:var(--panel);color:var(--ink);border:1px solid var(--line);padding:6px 9px;border-radius:4px}
section{background:var(--panel);border:1px solid var(--line);border-radius:7px;margin:14px 0;padding:14px}
.heading,.pager{display:flex;gap:12px;align-items:center;flex-wrap:wrap;margin:5px 0 12px}
.scroller{overflow:auto}table{border-collapse:collapse;min-width:100%;text-align:left;font-variant-numeric:tabular-nums}
th,td{padding:7px 9px;border-bottom:1px solid var(--line);vertical-align:top}th{font-size:12px;color:var(--muted)}
td{min-width:72px;max-width:400px;overflow-wrap:anywhere}.pager{margin:12px 0 0}button:disabled{opacity:.45}
</style></head><body><main><h1>__TITLE__</h1><p>__SUBTITLE__</p><nav>__NAV__</nav><div id="filters"></div><div id="sections"></div>
<script type="application/json" id="data">__DATA__</script><script>
const sections=JSON.parse(document.getElementById('data').textContent), filters=__FILTERS__;
const filterBox=document.getElementById('filters'), host=document.getElementById('sections');
const create=(tag,parent,text)=>{const e=document.createElement(tag); if(text!==undefined)e.textContent=text; parent.append(e); return e};
const selects=filters.map((name,index)=>{
  const label=create('label',filterBox,name.replaceAll('_',' ')), select=create('select',label);
  const values=new Set(); sections.forEach(s=>s.rows.forEach(r=>{if(r[0][index]!=null && r[0][index]!=='')values.add(r[0][index])}));
  create('option',select,'All').value=''; [...values].sort((a,b)=>String(a).localeCompare(String(b),undefined,{numeric:true}))
    .forEach(value=>{create('option',select,value).value=value});
  return select;
});
const views=sections.map(section=>{
  const wrap=create('section',host), heading=create('div',wrap); heading.className='heading';
  create('h2',heading,section.title);
  if(section.link){const link=create('a',heading,'Records'); link.href=section.link}
  let search=null;
  if(section.searchable){const label=create('label',heading,'Filter by symbol or name');search=create('input',label);search.type='search'}
  const scroller=create('div',wrap); scroller.className='scroller'; const table=create('table',scroller);
  const header=create('tr',create('thead',table)); section.columns.forEach(name=>create('th',header,name));
  if(section.rows.some(r=>r[3]))create('th',header,'Chart');
  const body=create('tbody',table), pager=create('div',wrap); pager.className='pager';
  const prev=create('button',pager,'Previous'), next=create('button',pager,'Next'), status=create('span',pager);
  status.setAttribute('aria-live','polite');
  const view={section,body,prev,next,status,search,page:0}; prev.onclick=()=>{view.page--;show(view)};
  if(search)search.oninput=()=>{view.page=0;show(view)};
  next.onclick=()=>{view.page++;show(view)}; return view;
});
function show(view){
  const {section,body,prev,next,status,search}=view, term=search?.value.trim().toLowerCase(), visible=section.rows.filter(
    row=>(!term || row[1].slice(0,2).some(value=>value.toLowerCase().includes(term))) &&
    selects.every((s,i)=>!s.value || row[0][i]==null || row[0][i]==='' || String(row[0][i])===s.value));
  const size=35,start=view.page*size; body.replaceChildren();
  for(const row of visible.slice(start,start+size)){
    const tr=create('tr',body);
    row[1].forEach((value,i)=>{const td=create('td',tr,value), n=row[2][i]; if(n!==null){
      const shade=Math.min(.62,.14+.48*Math.abs(n)); td.style.background=n>=0?
        'rgba(40,131,107,'+shade+')':'rgba(185,62,72,'+shade+')';
    }});
    if(row[3]){const a=create('a',create('td',tr),'Open');a.href=row[3]}
  }
  prev.disabled=view.page===0; next.disabled=start+size>=visible.length;
  status.textContent=visible.length? (start+1)+'–'+Math.min(start+size,visible.length)+' of '+visible.length:'No matching records';
}
selects.forEach(s=>s.onchange=()=>views.forEach(v=>{v.page=0;show(v)})); views.forEach(show);
</script></main></body></html>"""
    for token, value in {
        "__TITLE__": escape(title), "__SUBTITLE__": escape(subtitle), "__NAV__": navigation,
        "__DATA__": data, "__FILTERS__": filters,
    }.items():
        html = html.replace(token, value)
    (folder / "index.html").write_text(html, encoding="utf-8")


def create_briefing(folder, cutoff, coverage, group_rows, relations, relation_changes, learned, alerts, clusters,
                    queue, changes, benchmarks, observations=None):
    scope = {"us_large_cap": "US-listed stocks with verified capitalization above US$10 billion",
             "us_listed": "US-listed stocks and ETFs",
             "full_cache": "Full cached universe"}[coverage["scope"]]
    raw_heat = ("pearson", "spearman", "market_adjusted")
    market_map = [row for row in group_rows if row["level"] in {"sector_size", "industry_size"}]
    coverage_rows = [{"market": name.split(":")[0], "status": name.split(":")[1], "count": count}
                     for name, count in coverage["markets"].items()]
    quality = coverage["pilot_coverage"]
    quality_rows = [{"measure": key, "coverage": value} for key, value in quality.items()]
    prominent = [change for change in relation_changes if change.get("prominent")]
    listing = coverage.get("listing_scope")
    visible_relations = relations
    if listing:
        # Keep the offline HTML responsive for a full exchange universe.
        sections_by_window = defaultdict(list)
        for row in relations:
            rho = row["pearson"]
            if rho is not None and rho != 0:
                sections_by_window[row["kind"], row.get("sector", ""), row["window"], rho > 0].append(row)
        visible_relations = [row for key in sorted(sections_by_window)
                             for row in heapq.nlargest(20, sections_by_window[key], key=lambda r: abs(r["pearson"]))]
    sections = [
        _section("Coverage", coverage_rows, ("market", "status", "count"), "observations.json"),
        _section("Classification, capitalization and event coverage", quality_rows,
                 ("measure", "coverage"), "market_event_context.json"),
        _section("Sector and capitalization map", market_map,
                 ("market", "sector", "industry", "cap_band", "horizon", "usable", "count", "coverage",
                  "equal_weight_return", "cap_weight_return", "advancing"), "groups.json",
                 ("equal_weight_return", "cap_weight_return")),
        _section("Group comparisons", group_rows,
                 ("market", "asset_type", "level", "sector", "industry", "cap_band", "horizon", "status",
                  "count", "usable", "coverage", "industry_coverage", "median_return", "equal_weight_return",
                  "cap_weight_return", "advancing", "outperforming", "breakout", "breakdown", "reclaim",
                  "median_relative_volume", "high_volume_advancing", "high_volume_declining",
                  "top_three_absolute_contribution", "changes"), "groups.json"),
        _section("Return relationship highlights" if listing else "Return relationships", visible_relations,
                 ("market", "kind", "left", "right", "scope", "window", "coverage", "pearson", "spearman",
                  "market_adjusted", "pearson_without_influential", "reason"), "relationships.json", raw_heat),
        _section("Exploratory group correlation changes", prominent,
                 ("market", "left", "right", "delta", "adjusted_delta", "sign_change",
                  "adjusted_survives_influential_removal", "membership_changed", "follow_through"), "relationship_changes.json"),
        _section("Price-behavior groups", learned, ("market", "members", "sectors", "industries", "pair_count"), "price_groups.json"),
        _section("Individual divergences", alerts,
                 ("market", "symbol", "industry", "event_date", "kind", "direction", "high_volume_divergence",
                  "relative_volume", "volume_vs_market_median", "robust_deviations", "event_context", "follow_through"), "divergences.json"),
        _section("Industry clusters", clusters,
                 ("market", "industry", "start", "end", "direction", "members", "outsiders",
                  "outside_status", "spread", "follow_through"), "clusters.json"),
        _section("Leadership research", [{"status": "Follow-on research. The scan archives inputs for later studies."}], ("status",)),
        _section("Research queue", queue,
                 ("horizon", "symbol", "market", "asset_type", "sector", "industry", "setup", "state", "return",
                  "relative_return", "evidence_status"), "research_queue.json"),
        _section("Trade plans", [{"status": "Awaiting reviewed research evidence."}], ("status",)),
        _section("Changes since last run", [{"observation": label, "count": len(rows)} for label, rows in changes.items()],
                 ("observation", "count"), "changes.json"),
    ]
    if listing:
        lookup = [{**row, "one_week_return": row.get("returns", {}).get("5"),
                   "one_month_return": row.get("returns", {}).get("21")}
                  for row in sorted(observations.values(), key=lambda r: r["symbol"]) if row.get("asset_type") != "index"]
        sections[1:1] = [
            _section("Exchange listing coverage", [{"asset_and_status": key, "count": value}
                     for key, value in sorted(listing["by_asset_and_status"].items())], ("asset_and_status", "count"),
                     "listing_universe.json"),
            _section("Stock and ETF lookup", lookup, ("symbol", "name", "asset_type", "status", "date", "close",
                     "one_week_return", "one_month_return", "sector", "industry", "fund_structure", "reason"),
                     "observations.json", ("one_week_return", "one_month_return"), searchable=True),
        ]
    render_html(folder, "Market discovery", f"{scope}. Completed sessions as of {cutoff}. Current-cohort exploration · adjusted local returns.",
                sections, (("Briefing", "briefing.md"), ("Manifest", "manifest.json"),
                           ("Frozen inputs", "inputs.json"), ("All candidates", "candidates.json")))
    lines = ["# Market discovery briefing", "", f"{scope}. Completed sessions as of {cutoff}. Current-cohort exploration uses present cohort membership.",
             "", "## Coverage", "", *(f"- {name.title()}: {count:,}" for name, count in sorted(coverage["status"].items())),
             f"- Stock sector coverage: {coverage['classification']}.",
             f"- Stock industry coverage: {quality['industry_classified']}/{quality['stock_listings']} listings.",
             f"- Independent issuer count: {quality['independent_issuers']} across {quality['stock_listings']} listings.",
             f"- Capitalization session provenance: {quality['capitalization_session_provenance']}.",
             f"- Qualified sector × cap cells on the one-month horizon: {quality['qualified_sector_cap_cells']}.",
             f"- Event tag coverage: {quality['event_tag_counts']}.",
             f"- Opposite-direction sensitivity by absolute peer return: {quality['peer_move_sensitivity']}.", "",
             "## Market comparisons", ""]
    if listing:
        lines[3:3] = ["", f"{listing['tracked_listings']:,} listings were matched against the price cache. "
                      "The report includes missing histories and unresolved identities.", "",
                      *(f"- {key.replace(':', ' · ')}: {count:,}" for key, count in sorted(listing["by_asset_and_status"].items())),
                      f"- ETF exposures classified: {listing['etfs_with_exposure_classification']:,}.", "",
                      "[Official listing inputs and source revisions](listing_universe.json)", "",
                      "The HTML shows the strongest positive and negative relationships by comparison and window. "
                      "[All measured relationships](relationships.json)", ""]
    lines.extend(f"- {m}: {b['id']} ({b['kind'].replace('_', ' ')}, {b.get('session', 'session unavailable')})."
                 for m, b in sorted(benchmarks.items()))
    active = sorted([g for g in group_rows if g["status"] == "normal" and g["level"] == "sector" and g["horizon"] == "month"
                     and g["equal_weight_return"] is not None], key=lambda g: -g["equal_weight_return"])
    for group in active[:12]:
        lines.append(f"- {group['market']} {group['sector']}: {group['equal_weight_return']:+.1%} over "
                     f"{group['window']} sessions, with {group['usable']}/{group['count']} usable issuers.")
    lines.extend(["", "## Relationships and divergences", "",
                  f"{len(relations):,} window measurements, {len(prominent):,} visible group-level change diagnostics, "
                  f"{len(learned):,} price-behavior groups, {len(alerts):,} individual alerts, and {len(clusters):,} clusters.",
                  "Prominent group changes compare non-overlapping windows after market adjustment and removal of the most influential observation. Their thresholds describe effect sizes. Statistical significance was not tested.",
                  "", "## Research queue", ""])
    for h in HORIZONS:
        lines.extend([f"### {h.replace('_', ' ').title()}", ""])
        for c in [record for record in queue if record["horizon"] == h]:
            chart = f" [Chart]({c['chart']})." if c.get("chart") else ""
            lines.append(f"- **{c['symbol']}** · {c['setup'].replace('_', ' ')} · {c['state']}. {c['reason']}. "
                         f"Reference {c['close']:g} {c['currency']} on {c['close_date']}.{chart}")
        if not any(c["horizon"] == h for c in queue):
            lines.append("No qualifying technical candidates.")
        lines.append("")
    lines.extend(["## Evidence and plans", "", "Reviewed evidence is pending. A technical observation remains conditional.",
                  "", "[Open the local report](index.html)"])
    (folder / "briefing.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
