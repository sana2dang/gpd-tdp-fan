"""Regenerate the README example screens (docs/screenshot-*.png).

The images are *example* screens, not device captures: each one is an HTML mock-up of the
plugin UI (labels, defaults and layout taken from src/index.tsx; graphs drawn with the same
maths as src/charts.tsx; overlay text produced by overlay.line_text, so widths and icons match
the real overlay). Pages are rendered with headless Chrome/Edge at 2x and trimmed with Pillow.

    python scripts/make_screenshots.py            # all four
    python scripts/make_screenshots.py settings   # only some (tdp, fan, settings, overlay)
    python scripts/make_screenshots.py --browser "C:/path/to/chrome.exe"

Needs: node_modules (pnpm install; icons come from react-icons), Pillow, Chrome or Edge,
the "Noto Sans KR" font (falls back to Malgun Gothic). Update the mock-ups below when the UI changes.
"""
import argparse
import html
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "py_modules"))
from gpd_tdp_fan import overlay as ov  # noqa: E402

DOCS = os.path.join(ROOT, "docs")
SCALE = 2
PANEL_W = 360

# ---------------- icons (Font Awesome via react-icons) ----------------

_FA_SRC = None


def fa(name: str, size: str = "1em", color: str = "currentColor", style: str = "") -> str:
    global _FA_SRC
    if _FA_SRC is None:
        with open(os.path.join(ROOT, "node_modules", "react-icons", "fa", "index.js"), encoding="utf-8") as f:
            _FA_SRC = f.read()
    m = re.search(r"module\.exports\.%s = function %s \(props\) \{\s*return GenIcon\((\{.*?\})\)\(props\);" % (name, name), _FA_SRC, re.S)
    if not m:
        raise SystemExit(f"icon {name} not found in react-icons/fa")
    tree = json.loads(m.group(1))

    def render(n):
        attrs = " ".join(f'{k}="{html.escape(str(v))}"' for k, v in n.get("attr", {}).items())
        return f"<{n['tag']} {attrs}>" + "".join(render(c) for c in n.get("child", [])) + f"</{n['tag']}>"

    inner = "".join(render(c) for c in tree.get("child", []))
    vb = tree["attr"]["viewBox"]
    return (f'<svg viewBox="{vb}" fill="{color}" style="width:{size};height:{size};vertical-align:-0.125em;{style}">'
            f"{inner}</svg>")


# MangoHud's ForkAwesome code points (overlay.py) -> the matching Font Awesome icon
OV_ICON = {
    "\uf0e7": "FaBolt", "\uf2db": "FaMicrochip", "\uf2dc": "FaRegSnowflake", "\uf2c9": "FaThermometerHalf",
    "\uf017": "FaClock", "\uf252": "FaHourglassHalf", "\uf0e4": "FaTachometerAlt", "\uf1eb": "FaWifi",
    "\uf0e8": "FaSitemap", "\uf1e6": "FaPlug", "\uf244": "FaBatteryEmpty", "\uf243": "FaBatteryQuarter",
    "\uf242": "FaBatteryHalf", "\uf241": "FaBatteryThreeQuarters", "\uf240": "FaBatteryFull",
}

# ---------------- example data ----------------

GAME = "ELDEN RING"
C_TEMP, C_FAN, C_POWER = "#ff9f43", "#1a9fff", "#7bd88f"
C_GRID, C_TEXT = "rgba(255,255,255,0.12)", "rgba(255,255,255,0.55)"
CURVE = [(40, 30), (45, 35), (50, 40), (55, 45), (60, 55), (65, 61), (70, 72), (80, 88), (90, 100)]


def history():
    """5 minutes of samples (every 2 s): menu -> game -> loading -> game."""
    out = []
    for i in range(151):
        t = i * 2
        phase = 0 if t < 40 else 1 if t < 150 else 0 if t < 190 else 1
        w = math.sin(t / 7.0)
        tctl = (58 if phase == 0 else 74) + 1.6 * w
        rpm = (1900 if phase == 0 else 4300) + 160 * w
        soc = (7.5 if phase == 0 else 14.4) + 0.9 * math.sin(t / 5.0)
        out.append({"t": t, "tctl": tctl, "rpm": rpm, "soc": soc})
    return out


# ---------------- graphs (same maths as src/charts.tsx) ----------------

def curve_graph(points, temp, pct):
    W, H, L, R, T, B = 260, 120, 26, 6, 6, 18
    t_min, t_max = 30, 100
    x = lambda t: L + ((min(t_max, max(t_min, t)) - t_min) / (t_max - t_min)) * (W - L - R)
    y = lambda v: T + (1 - v / 100) * (H - T - B)
    d = f"M {x(t_min)} {y(points[0][1])} L {x(points[0][0])} {y(points[0][1])}"
    for t, v in points[1:]:
        d += f" L {x(t)} {y(v)}"
    d += f" L {x(t_max)} {y(points[-1][1])}"
    s = [f'<svg viewBox="0 0 {W} {H}" style="width:100%;display:block">']
    for v in (0, 50, 100):
        s.append(f'<line x1="{L}" x2="{W - R}" y1="{y(v)}" y2="{y(v)}" stroke="{C_GRID}" stroke-width="1"/>'
                 f'<text x="{L - 4}" y="{y(v) + 3}" font-size="8" fill="{C_TEXT}" text-anchor="end">{v}%</text>')
    for t in (40, 60, 80, 100):
        s.append(f'<text x="{x(t)}" y="{H - 5}" font-size="8" fill="{C_TEXT}" text-anchor="{"end" if t == t_max else "middle"}">{t}°</text>')
    s.append(f'<path d="{d}" fill="none" stroke="{C_FAN}" stroke-width="2"/>')
    s += [f'<circle cx="{x(t)}" cy="{y(v)}" r="2.5" fill="{C_FAN}"/>' for t, v in points]
    s.append(f'<line x1="{x(temp)}" x2="{x(temp)}" y1="{T}" y2="{H - B}" stroke="{C_TEMP}" stroke-width="1" stroke-dasharray="3 2"/>'
             f'<circle cx="{x(temp)}" cy="{y(pct)}" r="4" fill="{C_TEMP}" stroke="#000" stroke-width="1"/>')
    return "".join(s) + "</svg>"


def _path(samples, get, f, x):
    return " ".join(f"{'L' if i else 'M'} {x(s['t']):.1f} {f(get(s)):.1f}" for i, s in enumerate(samples))


def history_graph(samples):
    W, H, L, R, T, B = 260, 110, 26, 26, 6, 16
    t1 = samples[-1]["t"]; t0 = t1 - 300
    x = lambda t: L + ((t - t0) / 300) * (W - L - R)
    yT = lambda v: T + (1 - (min(100, max(30, v)) - 30) / 70) * (H - T - B)
    max_rpm = max(6500, *(s["rpm"] for s in samples))
    yF = lambda v: T + (1 - min(1, max(0, v / max_rpm))) * (H - T - B)
    s = [f'<svg viewBox="0 0 {W} {H}" style="width:100%;display:block">']
    for v in (40, 70, 100):
        s.append(f'<line x1="{L}" x2="{W - R}" y1="{yT(v)}" y2="{yT(v)}" stroke="{C_GRID}" stroke-width="1"/>'
                 f'<text x="{L - 4}" y="{yT(v) + 3}" font-size="8" fill="{C_TEMP}" text-anchor="end">{v}°</text>')
    for v in (0, max_rpm / 2, max_rpm):
        s.append(f'<text x="{W - R + 3}" y="{yF(v) + 3}" font-size="7" fill="{C_FAN}">{v / 1000:.1f}k</text>')
    s.append(f'<path d="{_path(samples, lambda q: q["tctl"], yT, x)}" fill="none" stroke="{C_TEMP}" stroke-width="1.5"/>')
    s.append(f'<path d="{_path(samples, lambda q: q["rpm"], yF, x)}" fill="none" stroke="{C_FAN}" stroke-width="1.5"/>')
    s.append(f'<text x="{L}" y="{H - 3}" font-size="8" fill="{C_TEXT}">5분 전</text>'
             f'<text x="{W - R}" y="{H - 3}" font-size="8" fill="{C_TEXT}" text-anchor="end">지금</text>')
    return "".join(s) + "</svg>"


def power_graph(samples, tdp, mx):
    W, H, L, R, T, B = 260, 100, 26, 6, 6, 16
    t1 = samples[-1]["t"]; t0 = t1 - 300
    y_max = math.ceil(max(mx, *(s["soc"] for s in samples)) / 10) * 10
    x = lambda t: L + ((t - t0) / 300) * (W - L - R)
    y = lambda v: T + (1 - min(1, max(0, v / y_max))) * (H - T - B)
    s = [f'<svg viewBox="0 0 {W} {H}" style="width:100%;display:block">']
    for v in (0, y_max // 2, y_max):
        s.append(f'<line x1="{L}" x2="{W - R}" y1="{y(v)}" y2="{y(v)}" stroke="{C_GRID}" stroke-width="1"/>'
                 f'<text x="{L - 4}" y="{y(v) + 3}" font-size="8" fill="{C_TEXT}" text-anchor="end">{v}W</text>')
    s.append(f'<line x1="{L}" x2="{W - R}" y1="{y(tdp)}" y2="{y(tdp)}" stroke="{C_TEMP}" stroke-width="1" stroke-dasharray="4 3"/>'
             f'<text x="{W - R}" y="{y(tdp) - 3}" font-size="8" fill="{C_TEMP}" text-anchor="end">TDP {tdp}W</text>')
    s.append(f'<path d="{_path(samples, lambda q: q["soc"], y, x)}" fill="none" stroke="{C_POWER}" stroke-width="1.5"/>')
    s.append(f'<text x="{L}" y="{H - 3}" font-size="8" fill="{C_TEXT}">5분 전</text>'
             f'<text x="{W - R}" y="{H - 3}" font-size="8" fill="{C_TEXT}" text-anchor="end">지금</text>')
    return "".join(s) + "</svg>"


# ---------------- Quick Access panel pieces ----------------

CSS = """
* { box-sizing: border-box; }
html, body { margin: 0; background: #1d2027; }
body { font-family: "Noto Sans KR", "Malgun Gothic", sans-serif; color: #fff; -webkit-font-smoothing: antialiased; }
.head { display: flex; align-items: center; gap: 10px; height: 48px; padding: 0 16px; background: #23262e; font-size: 16px; font-weight: 700; }
.badge { margin-left: auto; font-size: 10px; font-weight: 700; color: #ffb454; border: 1px solid #ffb454; border-radius: 4px; padding: 1px 6px; }
.body { padding: 4px 16px 12px; }
.tabs { display: flex; gap: 4px; padding: 6px 0 2px; align-items: center; }
.hint { font-size: 10px; color: #8b929a; border: 1px solid #5a626e; border-radius: 3px; padding: 0 3px; line-height: 14px; }
.btn { flex: 1; min-width: 0; text-align: center; background: #3d4450; color: #dfe3e6; border-radius: 2px; padding: 6px 0; font-size: 14px; }
.btn.sel { background: #1a9fff; color: #fff; font-weight: 700; }
.tiles { display: flex; gap: 6px; padding-top: 8px; }
.tile { flex: 1; min-width: 0; background: rgba(255,255,255,0.06); border-radius: 6px; padding: 6px 8px; }
.tl { font-size: 10px; letter-spacing: 0.5px; }
.tv { font-size: 16px; font-weight: 700; line-height: 1.25; white-space: nowrap; }
.ts { font-size: 11px; color: #b8bcbf; white-space: nowrap; }
.scope { font-size: 11px; color: #8b929a; margin-top: 5px; display: flex; align-items: center; gap: 4px; }
.sub { font-size: 11px; font-weight: 700; color: #8b929a; letter-spacing: 1px; padding: 14px 0 2px; }
.row { padding: 10px 0; border-bottom: 1px solid rgba(255,255,255,0.08); }
.row.nosep { border-bottom: none; }
.line { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.lab { font-size: 15px; }
.val { font-size: 14px; color: #dfe3e6; text-align: right; }
.desc { font-size: 12px; color: #8b929a; margin-top: 4px; line-height: 1.45; }
.tog { width: 38px; height: 20px; border-radius: 10px; background: #3d4450; position: relative; flex: none; }
.tog::after { content: ""; position: absolute; top: 2px; left: 2px; width: 16px; height: 16px; border-radius: 50%; background: #b8bcbf; }
.tog.on { background: #1a9fff; }
.tog.on::after { left: 20px; background: #fff; }
.slider { position: relative; height: 18px; margin: 8px 6px 0; }
.slider .tr { position: absolute; top: 7px; left: 0; right: 0; height: 4px; border-radius: 2px; background: #3d4450; }
.slider .fi { position: absolute; top: 7px; left: 0; height: 4px; border-radius: 2px; background: #1a9fff; }
.slider .kn { position: absolute; top: 1px; width: 16px; height: 16px; margin-left: -8px; border-radius: 50%; background: #fff; }
.dd { margin-top: 8px; background: #3d4450; border-radius: 2px; padding: 8px 10px; font-size: 14px; display: flex; justify-content: space-between; }
.dd::after { content: "\\25BE"; color: #dfe3e6; }
.inl { background: #3d4450; border-radius: 2px; padding: 4px 12px; font-size: 13px; color: #dfe3e6; }
.cap { font-size: 12px; color: #8b929a; margin: 0 0 6px; }
.grid { display: flex; gap: 4px; margin-bottom: 4px; }
.grid .btn { padding: 5px 0; font-size: 13px; }
.prev { font-size: 12px; color: #b8bcbf; background: rgba(0,0,0,0.35); border-radius: 4px; padding: 4px 6px; font-family: Consolas, monospace; white-space: pre; overflow: hidden; }
.ord { display: flex; align-items: center; gap: 4px; margin-bottom: 3px; padding: 1px 2px; border-radius: 6px; outline: 2px solid transparent; }
.ord.act { outline-color: #1a9fff; background: rgba(26,159,255,0.15); }
.ord .n { width: 18px; font-size: 12px; color: #8b929a; text-align: right; }
.ord.act .n { color: #fff; }
.ord .nm { flex: 1; font-size: 14px; }
.ord.act .nm { font-weight: 700; }
.arr { width: 40px; flex: none; text-align: center; background: #3d4450; color: #dfe3e6; border-radius: 2px; padding: 2px 0; font-size: 13px; }
.arr.dim { opacity: 0.35; }
.arr.focus { background: #1a9fff; color: #fff; opacity: 1; box-shadow: inset 0 0 0 3px #fff, 0 0 6px 1px rgba(255,255,255,0.7); }
.graph { margin-top: 6px; }
"""


def header():
    return (f'<div class="head">{fa("FaFan", "18px", "#1a9fff")}<span>GPD TDP·팬 제어</span>'
            f'<span class="badge">예시 화면</span></div>')


def tabs(active):
    b = "".join(f'<div class="btn{" sel" if k == active else ""}">{lab}</div>'
                for k, lab in (("tdp", "TDP"), ("fan", "팬"), ("settings", "설정")))
    return f'<div class="tabs"><span class="hint">L1</span>{b}<span class="hint">R1</span></div>'


def summary():
    return f"""<div class="tiles">
<div class="tile"><div class="tl" style="color:{C_FAN}">팬 · 커브(코어)</div><div class="tv">64%</div><div class="ts">3720 RPM</div></div>
<div class="tile"><div class="tl" style="color:{C_POWER}">전력 · TDP 15W</div><div class="tv">14.2W</div><div class="ts">배터리 19.8W</div></div>
<div class="tile" style="flex:0.8"><div class="tl" style="color:{C_TEMP}">온도</div><div class="tv">66°</div><div class="ts">표면 58°</div></div>
</div><div class="scope">{fa("FaGamepad", "13px", "#8b929a")} {GAME}</div>"""


def sub(text):
    return f'<div class="sub">{text}</div>'


def toggle(label, on, desc=None, sep=True):
    d = f'<div class="desc">{desc}</div>' if desc else ""
    return (f'<div class="row{"" if sep else " nosep"}"><div class="line"><span class="lab">{label}</span>'
            f'<span class="tog{" on" if on else ""}"></span></div>{d}</div>')


def slider(label, value, frac, desc=None):
    d = f'<div class="desc">{desc}</div>' if desc else ""
    p = f"{frac * 100:.1f}%"
    return (f'<div class="row"><div class="line"><span class="lab">{label}</span><span class="val">{value}</span></div>{d}'
            f'<div class="slider"><div class="tr"></div><div class="fi" style="width:{p}"></div><div class="kn" style="left:{p}"></div></div></div>')


def dropdown(label, value, desc=None):
    d = f'<div class="desc">{desc}</div>' if desc else ""
    return f'<div class="row"><div class="lab">{label}</div><div class="dd"><span>{value}</span></div>{d}</div>'


def field(label, value, sep=False):
    return (f'<div class="row{"" if sep else " nosep"}" style="padding:8px 0"><div class="line">'
            f'<span class="lab">{label}</span><span class="val">{value}</span></div></div>')


def inline_btn(label, value):
    return f'<div class="row"><div class="line"><span class="lab">{label}</span><span class="inl">{value}</span></div></div>'


def page(body, width=PANEL_W, extra_css=""):
    return (f'<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8"><style>{CSS}{extra_css}'
            f"body{{width:{width}px}}</style></head><body>{body}</body></html>")


def panel(active, content):
    return page(header() + f'<div class="body">{tabs(active)}{summary()}{content}</div>')


# ---------------- the four screens ----------------

def screen_tdp():
    h = history()
    c = [
        toggle("TDP 제어", True, "끄면 TDP를 건드리지 않습니다. (이미 적용된 값은 재부팅 전까지 유지)"),
        slider("TDP", "15W", (15 - 4) / (30 - 4)),
        '<div class="row"><div class="grid" style="margin:0">'
        '<div class="btn" style="font-size:12px;padding:4px 0">절전 8W</div>'
        '<div class="btn sel" style="font-size:12px;padding:4px 0">균형 15W</div>'
        '<div class="btn" style="font-size:12px;padding:4px 0">성능 25W</div></div></div>',
        toggle("CPU 부스트", True, "끄면 CPU 최대 클럭을 낮춰 발열·전력을 줄입니다. 저TDP에서 GPU에 전력을 더 줄 수 있습니다."),
        sub("퍼포먼스"),
        dropdown("CPU 전력 프로필", "균형 (절전 쪽)", "같은 TDP에서 CPU가 전력을 얼마나 적극적으로 쓸지 정합니다 (EPP·거버너)."),
        dropdown("SMT (멀티스레드)", "변경 안 함", "끄면 스레드가 절반이 됩니다. 저TDP에서 스레드를 적게 쓰는 게임에 유리할 수 있습니다."),
        dropdown("GPU 모드", "고정 클럭", "한 클럭으로 고정해 프레임 타임을 일정하게 합니다."),
        slider("GPU 고정 클럭", "1600 MHz", (1600 - 800) / (2700 - 800)),
        sub("상태"),
        field("적용 상태", "✅ 15W 적용됨"),
        field("적용 방식", "내장 (SMU 직접, HAWKPOINT)"),
        field("SoC 전력", "14.2W (평균 13.6W)"),
        field("GPU 클럭", "1600 MHz"),
        field("배터리", "19.8W 소모 중", sep=True),
        '<div class="row nosep"><div class="lab">최근 5분 SoC 전력</div>'
        '<div class="desc">TDP는 평균 전력 제한이라 순간적으로 설정값을 넘을 수 있습니다.</div>'
        f'<div class="graph">{power_graph(h, 15, 30)}</div></div>',
    ]
    return panel("tdp", "".join(c))


def screen_fan():
    h = history()
    c = [
        dropdown("팬 모드", "수동 커브 (코어 온도, 빠르게)", "칩 내부 최고 온도(Tctl) 기준. 반응이 빨라 스로틀링을 막는 데 좋습니다."),
        f'<div class="row">{curve_graph(CURVE, 66, 64)}</div>',
        dropdown("반응 방식", "선형 보간 (부드럽게)", "지점 사이를 직선으로 이어 계산하고, 초당 최대 10%(감속 4%)씩 바뀝니다."),
        dropdown("프리셋 적용", "선택…"),
        toggle("커브 세부 편집", False, "온도 지점 9개를 슬라이더로 직접 조정합니다."),
        '<div class="row nosep"><div class="lab">최근 5분</div><div class="desc">주황: 코어 온도 · 파랑: 팬 RPM</div>'
        f'<div class="graph">{history_graph(h)}</div></div>',
    ]
    return panel("fan", "".join(c))


# overlay items shown in the settings example (order as in the order list)
SHOWN = ["tdp", "soc", "fan", "temp", "bat", "pwr", "net"]
ITEM_LABEL = {"tdp": "TDP", "soc": "SoC 전력", "fan": "팬", "temp": "온도", "time": "현재 시간",
              "bat": "배터리", "rem": "남은 시간", "pwr": "소모 전력", "net": "네트워크"}
UI_ICON = {"tdp": "FaBolt", "soc": "FaMicrochip", "fan": "FaRegSnowflake", "temp": "FaThermometerHalf",
           "bat": "FaBatteryThreeQuarters", "pwr": "FaTachometerAlt", "net": "FaWifi"}
UI_VAL = {"tdp": "15W", "soc": "14.2W", "fan": "45%", "temp": "72°", "bat": "83%", "pwr": "19.8W", "net": ""}


def screen_settings():
    keys = ["tdp", "soc", "fan", "temp", "time", "bat", "rem", "pwr", "net"]
    grid = ""
    for i in range(0, 9, 3):
        grid += '<div class="grid">' + "".join(
            f'<div class="btn{" sel" if k in SHOWN else ""}">{"✓ " if k in SHOWN else ""}{ITEM_LABEL[k]}</div>'
            for k in keys[i:i + 3]) + "</div>"
    prev = " ".join(fa(UI_ICON[k], "11px", "#b8bcbf") + UI_VAL[k] for k in SHOWN)
    focus = "pwr"   # the row the controller is on (shows the focus highlight)
    rows = ""
    for i, k in enumerate(SHOWN):
        act = k == focus
        rows += (f'<div class="ord{" act" if act else ""}"><span class="n">{i + 1}</span><span class="nm">{ITEM_LABEL[k]}</span>'
                 f'<span class="arr{" focus" if act else ""}{" dim" if i == 0 else ""}">▲</span>'
                 f'<span class="arr{" dim" if i == len(SHOWN) - 1 else ""}">▼</span></div>')
    c = [
        sub("프로필"),
        toggle("이 게임 전용 설정", True, f"{GAME} 실행 중에는 팬·TDP 모두 이 설정을 사용합니다."),
        toggle("충전 중 별도 설정", False, "현재: 배터리. 게임 전용 설정이 있으면 그쪽이 우선합니다."),
        sub("TDP"),
        slider("TDP 재적용 간격", "15초", 1.0, "펌웨어가 TDP를 되돌리는 기기(특히 충전 중)에서는 짧게 하세요. 충전기를 꽂거나 뺄 때는 간격과 관계없이 바로 다시 적용합니다."),
        slider("TDP 슬라이더 최대값", "30W", (30 - 15) / (40 - 15), "기기가 감당할 수 있는 범위로 설정하세요. (Win Mini 8840U 권장 28~30W)"),
        sub("오버레이"),
        toggle("성능 오버레이에 TDP·팬 표시", True, "Steam 성능 오버레이에 'TDP 15W FAN 45%'를 추가합니다. (약 1초마다 갱신)"),
        toggle("레벨 1 (FPS)", True, "FPS 옆에 한 줄로 표시"),
        toggle("레벨 2 (가로 막대)", True, "가로 막대 끝에 표시"),
        toggle("레벨 3 (세로 상세)", False, "TDP / FAN 두 줄로 표시"),
        f'<div class="row"><div class="cap">표시 항목</div>{grid}<div class="prev">{prev}</div></div>',
        f'<div class="row"><div class="cap">표시 순서 (위 → 왼쪽부터)</div>{rows}'
        '<div style="display:flex;justify-content:flex-end;margin-top:2px"><span class="inl" style="font-size:12px;padding:3px 10px">기본 순서로</span></div></div>',
        toggle("아이콘으로 짧게", True, "TDP·FAN 같은 글자 대신 아이콘(⚡ ❄ 🌡 🔋 등)을 써서 줄 길이를 약 40% 줄입니다."),
        toggle("큰 글자", True, "TDP·FAN 글자를 FPS와 같은 크기로 키웁니다. (W, % 같은 작은 단위 글자도 함께 커짐)"),
        sub("TDP 단축키"),
        toggle("컨트롤러 버튼으로 TDP 조절", True, "게임 중 L2 + R2를 누른 채 십자키 → 은 +1W, 십자키 ← 은 −1W. 길게 누르면 연속 조절."),
        inline_btn("누르고 있을 버튼", "L2 + R2"),
        inline_btn("TDP +1W 버튼", "십자키 →"),
        inline_btn("TDP −1W 버튼", "십자키 ←"),
        toggle("변경 알림", True, "바뀐 TDP를 화면 알림으로 표시합니다. 연속으로 바꾸면 이전 알림을 바로 교체합니다.", sep=False),
    ]
    return panel("settings", "".join(c))


OV_CSS = """
body { background: radial-gradient(ellipse at 70% 25%, #5d7491 0%, #2b3a50 45%, #0f141c 100%); height: 430px; position: relative; overflow: hidden; }
.lv { position: absolute; left: 14px; font-size: 12px; color: #ffb454; }
.bar { position: absolute; left: 14px; background: rgba(10,12,16,0.82); padding: 4px 8px; display: flex; align-items: center; white-space: pre; }
.mono { font-family: Consolas, monospace; }
.sep { color: #8b929a; margin: 0 5px; }
.k { font-weight: 700; margin-right: 4px; }
.toast { position: absolute; right: 16px; bottom: 54px; width: 134px; background: #23262e; border-radius: 4px; padding: 12px; display: flex; gap: 10px; align-items: center; box-shadow: 0 4px 14px rgba(0,0,0,0.5); }
.toast .ic { width: 30px; height: 30px; border-radius: 3px; background: #1a9fff; display: flex; align-items: center; justify-content: center; }
.toast .t1 { font-size: 15px; font-weight: 700; }
.toast .t2 { font-size: 11px; color: #b8bcbf; }
.combo { position: absolute; left: 16px; bottom: 16px; background: rgba(10,12,16,0.82); border-radius: 3px; padding: 4px 8px; font-size: 12px; color: #dfe3e6; }
"""


def ov_line_html(values, items, size):
    """Our overlay text exactly as the plugin writes it, ForkAwesome glyphs drawn as SVG."""
    text = ov.line_text(values, items, icons=True)
    out = ""
    for ch in text:
        if ch in OV_ICON:
            out += fa(OV_ICON[ch], f"{size * 0.95:.0f}px", "#fff", "margin-right:1px")
        else:
            out += html.escape(ch)
    return out


def screen_overlay():
    vals = {"tdp": "15W", "soc": "14.2W", "fan": "45%", "temp": "72\u00b0C", "bat": "83%", "pwr": "19.8W", "net": "WIFI"}
    l1 = (f'<span class="k" style="color:#e65c5c;font-size:16px">FPS</span><b style="font-size:16px">60</b>'
          f'<span class="sep">|</span><span class="mono" style="font-size:16px">{ov_line_html(vals, SHOWN, 16)}</span>')
    seg = lambda k, c, v: f'<span class="k" style="color:{c}">{k}</span><span class="mono">{v}</span><span class="sep">|</span>'
    l2 = (seg("GPU", "#2e9762", "48% 61°C  9W") + seg("CPU", "#2e97cb", "31% 70°C  5W") + seg("RAM", "#c26693", "7.1GB")
          + seg("BAT", "#ff9078", "83%") + '<b>60</b>&nbsp;<span class="mono">FPS</span><span class="sep">|</span>'
          + f'<span class="mono">{ov_line_html(vals, SHOWN, 12)}</span>')
    body = (f'<span class="badge" style="position:absolute;right:12px;top:10px">예시 화면</span>'
            f'<div class="lv" style="top:18px">레벨 1</div><div class="bar" style="top:40px;font-size:16px">{l1}</div>'
            f'<div class="lv" style="top:96px">레벨 2</div><div class="bar" style="top:118px;font-size:12px">{l2}</div>'
            f'<div class="toast"><div class="ic">{fa("FaFan", "16px", "#fff")}</div><div><div class="t1">TDP 16W</div>'
            f'<div class="t2">게임 설정</div></div></div>'
            f'<div class="combo">L2 + R2 + 십자키 → : TDP +1W</div>')
    return page(body, 760, OV_CSS)


SCREENS = {
    "tdp": (screen_tdp, PANEL_W, None),
    "fan": (screen_fan, PANEL_W, None),
    "settings": (screen_settings, PANEL_W, None),
    "overlay": (screen_overlay, 760, 430),
}

# ---------------- rendering ----------------

BROWSERS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    "google-chrome", "chromium", "chromium-browser", "microsoft-edge",
]


def find_browser(given):
    for b in ([given] if given else BROWSERS):
        p = b if os.path.isabs(b) else shutil.which(b)
        if p and os.path.exists(p):
            return p
    raise SystemExit("Chrome/Edge not found: pass --browser")


def trim_bottom(png, pad):
    """Cut the empty background below the content (the window is taller than the page)."""
    from PIL import Image, ImageChops
    im = Image.open(png).convert("RGB")
    w, h = im.size
    bg = im.getpixel((w - 2, h - 2))
    solid = Image.new("RGB", (w, 1), bg)
    y = h - 1
    while y > 0 and not ImageChops.difference(im.crop((0, y, w, y + 1)), solid).getbbox():
        y -= 1
    im.crop((0, 0, w, min(h, y + 1 + pad))).save(png, optimize=True)


def render(browser, name, tmp):
    make, width, height = SCREENS[name]
    src = os.path.join(tmp, f"{name}.html")
    with open(src, "w", encoding="utf-8") as f:
        f.write(make())
    out = os.path.join(DOCS, f"screenshot-{name}.png")
    subprocess.run([browser, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
                    f"--user-data-dir={os.path.join(tmp, 'profile')}",
                    f"--force-device-scale-factor={SCALE}", f"--window-size={width},{height or 3000}",
                    f"--screenshot={out}", "file:///" + src.replace(os.sep, "/")],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
    if height is None:
        trim_bottom(out, 12 * SCALE)
    print("wrote", os.path.relpath(out, ROOT))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("screens", nargs="*", help="tdp, fan, settings, overlay (default: all)")
    ap.add_argument("--browser")
    a = ap.parse_args()
    bad = [s for s in a.screens if s not in SCREENS]
    if bad:
        ap.error(f"unknown screen(s): {bad}")
    browser = find_browser(a.browser)
    # the browser may still hold its profile files open for a moment after exiting
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        for name in a.screens or SCREENS:
            render(browser, name, tmp)


if __name__ == "__main__":
    main()
