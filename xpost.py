"""
Wall Street Weather: post the readings to X (@WSWeatherApp).

Three kinds of post, each a 1080x1080 image rendered with headless Chrome and posted through
the official X API (v2, OAuth 1.0a user context):

    daily     every trading day after the close (pulse.yml, right after pulse.py)
    weekly    the Weekly wrap, Saturday afternoon Helsinki time (recaps.yml)
    monthly   the monthly recap, on the first trading day of a month before the US open (recaps.yml)

Nothing is posted on market holidays, when the data did not update, or twice for the same
day, week or month (data/xposted.json keeps a record per kind). Each post takes the next
cashtag in CASHTAG_ROTATION.

Dry run is the default: the image and text are written to out/ and nothing is posted.
Live posting needs --live (or X_POST_LIVE=true) and these environment variables,
stored as GitHub Secrets:
    X_API_KEY, X_API_SECRET, X_ACCESS_TOKEN, X_ACCESS_TOKEN_SECRET

Run locally:
    python xpost.py                          daily dry run for today (skips if not a posting day)
    python xpost.py --kind weekly --force    weekly wrap of the latest week, whatever the day
    python xpost.py --kind monthly --force   recap of the last complete month
"""

import argparse
import base64
import csv
import hashlib
import hmac
import html
import json
import math
import os
import re
import secrets
import shutil
import struct
import subprocess
import sys
import time
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
OUT = os.path.join(ROOT, "out")
FONTS = os.path.join(ROOT, "post", "fonts")
POSTED = os.path.join(DATA, "xposted.json")
NY = ZoneInfo("America/New_York")
# One cashtag per post (the X API refuses more). Each post takes the next one in this list after
# the one used last time (saved in data/xposted.json), dailies and weekly wraps alike.
# 6 tags over 5 weekdays, so each tag lands on a different weekday every week.
CASHTAG_ROTATION = ["$NDX", "$SPY", "$VIX", "$QQQ", "$DIA", "$IWM"]
CASHTAGS = CASHTAG_ROTATION[0]   # replaced in main() with the next tag in the rotation

# ---------------------------------------------------------------- weather scale
# Same scale and colors as the website (index.html)
COND = [
    {"name": "Storm", "max": 24, "hex": "#7B6FD6", "mood": "extreme fear", "emoji": "⛈️"},
    {"name": "Rain", "max": 44, "hex": "#4F86C6", "mood": "fear", "emoji": "\U0001f327️"},
    {"name": "Clear", "max": 55, "hex": "#BFD3E6", "mood": "neutral", "emoji": "\U0001f324️"},
    {"name": "Sunshine", "max": 75, "hex": "#F5C342", "mood": "greed", "emoji": "☀️"},
    {"name": "Heat", "max": 100, "hex": "#F0642E", "mood": "extreme greed", "emoji": "\U0001f525"},
]
# No direction words ("Storm easing", "Conditions warming"...): they read as where things are heading.
# WSW states the measured change only, and names a condition change when one happened.
# "What moved it": phrase when the input's score went up (warmer) / down (cooler)
# "What moved it": the signal's plain name and whether the metric itself rises when the reading
# warms. The arrow shows which way the metric moved; its color shows the effect on the reading
# (yellow = warmer, blue = colder). Facts only: no "panic building", no "trend firming".
MOVES = {
    "mom_spx": ("S&P 500 vs trend", True),        # S&P 500 vs its 125-day average
    "mom_ndx": ("Nasdaq-100 vs trend", True),     # Nasdaq-100 vs its 125-day average
    "vix": ("Volatility", False),                 # VIX vs its 50-day average: higher = colder
    "term": ("VIX vs 3-month VIX", False),        # VIX term structure: higher = colder
    "credit": ("Junk bonds vs Treasuries", True), # HYG vs IEI
    "safe_haven": ("Stocks vs bonds", True),      # 20-day stock return minus Treasury return
}
UP, DOWN, SOFT, MUTED, TEXT = "#F5C342", "#4F86C6", "#C9D0DB", "#9AA3B2", "#E8ECF2"


def deg(v):
    """Whole degrees the way the website rounds them (JavaScript Math.round: .5 goes up).
    Python's round() sends .5 to the even number, so 24.5 would show 24° here and 25° on the site."""
    return math.floor(v + 0.5)


def cond_of(v):
    r = deg(v)
    return next((c for c in COND if r <= c["max"]), COND[-1])


def signed(n):
    return f"+{n}" if n > 0 else (f"−{abs(n)}" if n < 0 else "0")


def day_label(d):            # "Fri 27 Nov"
    return f"{d:%a}, {d:%b} {d.day}"


def month_day(d):            # "Nov 30"
    return f"{d:%b} {d.day}"


def short_day(d):            # "Fri 27"
    return f"{d:%a} {d.day}"


# ---------------------------------------------------------------- NYSE calendar
def easter(y):
    a, b, c = y % 19, y // 100, y % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    return date(y, month, (h + l - 7 * m + 114) % 31 + 1)


def nth_weekday(y, month, weekday, n):
    d = date(y, month, 1)
    d += timedelta(days=(weekday - d.weekday()) % 7)
    return d + timedelta(weeks=n - 1)


def last_weekday(y, month, weekday):
    d = date(y + (month == 12), month % 12 + 1, 1) - timedelta(days=1)
    return d - timedelta(days=(d.weekday() - weekday) % 7)


def observed(d):
    if d.weekday() == 5:
        return d - timedelta(days=1)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


def nyse_holidays(y):
    """Full-day NYSE closures by the standard rules. One-off closures (days of
    mourning) are not listed: those are caught by the 'data did not update' check."""
    h = set()
    ny = date(y, 1, 1)
    if ny.weekday() != 5:               # NYSE does not move a Saturday New Year to Friday
        h.add(observed(ny))
    h.add(nth_weekday(y, 1, 0, 3))      # Martin Luther King Jr. Day
    h.add(nth_weekday(y, 2, 0, 3))      # Washington's Birthday
    h.add(easter(y) - timedelta(days=2))  # Good Friday
    h.add(last_weekday(y, 5, 0))        # Memorial Day
    if y >= 2022:
        h.add(observed(date(y, 6, 19)))  # Juneteenth
    h.add(observed(date(y, 7, 4)))      # Independence Day
    h.add(nth_weekday(y, 9, 0, 1))      # Labor Day
    h.add(nth_weekday(y, 11, 3, 4))     # Thanksgiving
    h.add(observed(date(y, 12, 25)))    # Christmas
    if date(y + 1, 1, 1).weekday() == 6:
        pass                            # observed on Mon 2 Jan of next year, handled there
    return h


def is_trading_day(d):
    return d.weekday() < 5 and d not in nyse_holidays(d.year)


# ---------------------------------------------------------------- data
def load():
    with open(os.path.join(DATA, "latest.json")) as f:
        latest = json.load(f)
    with open(os.path.join(DATA, "history.json")) as f:
        hist = json.load(f)
    rows = []
    path = os.path.join(DATA, "history.csv")
    if os.path.exists(path):
        with open(path) as f:
            rows = list(csv.DictReader(f))
    for p in hist:
        p["date"] = date.fromisoformat(p["d"])
    return latest, hist, rows


def what_moved(latest, rows):
    """Top 2 inputs by their change in weighted contribution since the previous close."""
    if len(rows) < 2:
        return []
    now, prev = rows[-1], rows[-2]
    used = [i for i in latest["inputs"] if i["weight"] > 0 and i["key"] in MOVES]
    total_w = sum(i["weight"] for i in used) or 1
    moves = []
    for i in used:
        try:
            a, b = float(now[i["key"]]), float(prev[i["key"]])
        except (KeyError, ValueError):
            continue
        d = a - b
        if abs(d) < 1:
            continue
        moves.append((abs(d) * i["weight"] / total_w, i["key"], d))
    moves.sort(reverse=True)
    # (label, metric went up, reading got warmer)
    return [(MOVES[k][0], (d > 0) == MOVES[k][1], d > 0) for _, k, d in moves[:2]]


def weekly_averages(hist):
    weeks = []
    for p in hist:
        mon = p["date"] - timedelta(days=p["date"].weekday())
        if weeks and weeks[-1]["mon"] == mon:
            weeks[-1]["days"].append(p)
        else:
            weeks.append({"mon": mon, "days": [p]})
    for w in weeks:
        w["avg"] = sum(p["s"] for p in w["days"]) / len(w["days"])
    return weeks


# ---------------------------------------------------------------- drawing
CLOUD = "M6.5 15.5h11a3.5 3.5 0 0 0 .4-7A5.5 5.5 0 0 0 7.3 8 3.8 3.8 0 0 0 6.5 15.5z"


def icon(name, size, label=None):
    import math
    sw, c = 1.6, next(x["hex"] for x in COND if x["name"] == name)

    def ray(cx, cy, r1, r2, a):
        t = math.radians(a)
        return (f'<path d="M{cx + r1 * math.cos(t):.1f} {cy + r1 * math.sin(t):.1f}'
                f'L{cx + r2 * math.cos(t):.1f} {cy + r2 * math.sin(t):.1f}" stroke="{c}" stroke-width="{sw}"/>')

    if name == "Storm":
        b = (f'<path d="{CLOUD}" stroke="#C9D0DB" stroke-width="{sw}"/><path d="M12.8 16.5l-2.3 3.2h2.6l-1.6 3" '
             f'stroke="#F5C342" stroke-width="{sw}"/><path d="M8 17.5l-.8 2M16.5 17.5l-.8 2" stroke="{c}" stroke-width="{sw}"/>')
    elif name == "Rain":
        b = (f'<path d="{CLOUD}" stroke="#C9D0DB" stroke-width="{sw}"/>'
             f'<path d="M8.5 18l-1 2.5M12.5 18l-1 2.5M16.5 18l-1 2.5" stroke="{c}" stroke-width="{sw}"/>')
    elif name == "Clear":
        b = (f'<circle cx="12" cy="10.5" r="4.5" stroke="{c}" stroke-width="{sw}"/>'
             f'<path d="M4 18.5h16M7.5 21.5h9" stroke="{c}" stroke-width="{sw}"/>')
    elif name == "Sunshine":
        b = f'<circle cx="12" cy="12" r="4" stroke="{c}" stroke-width="{sw}"/>' + "".join(ray(12, 12, 6.5, 9, a) for a in range(0, 360, 45))
    else:   # Heat: Sunshine's sun and ray proportions, half set, over two heat waves
        b = (f'<path d="M8 12.5a4 4 0 1 1 8 0" stroke="{c}" stroke-width="{sw}"/>'
             + "".join(ray(12, 12.5, 6.5, 9, a) for a in range(180, 361, 45))
             + f'<path d="M3 16.3c1.5 -1.0 3.0 -1.0 4.5 0c1.5 1.0 3.0 1.0 4.5 0c1.5 -1.0 3.0 -1.0 4.5 0c1.5 1.0 3.0 1.0 4.5 0M3 19.8c1.5 -1.0 3.0 -1.0 4.5 0c1.5 1.0 3.0 1.0 4.5 0c1.5 -1.0 3.0 -1.0 4.5 0c1.5 1.0 3.0 1.0 4.5 0" stroke="{c}" stroke-width="{sw}"/>')
    a11y = f'role="img" aria-label="{name}"' if label else 'aria-hidden="true"'
    return (f'<svg viewBox="0 0 24 24" width="{size}" height="{size}" fill="none" stroke-linecap="round" '
            f'stroke-linejoin="round" {a11y}>{b}</svg>')


def line_chart(values, first_label, last_label, height, dots, uid, guides=None, names=False):
    """Smooth line, each segment a gradient between the weather colors of its ends."""
    W, R, top = 936, 924, 12
    L = 64 if names else 44   # room for the color strip between the degree labels and the chart
    base = height - 28
    n = len(values)
    xs = [L + (R - L) * i / max(1, n - 1) for i in range(n)]
    ys = [top + (base - top) * (1 - max(0, min(100, v)) / 100) for v in values]
    g = ""
    # 0° / 50° / 100° lines, plus any `guides`. With names=True there are lines at 0/25/50/75/100°,
    # degrees on the left and a thin color strip showing where each weather zone sits.
    if names:
        rows = [(v, "" if v == 0 else ' stroke-dasharray="5 5"', f"{v}°") for v in (0, 25, 50, 75, 100)]
        # a thin strip on the left in the five weather colors, split at the real borders (25°, 45°, 56°, 76°)
        lo = 0
        for c in COND:
            hi = min(100, c["max"] + 1)
            y1, y2 = top + (base - top) * (1 - hi / 100), top + (base - top) * (1 - lo / 100)
            g += f'<rect x="46" y="{y1 + 1:.1f}" width="6" height="{max(1, y2 - y1 - 2):.1f}" rx="3" fill="{c["hex"]}"/>'
            lo = hi
    else:
        rows = [(0, "", "0°"), (50, ' stroke-dasharray="5 5"', "50°"), (100, ' stroke-dasharray="5 5"', "100°"),
                *((v, ' stroke-dasharray="2 6" opacity="0.7"', n) for v, n in (guides or ()))]
    for v, dash, name in rows:
        y = top + (base - top) * (1 - v / 100)
        g += (f'<line x1="{L}" x2="{R}" y1="{y:.1f}" y2="{y:.1f}" stroke="#263041" stroke-width="1.5"{dash} stroke-linecap="round"/>'
              f'<text x="{38 if names else L - 8}" y="{y + 6:.1f}" text-anchor="end" font-size="17" font-family="Inter, sans-serif" '
              f'fill="{next((c["hex"] for c in COND if c["name"] == name), "#9AA3B2")}">{name}</text>')
    defs, segs, curve = "", "", []
    for i in range(n - 1):
        p0, p3 = max(0, i - 1), min(n - 1, i + 2)
        clamp = lambda y: max(top, min(base, y))   # keep the curve between 0° and 100°
        c1x, c1y = xs[i] + (xs[i + 1] - xs[p0]) / 6, clamp(ys[i] + (ys[i + 1] - ys[p0]) / 6)
        c2x, c2y = xs[i + 1] - (xs[p3] - xs[i]) / 6, clamp(ys[i + 1] - (ys[p3] - ys[i]) / 6)
        seg = f"C{c1x:.1f} {c1y:.1f} {c2x:.1f} {c2y:.1f} {xs[i + 1]:.1f} {ys[i + 1]:.1f}"
        curve.append(seg)
        defs += (f'<linearGradient id="{uid}{i}" gradientUnits="userSpaceOnUse" x1="{xs[i]:.1f}" x2="{xs[i + 1]:.1f}" y1="0" y2="0">'
                 f'<stop offset="0" stop-color="{cond_of(values[i])["hex"]}"/><stop offset="1" stop-color="{cond_of(values[i + 1])["hex"]}"/></linearGradient>')
        segs += f'<path d="M{xs[i]:.1f} {ys[i]:.1f} {seg}" fill="none" stroke="url(#{uid}{i})" stroke-width="5" stroke-linecap="round"/>'
    area = ""
    if n > 1:
        area = (f'<path d="M{xs[0]:.1f} {ys[0]:.1f} {" ".join(curve)} L{xs[-1]:.1f} {base:.1f} L{xs[0]:.1f} {base:.1f} Z" '
                f'fill="#E8ECF2" opacity="0.05"/>')
    pts = ""
    if dots:
        pts = "".join(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="6" fill="{cond_of(v)["hex"]}"/>' for x, y, v in zip(xs[:-1], ys[:-1], values[:-1]))
        pts += f'<circle cx="{xs[-1]:.1f}" cy="{ys[-1]:.1f}" r="10" fill="{cond_of(values[-1])["hex"]}"/>'
    else:
        pts = f'<circle cx="{xs[-1]:.1f}" cy="{ys[-1]:.1f}" r="10" fill="{cond_of(values[-1])["hex"]}" stroke="#0B111C" stroke-width="3"/>'
    labels = (f'<text x="{L}" y="{height - 2}" font-size="17" font-family="Inter, sans-serif" fill="#9AA3B2">{first_label}</text>'
              f'<text x="{R}" y="{height - 2}" text-anchor="end" font-size="17" font-family="Inter, sans-serif" fill="#9AA3B2">{last_label}</text>')
    return (f'<svg viewBox="0 0 {W} {height}" width="{W}" height="{height}" role="img" aria-label="Line chart of readings">'
            f'<defs>{defs}</defs>{g}{area}{segs}{pts}{labels}</svg>')


TILE = "flex: 1; background: #17202E; border-radius: 14px; padding: 12px 8px; display: flex; flex-direction: column; align-items: center; gap: 6px"


def tile(d, value, highlight):
    c = cond_of(value)
    ring = f"; outline: 3px solid {c['hex']}" if highlight else ""
    return (f'<div style="{TILE}{ring}"><span style="font-size: 20px; color: #9AA3B2">{short_day(d)}</span>{icon(c["name"], 48)}'
            f'<span class="sg" style="font-size: 30px; font-weight: 700">{deg(value)}°</span></div>')


def closed_tile(d):
    label = "Closed" if not is_trading_day(d) else "No data"
    return ('<div style="flex: 1; background: #121925; border: 2px dashed #263041; border-radius: 14px; padding: 12px 8px; '
            'display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 6px">'
            f'<span style="font-size: 20px; color: #5A6577">{short_day(d)}</span><span style="font-size: 18px; color: #5A6577">{label}</span></div>')


def font_css():
    """Local font files when present (the workflow downloads them), Google Fonts otherwise."""
    css, link = "", ""
    for fam, fn in (("Space Grotesk", "SpaceGrotesk.ttf"), ("Inter", "Inter.ttf")):
        p = os.path.join(FONTS, fn)
        if os.path.exists(p):
            css += f"@font-face{{font-family:'{fam}';src:url('file://{p}') format('truetype');font-weight:300 700;}}\n"
    if not css:
        link = ('<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600&amp;'
                'family=Space+Grotesk:wght@500;700&amp;display=swap" rel="stylesheet">')
    return link, css


def page(body):
    link, css = font_css()
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">{link}
<style>{css}
html,body{{margin:0;width:1080px;height:1080px;overflow:hidden;background:#0B111C}}
.sg{{font-family:'Space Grotesk',sans-serif}}
</style></head><body>
<div style="width: 1080px; height: 1080px; box-sizing: border-box; padding: 60px 72px 52px; background: #0B111C; color: #E8ECF2; font-family: Inter, system-ui, sans-serif; display: flex; flex-direction: column; justify-content: space-between">
{body}
<div style="display: flex; justify-content: space-between; font-size: 22px; color: #9AA3B2"><span>wsweather.app</span><span>Not investment advice</span></div>
</div></body></html>"""


def hero(value, lines, label=None, under=""):
    """Big icon, number, condition and mood. `under` sits right below the mood (the daily change line),
    `lines` below the number row."""
    c = cond_of(value)
    # the icon never shrinks, however long the text beside it gets
    return (f'<div style="display: flex; align-items: center; gap: 36px"><div style="flex-shrink: 0; display: flex">{icon(c["name"], 240, True)}</div>'
            '<div style="display: flex; flex-direction: column; gap: 10px">'
            '<div style="display: flex; align-items: center; gap: 22px">'
            f'<span class="sg" style="font-size: 160px; font-weight: 700; line-height: 0.85">{deg(value)}°</span>'
            '<div style="display: flex; flex-direction: column; gap: 6px">'
            f'<span class="sg" style="font-size: 58px; font-weight: 700; line-height: 1; color: {c["hex"]}">{c["name"].upper()}</span>'
            f'<span class="sg" style="font-size: 26px; font-weight: 600; letter-spacing: 3px; color: #C9D0DB">{(label or c["mood"]).upper()}</span>'
            f'{under}</div></div>{lines}</div></div>')


def title_block(sub):
    return ('<div style="display: flex; flex-direction: column; gap: 6px">'
            '<span class="sg" style="font-size: 42px; font-weight: 700; letter-spacing: 2px; white-space: nowrap">WALL STREET WEATHER</span>'
            f'<span style="font-size: 24px; color: #9AA3B2">{html.escape(sub)}</span></div>')


def section(label, inner, extra=""):
    return (f'<div style="display: flex; flex-direction: column; gap: 6px{extra}">'
            f'<span style="font-size: 18px; color: #9AA3B2; letter-spacing: 1px">{label}</span>{inner}</div>')


# ---------------------------------------------------------------- daily post
def day_change(hist):
    now, prev = deg(hist[-1]["s"]), deg(hist[-2]["s"])
    dd = now - prev
    cn, cp = cond_of(now), cond_of(prev)
    if dd == 0:
        return dd, "Unchanged", SOFT
    if cn["name"] != cp["name"]:
        return dd, f"Turned to {cn['name']} from {cp['name']}", cn["hex"]
    return dd, "", UP if dd > 0 else DOWN


# ---------------------------------------------------------------- post text
# Every post looks the same (the image keeps its own wording):
#   Wall Street Weather - Thu, Dec 3
#
#   ⛈️ 24° Storm | Extreme fear
#
#   ➡️ Unchanged from Wednesday
#
#   📈 NDX +0.89% | SPX +0.06%
#
#   $IWM
ARROWS = {1: "\u2197\ufe0f", -1: "\u2198\ufe0f", 0: "\u27a1\ufe0f"}   # ↗️ warmer, ↘️ colder, ➡️ unchanged


def arrow(change):
    return ARROWS[(change > 0) - (change < 0)]


def post_text(c, reading, arrow_mark, note, when, extra=None, market=None):
    lines = [f"Wall Street Weather - {when}", "", f"{c['emoji']} {reading}"]
    if note:
        lines += ["", f"{arrow_mark} {note}"]
    if extra:
        lines.append(extra)
    full = "\n".join(lines + ([""] + market if market else []) + ["", CASHTAGS])
    # X shows 9 lines on phones before "more", and its 280 limit counts emoji as 2.
    # If a post would not fit, leave the market lines out.
    fits = lambda t: x_length(t) <= 280 and t.count("\n") + 1 <= MAX_LINES
    return full if fits(full) else "\n".join(lines + ["", CASHTAGS])


MAX_LINES = 9   # what X shows on phones before cutting a post off with "more"


def x_length(text):
    """Character count the way X counts it (twitter-text): an emoji counts 2, most Latin text 1."""
    text = re.sub("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2190-\u21FF\u2B00-\u2BFF]\ufe0f?", "EE", text)
    return sum(1 if ord(ch) <= 4351 or 8192 <= ord(ch) <= 8205 or 8208 <= ord(ch) <= 8223 or 8242 <= ord(ch) <= 8247
               else 2 for ch in text)


def market_lines(rows, start, end):
    """How the market closed for a period, on one line: the Nasdaq-100 (NDX) and S&P 500 (SPX) change
    from the last close before `start` to the last close on or before `end`. Facts only.
    📈/📉 follows the Nasdaq-100. (VIX was left out on purpose: its level alone says little.)"""
    def num(r, k):
        try:
            return float(r[k])
        except (KeyError, TypeError, ValueError):
            return None
    s, e = start.isoformat(), end.isoformat()
    before = [r for r in rows if r["date"] < s]
    within = [r for r in rows if s <= r["date"] <= e]
    if not before or not within:
        return []
    a, b = before[-1], within[-1]
    parts, chart = [], None
    for key, name in (("ndx", "NDX"), ("spx", "SPX")):
        x, y = num(a, key), num(b, key)
        if x and y:
            ch = round((y / x - 1) * 100, 2)
            sign = "+" if ch > 0 else "\u2212" if ch < 0 else ""
            parts.append(f"{name} {sign}{abs(ch):.2f}%")
            if chart is None:
                chart = "\U0001F4C8" if ch >= 0 else "\U0001F4C9"   # 📈 / 📉
    if not parts:
        return []
    return [(chart + " " if chart else "") + " | ".join(parts)]


def compare_note(now, before, label):
    """'Up 16° from November', 'Unchanged from October', 'Turned to Rain from Storm': the measured
    change, like the daily post (no 'warmer' / 'colder', which read as a direction)."""
    if before is None:
        return "First on record"
    cn, cb = cond_of(now), cond_of(before)
    if cn["name"] != cb["name"]:
        return f"Turned to {cn['name']} from {cb['name']}"
    if now == before:
        return f"Unchanged from {label}"
    return f"{'Up' if now > before else 'Down'} {abs(now - before)}° from {label}"


# The streak tag: how many trading days in a row the weather has been in its current condition.
# (It replaced the "SIGNAL | Storm passing" turn signal in Dec 2026: since 2003 that signal told
# nothing beyond being in Storm, and "passing" read as a forecast.)
def streak(hist):
    name, n = cond_of(hist[-1]["s"])["name"], 0
    for p in reversed(hist):
        if cond_of(p["s"])["name"] != name:
            break
        n += 1
    return name, n


def streak_tag(hist):
    name, n = streak(hist)
    return ('<div style="display: flex"><span style="display: flex; border-radius: 8px; overflow: hidden; font-weight: 600">'
            '<span style="background: #1F2A3B; color: #C9D0DB; padding: 7px 14px; font-size: 17px; letter-spacing: 2.5px; display: flex; align-items: center">STREAK</span>'
            f'<span style="background: #2A3548; color: #E8ECF2; padding: 6px 16px; font-size: 22px">Day {n} in {html.escape(name)}</span></span></div>')


def market_arrows(rows):
    """The main drivers, plainly: the Nasdaq-100 and S&P 500 change from the previous close,
    then which way VIX and bonds (IEF, Treasury prices) closed. One color for every arrow."""
    if len(rows) < 2:
        return []
    now, prev = rows[-1], rows[-2]
    out = []
    for key, name in (("ndx", "NDX"), ("spx", "SPX"), ("vix_close", "VIX"), ("ief_close", "Bonds")):
        try:
            a, b = float(now[key]), float(prev[key])
        except (KeyError, TypeError, ValueError):
            continue
        if key in ("ndx", "spx"):
            ch = round((a / b - 1) * 100, 2)
            out.append(f"{name} {'+' if ch > 0 else chr(0x2212) if ch < 0 else ''}{abs(ch):.2f}%")
        else:
            mark = "\u2192" if abs(a / b - 1) < 0.0005 else ("\u2191" if a > b else "\u2193")   # flat under 0.05%
            out.append(f'{name} <span style="color: {SOFT}">{mark}</span>')
    return out


def build_daily(latest, hist, rows):
    today = hist[-1]
    s = deg(today["s"])
    c = cond_of(s)
    dd, words, col = day_change(hist)
    change = "Unchanged from last session" if dd == 0 else f"{signed(dd)}° from last session" + (f" · {words}" if words else "")
    under = f'<span style="font-size: 26px; color: {col}; font-weight: 600; white-space: nowrap">{html.escape(change.split(" · ")[0])}</span>'
    if words:   # a condition change gets its own line, so the row never gets too wide
        under += f'<span style="font-size: 26px; color: {col}; font-weight: 600; white-space: nowrap">{html.escape(words)}</span>'
    lines = ""
    # the streak sits top right, beside the title (where the wraps have their badge)
    name, days_in = streak(hist)
    streak_note = (f'<span style="font-size: 26px; font-weight: 600; color: {SOFT}; white-space: nowrap">'
                   f'Day {days_in} in {html.escape(name)}</span>')

    moved = " · ".join(market_arrows(rows)) or "No market data"
    moved_row = ('<div style="display: flex; align-items: baseline; gap: 18px; border-top: 1px solid #263041; border-bottom: 1px solid #263041; padding: 16px 0">'
                 '<span style="font-size: 18px; color: #9AA3B2; letter-spacing: 1px; white-space: nowrap">SESSION CLOSE</span>'
                 f'<span id="moved" style="font-size: 25px; color: #E8ECF2; white-space: nowrap">{moved}</span></div>')

    last30 = hist[-30:]
    chart = line_chart([p["s"] for p in last30], month_day(last30[0]["date"]),
                       month_day(today["date"]), 190, False, "d", names=True)
    last5 = hist[-5:]
    tiles = "".join(tile(p["date"], p["s"], i == len(last5) - 1) for i, p in enumerate(last5))
    header = ('<div style="display: flex; justify-content: space-between; align-items: flex-start; gap: 24px">'
              + title_block(f"Market conditions at the close · {day_label(today['date'])}") + streak_note + "</div>")
    body = (header
            + hero(s, lines, under=under) + moved_row
            + section("LAST 30 SESSIONS", chart)
            + section("LAST 5 SESSIONS", f'<div style="display: flex; gap: 14px">{tiles}</div>', "; gap: 8px"))

    if dd == 0:
        note = f"Unchanged from {hist[-2]['date']:%A}"
    elif words.startswith("Turned"):
        note = words
    else:
        note = f"{'Up' if dd > 0 else 'Down'} {abs(dd)}° from {hist[-2]['date']:%A}"
    text = post_text(c, f"{s}° {c['name']} | {c['mood'].capitalize()}", arrow(dd), note, day_label(today["date"]),
                     market=market_lines(rows, today["date"], today["date"]))
    alt = (f"Wall Street Weather at the close on {day_label(today['date'])}: {s}° {c['name']} ({c['mood']}), "
           f"{change.replace(' · ', ', ').replace(chr(0x2212), 'minus ')}. Line chart of the last 30 sessions and tiles for the last 5.")
    return page(body), text, alt


# ---------------------------------------------------------------- weekly wrap
def wrap_badge(label):
    """The one 'wrap' badge for weekly and monthly posts: storm-to-heat gradient outline."""
    return ('<div style="display: flex; align-items: center; gap: 10px; padding: 11px 22px; border-radius: 999px; '
            'border: 3px solid transparent; background: linear-gradient(#0B111C, #0B111C) padding-box, '
            'linear-gradient(90deg, #7B6FD6, #F0642E) border-box; white-space: nowrap">'
            '<svg viewBox="0 0 24 24" width="30" height="30" fill="none" stroke="#E8ECF2" stroke-width="2.2" stroke-linecap="round" '
            'stroke-linejoin="round" aria-hidden="true"><rect x="3.5" y="5" width="17" height="15.5" rx="2.5"/><path d="M3.5 10h17M8 3v4M16 3v4"/></svg>'
            f'<span class="sg" style="font-size: 28px; font-weight: 700; letter-spacing: 2px; color: #E8ECF2">{label}</span></div>')


def build_weekly(latest, hist, rows, run_day):
    weeks = weekly_averages(hist)
    wk = weeks[-1]
    avg = deg(wk["avg"])
    c = cond_of(avg)
    prev = deg(weeks[-2]["avg"]) if len(weeks) > 1 else None
    if prev is None:
        vs, col = "First week on record", SOFT
    elif avg == prev:
        vs, col = f"Same as last week ({prev}°)", SOFT
    else:
        vs, col = f"{signed(avg - prev)}° vs last week ({prev}°)", UP if avg > prev else DOWN
    days = wk["days"]
    lo = min(days, key=lambda p: p["s"])
    hi = max(days, key=lambda p: p["s"])
    n = len(days)
    stats = f"Low {deg(lo['s'])}° {lo['date']:%a} · High {deg(hi['s'])}° {hi['date']:%a} · {n} trading day{'s' * (n != 1)}"
    lines = (f'<span style="font-size: 26px; color: {col}">{html.escape(vs)}</span>'
             f'<span style="font-size: 22px; color: #9AA3B2">{html.escape(stats)}</span>')

    last13 = weeks[-13:]
    chart = line_chart([w["avg"] for w in last13], month_day(last13[0]["mon"]),
                       month_day(wk["mon"]), 250, True, "w", names=True)
    by_date = {p["date"]: p for p in days}
    last_day = days[-1]["date"]
    tiles = ""
    for k in range(5):
        d = wk["mon"] + timedelta(days=k)
        if d in by_date:
            tiles += tile(d, by_date[d]["s"], False)   # no highlight: the wrap is about the whole week
        elif d > max(run_day, last_day) and is_trading_day(d):
            continue   # not reached
        else:
            tiles += closed_tile(d)
    header = ('<div style="display: flex; justify-content: space-between; align-items: flex-start; gap: 24px">'
              + title_block(f"Week of {month_day(wk['mon'])} · Mon–Fri") + wrap_badge("WEEKLY WRAP") + "</div>")
    body = (header + hero(avg, lines, "weekly average")
            + section("WEEKLY AVERAGE · LAST 13 WEEKS", chart, "; border-top: 1px solid #263041; padding-top: 16px")
            + section("THIS WEEK", f'<div style="display: flex; gap: 14px">{tiles}</div>', "; gap: 8px"))

    # Post text: the week from its first close to its last (the tiles in the image), then the weekly
    # average (the image's big number). The NDX / SPX line is the usual Friday-to-Friday weekly change.
    first, last = days[0], days[-1]
    ce = cond_of(last["s"])
    span = (f"{deg(last['s'])}°" if len(days) == 1 else
            f"{first['date']:%a} {deg(first['s'])}° \u2192 {last['date']:%a} {deg(last['s'])}°")
    reading = f"{span} {ce['name']} | {ce['mood'].capitalize()}\n\U0001F4CA Weekly average {avg}°"
    text = post_text(ce, reading, None, None, f"Week of {month_day(wk['mon'])}",
                     market=market_lines(rows, wk["mon"], wk["mon"] + timedelta(days=6)))
    alt = (f"Wall Street Weather weekly wrap for the week of {wk['mon']:%B} {wk['mon'].day}: average {avg}° {c['name']} "
           f"({c['mood']}), {vs[0].lower() + vs[1:].replace(chr(0x2212), 'minus ')}. {stats}. Line chart of weekly averages over 13 weeks.")
    return page(body), text, alt


# ---------------------------------------------------------------- rendering
def find_chrome():
    for name in (os.environ.get("CHROME"), "google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        if name and shutil.which(name):
            return shutil.which(name)
    sys.exit("Chrome not found: set CHROME to the browser binary.")


def png_size(path):
    with open(path, "rb") as f:
        head = f.read(24)
    return struct.unpack(">II", head[16:24])


def render(html_text, name):
    os.makedirs(OUT, exist_ok=True)
    src, png = os.path.join(OUT, name + ".html"), os.path.join(OUT, name + ".png")
    with open(src, "w") as f:
        f.write(html_text)
    if os.path.exists(png):
        os.remove(png)
    cmd = [find_chrome(), "--headless=new", "--no-sandbox", "--disable-gpu", "--hide-scrollbars",
           "--allow-file-access-from-files", "--force-device-scale-factor=1", "--window-size=1080,1080",
           "--default-background-color=0B111CFF", "--virtual-time-budget=8000",
           f"--screenshot={png}", "file://" + src]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if not os.path.exists(png):
        sys.exit(f"Render failed:\n{r.stderr[-2000:]}")
    if png_size(png) != (1080, 1080):
        sys.exit(f"Rendered image is {png_size(png)}, expected 1080x1080.")
    return png


# ---------------------------------------------------------------- X API
def _enc(s):
    return urllib.parse.quote(str(s), safe="-._~")


def oauth1_header(method, url, keys, nonce=None, timestamp=None):
    """OAuth 1.0a HMAC-SHA1 header. JSON bodies are not part of the signature."""
    p = urllib.parse.urlsplit(url)
    base_url = f"{p.scheme}://{p.netloc}{p.path}"
    oauth = {
        "oauth_consumer_key": keys["api_key"],
        "oauth_nonce": nonce or secrets.token_hex(16),
        "oauth_signature_method": "HMAC-SHA1",
        "oauth_timestamp": str(timestamp or int(time.time())),
        "oauth_token": keys["access_token"],
        "oauth_version": "1.0",
    }
    params = dict(urllib.parse.parse_qsl(p.query))
    params.update(oauth)
    pstr = "&".join(f"{k}={v}" for k, v in sorted((_enc(k), _enc(v)) for k, v in params.items()))
    base = "&".join([method.upper(), _enc(base_url), _enc(pstr)])
    key = f"{_enc(keys['api_secret'])}&{_enc(keys['access_secret'])}"
    oauth["oauth_signature"] = base64.b64encode(hmac.new(key.encode(), base.encode(), hashlib.sha1).digest()).decode()
    return "OAuth " + ", ".join(f'{_enc(k)}="{_enc(v)}"' for k, v in sorted(oauth.items()))


def x_keys():
    names = {"api_key": "X_API_KEY", "api_secret": "X_API_SECRET",
             "access_token": "X_ACCESS_TOKEN", "access_secret": "X_ACCESS_TOKEN_SECRET"}
    keys = {k: os.environ.get(v, "").strip() for k, v in names.items()}
    missing = [names[k] for k, v in keys.items() if not v]
    if missing:
        sys.exit("Missing GitHub Secrets: " + ", ".join(missing))
    return keys


def x_post_json(url, payload, keys):
    import requests
    r = requests.post(url, json=payload, timeout=60,
                      headers={"Authorization": oauth1_header("POST", url, keys)})
    if r.status_code >= 300:
        raise RuntimeError(f"{url} -> HTTP {r.status_code}: {r.text[:500]}")
    return r.json()


def post_to_x(text, png, alt):
    import requests
    keys = x_keys()
    url = "https://api.x.com/2/media/upload"
    with open(png, "rb") as f:   # multipart: the body is not part of the OAuth 1.0a signature
        r = requests.post(url, files={"media": (os.path.basename(png), f, "image/png")},
                          data={"media_category": "tweet_image"}, timeout=120,
                          headers={"Authorization": oauth1_header("POST", url, keys)})
    if r.status_code >= 300:
        raise RuntimeError(f"{url} -> HTTP {r.status_code}: {r.text[:500]}")
    media_id = r.json()["data"]["id"]
    print(f"     media uploaded: {media_id}")
    try:
        x_post_json("https://api.x.com/2/media/metadata",
                    {"id": media_id, "metadata": {"alt_text": {"text": alt[:1000]}}}, keys)
    except Exception as e:   # alt text is nice to have; post anyway
        print(f"     alt text not set: {e}")
    res = x_post_json("https://api.x.com/2/tweets", {"text": text, "media": {"media_ids": [media_id]}}, keys)
    return res["data"]["id"]


# ---------------------------------------------------------------- main
def summary(lines):
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a") as f:
            f.write("\n".join(lines) + "\n")


def next_cashtag(last_post):
    """The tag after the one in the last post; older records without a 'cashtag' field are read from the text."""
    last = last_post.get("cashtag") or next((w for w in reversed(last_post.get("text", "").split()) if w.startswith("$")), None)
    if last not in CASHTAG_ROTATION:
        return CASHTAG_ROTATION[0]
    return CASHTAG_ROTATION[(CASHTAG_ROTATION.index(last) + 1) % len(CASHTAG_ROTATION)]


def load_record():
    """data/xposted.json: {"last": <latest post of any kind>, "daily": ..., "weekly": ..., "monthly": ...}."""
    if not os.path.exists(POSTED):
        return {}
    with open(POSTED) as f:
        rec = json.load(f)
    if "kind" in rec:   # first-day format: one flat record of a daily post
        rec = {"last": rec, rec["kind"]: rec}
    return rec


def prev_trading_day(d):
    x = d - timedelta(days=1)
    while not is_trading_day(x):
        x -= timedelta(days=1)
    return x


POSTLOG = os.path.join(DATA, "postlog.csv")


def scheduled_time(cron, at):
    """When the cron schedule that started this run was due: the latest time on or before `at`
    matching its minute and hour (all our schedules run at one fixed UTC time of day)."""
    try:
        minute, hour = (int(x) for x in cron.split()[:2])
    except (ValueError, AttributeError):
        return None
    due = at.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return due if due <= at else due - timedelta(days=1)


def log_post(entry):
    """One line per live post in data/postlog.csv: what started it (cloudflare, github or manual) and how late."""
    now = datetime.now(timezone.utc)
    due = scheduled_time(os.environ.get("SCHEDULE", ""), now)
    started = os.environ.get("RUN_STARTED")   # when the job began, set by the workflow
    new = not os.path.exists(POSTLOG)
    with open(POSTLOG, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["kind", "for", "trigger", "scheduled_utc", "started_utc", "posted_utc", "delay_min", "cashtag", "post_id"])
        w.writerow([entry["kind"], entry["for"], os.environ.get("TRIGGER", "manual"), due.strftime("%Y-%m-%dT%H:%MZ") if due else "manual",
                    started or "", now.strftime("%Y-%m-%dT%H:%MZ"),
                    round((now - due).total_seconds() / 60) if due else "", entry["cashtag"], entry["id"]])


def build_monthly(hist, ym, rows=()):
    import recap
    doc, p = recap.build(hist, ym)
    y, m = map(int, ym.split("-"))
    first = date(y, m, 1)
    last = date(y + m // 12, m % 12 + 1, 1) - timedelta(days=1)
    # p["extra"] ("All 20 trading days were Storm") stays in the image only: the text keeps to 9 lines
    text = post_text(p["c"], p["reading"], arrow(p["change"]), p["note"], p["when"], None,
                     market=market_lines(rows, first, last))
    alt = (f"Wall Street Weather monthly wrap for {p['when']}: {p['reading']}. {p['note']}. {p['alt']} "
           "Calendar of every trading day and a day-by-day bar chart.")
    return doc, text, alt


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--live", action="store_true", help="really post (default: dry run)")
    ap.add_argument("--force", action="store_true", help="ignore the day and data-date checks")
    ap.add_argument("--kind", choices=["daily", "weekly", "monthly"], default="daily")
    ap.add_argument("--date", help="pretend today is YYYY-MM-DD (New York), for testing")
    ap.add_argument("--hour", type=int, help="pretend the New York hour is this, for testing")
    a = ap.parse_args()
    live = a.live or os.environ.get("X_POST_LIVE", "").lower() == "true"
    kind = a.kind

    latest, hist, rows = load()
    run_day = date.fromisoformat(a.date) if a.date else datetime.now(NY).date()
    ny_hour = a.hour if a.hour is not None else (12 if a.date else datetime.now(NY).hour)
    data_day = date.fromisoformat(latest["date"])
    if hist[-1]["d"] != latest["date"]:
        sys.exit("latest.json and history.json disagree: nothing posted.")
    if len(hist) < 2:
        sys.exit("Not enough history to post.")

    def skip(why):
        print(f"No post: {why}")
        summary([f"**No {kind} X post:** {why}"])
        sys.exit(0)

    # what this post covers, and the checks for it
    # GitHub often starts scheduled runs late: each kind accepts a late run, and the record
    # in data/xposted.json makes sure nothing goes out twice.
    if kind == "daily":
        key = latest["date"]
        if latest.get("stale_inputs") and not a.force:
            skip(f"no fresh close for {', '.join(latest['stale_inputs'])}: not posting a reading built on old numbers")
        # a run so late it is already the next morning in New York still posts the last close
        late_ok = ny_hour < 9 and data_day == prev_trading_day(run_day)
        if not a.force:
            if not is_trading_day(run_day) and not late_ok:
                skip(f"{run_day} is a weekend or a market holiday")
            if data_day != run_day and not late_ok:
                skip(f"data is from {data_day}, not today ({run_day}): the update did not run or the market was closed")
    elif kind == "weekly":
        mon = data_day - timedelta(days=data_day.weekday())
        key = mon.isoformat()
        if not a.force:
            if run_day.weekday() not in (5, 6):
                skip(f"the weekly wrap goes out on Saturdays (Sunday as a backup), {run_day} is a {run_day:%A}")
            if mon != run_day - timedelta(days=run_day.weekday()):
                skip(f"no trading data from the week that just ended (latest data {data_day})")
            last_close = mon + timedelta(days=4)
            while last_close > mon and not is_trading_day(last_close):
                last_close -= timedelta(days=1)
            if run_day.weekday() == 5 and data_day < last_close:
                skip(f"the week's last close ({last_close}) is not in the data yet; Sunday's backup run will post the wrap")
    else:
        if a.force:
            prev = data_day.replace(day=1) - timedelta(days=1) if data_day.month == run_day.month else data_day
        else:
            # first trading day of the month; later days of its first week are backups
            if not is_trading_day(run_day) or run_day.day > 7:
                skip(f"{run_day} is not in the first trading week of {run_day:%B}")
            prev = run_day.replace(day=1) - timedelta(days=1)
            if data_day < prev_trading_day(run_day.replace(day=1)):
                skip(f"latest data ({data_day}) does not include the last close of {prev:%B}")
        key = prev.strftime("%Y-%m")
        if not any(p["d"].startswith(key) for p in hist):
            skip(f"no data for {key}")

    record = load_record()
    if live and record.get(kind, {}).get("for") == key or live and kind == "daily" and record.get("daily", {}).get("date") == key:
        skip(f"already posted the {kind} post for {key}")
    global CASHTAGS
    CASHTAGS = next_cashtag(record.get("last", {}))

    if kind == "weekly":
        doc, text, alt = build_weekly(latest, hist, rows, max(run_day, data_day))
    elif kind == "monthly":
        doc, text, alt = build_monthly(hist, key, rows)
    else:
        doc, text, alt = build_daily(latest, hist, rows)
    png = render(doc, f"post-{kind}")
    with open(os.path.join(OUT, "post.txt"), "w") as f:
        f.write(text + "\n")
    with open(os.path.join(OUT, "alt.txt"), "w") as f:
        f.write(alt + "\n")

    print(f"{kind} post for {key} ({len(text)} chars):\n  {text}\n  image: {os.path.relpath(png, ROOT)}")
    if not live:
        print("Dry run: nothing posted.")
        summary([f"**Dry run, {kind} post for {key}** (download the image from the run's artifacts)", "", "> " + text])
        return

    tweet_id = post_to_x(text, png, alt)
    print(f"Posted: https://x.com/WSWeatherApp/status/{tweet_id}")
    entry = {"for": key, "date": latest["date"], "kind": kind, "id": tweet_id, "cashtag": CASHTAGS,
             "posted_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ"), "text": text}
    record[kind] = entry
    record["last"] = entry
    with open(POSTED, "w") as f:
        json.dump(record, f, indent=2, ensure_ascii=False)
    log_post(entry)
    summary([f"**Posted {kind} to X:** https://x.com/WSWeatherApp/status/{tweet_id}", "", "> " + text])


if __name__ == "__main__":
    main()
