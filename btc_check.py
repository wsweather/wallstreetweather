"""Bitcoin check for Wall Street Weather.

Does the stock market's mood say anything about Bitcoin?
Run by hand from the Actions tab ("Bitcoin check"). It publishes nothing.
"""
import numpy as np
import pandas as pd

import pulse

ZONES = [(0, 25, 'Storm'), (25, 45, 'Rain'), (45, 56, 'Clear'), (56, 76, 'Sunshine'), (76, 101, 'Heat')]


def fwd(px, h):
    return (px.shift(-h) / px - 1) * 100


def episodes(mask, gap=63):
    out, last = [], None
    for i, (dt, on) in enumerate(mask.items()):
        if on and (last is None or i - last > gap):
            out.append(dt)
            last = i
    return out


def zone_table(x, label):
    print(f"\n   {label}: next 1 and 3 months of Bitcoin by Wall Street Weather condition")
    print(f"   {'condition':10s} {'days':>6s} {'1m avg':>8s} {'1m up':>6s} {'3m avg':>8s} {'3m up':>6s} {'3m median':>10s}")
    for lo, hi, name in ZONES:
        z = x[(x.p >= lo) & (x.p < hi)]
        if len(z) == 0:
            continue
        print(f"   {name:10s} {len(z):6d} {z.f21.mean():7.1f}% {100 * (z.f21 > 0).mean():5.0f}% "
              f"{z.f63.mean():7.1f}% {100 * (z.f63 > 0).mean():5.0f}% {z.f63.median():9.1f}%")
    print(f"   {'all days':10s} {len(x):6d} {x.f21.mean():7.1f}% {100 * (x.f21 > 0).mean():5.0f}% "
          f"{x.f63.mean():7.1f}% {100 * (x.f63 > 0).mean():5.0f}% {x.f63.median():9.1f}%")


def main():
    raw = pulse.load_data()
    btc_all = pulse.fetch_yahoo('BTC-USD')
    print(f"ok   BTC-USD  {len(btc_all)} rows, from {btc_all.index[0].date()} to {btc_all.index[-1].date()}")
    rawin, spx, ndx, _ = pulse.build_inputs(raw)
    _, p = pulse.score_inputs(rawin)

    # Bitcoin trades every day; compare on stock-market days, using Bitcoin's price on those days
    btc = btc_all.reindex(p.index).ffill(limit=3)
    x = pd.DataFrame({'p': p, 'btc': btc, 'ndx': ndx}).dropna()
    for h in (21, 63):
        x[f'f{h}'] = fwd(x.btc, h)
        x[f'n{h}'] = fwd(x.ndx, h)
    x = x.dropna(subset=['f21'])
    print(f"\n   {len(x)} stock-market days with both readings, {x.index[0].date()} to {x.index[-1].date()}")

    print("\n== 1. Bitcoin after each condition ==")
    zone_table(x.dropna(subset=['f63']), 'all years')
    zone_table(x.loc[:'2019'].dropna(subset=['f63']), '2014-2019')
    zone_table(x.loc['2020':].dropna(subset=['f63']), '2020-now')

    print("\n== 2. Separate episodes (first day, at least 3 months apart) ==")
    y = x.dropna(subset=['f63'])
    for name, mask in [('under 10 deg (deep storm)', y.p < 10), ('under 25 deg (storm)', y.p < 25), ('over 75 deg (heat)', y.p > 75)]:
        ep = episodes(mask)
        e = y.loc[ep]
        print(f"   {name:26s} {len(ep):3d} episodes | Bitcoin next 3m avg {e.f63.mean():6.1f}% median {e.f63.median():6.1f}% up {100 * (e.f63 > 0).mean():3.0f}% "
              f"| Nasdaq-100 next 3m {e.n63.mean():5.1f}%")
        for dt in ep[-6:]:
            print(f"      {dt.date()}  reading {y.p.loc[dt]:3.0f}  Bitcoin next 3m {y.f63.loc[dt]:7.1f}%")

    print("\n== 3. Rank correlation of reading with next 3 months (negative = fear is followed by gains) ==")
    for lab, z in [('all years', y), ('2014-2019', y.loc[:'2019']), ('2020-now', y.loc['2020':])]:
        print(f"   {lab:10s} Bitcoin {z.p.rank().corr(z.f63.rank()):+.3f} | Nasdaq-100 {z.p.rank().corr(z.n63.rank()):+.3f}")

    print("\n== 4. Do they move together day to day? ==")
    print("   correlation of the daily change in the reading with Bitcoin's daily return, by year")
    d = pd.DataFrame({'dp': x.p.diff(), 'rb': x.btc.pct_change(), 'rn': x.ndx.pct_change()}).dropna()
    for yr, g in d.groupby(d.index.year):
        print(f"   {yr}  Bitcoin {g.dp.corr(g.rb):+.2f} | Bitcoin vs Nasdaq-100 returns {g.rb.corr(g.rn):+.2f}")

    print("\n== 5. Major Bitcoin bottoms: what was the weather? ==")
    b = btc_all
    roll = b.rolling(241, center=True, min_periods=120).min()
    for dt in b[b == roll].index:
        hi = b.loc[:dt].iloc[-365:].max()
        dd = (b.loc[dt] / hi - 1) * 100
        if dd > -40:
            continue
        w = p.loc[dt - pd.Timedelta(days=14):dt + pd.Timedelta(days=14)].dropna()
        on = p.reindex([dt], method='ffill').iloc[0]
        print(f"   {dt.date()}  Bitcoin {dd:4.0f}% from its 1-year high | reading that day {on:3.0f} | lowest within 2 weeks {w.min() if len(w) else float('nan'):3.0f}")

    print(f"\n   latest: reading {x.p.iloc[-1]:.0f}, Bitcoin {x.btc.iloc[-1]:,.0f} on {x.index[-1].date()}")


if __name__ == '__main__':
    main()
