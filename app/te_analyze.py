# te_analyze.py
#
# Track-Engineer-Analyse & Visualisierung (reines Debug-/Validierungs-Tool,
# KEIN Live-Bestandteil). Liest eine .ibt (oder die neueste), findet die
# schnellste saubere VOLLE Runde, lässt den echten EventDetector darüber laufen
# und schreibt eine standalone interaktive HTML-Grafik: Gas/Bremse über die
# Streckenposition in 3 breiten Streifen, mit den erkannten Brems-/Gaspunkten
# und Maus-Tooltip (genaue Position + Gas%/Bremse%).
#
# So bleibt die Erkennung überall reproduzierbar (die .ibt liegt bei iRacing in
# Documents/OneDrive und synct über Rechner hinweg):
#
#   python te_analyze.py                 # neueste .ibt -> te_analysis.html
#   python te_analyze.py PFAD.ibt        # bestimmte .ibt
#   python te_analyze.py -o graph.html   # Ausgabedatei wählen
#
# Öffne die erzeugte HTML-Datei einfach im Browser.

import json
import os
import sys

import ibt_reader
from track_engineer import EventDetector

NB = 240   # pct-Bins für die Trace


def _samples(rows):
    out = []
    for ir in rows:
        try:
            t = float(ir["SessionTime"])
            th = float(ir["Throttle"]); br = float(ir["Brake"])
            pct = float(ir["LapDistPct"]); sp = float(ir["Speed"])
        except Exception:
            continue
        op = bool(ir["OnPitRoad"]) if "OnPitRoad" in ir else False
        out.append([t, th, br, pct % 1.0, sp, op])
    return out


def _split_laps(S):
    laps, cur, prev = [], [], None
    for s in S:
        if prev is not None and prev > 0.8 and s[3] < 0.2:
            laps.append(cur); cur = []
        prev = s[3]; cur.append(s)
    laps.append(cur)
    return laps


def _best_lap(laps):
    best = None
    for lp in laps:
        if not lp:
            continue
        pcts = [x[3] for x in lp]
        dur = lp[-1][0] - lp[0][0]
        full = max(pcts) > 0.9 and min(pcts) < 0.1
        onpit = any(x[5] for x in lp)
        if full and not onpit and dur > 30 and (best is None or dur < best[1]):
            best = (lp, dur)
    return best


# _samples() liest nur diese Kanaele – gezielt laden spart Speicher.
_IBT_CHANNELS = ("SessionTime", "Throttle", "Brake", "LapDistPct",
                 "Speed", "OnPitRoad")


def analyze(ibt_path):
    S = _samples(ibt_reader.read(ibt_path, _IBT_CHANNELS))
    if not S:
        raise SystemExit("Keine brauchbaren Samples in der .ibt.")
    best = _best_lap(_split_laps(S))
    if not best:
        raise SystemExit("Keine volle saubere Runde gefunden (nur Out-/In-Laps?).")
    lap, dur = best

    det = EventDetector()
    raw_events = []
    for (t, th, br, pct, sp, op) in lap:
        for ev in det.feed(th, br, pct, sp, pct * 3885.0):
            raw_events.append({"pct": ev["pct"], "type": ev["type"]})

    sumt = [0.0] * NB; sumb = [0.0] * NB; cnt = [0] * NB
    for (t, th, br, pct, sp, op) in lap:
        b = min(NB - 1, max(0, int(pct * NB)))
        sumt[b] += th; sumb[b] += br; cnt[b] += 1
    thr = []; brk = []; lt = 0.0; lb = 0.0
    for i in range(NB):
        if cnt[i]:
            lt = sumt[i] / cnt[i]; lb = sumb[i] / cnt[i]
        thr.append(round(lt, 2)); brk.append(round(lb, 2))

    # Marker exakt dort, wo der Detector feuert (= wo der Beep LIVE ausgeloest
    # wird). Frueher wurde der Bremsmarker auf den Gaslupf zurueckgeschnappt
    # (letzter Bin mit vollem Gas) -- das zog ihn bis zu ~90 m / ~1 s VOR den
    # echten Bremspunkt, sobald zwischen Lupf und Bremsen gerollt wird (z.B.
    # Kemmel-Ende in Spa), und stimmte dann nicht mehr mit dem Live-Beep ueberein.
    # Der Detector ankert die Events bereits sauber am Onset (Brems-/Gasbeginn),
    # daher die rohe pct direkt uebernehmen.
    events = [{"pct": round(ev["pct"], 4), "type": ev["type"]} for ev in raw_events]

    from collections import Counter
    print(f"Runde: {dur:.2f}s, {len(lap)} Samples, Events: {dict(Counter(e['type'] for e in events))}")
    return {"thr": thr, "brk": brk, "events": events, "lap_time": round(dur, 2)}


_HTML = r"""<!DOCTYPE html><html lang="de"><head><meta charset="utf-8">
<title>Track Engineer — Erkennung</title>
<style>
 body{margin:0;background:#0d1117;color:#c9d1d9;font-family:system-ui,-apple-system,"Segoe UI",sans-serif;padding:16px}
 h1{font-size:18px;font-weight:600;margin:0 0 4px}
 .sub{color:#8b949e;font-size:13px;margin:0 0 12px}
 .legend{display:flex;flex-wrap:wrap;gap:18px;font-size:14px;color:#8b949e;margin:0 0 10px}
 .legend span{display:flex;align-items:center;gap:6px}
 .sw{width:14px;height:4px;display:inline-block}.dot{width:15px;height:15px;border-radius:50%;display:inline-block}
 #wrap{position:relative;max-width:1000px}
 #tip{position:absolute;display:none;pointer-events:none;background:#161b22;border:1px solid #30363d;border-radius:7px;padding:6px 11px;font-size:14px;color:#e6edf3;white-space:nowrap}
</style></head><body>
<h1>Track Engineer — Brems- & Gaspunkt-Erkennung</h1>
<p class="sub">Volle Runde __LAP__ s · Gas/Bremse über die Streckenposition, 3 Streifen. Maus für genaue Werte.</p>
<div class="legend">
 <span><span class="sw" style="background:#1baf7a"></span>Gas</span>
 <span><span class="sw" style="background:#e34948"></span>Bremse</span>
 <span><span class="dot" style="background:#e34948"></span>B = Bremspunkt</span>
 <span><span class="dot" style="background:#2a78d6"></span>G = Gaspunkt</span>
</div>
<div id="wrap"><svg id="svg" viewBox="0 0 680 620" width="100%"></svg>
<div id="tip"></div></div>
<script>
const THR=__THR__,BRK=__BRK__,EV=__EV__;
const n=THR.length,x0=44,x1=668;
const strips=[{a:0,b:0.34,top:56,bot:180},{a:0.33,b:0.67,top:256,bot:380},{a:0.66,b:1.001,top:456,bot:580}];
const COL={brake:"#e34948",gas:"#2a78d6"},LET={brake:"B",gas:"G"};
const NS="http://www.w3.org/2000/svg",svg=document.getElementById("svg"),tip=document.getElementById("tip");
const el=(t,a)=>{const e=document.createElementNS(NS,t);for(const k in a)e.setAttribute(k,a[k]);return e;};
const pAt=i=>(i+0.5)/n;
strips.forEach(s=>{
 const Xs=p=>x0+(p-s.a)/(s.b-s.a)*(x1-x0), Ys=v=>s.bot-Math.max(0,Math.min(1,v))*(s.bot-s.top);
 [0,.5,1].forEach(v=>{const y=Ys(v);svg.appendChild(el("line",{x1:x0,y1:y,x2:x1,y2:y,stroke:"#30363d","stroke-width":1}));const t=el("text",{x:x0-5,y:y+4,"text-anchor":"end","font-size":11,fill:"#8b949e"});t.textContent=Math.round(v*100)+"%";svg.appendChild(t);});
 for(let k=Math.ceil(s.a*100);k<=Math.min(100,Math.floor(s.b*100));k++){const p=k/100,x=Xs(p),maj=(k%2===0);svg.appendChild(el("line",{x1:x,y1:s.top,x2:x,y2:s.bot,stroke:maj?"#262c33":"#1a1f26","stroke-width":1}));if(maj){const t=el("text",{x:x,y:s.bot+16,"text-anchor":"middle","font-size":11,fill:"#8b949e"});t.textContent=p.toFixed(2);svg.appendChild(t);}}
 const line=(arr,col)=>{let pts="";for(let i=0;i<n;i++){const p=pAt(i);if(p<s.a-0.005||p>s.b+0.005)continue;pts+=Xs(p).toFixed(1)+","+Ys(arr[i]).toFixed(1)+" ";}svg.appendChild(el("polyline",{points:pts.trim(),fill:"none",stroke:col,"stroke-width":2.4,"stroke-linejoin":"round"}));};
 line(BRK,"#e34948");line(THR,"#1baf7a");
 EV.filter(e=>e.pct>=s.a&&e.pct<s.b).forEach(e=>{const x=Xs(e.pct),c=COL[e.type];if(!c)return;svg.appendChild(el("line",{x1:x,y1:s.top,x2:x,y2:s.bot,stroke:c,"stroke-width":1.6,"stroke-dasharray":"4 4"}));svg.appendChild(el("circle",{cx:x,cy:s.top-15,r:10,fill:c}));const t=el("text",{x:x,y:s.top-11,"text-anchor":"middle","font-size":13,"font-weight":600,fill:"#fff"});t.textContent=LET[e.type];svg.appendChild(t);});
});
const cross=el("line",{stroke:"#8b949e","stroke-width":1.2,opacity:0});svg.appendChild(cross);
svg.addEventListener("mousemove",ev=>{const r=svg.getBoundingClientRect(),sx=(ev.clientX-r.left)/r.width*680,sy=(ev.clientY-r.top)/r.height*620;const s=strips.find(z=>sy>=z.top-22&&sy<=z.bot);if(!s||sx<x0||sx>x1){cross.setAttribute("opacity",0);tip.style.display="none";return;}const p=s.a+(sx-x0)/(x1-x0)*(s.b-s.a);let i=Math.max(0,Math.min(n-1,Math.round(p*n-0.5)));cross.setAttribute("x1",sx);cross.setAttribute("x2",sx);cross.setAttribute("y1",s.top);cross.setAttribute("y2",s.bot);cross.setAttribute("opacity",0.6);tip.style.display="block";tip.innerHTML="Pos "+p.toFixed(3)+" &middot; Gas "+Math.round(THR[i]*100)+"% &middot; Bremse "+Math.round(BRK[i]*100)+"%";tip.style.left=Math.max(0,Math.min(r.width-180,(sx/680)*r.width+10))+"px";tip.style.top=Math.max(0,(s.top/620)*r.height-34)+"px";});
svg.addEventListener("mouseleave",()=>{cross.setAttribute("opacity",0);tip.style.display="none";});
</script></body></html>"""


def write_html(data, out_path):
    html = (_HTML
            .replace("__THR__", json.dumps(data["thr"], separators=(",", ":")))
            .replace("__BRK__", json.dumps(data["brk"], separators=(",", ":")))
            .replace("__EV__", json.dumps(data["events"], separators=(",", ":")))
            .replace("__LAP__", f"{data['lap_time']:.1f}"))
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html)
    print("Grafik geschrieben:", os.path.abspath(out_path))


def main():
    args = [a for a in sys.argv[1:]]
    out = "te_analysis.html"
    if "-o" in args:
        i = args.index("-o"); out = args[i + 1]; del args[i:i + 2]
    ibt = args[0] if args else ibt_reader.latest_ibt()
    if not ibt or not os.path.exists(ibt):
        raise SystemExit(f"Keine .ibt gefunden ({ibt}).")
    print("Analysiere:", os.path.basename(ibt))
    data = analyze(ibt)
    write_html(data, out)


if __name__ == "__main__":
    main()
