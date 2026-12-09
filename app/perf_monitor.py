#!/usr/bin/env python
"""perf_monitor.py – Performance-Monitor fuer iRacing.

Loggt waehrend einer iRacing-Session parallel

  * System:  CPU gesamt + pro Kern, Takt, RAM, Disk-/Netz-Durchsatz
  * GPU:     Auslastung, VRAM, Temperatur, Leistung, Takt, Drossel-Gruende (NVML)
  * iRacing: Prozess (CPU, RAM, Threads, Prioritaet) + die iRacing-eigenen
             Performance-Kanaele aus dem irsdk (FrameRate, CpuUsageFG/BG,
             GpuUsage, ChanLatency/Quality, MemUsed, Page-Faults)
  * Hintergrund: die CPU-hungrigsten anderen Prozesse (inkl. iDash selbst)

und schreibt beim Beenden (Ctrl+C oder iRacing weg) einen Report
(`perf_reports/perf_<ts>.md` + `.json`) mit Messwerten UND konkreten
Optimierungs-Hinweisen (regelbasiert: GPU-/CPU-Limit, Drosselung, VRAM,
Stotterer, Hintergrund-Fresser, Windows-/iRacing-Einstellungen).

Aufruf (aus app/, im venv):
    python perf_monitor.py                 # wartet auf iRacing, loggt bis Ctrl+C
    python perf_monitor.py --any           # sofort loggen, auch ohne iRacing
    python perf_monitor.py --duration 600  # 10 Minuten, dann Report
    python perf_monitor.py --ibt PFAD.ibt  # Offline: FPS/CPU/GPU aus einer .ibt
    python perf_monitor.py --ibt           # neueste .ibt
    python perf_monitor.py --check         # nur statische Checks (kein Loggen)
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import platform
import re
import statistics
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

try:
    import psutil
except ImportError:  # pragma: no cover
    print("psutil fehlt:  pip install psutil")
    sys.exit(1)

try:
    import irsdk
    import irsdk_fix  # noqa: F401 — DriverInfo-Crash bei leeren Namen (pyirsdk 1.3.5)
except ImportError:
    irsdk = None

try:
    import pynvml
except ImportError:
    pynvml = None

for _st in (sys.stdout, sys.stderr):
    try:
        _st.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

HERE = Path(__file__).resolve().parent
REPORT_DIR = HERE / "perf_reports"

SIM_EXE = "iracingsim64dx11.exe"
UI_EXE = "iracingui.exe"

# VR-Runtimes: laeuft eine davon, rendert iRacing ins Headset -> der Desktop-Refresh
# ist als FPS-Ziel irrelevant, es zaehlt der Headset-Takt.
VR_RUNTIMES = {
    "ovrserver_x64.exe": "Meta/Oculus",
    "oculusclient.exe": "Meta/Oculus",
    "oculusdash.exe": "Meta/Oculus",
    "vrserver.exe": "SteamVR",
    "vrmonitor.exe": "SteamVR",
    "vrdashboard.exe": "SteamVR",
    "virtualdesktop.streamer.exe": "Virtual Desktop",
}
VR_REFRESH_HZ = (72, 80, 90, 120, 144)
# Meta/Oculus-Headset-Codenamen -> Klartext (subtype in DeviceCache.json)
OCULUS_MODELS = {
    "eureka": "Meta Quest 3", "panther": "Meta Quest 3S", "hollywood": "Meta Quest 2",
    "seacliff": "Meta Quest Pro", "monterey": "Meta Quest 2", "rift_s": "Oculus Rift S",
}


def _nearest_vr_hz(fps):
    """Rundet die beobachtete FPS-Obergrenze auf den naechsten bekannten
    VR-Headset-Takt (in VR ist die FPS am Headset-Refresh gedeckelt)."""
    if not fps or fps <= 0:
        return None
    return min(VR_REFRESH_HZ, key=lambda h: abs(h - fps))
# Prozesse, die erfahrungsgemaess FPS/Stotterer verursachen (Name -> Hinweis)
KNOWN_HOGS = {
    "msmpeng.exe": "Windows Defender scannt – iRacing-Ordner + Documents\\iRacing als Ausnahme eintragen",
    "searchindexer.exe": "Windows-Suchindex laeuft – Indizierung waehrend des Fahrens pausieren/Ordner ausschliessen",
    "tiworker.exe": "Windows-Update-Installer aktiv – Updates vor der Session erledigen",
    "wuauclt.exe": "Windows Update aktiv",
    "onedrive.exe": "OneDrive synchronisiert (Documents\\iRacing liegt in OneDrive!) – Sync waehrend des Fahrens pausieren",
    "armourycrate.service.exe": "ASUS Armoury Crate – bekannt fuer CPU-Spikes/Stotterer",
    "asus_framework.exe": "ASUS Armoury Crate Framework – bekannt fuer Stotterer",
    "lightingservice.exe": "ASUS Aura LightingService – RGB-Polling, bekannt fuer Stotterer",
    "icue.exe": "Corsair iCUE – RGB/Sensor-Polling kostet CPU",
    "signalrgb.exe": "SignalRGB – RGB-Polling",
    "wallpaper64.exe": "Wallpaper Engine – beim Spielen pausieren",
    "wallpaper32.exe": "Wallpaper Engine – beim Spielen pausieren",
    "obs64.exe": "OBS laeuft – Encoder-Last; NVENC nutzen, Vorschau ausschalten",
    "discord.exe": "Discord – Hardwarebeschleunigung/Overlay pruefen",
    "chrome.exe": "Chrome – Tabs mit Video/WebGL schliessen",
    "msedge.exe": "Edge – Tabs mit Video/WebGL schliessen",
    "firefox.exe": "Firefox – Tabs mit Video schliessen",
    "steamwebhelper.exe": "Steam-Webhelper – Steam-Fenster/Store schliessen",
    "nvidia app.exe": "NVIDIA App – Overlay/Instant Replay deaktivieren",
    "nvcontainer.exe": "NVIDIA Container (ShadowPlay/Overlay) – Instant Replay aus",
    "gamebar.exe": "Xbox Game Bar aktiv – deaktivieren",
    "gamebarftserver.exe": "Xbox Game Bar aktiv – deaktivieren",
    "rtss.exe": "RivaTuner (RTSS) – Overlay/Limiter kollidiert evtl. mit iRacing-Limiter",
    "msiafterburner.exe": "MSI Afterburner – Sensor-Polling",
    "hwinfo64.exe": "HWiNFO – Sensor-Polling kann Stotterer verursachen (Polling-Intervall erhoehen)",
    "crashplanservice.exe": "Backup-Dienst aktiv",
    "dropbox.exe": "Dropbox synchronisiert",
    "googledrivefs.exe": "Google Drive synchronisiert",
    "ovrserver_x64.exe": "Meta/Oculus-Runtime laeuft (VR-Modus?)",
    "virtualdesktop.streamer.exe": "Virtual Desktop Streamer aktiv (VR-Encoding)",
    "vrserver.exe": "SteamVR laeuft – wenn nicht in VR gefahren wird: beenden",
}
# Namens-Fragmente (fuer Prozesse mit Sonderzeichen/Versionen im Namen)
KNOWN_HOG_FRAGMENTS = {
    "racehub": "RaceHub-Overlay laeuft parallel zu iDash – doppelte Overlay-Suiten kosten CPU/GPU-Composition; eine abschalten",
    "racelab": "RaceLab-Overlay laeuft parallel zu iDash – doppelte Overlay-Suiten kosten CPU/GPU-Composition; eine abschalten",
    "simhub": "SimHub – Dash/LED-Updates; Refresh-Raten der Dashes senken",
    "crewchief": "CrewChief – normal, nur bei hoher Last pruefen",
    "logioptionsplus": "Logitech Options+ – Agent laeuft dauerhaft; bei Stotterern beenden",
    "armoury": "ASUS Armoury Crate – bekannt fuer CPU-Spikes/Stotterer",
    "claude": "Claude Desktop – beim Fahren schliessen",
}
IDASH_MARKERS = ("overlay_manager", "telemetry_server", "idash")

IR_CHANNELS = [
    "FrameRate", "CpuUsageFG", "CpuUsageBG", "GpuUsage",
    "ChanLatency", "ChanQuality", "ChanPartnerQuality", "ChanAvgLatency", "ChanClockSkew",
    "MemUsed", "MemSoftPageFaultSec",
    "IsOnTrack", "IsReplayPlaying", "SessionTime", "Speed", "OnPitRoad", "LapDistPct",
]
RENDERER_KEYS = [
    "AntiAliasMethod", "MSAASamples", "Sharpening", "SSAO", "SSRLevel", "EnableHDR",
    "ShadowMapType", "DynamicShadowMaps", "ShadowDetail", "DNSMEnable", "DNSMNumLights",
    "StaticShadowRes", "DynamicShadowRes", "ShaderQuality", "TwoPassTrees",
    "NumDynamicCubemaps", "NumFixedCubemaps", "MaxCockpitMirrors", "MirrorDetail",
    "VirtualMirrors", "MaxCarsToDraw", "MaxCarsToDrawInMirrors", "CrowdDetail",
    "GrandstandDetail", "ObjectDetail", "CarDetail", "ParticleDetail", "ParticlesFullRes",
    "HeatHaze", "MotionBlurDrivingCams", "Distortion", "LimitFrameRate", "DesiredFPSLimit",
    "MaxPreRenderedFrames", "VerticalSync", "VidMemToUseMB", "SysMemToUseMB",
    "LODMinFPSTarget", "LODPctMin", "LODPctMax", "RenderViewPerMonitor",
    "fullScreen", "border", "windowedWidth", "windowedHeight", "fullScreenWidth",
    "fullScreenHeight", "RefreshRate", "maxParticleThreads",
]


# ----------------------------------------------------------------------------
# Hilfsfunktionen
# ----------------------------------------------------------------------------
def _pct(xs, p):
    if not xs:
        return None
    s = sorted(xs)
    k = max(0, min(len(s) - 1, int(round((len(s) - 1) * p))))
    return s[k]


def _avg(xs):
    xs = [x for x in xs if x is not None]
    return (sum(xs) / len(xs)) if xs else None


def _fmt(x, nd=1, unit=""):
    if x is None:
        return "n/a"
    return f"{x:.{nd}f}{unit}"


def _powershell(cmd, timeout=15):
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd],
            capture_output=True, text=True, timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return out.stdout.strip()
    except Exception:
        return ""


def _reg_read(root, path, name):
    try:
        import winreg
        hk = {"HKCU": winreg.HKEY_CURRENT_USER, "HKLM": winreg.HKEY_LOCAL_MACHINE}[root]
        with winreg.OpenKey(hk, path) as k:
            v, _ = winreg.QueryValueEx(k, name)
            return v
    except Exception:
        return None


def iracing_docs_dir():
    cands = []
    up = Path(os.environ.get("USERPROFILE", Path.home()))
    for base in (up / "OneDrive", up):
        for d in ("Documents", "Dokumente"):
            cands.append(base / d / "iRacing")
    ps = _powershell("[Environment]::GetFolderPath('MyDocuments')")
    if ps:
        cands.insert(0, Path(ps) / "iRacing")
    for c in cands:
        if (c / "app.ini").exists():
            return c
    return None


def parse_ini(path):
    """Liest iRacing-INI (Sektion -> {key: value}); Kommentare (;) entfernt."""
    data, sect = {}, None
    try:
        for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.split(";", 1)[0].strip()
            if not line:
                continue
            if line.startswith("[") and line.endswith("]"):
                sect = line[1:-1].strip()
                data.setdefault(sect, {})
            elif "=" in line and sect is not None:
                k, v = line.split("=", 1)
                data[sect][k.strip()] = v.strip()
    except Exception:
        pass
    return data


def _ini_lookup(ini, key):
    for sect, kv in ini.items():
        if key in kv:
            return kv[key]
    return None


# ----------------------------------------------------------------------------
# GPU (NVML)
# ----------------------------------------------------------------------------
class Gpu:
    THROTTLE = {
        0x1: "GpuIdle", 0x2: "AppClockSetting", 0x4: "SwPowerCap (Power-Limit)",
        0x8: "HwSlowdown", 0x10: "SyncBoost", 0x20: "SwThermalSlowdown",
        0x40: "HwThermalSlowdown", 0x80: "HwPowerBrake", 0x100: "DisplayClockSetting",
    }

    def __init__(self):
        self.ok = False
        self.h = None
        self.info = {}
        if pynvml is None:
            return
        try:
            pynvml.nvmlInit()
            self.h = pynvml.nvmlDeviceGetHandleByIndex(0)
            name = pynvml.nvmlDeviceGetName(self.h)
            if isinstance(name, bytes):
                name = name.decode()
            drv = pynvml.nvmlSystemGetDriverVersion()
            if isinstance(drv, bytes):
                drv = drv.decode()
            mem = pynvml.nvmlDeviceGetMemoryInfo(self.h)
            self.info = {"name": name, "driver": drv, "vram_total_mb": mem.total / 2**20}
            try:
                self.info["power_limit_w"] = pynvml.nvmlDeviceGetEnforcedPowerLimit(self.h) / 1000
            except Exception:
                pass
            self.ok = True
        except Exception as e:
            self.info = {"error": str(e)}

    def sample(self):
        if not self.ok:
            return {}
        d = {}
        h = self.h
        try:
            u = pynvml.nvmlDeviceGetUtilizationRates(h)
            d["util"] = u.gpu
            d["mem_util"] = u.memory
        except Exception:
            pass
        try:
            m = pynvml.nvmlDeviceGetMemoryInfo(h)
            d["vram_mb"] = m.used / 2**20
        except Exception:
            pass
        try:
            d["temp"] = pynvml.nvmlDeviceGetTemperature(h, pynvml.NVML_TEMPERATURE_GPU)
        except Exception:
            pass
        try:
            d["power_w"] = pynvml.nvmlDeviceGetPowerUsage(h) / 1000
        except Exception:
            pass
        try:
            d["clock_mhz"] = pynvml.nvmlDeviceGetClockInfo(h, pynvml.NVML_CLOCK_GRAPHICS)
            d["mem_clock_mhz"] = pynvml.nvmlDeviceGetClockInfo(h, pynvml.NVML_CLOCK_MEM)
        except Exception:
            pass
        try:
            d["fan"] = pynvml.nvmlDeviceGetFanSpeed(h)
        except Exception:
            pass
        try:
            fn = getattr(pynvml, "nvmlDeviceGetCurrentClocksEventReasons", None) or \
                 getattr(pynvml, "nvmlDeviceGetCurrentClocksThrottleReasons", None)
            if fn:
                d["throttle"] = int(fn(h))
        except Exception:
            pass
        return d

    def throttle_names(self, mask):
        return [n for bit, n in self.THROTTLE.items() if mask & bit and bit != 0x1]


# ----------------------------------------------------------------------------
# irsdk-Sampler (eigener Thread, 20 Hz – faengt FPS-Einbrueche zwischen den
# 1-s-Systemsamples ein)
# ----------------------------------------------------------------------------
class IrSampler(threading.Thread):
    def __init__(self, hz=20.0):
        super().__init__(daemon=True)
        self.ir = irsdk.IRSDK() if irsdk else None
        self.hz = hz
        self.lock = threading.Lock()
        self.fps_win = []
        self.latest = {}
        self.connected = False
        self.stop_ev = threading.Event()
        self.cars_on_track = 0

    def run(self):
        if self.ir is None:
            return
        dt = 1.0 / self.hz
        while not self.stop_ev.is_set():
            try:
                if not self.ir.is_initialized:
                    self.ir.startup()
                if self.ir.is_initialized and self.ir.is_connected:
                    self.connected = True
                    self.ir.freeze_var_buffer_latest()
                    d = {}
                    for c in IR_CHANNELS:
                        try:
                            d[c] = self.ir[c]
                        except Exception:
                            pass
                    try:
                        arr = self.ir["CarIdxLapDistPct"] or []
                        self.cars_on_track = sum(1 for v in arr if v is not None and v >= 0)
                    except Exception:
                        pass
                    self.ir.unfreeze_var_buffer_latest()
                    with self.lock:
                        self.latest = d
                        if d.get("FrameRate"):
                            self.fps_win.append(float(d["FrameRate"]))
                else:
                    if self.connected:
                        try:
                            self.ir.shutdown()
                        except Exception:
                            pass
                    self.connected = False
                    with self.lock:
                        self.latest = {}
            except Exception:
                self.connected = False
            time.sleep(dt)

    def flush(self):
        """Liefert (latest, fps_liste_seit_letztem_flush)."""
        with self.lock:
            fps, self.fps_win = self.fps_win, []
            return dict(self.latest), fps


# ----------------------------------------------------------------------------
# Oculus/Meta-VR-Konfiguration (best-effort) — bei jedem Start mitgelesen, damit
# sie im Report neben der iRacing-Renderer-INI steht.
# ----------------------------------------------------------------------------
def read_oculus():
    """Headset (DeviceCache.json), Link-Encode (Registry RemoteHeadset) und die
    Renderaufloesung/ASW (neuestes PerfLog_*.json). Alles optional; fehlt Oculus
    oder ist ein Wert nicht lesbar, faellt er einfach weg."""
    o = {}
    base = Path(os.environ.get("LOCALAPPDATA", "")) / "Oculus"
    if not base.exists():
        return o
    # --- Headset + Link-Modus aus DeviceCache.json ---
    try:
        dc = json.loads((base / "DeviceCache.json").read_text(encoding="utf-8"))
        devs = [d for d in dc.get("devices", []) if d.get("type") == "headset"]
        hs = next((d for d in devs if d.get("connectionState") == "connected"), None) or (devs[0] if devs else None)
        if hs:
            sub = (hs.get("subtype") or "").lower()
            o["headset"] = OCULUS_MODELS.get(sub, sub or "unbekannt")
            o["airlink"] = bool(hs.get("isUsingAirLink"))
            o["link_usb"] = (hs.get("usbConnection") or {}).get("mode")
    except Exception:
        pass
    # --- Link-Encode aus der Registry (RemoteHeadset) ---
    rh = r"Software\Oculus\RemoteHeadset"
    for key, name in (("bitrate_mbps", "BitrateMbps"), ("dynamic_bitrate", "DBR"),
                      ("hevc", "HEVC"), ("encode_width_reg", "EncodeWidth"),
                      ("link_sharpening", "LinkSharpeningEnabled")):
        v = _reg_read("HKCU", rh, name)
        if v is not None:
            o[key] = v
    # --- Renderaufloesung / Encode / ASW aus dem neuesten PerfLog MIT Render-Daten ---
    # (die zuletzt geschriebene Log kann ein Service-Start-Stub ohne Render-Felder
    # sein -> neueste nehmen, die wirklich "app_render_width" enthaelt)
    try:
        logs = sorted(base.glob("PerfLog_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        txt = None
        for lp in logs[:8]:
            t = lp.read_text(encoding="utf-8", errors="ignore")
            if "app_render_width" in t:
                txt, o["perflog"] = t, lp.name
                break
        if txt:

            def last(field, cast):
                for v in reversed(re.findall(r'"' + field + r'"\s*:\s*"?([0-9.]+)', txt)):
                    try:
                        c = cast(v)
                        if c:
                            return c
                    except Exception:
                        pass
                return None
            for key, field, cast in (("render_w", "app_render_width", int),
                                     ("render_h", "app_render_height", int),
                                     ("encode_w", "encode_width", int),
                                     ("encode_h", "encode_height", int),
                                     ("ppd_override", "pixels_per_display_pixel_override", float)):
                val = last(field, cast)
                if val is not None:
                    o[key] = val
            o["asw"] = ('"asw_gk": 1' in txt) or ('"asw_asw_available"' in txt)
    except Exception:
        pass
    return o


# ----------------------------------------------------------------------------
# Statische Checks (Windows + iRacing-Config)
# ----------------------------------------------------------------------------
def static_checks(gpu: Gpu, renderer_name=None):
    s = {"os": f"{platform.system()} {platform.release()} build {platform.version()}"}
    s["cpu"] = platform.processor()
    s["cpu_cores"] = psutil.cpu_count(logical=False)
    s["cpu_threads"] = psutil.cpu_count(logical=True)
    s["ram_total_gb"] = psutil.virtual_memory().total / 2**30
    s["gpu"] = gpu.info

    cpu_name = _powershell("(Get-CimInstance Win32_Processor).Name")
    if cpu_name:
        s["cpu"] = cpu_name.strip()
    plan = _powershell("powercfg /getactivescheme")
    m = re.search(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", plan, re.I)
    guid = m.group(1).lower() if m else ""
    s["power_plan_guid"] = guid
    s["power_plan"] = {
        "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c": "Höchstleistung",
        "e9a42b02-d5df-448d-aa00-03f14749eb61": "Ultimative Leistung",
        "381b4222-f694-41f0-9685-ff5bb260df2e": "Ausbalanciert",
        "a1841308-3541-4fab-bc81-f71556f20b4a": "Energiesparmodus",
    }.get(guid, plan.strip() or "unbekannt")
    s["gamedvr_enabled"] = _reg_read("HKCU", r"System\GameConfigStore", "GameDVR_Enabled")
    s["gamedvr_fse"] = _reg_read("HKCU", r"System\GameConfigStore", "GameDVR_FSEBehaviorMode")
    s["gamedvr_appcapture"] = _reg_read("HKCU", r"SOFTWARE\Microsoft\Windows\CurrentVersion\GameDVR",
                                        "AppCaptureEnabled")
    # Das ist der Schalter hinter „Aufzeichnen, was geschehen ist" (Hintergrund-
    # aufzeichnung). Fehlt der Wert, ist sie AUS. GameDVR_Enabled in
    # GameConfigStore ist nur das Legacy-Feature-Flag, NICHT die Aufzeichnung.
    s["gamedvr_background"] = _reg_read("HKCU", r"SOFTWARE\Microsoft\Windows\CurrentVersion\GameDVR",
                                        "HistoricalCaptureEnabled")
    s["hags"] = _reg_read("HKLM", r"SYSTEM\CurrentControlSet\Control\GraphicsDrivers", "HwSchMode")
    s["game_mode"] = _reg_read("HKCU", r"SOFTWARE\Microsoft\GameBar", "AutoGameModeEnabled")
    s["gamebar_use"] = _reg_read("HKCU", r"SOFTWARE\Microsoft\GameBar", "UseNexusForGameBarEnabled")
    mon = _powershell(
        "Get-CimInstance Win32_VideoController | Where-Object {$_.CurrentRefreshRate} | "
        "Select-Object -First 1 -ExpandProperty CurrentRefreshRate")
    try:
        s["refresh_hz"] = float(mon)
    except Exception:
        s["refresh_hz"] = None

    # Oculus/Meta-VR-Konfiguration (leeres dict, wenn kein Oculus installiert)
    s["oculus"] = read_oculus()

    docs = iracing_docs_dir()
    s["iracing_docs"] = str(docs) if docs else None
    s["iracing_docs_in_onedrive"] = bool(docs and "onedrive" in str(docs).lower())
    s["renderer"] = {}
    if docs:
        rname = renderer_name or "rendererDX11Monitor.ini"
        rp = docs / rname
        if not rp.exists():
            rp = docs / "rendererDX11.ini"
        ini = parse_ini(rp)
        s["renderer_file"] = str(rp)
        for k in RENDERER_KEYS:
            v = _ini_lookup(ini, k)
            if v is not None:
                try:
                    s["renderer"][k] = float(v) if "." in v else int(v)
                except ValueError:
                    s["renderer"][k] = v
    return s


# ----------------------------------------------------------------------------
# Monitor-Schleife
# ----------------------------------------------------------------------------
class Monitor:
    def __init__(self, interval=1.0, top_n=8, wait_for_sim=True, duration=None,
                 log_path=None, quiet=False):
        self.interval = interval
        self.top_n = top_n
        self.wait_for_sim = wait_for_sim
        self.duration = duration
        self.quiet = quiet
        self.gpu = Gpu()
        self.ir = IrSampler()
        self.samples = []
        self.proc_acc = {}   # name -> [sum_cpu_pct_total, n, max]
        self.log_fh = open(log_path, "w", encoding="utf-8") if log_path else None
        self.ncpu = psutil.cpu_count(logical=True) or 1
        self._sim = None
        self._ui = None
        self._last_disk = psutil.disk_io_counters()
        self._last_net = psutil.net_io_counters()
        self._last_t = time.time()
        self.static = None

    # -- Prozesse ---------------------------------------------------------
    def _find_sim(self):
        for p in psutil.process_iter(["name"]):
            n = (p.info.get("name") or "").lower()
            # startswith statt ==: faengt jede iracingsim*-Variante ab. Achtung: bei
            # hoeher privilegiertem Sim (z.B. VR ueber die Oculus-Runtime) liefert
            # psutil den Namen evtl. LEER -> dann greift stattdessen der irsdk-Trigger.
            if n.startswith("iracingsim") and n.endswith(".exe"):
                return p
        return None

    def _iracing_up(self) -> bool:
        """iRacing laeuft? Prozess gefunden ODER Telemetrie fliesst (irsdk connected).
        Der irsdk-Weg ist rechte-unabhaengig und funktioniert in VR wie flach — der
        reine Prozessname scheitert, wenn der VR-Sim eleviert laeuft."""
        if self._find_sim() is not None:
            return True
        return bool(getattr(self.ir, "connected", False))

    def _vr_runtime(self, names=None):
        """Name der waehrend der Session gesehenen VR-Runtime (oder None).
        `names` = Menge gesehener Prozessnamen; default sind die live
        aggregierten (proc_acc). Beim Nachgenerieren aus Samples uebergibt
        report() die Namen aus den Sample-Top-Listen (proc_acc ist dann leer)."""
        src = names if names is not None else getattr(self, "proc_acc", {})
        for k in src:
            lbl = VR_RUNTIMES.get((k or "").lower())
            if lbl:
                return lbl
        return None

    def _proc_sample(self):
        """CPU pro Prozess (in % der GESAMT-CPU), sim/ui/idash/top-Liste."""
        rows = []
        idash = 0.0
        sim = ui = None
        for p in psutil.process_iter(["name", "pid", "cmdline"]):
            try:
                n = (p.info.get("name") or "")
                nl = n.lower()
                if nl in ("system idle process", "idle", ""):
                    continue
                c = p.cpu_percent(None) / self.ncpu   # 100 = ganze CPU
                cmd = " ".join(p.info.get("cmdline") or []).lower()
                if nl == SIM_EXE:
                    sim = (p, c)
                elif nl == UI_EXE:
                    ui = (p, c)
                is_idash = (nl.startswith("python") and any(m in cmd for m in IDASH_MARKERS)) \
                    or nl == "qtwebengineprocess.exe" or nl.startswith("idash")
                if is_idash:
                    idash += c
                    key = "iDash (" + (n if nl != "qtwebengineprocess.exe" else "QtWebEngine") + ")"
                else:
                    key = n
                rows.append((key, c))
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue
        # gleiche Namen zusammenfassen (z.B. 20x chrome.exe)
        agg = {}
        for k, c in rows:
            agg[k] = agg.get(k, 0.0) + c
        for k, c in agg.items():
            a = self.proc_acc.setdefault(k, [0.0, 0, 0.0])
            a[0] += c; a[1] += 1; a[2] = max(a[2], c)
        top = sorted(((k, c) for k, c in agg.items() if k.lower() not in (SIM_EXE,)),
                     key=lambda kv: -kv[1])[:self.top_n]
        return sim, ui, idash, top

    # -- ein Sample -------------------------------------------------------
    def sample(self):
        now = time.time()
        dt = max(1e-3, now - self._last_t)
        self._last_t = now
        per_core = psutil.cpu_percent(percpu=True)
        vm = psutil.virtual_memory()
        try:
            freq = psutil.cpu_freq()
            freq_mhz = freq.current if freq else None
        except Exception:
            freq_mhz = None
        disk = psutil.disk_io_counters()
        net = psutil.net_io_counters()
        d_rd = (disk.read_bytes - self._last_disk.read_bytes) / dt / 2**20
        d_wr = (disk.write_bytes - self._last_disk.write_bytes) / dt / 2**20
        n_rx = (net.bytes_recv - self._last_net.bytes_recv) / dt / 1024
        n_tx = (net.bytes_sent - self._last_net.bytes_sent) / dt / 1024
        self._last_disk, self._last_net = disk, net

        sim, ui, idash, top = self._proc_sample()
        simd = {}
        if sim:
            p, c = sim
            try:
                mi = p.memory_info()
                simd = {"cpu_total_pct": c, "rss_mb": mi.rss / 2**20,
                        "threads": p.num_threads(), "prio": str(p.nice()),
                        "affinity": len(p.cpu_affinity()) if hasattr(p, "cpu_affinity") else None}
            except Exception:
                simd = {"cpu_total_pct": c}
        uid = {"cpu_total_pct": ui[1]} if ui else {}

        latest, fps_list = self.ir.flush()
        gp = self.gpu.sample()

        rec = {
            "t": now,
            "cpu_total": sum(per_core) / len(per_core) if per_core else None,
            "cpu_core_max": max(per_core) if per_core else None,
            "cpu_cores": per_core,
            "cpu_mhz": freq_mhz,
            "ram_used_gb": (vm.total - vm.available) / 2**30,
            "ram_avail_gb": vm.available / 2**30,
            "disk_rd_mbs": d_rd, "disk_wr_mbs": d_wr,
            "net_rx_kbs": n_rx, "net_tx_kbs": n_tx,
            "gpu": gp,
            "sim": simd, "ui": uid, "idash_cpu_total_pct": idash,
            "top": top,
            "ir_connected": self.ir.connected,
            "ir": {k: latest.get(k) for k in IR_CHANNELS if k in latest},
            "fps_avg": _avg(fps_list), "fps_min": min(fps_list) if fps_list else None,
            "fps_max": max(fps_list) if fps_list else None,
            "cars_on_track": self.ir.cars_on_track,
        }
        self.samples.append(rec)
        if self.log_fh:
            self.log_fh.write(json.dumps(rec, default=float) + "\n")
            self.log_fh.flush()
        return rec

    def _line(self, rec):
        ir = rec["ir"]
        g = rec["gpu"]
        fps = f"FPS {_fmt(rec['fps_avg'], 0)} (min {_fmt(rec['fps_min'], 0)})" if rec["fps_avg"] else "FPS n/a"
        fg = ir.get("CpuUsageFG"); bg = ir.get("CpuUsageBG"); gu = ir.get("GpuUsage")
        irs = f"FG {_fmt(fg * 100 if fg is not None else None, 0, '%')} BG {_fmt(bg * 100 if bg is not None else None, 0, '%')} iRGPU {_fmt(gu * 100 if gu is not None else None, 0, '%')}"
        gpu = (f"GPU {_fmt(g.get('util'), 0, '%')} {_fmt(g.get('temp'), 0, '°C')} "
               f"{_fmt(g.get('power_w'), 0, 'W')} {_fmt(g.get('clock_mhz'), 0, 'MHz')} "
               f"VRAM {_fmt((g.get('vram_mb') or 0) / 1024, 1, 'G')}") if g else "GPU n/a"
        thr = self.gpu.throttle_names(g.get("throttle", 0)) if g else []
        thr_s = f" ⚠{','.join(thr)}" if thr else ""
        simc = rec["sim"].get("cpu_total_pct")
        sim_s = f"iR {_fmt(simc, 0, '%')} {_fmt(rec['sim'].get('rss_mb', 0) / 1024, 1, 'G')}" if rec["sim"] else "iR –"
        top = ", ".join(f"{k}:{c:.0f}%" for k, c in rec["top"][:3] if c >= 1)
        return (f"[{datetime.fromtimestamp(rec['t']).strftime('%H:%M:%S')}] {fps} | CPU {_fmt(rec['cpu_total'], 0, '%')}"
                f" (Kern max {_fmt(rec['cpu_core_max'], 0, '%')}) | {irs} | {gpu}{thr_s} | RAM {_fmt(rec['ram_used_gb'], 1, 'G')}"
                f" | {sim_s} | iDash {_fmt(rec['idash_cpu_total_pct'], 1, '%')} | {top}")

    def run(self):
        self.static = static_checks(self.gpu)
        print_static(self.static)
        if not self.gpu.ok:
            print(f"Hinweis: NVML nicht verfuegbar ({self.gpu.info.get('error', 'kein pynvml')}) – GPU-Daten fehlen.")
        self.ir.start()
        psutil.cpu_percent(percpu=True)  # Primer
        for p in psutil.process_iter():
            try:
                p.cpu_percent(None)
            except Exception:
                pass

        if self.wait_for_sim:
            print("Warte auf iRacing (Prozess ODER Telemetrie) … Ctrl+C zum Abbrechen")
            while not self._iracing_up():
                time.sleep(2)
            print("iRacing laeuft – Aufzeichnung startet.")
        t0 = time.time()
        seen_sim = False
        miss = 0
        try:
            while True:
                time.sleep(self.interval)
                rec = self.sample()
                # "iRacing laeuft" = Sim-Prozess sichtbar ODER Telemetrie fliesst.
                # Bei eleviertem VR-Sim ist rec["sim"] evtl. None (kein Prozesszugriff),
                # die irsdk-Kanaele (FPS/CpuUsageFG/GpuUsage) werden aber trotzdem
                # geloggt -> der Report ist nutzbar, nur die Sim-eigene CPU/RAM-Zeile
                # fehlt (dafuer als Admin starten).
                up = bool(rec["sim"]) or bool(getattr(self.ir, "connected", False))
                if up:
                    seen_sim = True
                    miss = 0
                elif seen_sim and self.wait_for_sim:
                    # erst nach 5 Samples ohne Sim/Telemetrie beenden (transiente
                    # AccessDenied/NoSuchProcess-Fehler beim Prozess-Scan)
                    miss += 1
                    if miss >= 5:
                        print("iRacing beendet – Report wird erstellt.")
                        break
                if not self.quiet:
                    print(self._line(rec))
                if self.duration and time.time() - t0 >= self.duration:
                    break
        except KeyboardInterrupt:
            print("\nAbbruch – Report wird erstellt.")
        finally:
            self.ir.stop_ev.set()
            if self.log_fh:
                self.log_fh.close()
        return self.report()

    # -- Auswertung -------------------------------------------------------
    def report(self):
        S = self.samples
        st = self.static or {}
        ren = st.get("renderer", {})
        rep = {"static": st, "n_samples": len(S), "findings": []}
        if not S:
            return rep
        sim_s = [s for s in S if s["sim"]] or S
        # Auswertung NUR on-track: Garage/Session-Start/-Ende haben eigene
        # Lastprofile (Loading, Upload-Tools) und wuerden die Fahr-Statistik
        # verfaelschen. Off-track wird separat ausgewiesen.
        on = [s for s in sim_s if s["ir"].get("IsOnTrack")]
        rep["on_track_fallback"] = not on
        if not on:
            on = sim_s   # nie on-track gewesen: alles auswerten, aber im Report kennzeichnen
        off = [s for s in sim_s if s["ir"].get("IsOnTrack") is False and s["fps_avg"]]
        rep["duration_s"] = S[-1]["t"] - S[0]["t"]
        rep["sim_seen"] = any(s["sim"] for s in S)
        rep["n_on_track"] = len(on)
        rep["offtrack"] = {
            "n": len(off), "fps_avg": _avg([s["fps_avg"] for s in off]),
            "fps_p5_low": _pct([s["fps_min"] for s in off if s["fps_min"]], 0.05),
            "cpu_avg": _avg([s["cpu_total"] for s in off]),
        } if off else {}

        # --- FPS ---
        fps_all = [s["fps_avg"] for s in on if s["fps_avg"]]
        fps_min = [s["fps_min"] for s in on if s["fps_min"]]
        refresh = st.get("refresh_hz") or 60.0
        target = refresh
        if ren.get("LimitFrameRate") == 1 and ren.get("DesiredFPSLimit"):
            target = min(refresh, float(ren["DesiredFPSLimit"]))
        # VR: das Headset gibt den Takt vor — Desktop-Refresh/FPS-Limit sind egal.
        # Headset-Takt aus der beobachteten FPS-Obergrenze (p95) ableiten.
        # Prozessnamen aus proc_acc (live) UND den Sample-Top-Listen (Nachgenerieren).
        _seen = set(getattr(self, "proc_acc", {}).keys())
        for _s in S:
            for _k, _c in (_s.get("top") or []):
                _seen.add(_k)
        vr_rt = self._vr_runtime(_seen)
        vr_hz = _nearest_vr_hz(_pct(fps_all, 0.95)) if (vr_rt and fps_all) else None
        if vr_hz:
            self.target_fps = vr_hz
        rep["vr"] = {"active": bool(vr_rt), "runtime": vr_rt, "headset_hz": vr_hz}
        if getattr(self, "target_fps", None):
            target = float(self.target_fps)   # z.B. VR-Headset-Takt (72/90/120)
        stutters = [s for s in on if s["fps_avg"] and s["fps_min"] and s["fps_min"] < 0.6 * s["fps_avg"]]
        below = [f for f in fps_all if f < 0.9 * target]
        rep["fps"] = {
            "target": target, "avg": _avg(fps_all), "p1_low": _pct(fps_min, 0.01),
            "p5_low": _pct(fps_min, 0.05), "min": min(fps_min) if fps_min else None,
            "share_below_target_pct": 100 * len(below) / len(fps_all) if fps_all else None,
            "stutter_windows": len(stutters),
        }
        # --- iRacing-eigene Kanaele ---
        def irvals(k):
            return [s["ir"].get(k) for s in on if s["ir"].get(k) is not None]
        fg, bg, gu = irvals("CpuUsageFG"), irvals("CpuUsageBG"), irvals("GpuUsage")
        rep["ir"] = {
            "cpu_fg_avg": _avg(fg), "cpu_fg_p95": _pct(fg, 0.95),
            "cpu_bg_avg": _avg(bg), "cpu_bg_p95": _pct(bg, 0.95),
            "gpu_avg": _avg(gu), "gpu_p95": _pct(gu, 0.95),
            "lat_avg": _avg(irvals("ChanAvgLatency")) or _avg(irvals("ChanLatency")),
            "lat_max": max(irvals("ChanLatency") or [0]) or None,
            "quality_min": min(irvals("ChanQuality") or [1.0]),
            "pagefaults_avg": _avg(irvals("MemSoftPageFaultSec")),
            "memused_max_mb": max(irvals("MemUsed") or [0]) or None,
            "cars_max": max((s["cars_on_track"] for s in on), default=0),
        }
        # --- System ---
        cores_avg = [_avg([s["cpu_cores"][i] for s in on if s["cpu_cores"]]) for i in range(self.ncpu)] \
            if on[0]["cpu_cores"] else []
        rep["cpu"] = {
            "total_avg": _avg([s["cpu_total"] for s in on]),
            "core_max_avg": _avg([s["cpu_core_max"] for s in on]),
            "core_max_p95": _pct([s["cpu_core_max"] for s in on if s["cpu_core_max"] is not None], 0.95),
            "hottest_core": (max(range(len(cores_avg)), key=lambda i: cores_avg[i] or 0) if cores_avg else None),
            "hottest_core_avg": max((c for c in cores_avg if c is not None), default=None),
            "mhz_avg": _avg([s["cpu_mhz"] for s in on]),
        }
        rep["ram"] = {"used_max_gb": max(s["ram_used_gb"] for s in on),
                      "avail_min_gb": min(s["ram_avail_gb"] for s in on)}
        rep["io"] = {"disk_rd_max_mbs": max(s["disk_rd_mbs"] for s in on),
                     "disk_wr_max_mbs": max(s["disk_wr_mbs"] for s in on),
                     "net_rx_avg_kbs": _avg([s["net_rx_kbs"] for s in on]),
                     "net_tx_avg_kbs": _avg([s["net_tx_kbs"] for s in on])}
        g = [s["gpu"] for s in on if s["gpu"]]
        thr_seen = {}
        for s in g:
            for n in self.gpu.throttle_names(s.get("throttle", 0)):
                thr_seen[n] = thr_seen.get(n, 0) + 1
        vram_total = (self.gpu.info.get("vram_total_mb") or 0)
        rep["gpu"] = {
            "util_avg": _avg([x.get("util") for x in g]), "util_p95": _pct([x.get("util") for x in g if x.get("util") is not None], 0.95),
            "temp_max": max((x.get("temp") or 0) for x in g) if g else None,
            "power_avg": _avg([x.get("power_w") for x in g]), "power_max": max((x.get("power_w") or 0) for x in g) if g else None,
            "power_limit": self.gpu.info.get("power_limit_w"),
            "clock_avg": _avg([x.get("clock_mhz") for x in g]), "clock_min": min((x.get("clock_mhz") or 9e9) for x in g) if g else None,
            "vram_max_mb": max((x.get("vram_mb") or 0) for x in g) if g else None, "vram_total_mb": vram_total,
            "throttle_seen": {k: 100 * v / len(g) for k, v in thr_seen.items()} if g else {},
        }
        sim = [s["sim"] for s in on if s["sim"]]
        rep["sim"] = {
            "cpu_avg": _avg([x.get("cpu_total_pct") for x in sim]),
            "rss_max_mb": max((x.get("rss_mb") or 0) for x in sim) if sim else None,
            "threads_max": max((x.get("threads") or 0) for x in sim) if sim else None,
            "prio": sim[-1].get("prio") if sim else None,
            "affinity": sim[-1].get("affinity") if sim else None,
        }
        rep["idash_cpu_avg"] = _avg([s["idash_cpu_total_pct"] for s in on])
        rep["ui_cpu_avg"] = _avg([s["ui"].get("cpu_total_pct") for s in on if s["ui"]])
        # Hintergrund-Prozesse: aus den Top-N-Listen der Samples, getrennt
        # on-track / off-track (ein Prozess, der nur in der Garage frisst,
        # stoert das Fahren nicht – wohl aber Session-Start/Boxenstopp-Menue).
        def _proc_split(samples):
            acc = {}
            for s_ in samples:
                for k, c in s_.get("top") or []:
                    a = acc.setdefault(k, [0.0, 0.0])
                    a[0] += c; a[1] = max(a[1], c)
            n = max(1, len(samples))
            return {k: (v[0] / n, v[1]) for k, v in acc.items()}
        p_on, p_off = _proc_split(on), _proc_split(off)
        procs = []
        for k in set(p_on) | set(p_off):
            if k.lower() == SIM_EXE:
                continue
            a_on, m_on = p_on.get(k, (0.0, 0.0))
            a_off, m_off = p_off.get(k, (0.0, 0.0))
            procs.append({"name": k, "avg_pct": a_on, "max_pct": max(m_on, m_off),
                          "avg_off_pct": a_off, "max_on_pct": m_on})
        procs.sort(key=lambda r: -(r["avg_pct"] + 0.25 * r["avg_off_pct"]))
        rep["top_procs"] = procs[:15]

        # --- FPS nach Streckenabschnitt (10 Bins) + Anlaufphase ---
        bins = {}
        for s_ in on:
            f, p = s_.get("fps_avg"), s_["ir"].get("LapDistPct")
            if f and p is not None and p >= 0:
                b = min(9, int(p * 10))
                bins.setdefault(b, []).append((f, s_["fps_min"] or f, s_["ir"].get("CpuUsageFG") or 0,
                                               s_["ir"].get("GpuUsage") or 0))
        rep["fps_by_section"] = [
            {"from_pct": b * 10, "n": len(v), "avg": _avg([x[0] for x in v]), "min": min(x[1] for x in v),
             "p5_low": _pct([x[1] for x in v], 0.05), "fg": _avg([x[2] for x in v]), "gpu": _avg([x[3] for x in v])}
            for b, v in sorted(bins.items())]
        t0 = on[0]["t"]
        warm = [s_["fps_avg"] for s_ in on if s_["fps_avg"] and s_["t"] - t0 < 300]
        rest = [s_["fps_avg"] for s_ in on if s_["fps_avg"] and s_["t"] - t0 >= 300]
        rep["fps_warmup"] = {"first5_avg": _avg(warm), "rest_avg": _avg(rest)}

        rep["findings"] = self._findings(rep)
        return rep

    def _findings(self, rep):
        F = []
        st = rep["static"]; ren = st.get("renderer", {})
        fps, ir, gpu, cpu = rep.get("fps", {}), rep.get("ir", {}), rep.get("gpu", {}), rep.get("cpu", {})

        def add(sev, title, detail):
            F.append({"sev": sev, "title": title, "detail": detail})

        # --- VR-Modus ---
        vr = rep.get("vr") or {}
        if vr.get("active"):
            hz = vr.get("headset_hz")
            add("info", f"VR-Modus erkannt ({vr.get('runtime')})" + (f" · Headset ~{hz:.0f} Hz" if hz else ""),
                "Bewertet wird gegen den Headset-Takt, nicht den Desktop-Monitor. Ziel in VR: die FPS konstant AUF "
                "dem Headset-Takt halten — jeder Einbruch darunter loest Reprojection/ASW aus (die FPS halbiert sich, "
                "z.B. auf 45 bei 90 Hz). iRacings eigener GpuUsage-Wert misst die VR-Compositor-Last (Distortion/"
                "Timewarp/Encode) NICHT mit — dafuer ist die NVML-GPU-Zahl massgeblich.")
            if hz and fps.get("p1_low") and abs(fps["p1_low"] - hz / 2.0) <= 4:
                add("mittel", "Reprojection/ASW greift zeitweise",
                    f"1%-Low {_fmt(fps.get('p1_low'), 0)} ≈ halber Headset-Takt ({hz / 2:.0f}) — in diesen Momenten "
                    "rechnet die Runtime Zwischenbilder (Ghosting/Unruhe). VRAM/Overlay-Last senken oder die "
                    "Renderaufloesung eine Stufe runter, damit die FPS konstant oben bleiben.")
            oc = st.get("oculus") or {}
            if oc.get("render_w") and oc.get("render_h"):
                mpx = oc["render_w"] * oc["render_h"] / 1e6
                add("info", f"VR-Renderaufloesung {oc['render_w']}×{oc['render_h']} (~{mpx:.1f} MPx)",
                    "Das ist der groesste VRAM-/GPU-Hebel in VR — die Pixelmenge, die iRacing pro Frame rendert. "
                    "Bei knappem VRAM (siehe oben) hier zuerst ansetzen: in der Oculus-App die Renderaufloesung eine "
                    "Stufe senken (bzw. per Debug-Tool Pixels-Per-Display-Pixel leicht < 1.0). Werte deutlich ueber der "
                    "nativen Headset-Aufloesung sind Supersampling und kosten quadratisch VRAM/GPU.")
            br = oc.get("bitrate_mbps")
            try:
                br_i = int(br) if br is not None else 0
            except (TypeError, ValueError):
                br_i = 0
            if br_i >= 400 and not oc.get("hevc"):
                add("info", f"Link-Bitrate {br_i} Mbps in H.264 ({'dynamisch' if oc.get('dynamic_bitrate') else 'fest'})",
                    "Sehr hohe feste Bitrate ueber H.264 kostet GPU-Encode (NVENC) und Waerme, ohne sichtbar besser zu "
                    "sein. HEVC bringt bei gleicher Optik ~halbe Bitrate (weniger Encode-Last), oder ~300–400 Mbps "
                    "testen. Bei sauberem USB3-Link ist die Bandbreite nicht das Problem — die Encode-Last schon.")

        # --- Engpass-Analyse ---
        fg95, gu95, gutil95 = ir.get("cpu_fg_p95"), ir.get("gpu_p95"), gpu.get("util_p95")
        below = fps.get("share_below_target_pct") or 0
        if fps.get("avg"):
            if below > 15:
                add("hoch", f"FPS in {below:.0f}% der Zeit unter Ziel ({fps['target']:.0f})",
                    f"Ø {fps['avg']:.0f} FPS, 1%-Low {_fmt(fps.get('p1_low'), 0)}, Minimum {_fmt(fps.get('min'), 0)}.")
            gpu_bound = (gu95 or 0) >= 0.9 or (gutil95 or 0) >= 95
            if gpu_bound:
                pc = (gpu.get("throttle_seen") or {}).get("SwPowerCap (Power-Limit)", 0)
                add("hoch" if below > 10 else "mittel", "GPU-limitiert",
                    f"NVML-Auslastung Ø {_fmt(gpu.get('util_avg'), 0, '%')} / p95 {_fmt(gutil95, 0, '%')}, Ø {_fmt(gpu.get('power_avg'), 0, ' W')} "
                    f"von {_fmt(gpu.get('power_limit'), 0, ' W')} Limit, {pc:.0f}% der Zeit im Power-Limit. "
                    f"(iRacings eigener GpuUsage-Wert zeigt nur {_fmt((gu95 or 0) * 100, 0, '%')} – der misst nicht die Auslastung, sondern Wartezeit; "
                    "die NVML-Zahl ist massgeblich.) Bei Triple-Screen 7680×1440 ist die Pixelmenge der Haupttreiber. Reihenfolge mit "
                    "dem groessten Effekt: MSAA 4×→2× (oder SMAA), MaxCarsToDraw/-InMirrors senken, Objekt-/Auto-Detail eine Stufe "
                    "runter, Partikel nicht Full-Res, Cockpit-Spiegel begrenzen. Alternativ FPS-Limit auf ~150 setzen: gleiche Optik, "
                    "aber Reserve fuer Start/Verkehr und weniger Power-Limit-Takteinbrueche.")
            if (fg95 or 0) >= 0.85:
                add("hoch", "CPU-limitiert (iRacing-Hauptthread)",
                    f"CpuUsageFG p95 {_fmt(fg95 * 100, 0, '%')} (>85% = Render-Thread am Anschlag). Das ist der Einzelkern-Pfad: "
                    "hilft NICHT mehr GPU-Settings runter, sondern weniger Draw-Calls: MaxCarsToDraw, Spiegel-Autos, Crowd/Grandstand, "
                    "dynamische Schatten (DNSM), Zwei-Pass-Baeume aus; Hintergrund-Prozesse vom Kern nehmen.")
            if (ir.get("cpu_bg_p95") or 0) >= 0.85:
                add("mittel", "iRacing-Hintergrund-Threads am Limit",
                    f"CpuUsageBG p95 {_fmt(ir['cpu_bg_p95'] * 100, 0, '%')} – Physik/Netz/Audio-Threads konkurrieren mit anderen Programmen. "
                    "Hintergrund-Prozesse reduzieren; maxParticleThreads pruefen.")
            if not gpu_bound and (gu95 or 0) < 0.8 and (fg95 or 0) < 0.8 and below > 8:
                if vr.get("active"):
                    add("mittel", "FPS unter dem Headset-Takt, obwohl iRacing CPU/GPU nicht am Anschlag meldet",
                        f"CpuUsageFG p95 {_fmt((fg95 or 0) * 100, 0, '%')}, iRacing-GpuUsage p95 {_fmt((gu95 or 0) * 100, 0, '%')} – "
                        f"in VR steckt die Last dann meist im VR-Compositor (Distortion/Timewarp/ASW) und in der Encode-/Link-"
                        f"Kette, die iRacings GpuUsage NICHT sieht (NVML-GPU real Ø {_fmt(gpu.get('util_avg'), 0, '%')} / "
                        f"p95 {_fmt(gutil95, 0, '%')}). Hebel: Renderaufloesung/Supersampling eine Stufe runter, VRAM entlasten "
                        "(Texturen/MaxCarsToDraw), Desktop-Overlays (im Headset unsichtbar) beenden, NVIDIA-Energieverwaltung "
                        "auf „Max. Leistung bevorzugen“.")
                else:
                    add("mittel", "FPS-Einbrueche, obwohl iRacing weder CPU noch GPU als ausgelastet meldet",
                        f"CpuUsageFG p95 {_fmt((fg95 or 0) * 100, 0, '%')}, GpuUsage p95 {_fmt((gu95 or 0) * 100, 0, '%')} – "
                        "die Bremse liegt also AUSSERHALB des Sim-Threads: typisch (a) Desktop-Composition/DWM bei Borderless-Triple-Screen "
                        "(→ „Optimierungen fuer Spiele im Fenstermodus“ an, oder echtes Fullscreen testen), (b) andere Prozesse auf dem "
                        "Render-Kern (Overlays, RGB-/Sensor-Tools), (c) Limiter-Kollision (RTSS/NVIDIA-Panel + iRacing-Limiter), "
                        "(d) Treiber-Energiesparen (NVIDIA-Panel: Energieverwaltung → Max. Leistung bevorzugen). "
                        "Der Live-Monitor (NVML-GPU-Last inkl. DWM, Kern-Auslastung, Prozesse) entscheidet, welcher Fall vorliegt.")
            sec = rep.get("fps_by_section") or []
            if fps.get("avg") and sec:
                worst = sorted(sec, key=lambda r: (r["p5_low"] or 0))[:2]
                bad = [r for r in worst if (r["p5_low"] or 0) < 0.85 * fps["avg"]]
                if bad:
                    add("info", "Schwaechste Streckenabschnitte: " + ", ".join(f"{r['from_pct']}–{r['from_pct'] + 10}% (5%-Low {r['p5_low']:.0f})" for r in bad),
                        "Abschnitte mit vielen Objekten/Autos im Blick (Start-Ziel, Boxengasse, Tribuenen) – hier greifen MaxCarsToDraw, "
                        "Grandstand-/Crowd-/Pit-Object-Detail und Spiegel-Autos.")
            wu = rep.get("fps_warmup") or {}
            if wu.get("first5_avg") and wu.get("rest_avg") and wu["first5_avg"] < 0.9 * wu["rest_avg"]:
                add("info", f"Anlaufphase: erste 5 min Ø {wu['first5_avg']:.0f} FPS vs. danach Ø {wu['rest_avg']:.0f}",
                    "Shader-/Textur-Streaming und Auto-Spawns beim Session-Start. Normal; vor dem Rennstart 1–2 Runden fahren oder "
                    "kurz in der Box warten, bis es sich beruhigt. Bei Cache auf HDD/OneDrive verstaerkt.")
        if fps.get("stutter_windows", 0) >= 3:
            add("hoch", f"{fps['stutter_windows']} Stotter-Fenster erkannt",
                "In diesen Sekunden fiel die Minimal-FPS unter 60% des Durchschnitts. Ursachen sind meist Hintergrundprozesse, "
                "Texture-Streaming (LoadTexturesWhenDriving), OneDrive/Defender-Zugriffe oder GPU-Drossel-Ereignisse.")

        # --- GPU-Drossel ---
        for name, pct in (gpu.get("throttle_seen") or {}).items():
            if pct < 3:
                continue
            if "Power" in name:
                add("mittel", f"GPU im Power-Limit ({pct:.0f}% der Zeit)",
                    f"Ø {_fmt(gpu.get('power_avg'), 0, 'W')}, max {_fmt(gpu.get('power_max'), 0, 'W')}, Limit {_fmt(gpu.get('power_limit'), 0, 'W')}. "
                    "Power-Limit im Treiber/Afterburner anheben oder Undervolting-Kurve setzen.")
            elif "Thermal" in name:
                add("hoch", f"GPU thermisch gedrosselt ({pct:.0f}% der Zeit)",
                    f"Max. Temperatur {_fmt(gpu.get('temp_max'), 0, '°C')}. Luefterkurve, Gehaeuse-Airflow, Staub.")
            elif name not in ("GpuIdle", "AppClockSetting"):
                add("niedrig", f"GPU-Drossel-Grund {name} ({pct:.0f}%)", "")
        if (gpu.get("temp_max") or 0) >= 83:
            add("mittel", f"GPU heiss (max {gpu['temp_max']:.0f} °C)", "Ab ~83 °C beginnt Boost-Reduktion. Luefterkurve/Airflow.")
        if gpu.get("vram_max_mb") and gpu.get("vram_total_mb") and gpu["vram_max_mb"] / gpu["vram_total_mb"] > 0.9:
            add("mittel", "VRAM fast voll",
                f"{gpu['vram_max_mb'] / 1024:.1f} von {gpu['vram_total_mb'] / 1024:.1f} GB. Texturen (CarPaint2048, CompressTextures*) "
                "reduzieren oder VidMemToUseMB nicht ueber ~80% des physischen VRAM setzen.")

        # --- CPU / RAM ---
        if (cpu.get("hottest_core_avg") or 0) >= 90 and (cpu.get("total_avg") or 0) < 50:
            add("info", f"Ein Kern (#{cpu.get('hottest_core')}) dauerhaft ~{cpu['hottest_core_avg']:.0f}% – Einzelkern-Pfad",
                "iRacing ist auf dem Render-Thread einkernig; das ist normal. Wichtig ist nur, dass NICHTS anderes auf diesem Kern laeuft.")
        if rep.get("ram") and rep["ram"]["avail_min_gb"] < 4:
            add("hoch", f"RAM knapp (min. {rep['ram']['avail_min_gb']:.1f} GB frei)", "Programme schliessen.")
        if (ir.get("pagefaults_avg") or 0) > 2000:
            add("mittel", f"Viele Soft-Page-Faults (Ø {ir['pagefaults_avg']:.0f}/s)",
                "Speicherdruck oder Texture-Streaming. SysMemToUseMB pruefen; RAM-Fresser schliessen.")

        # --- Hintergrund-Prozesse ---
        hogs = []
        for p in rep.get("top_procs", []):
            nl = p["name"].lower()
            if nl in (SIM_EXE, UI_EXE, "system", "registry", "memory compression", "system idle process"):
                continue
            hint = KNOWN_HOGS.get(nl)
            if hint is None:
                for frag, h in KNOWN_HOG_FRAGMENTS.items():
                    if frag in nl:
                        hint = h
                        break
            a_off = p.get("avg_off_pct", 0.0)
            if p["avg_pct"] < 2.0 and a_off >= 8.0:
                # Frisst nur AUSSERHALB der Strecke (Garage, Session-Start/-Ende, Boxen-Menue)
                add("mittel", f"Nur off-track: {p['name']} Ø {a_off:.0f}% / max {p['max_pct']:.0f}% der Gesamt-CPU, wenn das Auto nicht auf der Strecke ist",
                    (hint + " – " if hint else "") + "Beim Fahren unauffaellig, aber in Garage/Session-Start/Boxen-Menue bricht die FPS ein "
                    "(Telemetrie-Upload/Analyse). Upload auf „nach der Session“ stellen oder das Tool erst nach dem Rennen starten.")
                continue
            if p["avg_pct"] >= 2.0 or p.get("max_on_pct", p["max_pct"]) >= 12.0 or (hint and p["avg_pct"] >= 0.5):
                hogs.append(p | {"hint": hint})
        for p in hogs[:8]:
            sev = "hoch" if p["avg_pct"] >= 5 else "mittel"
            add(sev, f"Hintergrund: {p['name']} Ø {p['avg_pct']:.1f}% / max {p.get('max_on_pct', p['max_pct']):.0f}% der Gesamt-CPU (on-track)",
                p["hint"] or "Waehrend des Fahrens beenden oder mit niedriger Prioritaet/anderer Affinitaet laufen lassen.")
        if (rep.get("idash_cpu_avg") or 0) >= 3:
            add("mittel", f"iDash-Overlays Ø {rep['idash_cpu_avg']:.1f}% der Gesamt-CPU",
                "Eigene Overlays kosten spuerbar: Overlays, die nicht gebraucht werden, schliessen; QtWebEngine-Fenster sind je ~1 Prozess.")
        if (rep.get("ui_cpu_avg") or 0) >= 2:
            add("niedrig", f"iRacingUI.exe Ø {rep['ui_cpu_avg']:.1f}%", "Die iRacing-UI (Electron) laeuft im Hintergrund weiter – minimieren reicht meist.")

        # --- Netz ---
        if (ir.get("quality_min") or 1) < 0.97 or (ir.get("lat_max") or 0) > 0.25:
            add("mittel", "Netzwerk-Qualitaet/Latenz",
                f"ChanQuality min {_fmt((ir.get('quality_min') or 0) * 100, 1, '%')}, Latenz Ø {_fmt((ir.get('lat_avg') or 0) * 1000, 0, ' ms')} "
                f"max {_fmt((ir.get('lat_max') or 0) * 1000, 0, ' ms')}. Fuehlt sich wie Stottern an (Autos springen). LAN statt WLAN, "
                "Uploads/Streams stoppen, iRacing Connection-Type pruefen.")

        # --- Windows-Einstellungen ---
        if st.get("gamedvr_background") == 1:
            add("mittel", "Xbox Hintergrundaufzeichnung („Aufzeichnen, was geschehen ist“) AN",
                "Einstellungen → Spielen → Aufzeichnungen: Schalter aus. Zeichnet dauerhaft im Hintergrund mit (GPU-Encoder + RAM).")
        elif st.get("gamedvr_appcapture") == 1:
            add("niedrig", "Xbox Game Bar Aufnahme-Funktion aktiv (Hintergrundaufzeichnung ist aus)",
                "Optional komplett abschalten: HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\GameDVR\\AppCaptureEnabled=0 "
                "und HKCU\\System\\GameConfigStore\\GameDVR_Enabled=0.")
        elif st.get("gamedvr_enabled") == 1:
            add("info", "Game DVR Feature-Flag gesetzt, Aufzeichnung ist aber aus",
                "Kein Handlungsbedarf. Wer es ganz sauber will: HKCU\\System\\GameConfigStore\\GameDVR_Enabled=0.")
        if st.get("power_plan_guid") and st["power_plan_guid"] not in (
                "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c", "e9a42b02-d5df-448d-aa00-03f14749eb61"):
            add("mittel", f"Energieplan: {st['power_plan']}", "Auf Höchstleistung stellen (powercfg /setactive SCHEME_MIN).")
        hags = st.get("hags")
        if True:
            hs = "Standard (Key fehlt; auf Win11 + RTX = AN)" if hags is None else ("AN" if hags == 2 else "AUS")
            add("info", f"Hardware-beschleunigte GPU-Planung (HAGS): {hs}",
                "Bei iRacing ist AN meist neutral bis leicht positiv; bei Stotterern testweise umschalten.")
        if st.get("game_mode") == 0:
            add("info", "Windows-Spielmodus AUS", "Kann Hintergrund-Updates waehrend des Fahrens bremsen – testweise AN.")
        if st.get("iracing_docs_in_onedrive"):
            add("mittel", "Documents\\iRacing liegt in OneDrive",
                "iRacing schreibt .ibt/Setups/Replays dorthin; OneDrive greift waehrend des Fahrens zu. "
                "Ordner von der Synchronisation ausnehmen oder Sync beim Fahren pausieren.")

        # --- iRacing-Renderer-Settings ---
        if ren:
            if ren.get("MaxPreRenderedFrames", 1) != 1:
                add("niedrig", f"MaxPreRenderedFrames={ren['MaxPreRenderedFrames']}", "1 ist der beste Kompromiss Latenz/Fluss.")
            if ren.get("VerticalSync") == 1:
                add("mittel", "VSync an", "VSync erzeugt Input-Lag und Ruckeln bei Unterschreiten; besser FPS-Limiter knapp unter Refresh.")
            if ren.get("LimitFrameRate") == 1 and st.get("refresh_hz") and ren.get("DesiredFPSLimit", 0) >= st["refresh_hz"]:
                add("info", f"FPS-Limit {ren['DesiredFPSLimit']} = Bildwiederholrate {st['refresh_hz']:.0f} Hz",
                    "Ohne G-Sync/VRR ist das ok. Mit G-Sync: Limit ~3–5 FPS UNTER die Refresh-Rate legen (z.B. 160), sonst Tearing/Lag an der Kante.")
            if ren.get("AntiAliasMethod") == 1 and ren.get("MSAASamples", 0) >= 4 and (gu95 or 0) >= 0.85:
                add("mittel", "MSAA 4× bei GPU-Limit", "Groesster einzelner GPU-Posten bei Triple-Screen. 2× MSAA + Sharpening testen.")
            if ren.get("Sharpening") == 1 and (gu95 or 0) >= 0.9:
                add("niedrig", "Sharpening an", "Kostet ~3–5% GPU.")
            if ren.get("MaxCarsToDraw", 0) > 20 and (fg95 or 0) >= 0.8:
                add("mittel", f"MaxCarsToDraw={ren['MaxCarsToDraw']}", "Bei CPU-Limit auf 15–20 senken.")
            if ren.get("MaxCarsToDrawInMirrors", 0) > 8 and (fg95 or 0) >= 0.8:
                add("niedrig", f"MaxCarsToDrawInMirrors={ren['MaxCarsToDrawInMirrors']}", "Auf 6–8 senken.")
            if ren.get("DynamicShadowMaps", 0) > 0 and (fg95 or 0) >= 0.8:
                add("mittel", "Dynamische Schatten an", "Kostet CPU (Draw-Calls) UND GPU. Bei Nachtrennen ok, sonst aus.")
            if ren.get("fullScreen") == 0 and ren.get("border") == 0:
                add("info", "Borderless-Window (Triple-Screen)",
                    "Korrekt fuer Triples mit RenderViewPerMonitor. Achtung: Windows 11 „Optimierungen fuer Spiele im Fenstermodus“ "
                    "(Grafikeinstellungen) einschalten → Flip-Model statt Composition.")
            if ren.get("VidMemToUseMB") and gpu.get("vram_total_mb") and ren["VidMemToUseMB"] > 0.85 * gpu["vram_total_mb"]:
                add("niedrig", f"VidMemToUseMB={ren['VidMemToUseMB']} (>85% VRAM)", "Windows/andere Apps brauchen 1–2 GB; auf ~80% setzen.")

        order = {"hoch": 0, "mittel": 1, "niedrig": 2, "info": 3}
        F.sort(key=lambda f: order.get(f["sev"], 9))
        return F


# ----------------------------------------------------------------------------
# Offline: .ibt-Auswertung (nur iRacing-eigene Kanaele)
# ----------------------------------------------------------------------------
def analyze_ibt(path, gpu_info=None):
    sys.path.insert(0, str(HERE))
    import ibt_reader
    if not path or path == "newest":
        path = ibt_reader.latest_ibt()
    if not path:
        raise SystemExit("Keine .ibt gefunden.")
    print(f"Lese {path} …")
    chans = ["FrameRate", "CpuUsageFG", "CpuUsageBG", "GpuUsage", "ChanLatency", "ChanQuality",
             "ChanAvgLatency", "MemUsed", "MemSoftPageFaultSec", "IsOnTrack", "Speed", "LapDistPct"]
    rows = ibt_reader.read(path, ["SessionTime"] + chans)
    m = Monitor.__new__(Monitor)
    m.ncpu = 1
    m.gpu = Gpu.__new__(Gpu); m.gpu.ok = False; m.gpu.info = gpu_info or {}
    m.proc_acc = {}
    m.static = static_checks(Gpu())
    samples = []
    win = []
    last_t = None
    for ir in rows:
        t = ir.get("SessionTime")
        if t is None:
            continue
        if ir.get("IsOnTrack") is False:
            continue
        f = ir.get("FrameRate")
        if f:
            win.append(float(f))
        if last_t is None:
            last_t = t
        if t - last_t >= 1.0:
            samples.append({
                "t": t, "cpu_total": None, "cpu_core_max": None, "cpu_cores": None, "cpu_mhz": None,
                "ram_used_gb": 0, "ram_avail_gb": 99, "disk_rd_mbs": 0, "disk_wr_mbs": 0,
                "net_rx_kbs": 0, "net_tx_kbs": 0, "gpu": {}, "sim": {"cpu_total_pct": None}, "ui": {},
                "idash_cpu_total_pct": 0, "top": [], "ir_connected": True,
                "ir": {k: ir.get(k) for k in chans}, "fps_avg": _avg(win),
                "fps_min": min(win) if win else None, "fps_max": max(win) if win else None,
                "cars_on_track": 0,
            })
            win = []
            last_t = t
    m.samples = samples
    rep = m.report()
    rep["source"] = str(path)
    return rep


# ----------------------------------------------------------------------------
# Ausgabe
# ----------------------------------------------------------------------------
def print_static(st):
    g = st.get("gpu", {})
    print("=== System ===")
    print(f"  CPU: {st.get('cpu')}  ({st.get('cpu_cores')}C/{st.get('cpu_threads')}T)   RAM: {st.get('ram_total_gb', 0):.0f} GB")
    print(f"  GPU: {g.get('name', 'n/a')}  Treiber {g.get('driver', 'n/a')}  VRAM {(g.get('vram_total_mb') or 0) / 1024:.0f} GB  "
          f"Power-Limit {_fmt(g.get('power_limit_w'), 0, ' W')}")
    print(f"  OS: {st.get('os')}   Monitor {_fmt(st.get('refresh_hz'), 0, ' Hz')}   Energieplan: {st.get('power_plan')}")
    print(f"  GameDVR-Hintergrundaufz.={'AN' if st.get('gamedvr_background') == 1 else 'aus'}  HAGS={'Standard' if st.get('hags') is None else st.get('hags')}  "
          f"Spielmodus={'Standard' if st.get('game_mode') is None else st.get('game_mode')}  "
          f"iRacing-Docs: {st.get('iracing_docs')}")
    r = st.get("renderer", {})
    if r:
        keys = ["windowedWidth", "windowedHeight", "fullScreen", "border", "LimitFrameRate", "DesiredFPSLimit", "VerticalSync",
                "MaxPreRenderedFrames", "AntiAliasMethod", "MSAASamples", "Sharpening", "ShadowMapType", "DynamicShadowMaps",
                "DNSMEnable", "MaxCarsToDraw", "MaxCarsToDrawInMirrors", "ObjectDetail", "CarDetail", "CrowdDetail",
                "ParticleDetail", "VidMemToUseMB", "RenderViewPerMonitor"]
        print("  Renderer (" + Path(st.get("renderer_file", "")).name + "): " +
              "  ".join(f"{k}={r[k]}" for k in keys if k in r))


def write_report(rep, out_dir=REPORT_DIR, stem=None):
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = stem or f"perf_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    jp = out_dir / f"{stem}.json"
    mp = out_dir / f"{stem}.md"
    jp.write_text(json.dumps(rep, indent=2, default=float, ensure_ascii=False), encoding="utf-8")
    mp.write_text(render_md(rep), encoding="utf-8")
    return mp, jp


def render_md(rep):
    st = rep.get("static", {}); g = st.get("gpu", {})
    fps, ir, gpu, cpu = rep.get("fps", {}), rep.get("ir", {}), rep.get("gpu", {}), rep.get("cpu", {})
    L = []
    L.append(f"# iRacing Performance-Report – {datetime.now().strftime('%d.%m.%Y %H:%M')}")
    if rep.get("source"):
        kind = "Roh-Samples des Live-Monitors" if str(rep["source"]).endswith(".jsonl") else "Offline-.ibt, nur iRacing-Kanaele"
        L.append(f"Quelle: `{rep['source']}` ({kind})")
    L.append("")
    L.append(f"**Dauer:** {_fmt(rep.get('duration_s', 0) / 60, 1, ' min')} · **Samples:** {rep.get('n_samples')} · "
             f"**iRacing gesehen:** {'ja' if rep.get('sim_seen') else 'nein'} · **Autos max:** {ir.get('cars_max') or 'n/a'}")
    ot = rep.get("offtrack") or {}
    if rep.get("on_track_fallback"):
        L.append("")
        L.append("**Achtung:** In dieser Aufnahme war das Auto nie on-track (nur Garage/Menue). Die Werte unten "
                 "sind deshalb NICHT repraesentativ fuers Fahren.")
    elif ot:
        L.append("")
        L.append(f"Alle Messwerte unten gelten **on-track** ({rep.get('n_on_track')} Samples). Off-track (Garage/Session-Start/-Ende, "
                 f"{ot['n']} Samples): FPS Ø {_fmt(ot.get('fps_avg'), 0)}, 5%-Low {_fmt(ot.get('fps_p5_low'), 0)}, "
                 f"CPU gesamt Ø {_fmt(ot.get('cpu_avg'), 0, '%')}.")
    L.append("")
    L.append("## System")
    L.append(f"- CPU: {st.get('cpu')} ({st.get('cpu_cores')}C/{st.get('cpu_threads')}T) · RAM {st.get('ram_total_gb', 0):.0f} GB")
    L.append(f"- GPU: {g.get('name', 'n/a')} · Treiber {g.get('driver', 'n/a')} · VRAM {(g.get('vram_total_mb') or 0) / 1024:.0f} GB · "
             f"Power-Limit {_fmt(g.get('power_limit_w'), 0, ' W')}")
    L.append(f"- {st.get('os')} · Monitor {_fmt(st.get('refresh_hz'), 0, ' Hz')} · {st.get('power_plan')}")
    _vr = rep.get("vr") or {}
    if _vr.get("active"):
        L.append(f"- **VR-Modus:** {_vr.get('runtime')} · Headset ~{_fmt(_vr.get('headset_hz'), 0, ' Hz')} "
                 f"(Desktop-Refresh/FPS-Limit sind hier irrelevant)")
    oc = st.get("oculus") or {}
    if oc:
        seg = []
        if oc.get("headset"):
            link = "Air Link" if oc.get("airlink") else (f"Link {oc.get('link_usb')}" if oc.get("link_usb") else "Link")
            seg.append(f"{oc['headset']} · {link}")
        if oc.get("render_w") and oc.get("render_h"):
            seg.append(f"Render {oc['render_w']}×{oc['render_h']} (~{oc['render_w'] * oc['render_h'] / 1e6:.1f} MPx)")
        if oc.get("encode_w") and oc.get("encode_h"):
            seg.append(f"Encode {oc['encode_w']}×{oc['encode_h']}")
        if oc.get("bitrate_mbps"):
            seg.append(f"{oc['bitrate_mbps']} Mbps {'HEVC' if oc.get('hevc') else 'H.264'} ({'dyn.' if oc.get('dynamic_bitrate') else 'fest'})")
        if oc.get("ppd_override"):
            seg.append(f"PPD-Override {oc['ppd_override']:.2f}")
        if oc.get("asw") is not None:
            seg.append("ASW " + ("verfügbar/an" if oc.get("asw") else "aus"))
        if seg:
            L.append("- **Oculus:** " + " · ".join(str(x) for x in seg))
    L.append(f"- GameDVR-Hintergrundaufzeichnung={'AN' if st.get('gamedvr_background') == 1 else 'aus'} · "
             f"HAGS={'Standard' if st.get('hags') is None else st.get('hags')} · "
             f"Spielmodus={'Standard' if st.get('game_mode') is None else st.get('game_mode')}")
    r = st.get("renderer", {})
    if r:
        L.append(f"- Renderer `{Path(st.get('renderer_file', '')).name}`: " +
                 ", ".join(f"{k}={v}" for k, v in r.items()))
    L.append("")
    if rep.get("n_samples"):
        L.append("## Messwerte")
        L.append("| Bereich | Wert |")
        L.append("|---|---|")
        L.append(f"| FPS Ziel{' (Headset)' if (rep.get('vr') or {}).get('active') else ''} | {_fmt(fps.get('target'), 0)} |")
        L.append(f"| FPS Ø / 5%-Low / 1%-Low / Min | {_fmt(fps.get('avg'), 0)} / {_fmt(fps.get('p5_low'), 0)} / {_fmt(fps.get('p1_low'), 0)} / {_fmt(fps.get('min'), 0)} |")
        L.append(f"| Zeit unter 90% Ziel | {_fmt(fps.get('share_below_target_pct'), 0, '%')} |")
        L.append(f"| Stotter-Fenster (min < 60% Ø) | {fps.get('stutter_windows')} |")
        L.append(f"| iRacing CpuUsageFG Ø / p95 | {_fmt((ir.get('cpu_fg_avg') or 0) * 100, 0, '%')} / {_fmt((ir.get('cpu_fg_p95') or 0) * 100, 0, '%')} |")
        L.append(f"| iRacing CpuUsageBG Ø / p95 | {_fmt((ir.get('cpu_bg_avg') or 0) * 100, 0, '%')} / {_fmt((ir.get('cpu_bg_p95') or 0) * 100, 0, '%')} |")
        L.append(f"| iRacing GpuUsage Ø / p95 | {_fmt((ir.get('gpu_avg') or 0) * 100, 0, '%')} / {_fmt((ir.get('gpu_p95') or 0) * 100, 0, '%')} |")
        L.append(f"| Netz Latenz Ø / max · Qualitaet min | {_fmt((ir.get('lat_avg') or 0) * 1000, 0, ' ms')} / {_fmt((ir.get('lat_max') or 0) * 1000, 0, ' ms')} · {_fmt((ir.get('quality_min') or 0) * 100, 1, '%')} |")
        L.append(f"| Soft-Page-Faults Ø | {_fmt(ir.get('pagefaults_avg'), 0, '/s')} |")
        if cpu.get("total_avg") is not None:
            L.append(f"| CPU gesamt Ø · heissester Kern (#{cpu.get('hottest_core')}) Ø · Kern-max p95 | {_fmt(cpu.get('total_avg'), 0, '%')} · {_fmt(cpu.get('hottest_core_avg'), 0, '%')} · {_fmt(cpu.get('core_max_p95'), 0, '%')} |")
            L.append(f"| CPU-Takt Ø | {_fmt(cpu.get('mhz_avg'), 0, ' MHz')} |")
            L.append(f"| RAM belegt max / frei min | {_fmt(rep['ram']['used_max_gb'], 1, ' GB')} / {_fmt(rep['ram']['avail_min_gb'], 1, ' GB')} |")
            L.append(f"| Disk max lesen/schreiben | {_fmt(rep['io']['disk_rd_max_mbs'], 1, ' MB/s')} / {_fmt(rep['io']['disk_wr_max_mbs'], 1, ' MB/s')} |")
            L.append(f"| Netz Ø rx/tx | {_fmt(rep['io']['net_rx_avg_kbs'], 0, ' kB/s')} / {_fmt(rep['io']['net_tx_avg_kbs'], 0, ' kB/s')} |")
        if gpu.get("util_avg") is not None:
            L.append(f"| GPU Auslastung Ø / p95 | {_fmt(gpu.get('util_avg'), 0, '%')} / {_fmt(gpu.get('util_p95'), 0, '%')} |")
            L.append(f"| GPU Temp max · Power Ø/max (Limit) | {_fmt(gpu.get('temp_max'), 0, ' °C')} · {_fmt(gpu.get('power_avg'), 0, ' W')}/{_fmt(gpu.get('power_max'), 0, ' W')} ({_fmt(gpu.get('power_limit'), 0, ' W')}) |")
            L.append(f"| GPU Takt Ø / min | {_fmt(gpu.get('clock_avg'), 0, ' MHz')} / {_fmt(gpu.get('clock_min'), 0, ' MHz')} |")
            L.append(f"| VRAM max | {_fmt((gpu.get('vram_max_mb') or 0) / 1024, 1, ' GB')} von {_fmt((gpu.get('vram_total_mb') or 0) / 1024, 1, ' GB')} |")
            thr = gpu.get("throttle_seen") or {}
            L.append(f"| GPU Drossel-Gruende | {', '.join(f'{k} {v:.0f}%' for k, v in thr.items()) or 'keine'} |")
        sim = rep.get("sim", {})
        if sim.get("cpu_avg") is not None:
            L.append(f"| iRacingSim64DX11 CPU Ø (Gesamt-CPU) · RAM max · Threads · Prio | {_fmt(sim.get('cpu_avg'), 1, '%')} · {_fmt((sim.get('rss_max_mb') or 0) / 1024, 1, ' GB')} · {sim.get('threads_max')} · {sim.get('prio')} |")
            L.append(f"| iDash-Overlays CPU Ø · iRacingUI Ø | {_fmt(rep.get('idash_cpu_avg'), 1, '%')} · {_fmt(rep.get('ui_cpu_avg'), 1, '%')} |")
        L.append("")
        if rep.get("fps_by_section"):
            L.append("## FPS nach Streckenabschnitt")
            L.append("| Abschnitt | Samples | FPS Ø | 5%-Low | Min | iR CPU-FG | iR GPU |")
            L.append("|---|---|---|---|---|---|---|")
            for r in rep["fps_by_section"]:
                L.append(f"| {r['from_pct']}–{r['from_pct'] + 10}% | {r['n']} | {_fmt(r['avg'], 0)} | {_fmt(r['p5_low'], 0)} | "
                         f"{_fmt(r['min'], 0)} | {_fmt((r['fg'] or 0) * 100, 0, '%')} | {_fmt((r['gpu'] or 0) * 100, 0, '%')} |")
            wu = rep.get("fps_warmup") or {}
            if wu.get("first5_avg"):
                L.append(f"Erste 5 min Ø {wu['first5_avg']:.0f} FPS · danach Ø {_fmt(wu.get('rest_avg'), 0)} FPS")
            L.append("")
        if rep.get("top_procs"):
            L.append("## Hintergrund-Prozesse (Anteil an der Gesamt-CPU)")
            L.append("| Prozess | Ø on-track | max on-track | Ø off-track |")
            L.append("|---|---|---|---|")
            for p in rep["top_procs"]:
                L.append(f"| {p['name']} | {p['avg_pct']:.1f}% | {p.get('max_on_pct', p['max_pct']):.0f}% | {p.get('avg_off_pct', 0):.1f}% |")
            L.append("")
    L.append("## Befunde & Empfehlungen")
    if not rep.get("findings"):
        L.append("Keine Auffaelligkeiten.")
    for f in rep.get("findings", []):
        L.append(f"- **[{f['sev']}] {f['title']}**" + (f" – {f['detail']}" if f['detail'] else ""))
    return "\n".join(L) + "\n"


def main():
    ap = argparse.ArgumentParser(description="iRacing Performance-Monitor")
    ap.add_argument("--interval", type=float, default=1.0, help="System-Sample-Intervall in s (Default 1)")
    ap.add_argument("--any", action="store_true", help="sofort loggen, nicht auf iRacing warten")
    ap.add_argument("--duration", type=float, default=None, help="nach N Sekunden automatisch beenden")
    ap.add_argument("--top", type=int, default=8, help="Anzahl Top-Prozesse pro Sample")
    ap.add_argument("--log", default=None, help="Roh-Samples als .jsonl mitschreiben (Pfad; 'auto' = perf_reports/)")
    ap.add_argument("--quiet", action="store_true", help="keine Live-Zeile pro Sample")
    ap.add_argument("--check", action="store_true", help="nur statische Checks + Befunde, kein Loggen")
    ap.add_argument("--ibt", nargs="?", const="newest", default=None, help=".ibt offline auswerten (ohne Pfad: neueste)")
    ap.add_argument("--samples", default=None, help="Report aus einer Roh-Sample-Datei (.jsonl) neu rechnen; 'newest' = neueste in perf_reports/")
    ap.add_argument("--renderer", default=None, help="rendererDX11*.ini-Name (Default: rendererDX11Monitor.ini)")
    ap.add_argument("--target-fps", type=float, default=None, help="FPS-Ziel erzwingen, z.B. 72/90/120 fuer VR-Headsets")
    a = ap.parse_args()

    if a.samples:
        sp = a.samples
        if sp == "newest":
            cands = sorted(REPORT_DIR.glob("samples_*.jsonl"), key=lambda p: p.stat().st_mtime)
            if not cands:
                print("Keine samples_*.jsonl in", REPORT_DIR); return
            sp = cands[-1]
        sp = Path(sp)
        print(f"Lese {sp} …")
        gpu = Gpu()
        m = Monitor.__new__(Monitor)
        m.ncpu = psutil.cpu_count(logical=True) or 1
        m.gpu = gpu
        m.static = static_checks(gpu, a.renderer)
        m.target_fps = a.target_fps
        m.samples = []
        with open(sp, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    try:
                        m.samples.append(json.loads(line))
                    except json.JSONDecodeError:
                        pass
        rep = m.report()
        rep["source"] = str(sp)
        mp, jp = write_report(rep, stem=f"perf_{sp.stem.replace('samples_', '')}")
        print(render_md(rep))
        print(f"Report: {mp}")
        return

    if a.ibt:
        rep = analyze_ibt(a.ibt)
        mp, jp = write_report(rep, stem=f"perf_ibt_{Path(rep['source']).stem}")
        print(render_md(rep))
        print(f"Report: {mp}")
        return

    if a.check:
        gpu = Gpu()
        st = static_checks(gpu, a.renderer)
        print_static(st)
        m = Monitor.__new__(Monitor)
        m.samples = []
        m.static = st
        m.gpu = gpu
        rep = {"static": st, "n_samples": 0, "findings": []}
        rep["findings"] = m._findings(rep)
        print()
        for f in rep["findings"]:
            print(f"[{f['sev']}] {f['title']}" + (f" – {f['detail']}" if f['detail'] else ""))
        return

    log = a.log
    if log == "auto":
        REPORT_DIR.mkdir(parents=True, exist_ok=True)
        log = REPORT_DIR / f"samples_{datetime.now().strftime('%Y%m%d_%H%M%S')}.jsonl"
    mon = Monitor(interval=a.interval, top_n=a.top, wait_for_sim=not a.any, duration=a.duration,
                  log_path=log, quiet=a.quiet)
    mon.target_fps = a.target_fps
    rep = mon.run()
    mp, jp = write_report(rep)
    print()
    print(render_md(rep))
    print(f"Report: {mp}")


if __name__ == "__main__":
    main()
