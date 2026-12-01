# setup_compare.py
#
# A/B(/C…)-Setup-Vergleich aus iRacing-.ibt-Telemetrie (reines Analyse-/
# Visualisierungs-Tool, KEIN Live-Bestandteil). Nimmt zwei oder mehr .ibt-
# Dateien (je ein Stint/Setup) und schreibt eine standalone-interaktive HTML:
#   - pro Setup eine Speed-Trackmap (nach km/h eingefaerbt, gemeinsame Skala)
#   - Dropdown je Setup: "Ø beste N" oder eine Einzelrunde
#   - Kurven-Minimalgeschwindigkeiten + Topspeed direkt auf der Map
#   - Trackdaten-Card (beste Runde / Ø, Topspeed, TrackTemp) oben links
#   - Kopfzeile: Auto / Strecke / Datum
#
# Der Setup-Name kommt aus dem .ibt-YAML (DriverInfo.DriverSetupName). Optional
# bestaetigt/ergaenzt das Live-Log app/lap_setup_log.json die Zuordnung, ist
# aber nicht noetig, weil iRacing pro On-Track-Stint eine eigene .ibt anlegt.
#
#   python setup_compare.py A.ibt B.ibt [C.ibt ...]     # bestimmte Stints
#   python setup_compare.py                             # die 2 neuesten .ibt
#   python setup_compare.py -o report.html A.ibt B.ibt
#
# Oeffne die erzeugte HTML einfach im Browser.

import os
import re
import sys
import json
import math
import statistics

import irsdk
import ibt_reader

NB = 240                       # pct-Bins ueber die Runde
ACCENTS = ["#f0b429", "#22d3ee", "#d04f33", "#8b5cf6", "#10b981", "#e879f9"]


def _setup_name(ir) -> str:
    try:
        raw = ir["DriverInfo"]["DriverSetupName"] or ""
    except Exception:
        raw = ""
    base = re.split(r"[\\/]", str(raw))[-1]
    return re.sub(r"\.sto$", "", base, flags=re.IGNORECASE).strip() or "Setup"


def _meta(ir) -> dict:
    def w(k):
        try:
            return ir["WeekendInfo"][k]
        except Exception:
            return None

    def me(k):
        try:
            di = ir["DriverInfo"]
            return di["Drivers"][di["DriverCarIdx"]].get(k)
        except Exception:
            return None
    track = w("TrackDisplayName") or "?"
    cfg = w("TrackConfigName")
    # car_class = Fahrzeugklasse des EIGENEN Autos (CarClassShortName, z.B. "GT3",
    # "LMP2"). Ermoeglicht Vergleich pro Strecke+Klasse ueber Sessions/Autos hinweg,
    # statt nur exakt gleiches Auto in derselben Session.
    return {"car": me("CarScreenName") or "?",
            "car_class": me("CarClassShortName") or None,
            "track": track + (f" · {cfg}" if cfg else "")}


def _extras(lp) -> dict:
    """Aggregiert pro Runde die Setup-relevanten Extras aus den Frame-Views
    (letztes Tupel-Element jedes Samples): Sprit/Runde, Reifentemp (Ø ueber die
    Lauf-/Mittel-/Rechts-Flaeche), Heissdruck, Restverschleiss je Reifen."""
    views = [s[7] for s in lp]

    def f(v, k):
        try:
            return float(v[k])
        except Exception:
            return None

    def mean_across(keys, stride=8):
        vals = []
        for v in views[::stride]:
            xs = [f(v, k) for k in keys]
            xs = [x for x in xs if x is not None]
            if xs:
                vals.append(sum(xs) / len(xs))
        return sum(vals) / len(vals) if vals else None

    def edge(seq, keys):
        for v in seq:
            xs = [f(v, k) for k in keys]
            xs = [x for x in xs if x is not None]
            if xs:
                return sum(xs) / len(xs)
        return None

    fs = edge(views, ["FuelLevel"])
    fe = edge(reversed(views), ["FuelLevel"])
    fuel = round(fs - fe, 2) if (fs is not None and fe is not None and fs >= fe) else None

    tires = {}
    for tk in ("LF", "RF", "LR", "RR"):
        temp = mean_across([tk + "tempL", tk + "tempM", tk + "tempR"])
        press = mean_across([tk + "pressure"])
        wear = edge(reversed(views), [tk + "wearL", tk + "wearM", tk + "wearR"])
        tires[tk] = {"temp": round(temp, 1) if temp is not None else None,
                     "press": round(press) if press is not None else None,
                     "wear": round(wear * 100) if wear is not None else None}
    return {"fuel": fuel, "level": round(fs, 1) if fs is not None else None, "tires": tires}


# Nur diese Kanaele lesen analyze()/_extras() tatsaechlich – gezielt laden spart
# ein Vielfaches an Speicher (die 64-breiten CarIdx*-Arrays werden nie geladen).
_TIRE_KEYS = tuple(f"{c}{s}" for c in ("LF", "RF", "LR", "RR")
                   for s in ("tempL", "tempM", "tempR", "pressure",
                             "wearL", "wearM", "wearR"))
_IBT_CHANNELS = ("SessionTime", "LapDistPct", "Speed", "Lat", "Lon",
                 "OnPitRoad", "TrackTemp", "FuelLevel") + _TIRE_KEYS


def analyze(path: str) -> dict:
    """Liest eine .ibt und liefert {name, laps:[{label,time,sp,ex}], geo[NB],
    track_temp}. laps sind saubere VOLLE Runden, schnellste zuerst."""
    ir = irsdk.IRSDK(); ir.startup(test_file=path)
    name = _setup_name(ir)
    meta = _meta(ir)
    ir.shutdown()

    S = []
    for d in ibt_reader.read(path, _IBT_CHANNELS):
        try:
            S.append((float(d["SessionTime"]), float(d["LapDistPct"]) % 1.0,
                      float(d["Speed"]) * 3.6, float(d["Lat"]), float(d["Lon"]),
                      bool(d["OnPitRoad"]) if "OnPitRoad" in d else False,
                      float(d["TrackTemp"]) if "TrackTemp" in d else None, d))
        except Exception:
            continue

    # nach LapDistPct-Wraps in Runden splitten
    laps_raw, cur, prev = [], [], None
    for s in S:
        if prev is not None and prev > 0.8 and s[1] < 0.2:
            laps_raw.append(cur); cur = []
        prev = s[1]; cur.append(s)
    laps_raw.append(cur)

    clean = []
    temps = []
    for idx, lp in enumerate(laps_raw):
        if len(lp) < 100:
            continue
        pcts = [x[1] for x in lp]
        dur = lp[-1][0] - lp[0][0]
        if max(pcts) > 0.9 and min(pcts) < 0.1 and not any(x[5] for x in lp) and 60 < dur < 200:
            clean.append((lp, dur, idx))          # idx = chronologische Runden-Position
            temps += [x[6] for x in lp if x[6] is not None]
    clean.sort(key=lambda c: c[1])

    laps = []
    for lp, dur, idx in clean:
        binsp = [[] for _ in range(NB)]
        for (t, pct, sp, lat, lon, op, tt, _v) in lp:
            binsp[min(NB - 1, int(pct * NB))].append(sp)
        prof, last = [], 0.0
        for i in range(NB):
            if binsp[i]:
                last = statistics.mean(binsp[i])
            prof.append(round(last))
        mm, ss = int(dur // 60), dur % 60
        laps.append({"label": f"{mm}:{ss:06.3f}", "time": round(dur, 3), "lapnum": idx + 1,
                     "sp": prof, "ex": _extras(lp)})

    return {"name": name, "meta": meta, "laps": laps,
            "clean": clean, "track_temp": round(statistics.mean(temps), 1) if temps else None}


def _geo_from(lp) -> list:
    lat0 = statistics.mean(x[3] for x in lp); lon0 = statistics.mean(x[4] for x in lp)
    mlat, mlon = 111320.0, 111320.0 * math.cos(math.radians(lat0))
    geo = [None] * NB
    for (t, pct, sp, lat, lon, op, tt, _v) in lp:
        geo[min(NB - 1, int(pct * NB))] = [round((lon - lon0) * mlon, 1), round((lat - lat0) * mlat, 1)]
    lastg = next((g for g in geo if g), [0, 0])
    for i in range(NB):
        if geo[i] is None: geo[i] = lastg
        else: lastg = geo[i]
    return geo


def build(paths: list) -> dict:
    setups, smin, smax, fastest, uniq = {}, 1e9, -1e9, None, {}
    car = track = None
    for i, p in enumerate(paths):
        a = analyze(p)
        if not a["laps"]:
            print(f"  (uebersprungen, keine saubere Runde): {os.path.basename(p)}")
            continue
        nm = a["name"]
        uniq[nm] = uniq.get(nm, 0) + 1
        key = nm if uniq[nm] == 1 else f"{nm} ({uniq[nm]})"
        car = car or a["meta"]["car"]; track = track or a["meta"]["track"]
        for lp in a["laps"]:
            smin = min(smin, min(lp["sp"])); smax = max(smax, max(lp["sp"]))
        best = min(a["clean"], key=lambda c: c[1])
        if fastest is None or best[1] < fastest[0]:
            fastest = (best[1], best[0])
        setups[key] = {"accent": ACCENTS[len(setups) % len(ACCENTS)],
                       "track_temp": a["track_temp"],
                       "laps": [{"label": l["label"], "lapnum": l["lapnum"], "sp": l["sp"], "ex": l["ex"]} for l in a["laps"]]}
        print(f"  {key}: {len(a['laps'])} saubere Runden, beste {a['laps'][0]['label']}")
    if not setups:
        raise ValueError("Keine auswertbaren Setups (keine sauberen Runden gefunden).")
    return {"car": car, "track": track,
            "date": __import__("datetime").datetime.now().strftime("%Y-%m-%d %H:%M"),
            "smin": round(smin), "smax": round(smax),
            "geo": _geo_from(fastest[1]), "setups": setups}


_HTML = r"""<!DOCTYPE html><html lang="de"><head><meta charset="utf-8">
<title>Setup-Vergleich — __TRACK__</title>
<style>
 :root{--bg:#0d1117;--surf:#161b22;--bord:#30363d;--t1:#e6edf3;--t2:#8b949e;--t3:#6e7681}
 *{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--t1);font-family:system-ui,"Segoe UI",Arial,sans-serif;padding:18px}
 h1{font-size:18px;font-weight:600;margin:0 0 2px}.sub{color:var(--t2);font-size:13px;margin:0 0 14px}
 .legend{display:flex;align-items:center;gap:8px;font-size:12px;color:var(--t2);margin:0 0 12px;flex-wrap:wrap}
 select{background:var(--surf);color:var(--t1);border:1px solid var(--bord);border-radius:8px;padding:7px 9px;font-size:13px;width:100%}
 #cols{display:flex;gap:14px;align-items:flex-start;flex-wrap:wrap}
 .col{flex:1;min-width:280px}
 .hdr{display:flex;flex-direction:column;align-items:stretch;gap:5px;margin-bottom:6px}
 .hdr .nm{font-size:12px;font-weight:700;letter-spacing:.05em}
 .card{position:absolute;top:2px;left:2px;background:var(--surf);border:1px solid var(--bord);border-radius:9px;padding:8px 10px;box-shadow:0 1px 4px rgba(0,0,0,.3)}
 .card2{background:var(--surf);border:1px solid var(--bord);border-radius:10px;padding:10px 12px;margin-top:8px}
 .ex-fuel{font-size:12px;color:var(--t2);margin-bottom:8px}
 .ex-fuel-v{font-size:17px;font-weight:700;color:var(--t1)}
 .ex-dim{color:var(--t3)}
 .ex-tires{display:grid;grid-template-columns:1fr 1fr;gap:6px}
 .tire{background:rgba(255,255,255,.04);border:1px solid var(--bord);border-radius:8px;padding:6px 9px}
 .t-top{display:flex;align-items:baseline;justify-content:space-between}
 .t-c{font-size:10px;font-weight:700;color:var(--t3);letter-spacing:.5px}
 .t-temp{font-size:16px;font-weight:600;color:var(--t1)}
 .t-sub{font-size:10px;color:var(--t2);margin-top:3px}
</style></head><body>
<h1>Setup-Vergleich · __CAR__</h1>
<p class="sub">__TRACK__ · __DATE__ · Kurven-Min-Speed + Topspeed auf der Map, Runde pro Setup waehlbar</p>
<div class="legend"><span>langsam</span><span style="width:110px;height:8px;border-radius:4px;display:inline-block;background:linear-gradient(90deg,#e34948,#eda100,#1baf7a)"></span><span>schnell</span>
<span style="margin-left:8px;color:var(--t3)">__SMIN__–__SMAX__ km/h</span>
<span style="margin-left:8px;display:flex;align-items:center;gap:4px"><span style="width:10px;height:10px;border-radius:50%;background:#22d3ee;display:inline-block"></span>Topspeed</span></div>
<div id="cols"></div>
<script>
const CFG=__CFG__;
const DATA={setups:CFG.setups,geo:CFG.geo,smin:CFG.smin,smax:CFG.smax};
// Hochkante Strecken (z.B. Spa) automatisch quer legen.
let GEO=DATA.geo.map(g=>[g[0],g[1]]);
{let x0=1e9,x1=-1e9,y0=1e9,y1=-1e9;for(const g of GEO){if(g[0]<x0)x0=g[0];if(g[0]>x1)x1=g[0];if(g[1]<y0)y0=g[1];if(g[1]>y1)y1=g[1];}if((y1-y0)>(x1-x0))GEO=GEO.map(g=>[g[1],-g[0]]);}
const NS="http://www.w3.org/2000/svg",N=GEO.length;
let mnx=1e9,mxx=-1e9,mny=1e9,mxy=-1e9,cX=0,cY=0;
for(const g of GEO){const px=g[0],py=-g[1];if(px<mnx)mnx=px;if(px>mxx)mxx=px;if(py<mny)mny=py;if(py>mxy)mxy=py;cX+=px;cY+=py;}
cX/=N;cY/=N;const rawW=mxx-mnx,rawH=mxy-mny;
const FS=Math.round(rawW*0.047),R=Math.round(FS*0.32),SW=Math.round(FS*0.34),OFF=Math.round(FS*0.75),OUT=Math.max(2,Math.round(FS*0.07));
const pad=Math.round(FS*3.6),vbw=rawW+2*pad,vbh=rawH+2*pad;
const vb=`${(mnx-pad).toFixed(0)} ${(mny-pad).toFixed(0)} ${vbw.toFixed(0)} ${vbh.toFixed(0)}`;
function col(k){let t=Math.max(0,Math.min(1,(k-DATA.smin)/(DATA.smax-DATA.smin)));let a,b,f;const Rr=[227,73,72],A=[237,161,0],G=[27,175,122];if(t<0.5){f=t/0.5;a=Rr;b=A;}else{f=(t-0.5)/0.5;a=A;b=G;}return`rgb(${Math.round(a[0]+(b[0]-a[0])*f)},${Math.round(a[1]+(b[1]-a[1])*f)},${Math.round(a[2]+(b[2]-a[2])*f)})`;}
const el=(t,at)=>{const e=document.createElementNS(NS,t);for(const k in at)e.setAttribute(k,at[k]);return e;};
function detectCorners(p){const W=6,sm=p.map((_,i)=>{let s=0,c=0;for(let j=Math.max(0,i-W);j<Math.min(N,i+W+1);j++){s+=p[j];c++;}return s/c;});const cor=[];let last=-999;for(let i=0;i<N;i++){let lo=Math.max(0,i-14),hi=Math.min(N,i+14),mn=Math.min.apply(null,sm.slice(lo,hi));if(sm[i]===mn&&i-last>8&&sm[i]<205){cor.push(i);last=i;}}return cor;}
const ALL=[];for(const k in DATA.setups)for(const l of DATA.setups[k].laps)ALL.push(l);
const REF=GEO.map((_,i)=>{let s=0;for(const l of ALL)s+=l.sp[i];return s/ALL.length;});
const CORNERS=detectCorners(REF);
function avgEx(ls){const tk=["LF","RF","LR","RR"],F=[],L=[],T={},P={},W={};tk.forEach(k=>{T[k]=[];P[k]=[];W[k]=[];});for(const l of ls){const e=l.ex;if(!e)continue;if(e.fuel!=null)F.push(e.fuel);if(e.level!=null)L.push(e.level);tk.forEach(k=>{const t=e.tires&&e.tires[k];if(t){if(t.temp!=null)T[k].push(t.temp);if(t.press!=null)P[k].push(t.press);if(t.wear!=null)W[k].push(t.wear);}});}const av=a=>a.length?a.reduce((x,y)=>x+y,0)/a.length:null,ti={};tk.forEach(k=>ti[k]={temp:av(T[k]),press:av(P[k]),wear:av(W[k])});return{fuel:av(F),level:av(L),tires:ti};}
function exCard(ex){if(!ex)return"";const tk=["LF","RF","LR","RR"];let cells="";for(const k of tk){const t=(ex.tires&&ex.tires[k])||{};cells+=`<div class="tire"><div class="t-top"><span class="t-c">${k}</span><span class="t-temp">${t.temp!=null?Math.round(t.temp)+"°":"–"}</span></div><div class="t-sub">${t.press!=null?Math.round(t.press)+" kPa":"– kPa"} · ${t.wear!=null?Math.round(t.wear)+"%":"–"}</div></div>`;}const used=ex.fuel!=null?ex.fuel.toFixed(1):"–";const lvl=ex.level!=null?" · Tank "+ex.level.toFixed(1)+" L":"";return `<div class="ex-fuel"><span class="ex-fuel-v">${used}</span> L/Runde<span class="ex-dim">${lvl}</span></div><div class="ex-tires">${cells}</div>`;}
function profile(key,sel){const laps=DATA.setups[key].laps;if(sel==="avg"){const n=Math.min(5,laps.length),best=laps.slice(0,n),out=[];for(let i=0;i<N;i++){let s=0;for(const l of best)s+=l.sp[i];out.push(s/n);}return{sp:out,label:"Ø beste "+n,sub:n+" Runden gemittelt",ex:avgEx(best)};}const l=laps[sel];return{sp:l.sp,label:l.label,sub:"Einzelrunde",ex:l.ex};}
function chip(x,y,txt,stroke,fill,tcol){const g=el("g",{});const w=txt.length*FS*0.62+FS*0.9,h=FS*1.55;g.appendChild(el("rect",{x:x-w/2,y:y-h/2,width:w,height:h,rx:FS*0.4,fill:fill,stroke:stroke,"stroke-width":OUT}));const t=el("text",{x:x,y:y+FS*0.36,"text-anchor":"middle","font-size":FS,"font-weight":700,fill:tcol});t.textContent=txt;g.appendChild(t);return g;}
function drawMap(svg,sp){svg.innerHTML="";const G=GEO;
 for(let i=1;i<G.length;i++)svg.appendChild(el("line",{x1:G[i-1][0].toFixed(1),y1:(-G[i-1][1]).toFixed(1),x2:G[i][0].toFixed(1),y2:(-G[i][1]).toFixed(1),stroke:col((sp[i-1]+sp[i])/2),"stroke-width":SW,"stroke-linecap":"round"}));
 CORNERS.forEach(bi=>{let lo=Math.max(0,bi-8),hi=Math.min(N,bi+9),mn=1e9,mi=bi;for(let j=lo;j<hi;j++)if(sp[j]<mn){mn=sp[j];mi=j;}const px=G[mi][0],py=-G[mi][1];svg.appendChild(el("circle",{cx:px,cy:py,r:R,fill:"#0d1117",stroke:"#e6edf3","stroke-width":OUT}));const dx=px-cX,dy=py-cY,dl=Math.hypot(dx,dy)||1;svg.appendChild(chip(px+dx/dl*OFF,py+dy/dl*OFF,String(Math.round(mn)),"#30363d","#161b22","#e6edf3"));});
 let ti=0;for(let i=0;i<N;i++)if(sp[i]>sp[ti])ti=i;const tx=G[ti][0],ty=-G[ti][1],dx=tx-cX,dy=ty-cY,dl=Math.hypot(dx,dy)||1;
 svg.appendChild(el("circle",{cx:tx,cy:ty,r:R*1.4,fill:"#22d3ee",stroke:"#0d1117","stroke-width":OUT}));
 svg.appendChild(chip(tx+dx/dl*OFF,ty+dy/dl*OFF,Math.round(sp[ti])+"↑","#22d3ee","#22d3ee","#06232b"));}
function buildCol(key){const S=DATA.setups[key],acc=S.accent,host=document.getElementById("cols");
 const col=document.createElement("div");col.className="col";
 const hdr=document.createElement("div");hdr.className="hdr";
 const lab=document.createElement("span");lab.className="nm";lab.textContent=key.toUpperCase();lab.style.color=acc;
 const sel=document.createElement("select");const oA=document.createElement("option");oA.value="avg";oA.textContent="Ø beste "+Math.min(5,S.laps.length);sel.appendChild(oA);
 S.laps.forEach((l,i)=>{const o=document.createElement("option");o.value=i;o.textContent="Runde "+(i+1)+" · "+l.label;sel.appendChild(o);});
 hdr.appendChild(lab);hdr.appendChild(sel);col.appendChild(hdr);
 const wrap=document.createElement("div");wrap.style.cssText="position:relative;overflow:visible";
 const svg=el("svg",{viewBox:vb,width:"100%",role:"img",style:"overflow:visible;display:block"});wrap.appendChild(svg);
 const card=document.createElement("div");card.className="card";wrap.appendChild(card);col.appendChild(wrap);
 const card2=document.createElement("div");card2.className="card2";col.appendChild(card2);host.appendChild(col);
 function render(){const p=profile(key,sel.value);drawMap(svg,p.sp);let top=0;for(const v of p.sp)if(v>top)top=v;const tt=S.track_temp!=null?S.track_temp.toFixed(1)+"°C":"–";
  card.innerHTML=`<div style="font-size:11px;font-weight:700;color:${acc};margin-bottom:3px">${key.toUpperCase()}</div>`+
   `<div style="font-size:19px;font-weight:600;line-height:1;font-variant-numeric:tabular-nums">${p.label}</div>`+
   `<div style="font-size:10px;color:var(--t3);margin-bottom:5px">${p.sub}</div>`+
   `<div style="display:grid;grid-template-columns:auto auto;gap:1px 8px;font-size:11px;color:var(--t2)">`+
   `<span>Top</span><span style="text-align:right;color:var(--t1);font-variant-numeric:tabular-nums">${Math.round(top)} km/h</span>`+
   `<span>TrackT</span><span style="text-align:right;color:var(--t1);font-variant-numeric:tabular-nums">${tt}</span></div>`;card2.innerHTML=exCard(p.ex);}
 sel.addEventListener("change",render);render();}
for(const k in DATA.setups)buildCol(k);
</script></body></html>"""


def write_html(cfg: dict, out_path: str) -> None:
    html = (_HTML
            .replace("__CFG__", json.dumps(cfg, separators=(",", ":")))
            .replace("__CAR__", str(cfg["car"]))
            .replace("__TRACK__", str(cfg["track"]))
            .replace("__DATE__", str(cfg["date"]))
            .replace("__SMIN__", str(cfg["smin"]))
            .replace("__SMAX__", str(cfg["smax"])))
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html)
    print("Report geschrieben:", os.path.abspath(out_path))


def main():
    args = sys.argv[1:]
    out = "setup_compare.html"
    if "-o" in args:
        i = args.index("-o"); out = args[i + 1]; del args[i:i + 2]
    if args:
        paths = args
    else:
        paths = ibt_reader.list_ibt(limit=2)[::-1]      # aelterer Stint zuerst
        if not paths:
            raise SystemExit("Keine .ibt gefunden — Dateien als Argumente uebergeben.")
        print("Keine Dateien angegeben -> die 2 neuesten Stints:")
        for p in paths:
            print("  ", os.path.basename(p))
    for p in paths:
        if not os.path.exists(p):
            raise SystemExit(f"Nicht gefunden: {p}")
    print("Analysiere …")
    try:
        cfg = build(paths)
    except ValueError as e:
        raise SystemExit(str(e))
    write_html(cfg, out)


if __name__ == "__main__":
    main()
