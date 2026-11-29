"""Method check for Wall Street Weather.

Compares the current credit input (HYG vs IEF) with a duration-matched version
(HYG vs IEI) and prints how each version of the full index behaves.
Run by hand from the Actions tab ("Method check"). It publishes nothing.
"""
import numpy as np
import pandas as pd

import pulse

BOTTOMS = ['2004-08-12', '2006-07-21', '2008-03-10', '2008-11-20', '2009-03-09', '2010-07-02', '2011-08-19',
           '2016-02-09', '2018-12-24', '2020-03-20', '2022-06-16', '2022-12-28', '2025-04-08', '2026-11-20']


def credit_from(hyg, treas):
    rel = hyg / treas
    return -(rel / rel.rolling(50).mean() - 1)


def stats(p, ndx, start=None, end=None):
    f63 = (ndx.shift(-63) / ndx - 1) * 100
    x = pd.DataFrame({'p': p, 'f63': f63}).dropna().loc[start:end]
    u10 = x[x.p < 10]
    ep, last = [], None
    for dt in u10.index:
        i = x.index.get_loc(dt)
        if last is None or i - last > 63:
            ep.append(dt)
            last = i
    epr = x.f63.reindex(ep)
    return (f"rho {x.p.corr(x.f63, method='spearman'):+.3f} | <10: {len(u10)} days, next 3m {u10.f63.mean():.1f}% "
            f"up {100 * (u10.f63 > 0).mean():.0f}% | {len(ep)} separate episodes: {epr.mean():.1f}% up {100 * (epr > 0).mean():.0f}% "
            f"| all days {x.f63.mean():.1f}% up {100 * (x.f63 > 0).mean():.0f}%")


def bottoms_hit(p):
    n = 0
    for b in BOTTOMS:
        b = pd.Timestamp(b)
        w = p.loc[b - pd.Timedelta(days=14):b + pd.Timedelta(days=14)]
        n += int(len(w) and w.min() < 25)
    return n


def main():
    raw = pulse.load_data()
    raw['iei'] = pulse.fetch_yahoo('IEI')
    print(f"ok   IEI      {len(raw['iei'])} rows, last {raw['iei'].index[-1].date()}")
    rawin, spx, ndx, _ = pulse.build_inputs(raw)
    days = rawin.index
    get = lambda k: raw[k].reindex(days).ffill(limit=5)
    hyg, ief, iei = get('hyg'), get('ief'), get('iei')

    variants = {'v0.2 HYG vs IEF': credit_from(hyg, ief), 'v0.3 HYG vs IEI': credit_from(hyg, iei)}

    print("\n== 1. How much of the credit input is really interest rates? ==")
    print("   correlation of the input's 20-day change with the 20-day return of 7-10y Treasuries (closer to 0 is cleaner)")
    rates = ief.pct_change(20)
    for name, c in variants.items():
        print(f"   {name}: {c.diff(20).corr(rates):+.2f}")

    print("\n== 2. Full index with each credit input ==")
    results = {}
    for name, c in variants.items():
        r = rawin.copy()
        r['credit'] = c
        _, p = pulse.score_inputs(r)
        results[name] = p
        print(f"\n   {name}")
        print(f"   all years  {stats(p, ndx)}")
        print(f"   2004-2014  {stats(p, ndx, '2004', '2014')}")
        print(f"   2015-now   {stats(p, ndx, '2015', None)}")
        print(f"   major bottoms with a reading under 25 within 2 weeks: {bottoms_hit(p)}/{len(BOTTOMS)}")
        print(f"   last 10 readings: {[int(round(v)) for v in p.dropna().tail(10)]}")
    a, b = results.values()
    both = pd.concat([a, b], axis=1).dropna()
    print(f"\n   the two versions agree closely: correlation {both.corr().iloc[0, 1]:.3f}, "
          f"average gap {(both.iloc[:, 0] - both.iloc[:, 1]).abs().mean():.1f} deg, largest gap {(both.iloc[:, 0] - both.iloc[:, 1]).abs().max():.0f} deg")


if __name__ == '__main__':
    main()
