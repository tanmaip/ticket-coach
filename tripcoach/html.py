# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""summary.html for stages 2 and 3: one self-contained file each (Leaflet and its
CSS are embedded; only the map tiles need the internet)."""
from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any, Dict, List

ASSETS = Path(__file__).resolve().parent / "assets"
TILES = ("https://{s}.basemaps.cartocdn.com/light_all/{z}/{x}/{y}{r}.png",
         '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors &copy; '
         '<a href="https://carto.com/attributions">CARTO</a>')

STYLE = """
:root{--bg:#fff;--fg:#1d1d1f;--muted:#6e6e73;--line:#e5e5ea;--card:#f7f7f9}
@media (prefers-color-scheme:dark){:root{--bg:#141416;--fg:#f2f2f7;--muted:#a1a1a6;--line:#2c2c30;--card:#1c1c1f}}
*{box-sizing:border-box}body{margin:0;font:14px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;background:var(--bg);color:var(--fg)}
header{padding:16px 20px 8px}h1{font-size:20px;margin:0 0 4px}h2{font-size:16px;margin:24px 0 8px}
.sub{color:var(--muted)}main{padding:0 20px 40px;max-width:1200px}
#map{height:520px;border-radius:10px;border:1px solid var(--line)}
table{border-collapse:collapse;width:100%;font-size:13px}th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--muted);font-weight:600;position:sticky;top:0;background:var(--bg)}
.legend{display:flex;flex-wrap:wrap;gap:12px;margin:8px 0;color:var(--muted);font-size:12px}
.sw{display:inline-block;width:12px;height:12px;border-radius:3px;margin-right:4px;vertical-align:-2px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:12px}
tr.ev{cursor:pointer}tr.ev:hover,tr.sel{background:rgba(255,149,0,.12)}
.pill{display:inline-block;padding:1px 7px;border-radius:9px;font-size:11px;font-weight:600;color:#fff}
.num{display:flex;align-items:center;justify-content:center;width:24px;height:24px;border-radius:50%;color:#fff;
 font:700 12px -apple-system,sans-serif;border:2px solid #fff;box-shadow:0 1px 3px rgba(0,0,0,.4)}
.num.big{transform:scale(1.5);z-index:9999!important}
.arrow{color:#555;font-size:12px;line-height:12px}
small{color:var(--muted)} code{font-size:12px}
details summary{cursor:pointer;color:var(--muted)}
pre{white-space:pre-wrap;font-size:12px;margin:4px 0}
svg text{fill:var(--muted);font-size:11px}
"""


def _page(title: str, subtitle: str, body: str, data: Dict[str, Any], script: str) -> str:
    css = (ASSETS / "leaflet.css").read_text()
    js = (ASSETS / "leaflet.js").read_text()
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(title)}</title><style>{css}</style><style>{STYLE}</style></head>
<body><header><h1>{html.escape(title)}</h1><div class="sub">{html.escape(subtitle)}</div></header>
<main>{body}</main>
<script>{js}</script>
<script id="data" type="application/json">{payload}</script>
<script>
const D = JSON.parse(document.getElementById('data').textContent);
const map = L.map('map');
L.tileLayer('{TILES[0]}', {{attribution: '{TILES[1]}', maxZoom: 19}}).addTo(map);
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}}[c]));
{script}
</script></body></html>"""


# --- Stage 2 ------------------------------------------------------------------------

SPEED_COLORS = [("at or under the limit", "#34c759"), ("up to 5 over", "#ffcc00"), ("5–10 over", "#ff9500"),
                ("more than 10 over", "#ff3b30"), ("no limit or speed", "#8e8e93")]
SOURCE_COLORS = {"user_confirmed": "#af52de", "osm": "#007aff", "inferred_from_neighbor": "#30b0c7",
                 "inferred_from_road_class": "#ff9500", "unknown": "#8e8e93", None: "#c7c7cc"}


def stage2_page(trip_id: str, rows: List[Dict[str, Any]], segments: Dict[str, Any], context: Dict[str, Any],
                report: Dict[str, Any], boundaries: Dict[str, Any]) -> str:
    pts = []
    for r in rows:
        if r.get("stale"):
            continue
        seg = segments.get(str(r["osmWayId"])) if r["osmWayId"] is not None else None
        lim = seg.get("speedLimitMph") if seg else None
        pts.append([round(r["lat"], 6), round(r["lon"], 6), round(r["t_s"], 1), r["speedMph"], lim,
                    seg.get("limitSource") if seg else None, (seg or {}).get("roadName"),
                    r.get("schoolZoneActive"), r.get("city")])
    sl = report.get("speed_limit", {})
    g = report.get("gps", {})
    rows_dq = [
        ("Duration", f"{(context['window'].get('durationS') or 0) / 60:.1f} min ({context['window'].get('startLocal')})"),
        ("Distance (cleaned GPS)", f"{(g.get('distance_m') or 0) / 1000:.2f} km"),
        ("GPS fixes kept / stale", f"{g.get('kept_fixes')} / {g.get('stale_fixes')}"),
        ("Gaps while moving / stationary", f"{(g.get('no_fix_gaps_while_moving') or {}).get('count')} / "
                                           f"{(g.get('no_fix_gaps_while_stationary') or {}).get('count')}"),
        ("Mean road-match confidence", str(sl.get("mean_snap_confidence"))),
        ("Speed-limit source (share of seconds)", ", ".join(f"{k.replace('_', ' ')} {v:.0%}" for k, v in
                                                             (sl.get("share_seconds_by_limit_source") or {}).items() if v)),
        ("Cities / counties", f"{', '.join(context.get('citiesCrossed') or []) or 'none'} / "
                              f"{', '.join(context.get('countiesCrossed') or [])}"),
        ("School zones", ", ".join(f"{z['schoolName']} ({z['status']})" for z in context["schoolZones"].values()) or "none"),
        ("Weather", "; ".join(f"{h[11:16]} UTC {w.get('weatherDescription')} {w.get('temperatureC')} °C"
                              for h, w in sorted(context["weather"]["hours"].items()))),
        ("Usable channels", ", ".join(c["channel"] for c in context.get("channels") or [] if c.get("usable"))),
        ("Not usable", "; ".join(f"{c['channel']}: {c['reason']}" for c in context.get("channels") or [] if not c.get("usable"))),
    ]
    table = "".join(f"<tr><th>{html.escape(k)}</th><td>{html.escape(str(v))}</td></tr>" for k, v in rows_dq)
    legend = "".join(f'<span><span class="sw" style="background:{c}"></span>{html.escape(n)}</span>' for n, c in SPEED_COLORS)
    src_legend = "".join(f'<span><span class="sw" style="background:{c}"></span>{html.escape((k or "unmatched").replace("_", " "))}</span>'
                         for k, c in SOURCE_COLORS.items())
    body = f"""
<div id="map"></div>
<div class="legend"><b>Speed vs limit:</b> {legend}</div>
<div class="legend"><b>Limit source layer:</b> {src_legend} · school zones shaded red · cities shaded blue</div>
<h2>Speed vs limit over time</h2><div class="card"><div id="chart"></div></div>
<h2>Data quality</h2><table>{table}</table>
<p><small>Weather: {html.escape(context['weather']['note'])} Jurisdiction: {html.escape(context.get('jurisdictionSource') or '')}; agencies and courts are likely, not certain.</small></p>"""
    data = {"pts": pts, "zones": list(context["schoolZones"].values()),
            "bounds": {k: v for k, v in boundaries.items() if k.startswith("city:")},
            "srcColors": {str(k): v for k, v in SOURCE_COLORS.items()}}
    script = r"""
const col = p => { if (p[3]==null || p[4]==null) return '#8e8e93'; const o = p[3]-p[4];
  return o<=0 ? '#34c759' : o<=5 ? '#ffcc00' : o<=10 ? '#ff9500' : '#ff3b30'; };
const speedLayer = L.layerGroup(), srcLayer = L.layerGroup(), zoneLayer = L.layerGroup(), cityLayer = L.layerGroup();
for (let i=1;i<D.pts.length;i++){ const a=D.pts[i-1], b=D.pts[i];
  L.polyline([[a[0],a[1]],[b[0],b[1]]],{color:col(b),weight:6,opacity:.9}).bindTooltip(
    `${esc(b[6]||'unnamed road')} · ${b[3]==null?'–':b[3].toFixed(1)} mph / limit ${b[4]??'–'} (${esc((b[5]||'none').replace(/_/g,' '))})`).addTo(speedLayer);
  L.polyline([[a[0],a[1]],[b[0],b[1]]],{color:D.srcColors[String(b[5])]||'#c7c7cc',weight:6,opacity:.9}).addTo(srcLayer); }
for (const z of D.zones){ L.circle([z.lat,z.lon],{radius:z.radiusM,color:'#ff3b30',weight:1,fillOpacity:.12})
  .bindPopup(`<b>${esc(z.schoolName)}</b><br>${esc(z.status)} school zone · ${z.limitMph} mph<br>` +
    (z.bellWindows||[]).map(w=>`${esc(w.label)} ${esc(w.start)}–${esc(w.end)}`).join('<br>')).addTo(zoneLayer); }
for (const [name,rings] of Object.entries(D.bounds)){ for (const r of rings)
  L.polygon(r,{color:'#007aff',weight:1,fillOpacity:.05}).bindTooltip(esc(name.slice(5))).addTo(cityLayer); }
speedLayer.addTo(map); zoneLayer.addTo(map); cityLayer.addTo(map);
L.control.layers(null,{'Speed vs limit':speedLayer,'Speed-limit source':srcLayer,'School zones':zoneLayer,'Cities':cityLayer},{collapsed:false}).addTo(map);
if (D.pts.length) map.fitBounds(D.pts.map(p=>[p[0],p[1]]),{padding:[20,20]}); else map.setView([39,-98],4);
// Timeline chart
(function(){ const W=1100,H=240,P=36, pts=D.pts.filter(p=>p[3]!=null); if(!pts.length) return;
  const tmax=Math.max(...pts.map(p=>p[2])), vmax=Math.max(10,...pts.map(p=>Math.max(p[3],p[4]||0)))*1.1;
  const x=t=>P+(W-2*P)*t/Math.max(1,tmax), y=v=>H-P+(-(H-2*P))*v/vmax;
  let sp='', lim='', prev=null;
  for (const p of pts){ sp+=`${sp?'L':'M'}${x(p[2]).toFixed(1)},${y(p[3]).toFixed(1)}`;
    if (p[4]!=null){ lim+= (prev==null?'M':'L')+`${x(p[2]).toFixed(1)},${y(p[4]).toFixed(1)}`; prev=p[4]; } else prev=null; }
  let grid=''; for (let v=0; v<=vmax; v+=10) grid+=`<line x1="${P}" x2="${W-P}" y1="${y(v)}" y2="${y(v)}" stroke="currentColor" opacity=".12"/><text x="4" y="${y(v)+4}">${v}</text>`;
  let tx=''; const step=tmax>1200?300:tmax>300?60:30; for (let t=0;t<=tmax;t+=step) tx+=`<text x="${x(t)-8}" y="${H-12}">${Math.round(t/60)}m</text>`;
  document.getElementById('chart').innerHTML=`<svg viewBox="0 0 ${W} ${H}" width="100%" style="color:var(--fg)">${grid}${tx}
   <path d="${lim}" fill="none" stroke="currentColor" stroke-dasharray="5 4" stroke-width="1.5"/>
   <path d="${sp}" fill="none" stroke="#007aff" stroke-width="1.5"/></svg>
   <div class="legend"><span><span class="sw" style="background:#007aff"></span>GPS speed (mph)</span><span>- - - speed limit</span></div>`;
})();
"""
    return _page(f"Trip {trip_id} · enriched", "Stage 2: facts about the route (no judgments about the driving)",
                 body, data, script)


# --- Stage 3 ------------------------------------------------------------------------

CAT_COLORS = {"possible_ticket": "#ff9500", "worth_a_look": "#8e8e93", "good_habit": "#34c759"}


def stage3_page(trip_id: str, td, doc: Dict[str, Any]) -> str:
    pts = [[round(p["lat"], 6), round(p["lon"], 6), p.get("courseDeg")] for p in td.fresh]
    rows = []
    for e in doc["events"]:
        cite = e["couldBeCited"]
        cite_txt = f"{cite['offense']} ({cite.get('band') or ''}) · {cite.get('statute') or ''}" if cite else "—"
        detail = json.dumps({k: e[k] for k in ("metrics", "threshold", "weightReasons", "likelyAgency", "likelyCourt",
                                                "linkedEvents")}, indent=1, ensure_ascii=False)
        rows.append(f"""<tr class="ev" data-id="{e['id']}">
<td><span class="pill" style="background:{CAT_COLORS[e['category']]}">{e['id']}</span></td>
<td><b>{html.escape(e['title'])}</b><br><small>{html.escape(e['description'])}</small>
<details><summary>all fields</summary><pre>{html.escape(detail)}</pre></details></td>
<td>{html.escape(e['start'][11:19])}<br><small>{e['durationS']} s</small></td>
<td>{html.escape(e['kind'].replace('_', ' '))}<br><small>{html.escape(e['type'].replace('_', ' '))}</small></td>
<td>{html.escape(e['roadName'] or '')}<br><small>{html.escape(e['roadType'] or '')} · {html.escape(e['city'] or '')}, {html.escape(e['county'] or '')} County</small></td>
<td>{html.escape(e['confidence'])}<br><small>{html.escape(e['confidenceReason'])}</small></td>
<td>{html.escape(e['weight'])}<br><small>{html.escape(', '.join(e['context']))}</small></td>
<td><small>{html.escape(cite_txt)}</small></td></tr>""")
    nc = "".join(f"<li><b>{html.escape(n['check'].replace('_', ' '))}</b>: {html.escape(n['reason'])}</li>"
                 for n in doc["notChecked"]) or "<li>everything was checked</li>"
    c = doc["counts"]
    legend = "".join(f'<span><span class="sw" style="background:{v}"></span>{k.replace("_", " ")}</span>'
                     for k, v in CAT_COLORS.items())
    body = f"""
<div class="grid"><div class="card"><b>{c['possible_ticket']}</b> possible tickets</div>
<div class="card"><b>{c['worth_a_look']}</b> worth a look</div><div class="card"><b>{c['good_habit']}</b> good habits</div></div>
<h2>Map</h2><div id="map"></div><div class="legend">{legend} · arrows show the direction of travel · click a table row to find its dot</div>
<h2>Events</h2><table><thead><tr><th>#</th><th>What</th><th>When</th><th>Kind</th><th>Where</th><th>Confidence</th><th>Weight · context</th><th>Could be cited</th></tr></thead>
<tbody>{''.join(rows) or '<tr><td colspan="8">No events.</td></tr>'}</tbody></table>
<h2>Not checked</h2><ul>{nc}</ul>
<p><small>Confidence says how sure the data is; weight says how much it matters. Agencies and courts are likely, not certain.
Statute references are for orientation only.</small></p>"""
    data = {"pts": pts, "events": [{k: e[k] for k in ("id", "category", "title", "location", "start", "confidence", "weight")}
                                    for e in doc["events"]], "colors": CAT_COLORS}
    script = r"""
L.polyline(D.pts.map(p=>[p[0],p[1]]),{color:'#636366',weight:4,opacity:.7}).addTo(map);
for (let i=0;i<D.pts.length;i+=Math.max(1,Math.round(D.pts.length/60))){ const p=D.pts[i]; if(p[2]==null) continue;
  L.marker([p[0],p[1]],{interactive:false,icon:L.divIcon({className:'',html:`<div class="arrow" style="transform:rotate(${p[2]}deg)">▲</div>`,iconSize:[12,12]})}).addTo(map); }
const markers={};
for (const e of D.events){ if(!e.location) continue;
  const icon=L.divIcon({className:'',html:`<div class="num" id="m-${e.id}" style="background:${D.colors[e.category]}">${e.id.slice(1).replace(/^0/,'')}</div>`,iconSize:[24,24]});
  markers[e.id]=L.marker([e.location.lat,e.location.lon],{icon}).bindPopup(`<b>${esc(e.id)} ${esc(e.title)}</b><br>${esc(e.start.slice(11,19))} · ${esc(e.confidence)} confidence · weight ${esc(e.weight)}`).addTo(map); }
if (D.pts.length) map.fitBounds(D.pts.map(p=>[p[0],p[1]]),{padding:[20,20]}); else map.setView([39,-98],4);
document.querySelectorAll('tr.ev').forEach(tr=>tr.addEventListener('click',()=>{
  document.querySelectorAll('tr.sel').forEach(x=>x.classList.remove('sel')); tr.classList.add('sel');
  document.querySelectorAll('.num.big').forEach(x=>x.classList.remove('big'));
  const m=markers[tr.dataset.id]; if(!m) return; map.setView(m.getLatLng(),Math.max(map.getZoom(),16));
  m.openPopup(); const el=document.getElementById('m-'+tr.dataset.id); if(el) el.classList.add('big');
  document.getElementById('map').scrollIntoView({behavior:'smooth',block:'center'}); }));
"""
    return _page(f"Trip {trip_id} · events", "Stage 3: possible tickets, things worth a look, and good habits",
                 body, data, script)
