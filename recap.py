"""
Wall Street Weather: monthly recap image (1080x1080) from data/history.json.

    python recap.py               recap of the last complete month
    python recap.py 2026-11       recap of a given month

Writes out/recap-YYYY-MM.png and prints a suggested post text. Nothing is posted.
"""

import html
import json
import os
import sys
from datetime import date, timedelta

import xpost
from xpost import COND, cond_of, icon, page, title_block, is_trading_day

MONTHS = "January February March April May June July August September October November December".split()


def load():
    with open(os.path.join(xpost.DATA, "history.json")) as f:
        hist = json.load(f)
    for p in hist:
        p["date"] = date.fromisoformat(p["d"])
    return hist


def month_stats(hist, ym):
    days = [p for p in hist if p["d"].startswith(ym)]
    before = [p for p in hist if p["d"] < ym + "-01"]
    avg = sum(p["s"] for p in days) / len(days)
    counts = {c["name"]: 0 for c in COND}
    for p in days:
        counts[cond_of(p["s"])["name"]] += 1
    ndx = (days[-1]["n"] / before[-1]["n"] - 1) * 100 if before else None
    # every complete month since the start of the data, coldest first
    by = {}
    for p in hist:
        by.setdefault(p["d"][:7], []).append(p["s"])
    months = sorted((sum(v) / len(v), k) for k, v in by.items() if len(v) >= 15 and k <= ym)
    rank = next(i for i, (_, k) in enumerate(months) if k == ym) + 1
    return days, avg, counts, ndx, months, rank


def week_start(y, m):
    """Monday of the month's first weekday (no empty row when the 1st is a weekend)."""
    first = date(y, m, 1)
    return first - timedelta(days=first.weekday()) if first.weekday() < 5 else first + timedelta(days=7 - first.weekday())


def cal_rows(y, m):
    last = date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1)
    return (last - week_start(y, m)).days // 7 + 1


TILE, GAP = 84, 10


def calendar(days, y, m):
    """Mon-Fri grid of the month: a coloured tile per session, dashed for market holidays."""
    by = {p["date"]: p for p in days}
    head = "".join(f'<div style="text-align: center; font-size: 17px; color: #9AA3B2">{d}</div>' for d in ["Mon", "Tue", "Wed", "Thu", "Fri"])
    cells = ""
    start = week_start(y, m)
    for r in range(cal_rows(y, m)):
        for k in range(5):
            x = start + timedelta(days=7 * r + k)
            if x.month != m:
                cells += "<div></div>"
            elif x in by:
                c = cond_of(by[x]["s"])
                ink = "#0B111C" if c["name"] in ("Clear", "Sunshine") else "#FFFFFF"
                cells += (f'<div style="background: {c["hex"]}; border-radius: 12px; display: flex; flex-direction: column; '
                          f'justify-content: space-between; padding: 8px 10px; color: {ink}">'
                          f'<span style="font-size: 15px; opacity: 0.75">{x.day}</span>'
                          f'<span class="sg" style="font-size: 28px; font-weight: 700; text-align: right">{round(by[x]["s"])}°</span></div>')
            elif not is_trading_day(x):
                cells += (f'<div style="border: 2px dashed #263041; border-radius: 12px; display: flex; flex-direction: column; '
                          f'justify-content: space-between; padding: 8px 10px; color: #5A6577">'
                          f'<span style="font-size: 15px">{x.day}</span><span style="font-size: 14px; text-align: right">Closed</span></div>')
            else:
                cells += '<div style="border: 2px solid #1B2433; border-radius: 12px"></div>'
    cols = f"grid-template-columns: repeat(5, {TILE}px); gap: {GAP}px"
    return ('<div style="display: flex; flex-direction: column; gap: 8px; flex: none">'
            f'<div style="display: grid; {cols}; height: 22px">{head}</div>'
            f'<div style="display: grid; {cols}; grid-auto-rows: {TILE}px">{cells}</div></div>')


def day_bars(days, rows):
    """One bar per session, coloured by its weather, on a scale that fits the month (0-25, 0-50 or 0-100)."""
    W, H = 436, rows * TILE + (rows - 1) * GAP
    L, B, T = 44, 26, 8
    hi = max(p["s"] for p in days)
    top = 25 if hi < 24.5 else 50 if hi < 54.5 else 100
    y = lambda v: T + (H - T - B) * (1 - v / top)
    n = len(days)
    step = (W - L) / n
    bw = step * 0.72
    g = ""
    for v in [0] + [b for b in (25, 45, 56, 76, 100) if b <= top]:
        g += (f'<line x1="{L}" x2="{W}" y1="{y(v):.1f}" y2="{y(v):.1f}" stroke="#263041" stroke-width="1.5"{"" if v == 0 else " stroke-dasharray=\"4 5\""}/>'
              f'<text x="{L - 8}" y="{y(v) + 6:.1f}" text-anchor="end" font-size="16" font-family="Inter, sans-serif" fill="#9AA3B2">{v}°</text>')
    b = ""
    for k, p in enumerate(days):
        x = L + k * step + (step - bw) / 2
        v = max(p["s"], top * 0.012)
        b += f'<rect x="{x:.1f}" y="{y(v):.1f}" width="{bw:.1f}" height="{y(0) - y(v):.1f}" rx="3" fill="{cond_of(p["s"])["hex"]}"/>'
    lab = lambda k, a: (f'<text x="{L + k * step + step / 2:.1f}" y="{H - 2}" text-anchor="{a}" font-size="16" font-family="Inter, sans-serif" '
                        f'fill="#9AA3B2">{days[k]["date"].day} {days[k]["date"]:%b}</text>')
    return ('<div style="display: flex; flex-direction: column; gap: 8px; flex: 1">'
            '<span style="font-size: 17px; color: #9AA3B2; letter-spacing: 1px; height: 22px">DAY BY DAY</span>'
            f'<svg viewBox="0 0 {W} {H}" width="{W}" height="{H}" role="img" aria-label="Bar chart of each day\'s reading">'
            f'{g}{b}{lab(0, "start")}{lab(n - 1, "end")}</svg></div>')


BADGE = ('<div style="display: flex; align-items: center; gap: 10px; padding: 12px 22px; border-radius: 999px; '
         'border: 2px solid #E8ECF2; white-space: nowrap">'
         '<svg viewBox="0 0 24 24" width="28" height="28" fill="none" stroke="#E8ECF2" stroke-width="2.2" stroke-linecap="round" '
         'stroke-linejoin="round" aria-hidden="true"><rect x="3.5" y="5" width="17" height="15.5" rx="2.5"/><path d="M3.5 10h17M8 3v4M16 3v4"/></svg>'
         '<span class="sg" style="font-size: 26px; font-weight: 700; letter-spacing: 2px">MONTHLY RECAP</span></div>')


def build(hist, ym):
    y, m = int(ym[:4]), int(ym[5:])
    days, avg, counts, ndx, months, rank = month_stats(hist, ym)
    c = cond_of(avg)
    n = len(days)
    main = counts[c["name"]]
    if main == n:
        share = f"All {n} trading days in {c['name']}"
    else:
        share = " · ".join(f"{counts[x['name']]} {x['name']}" for x in COND if counts[x['name']]) + " days"
    lo = min(days, key=lambda p: p["s"]); hi = max(days, key=lambda p: p["s"])
    place = f"Low {round(lo['s'])}° on {lo['date'].day} {lo['date']:%b} · High {round(hi['s'])}° on {hi['date'].day} {hi['date']:%b}"
    ndx_line = f"Nasdaq-100 {'+' if ndx >= 0 else '−'}{abs(ndx):.1f}%" if ndx is not None else ""
    header = ('<div style="display: flex; justify-content: space-between; align-items: flex-start; gap: 24px">'
              + title_block(f"{MONTHS[m - 1]} {y} in weather") + BADGE + "</div>")
    hero = (f'<div style="display: flex; align-items: center; gap: 32px">{icon(c["name"], 200, True)}'
            '<div style="display: flex; flex-direction: column; gap: 10px">'
            '<div style="display: flex; align-items: center; gap: 22px">'
            f'<span class="sg" style="font-size: 150px; font-weight: 700; line-height: 0.85">{round(avg)}°</span>'
            '<div style="display: flex; flex-direction: column; gap: 6px">'
            f'<span class="sg" style="font-size: 54px; font-weight: 700; line-height: 1; color: {c["hex"]}">{c["name"].upper()}</span>'
            f'<span class="sg" style="font-size: 24px; font-weight: 600; letter-spacing: 3px; color: #C9D0DB">MONTHLY AVERAGE</span></div></div>'
            f'<span style="font-size: 26px; font-weight: 600; color: {c["hex"]}">{html.escape(share)}</span>'
            f'<span style="font-size: 22px; color: #9AA3B2">{html.escape(place)}{" · " + html.escape(ndx_line) if ndx_line else ""}</span>'
            '</div></div>')
    lower = ('<div style="display: flex; gap: 40px; align-items: flex-start; border-top: 1px solid #263041; padding-top: 22px">'
             + calendar(days, y, m) + day_bars(days, cal_rows(y, m)) + '</div>')
    doc = page(header + hero + lower)
    said = f"All {n} trading days were {c['name']}" if main == n else share
    text = (f"{MONTHS[m - 1]} {y} in weather {c['emoji']}\n\n{said}. Average {round(avg)}°.\n\n"
            f"Coldest day: {round(lo['s'])}° on {lo['date']:%a} {lo['date'].day} {lo['date']:%b}. Warmest: {round(hi['s'])}° on {hi['date']:%a} {hi['date'].day} {hi['date']:%b}.")
    return doc, text


if __name__ == "__main__":
    hist = load()
    if len(sys.argv) > 1:
        ym = sys.argv[1]
    else:
        last = hist[-1]["date"].replace(day=1) - timedelta(days=1)
        ym = f"{last.year}-{last.month:02d}"
    doc, text = build(hist, ym)
    png = xpost.render(doc, f"recap-{ym}")
    print(png)
    print(text)
