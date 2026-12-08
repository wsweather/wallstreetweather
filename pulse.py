"""
Wall Street Weather: the US stock market mood as a 0-100 degree reading (method v0.3 "Cirrus")

Fetches free public market data, scores seven inputs 0-100 against their own
recent history, combines them into one Wall Street Weather reading and writes the files the
website reads:

    data/latest.json   today's reading, inputs and history stats
    data/history.json  daily readings (for the charts)
    data/history.csv   full daily table with every input (for your own analysis)

Run locally:   pip install -r requirements.txt   then   python pulse.py
On GitHub:     the workflow in .github/workflows/pulse.yml runs it every weekday.
"""

import io
import json
import math
import os
import sys
from datetime import datetime, timezone

import numpy as np
import pandas as pd

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
START = "1990-01-01"
WINDOW = 756        # about 3 years of trading days: each input is scored against this
MIN_PERIODS = 252   # need at least 1 year of history before scoring an input
FWD = 63            # about 3 months of trading days, for "what happened next" stats

YAHOO = {
    "spx": "^GSPC",   # S&P 500
    "ndx": "^NDX",    # Nasdaq-100
    "vix": "^VIX",    # 30-day volatility
    "vix3m": "^VIX3M",  # 3-month volatility
    "spy": "SPY",     # S&P 500 ETF (cap weight)
    "rsp": "RSP",     # S&P 500 equal-weight ETF
    "ief": "IEF",     # 7-10 year Treasury ETF
    "hyg": "HYG",     # high-yield (junk) bond ETF, for the credit input
    "iei": "IEI",     # 3-7 year Treasury ETF: similar duration to HYG, so credit is not a rates bet
}
# FRED does not answer requests from GitHub's servers, so it is switched off.
# To use the FRED high-yield spread instead of HYG vs IEI, uncomment the line below.
FRED = {
    # "hy_oas": "BAMLH0A0HYM2",  # high-yield bond spread over Treasuries
}

# key, display name, short explanation, True if a HIGH raw value means FEAR, weight in the score
# Weights from the v0.2 backtest (2003-2026): the VIX term structure and Nasdaq-100 momentum
# predicted forward returns best. Breadth (equal weight vs mega caps) read "greed" during
# mega-cap selloffs, so it is shown on the site but left out of the score (weight 0).
INPUTS = [
    ("mom_spx", "S&P 500 momentum", "S&P 500 vs its 125-day average", False, 1.0),
    ("mom_ndx", "Nasdaq-100 momentum", "Nasdaq-100 vs its 125-day average", False, 1.5),
    ("vix", "Volatility (VIX)", "VIX vs its 50-day average", True, 1.0),
    ("term", "VIX term structure", "30-day vs 3-month volatility; inverted = panic", True, 2.0),
    ("credit", "Junk bonds vs Treasuries", "Are investors still buying risky bonds?", True, 1.0),
    ("safe_haven", "Stocks vs bonds", "20-day stock return minus Treasury return", False, 1.0),
    ("breadth", "Equal weight vs mega caps", "Equal-weight vs cap-weight S&P 500. Saved for research, not in the score", False, 0.0),
]


def rating(score):
    if score is None or (isinstance(score, float) and np.isnan(score)):
        return None
    if score < 25:
        return "Extreme fear"
    if score < 45:
        return "Fear"
    if score <= 55:
        return "Neutral"
    if score <= 75:
        return "Greed"
    return "Extreme greed"


def fetch_yahoo(ticker, attempts=3):
    import time
    import yfinance as yf
    for i in range(attempts):
        try:
            hist = yf.Ticker(ticker).history(start=START, auto_adjust=True)
            if hist.empty:
                raise ValueError(f"empty data for {ticker}")
            break
        except Exception as e:
            print(f"     Yahoo {ticker} attempt {i + 1}/{attempts} failed: {e}")
            if i == attempts - 1:
                raise
            time.sleep(10)
    s = hist["Close"].dropna()
    idx = pd.DatetimeIndex(s.index)
    if idx.tz is not None:
        idx = idx.tz_localize(None)
    s.index = idx.normalize()
    return s[~s.index.duplicated(keep="last")]


def fetch_fred(series_id, attempts=3):
    import time
    import requests
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"
    last_error = None
    for i in range(attempts):
        try:
            r = requests.get(url, headers={"User-Agent": "Mozilla/5.0 (Wall Street Weather)"}, timeout=(10, 90))
            r.raise_for_status()
            break
        except Exception as e:
            last_error = e
            print(f"     FRED attempt {i + 1}/{attempts} failed: {e}")
            time.sleep(10)
    else:
        raise last_error
    df = pd.read_csv(io.StringIO(r.text))
    date_col = df.columns[0]
    s = pd.to_numeric(df[df.columns[-1]], errors="coerce")
    s.index = pd.to_datetime(df[date_col])
    return s.dropna()


def load_data():
    raw = {}
    for key, ticker in YAHOO.items():
        try:
            raw[key] = fetch_yahoo(ticker)
            print(f"ok   {ticker:8s} {len(raw[key])} rows, last {raw[key].index[-1].date()}")
        except Exception as e:  # keep going: missing inputs are skipped
            print(f"FAIL {ticker}: {e}")
    for key, sid in FRED.items():
        try:
            raw[key] = fetch_fred(sid)
            print(f"ok   {sid:8s} {len(raw[key])} rows, last {raw[key].index[-1].date()}")
        except Exception as e:
            print(f"FAIL {sid}: {e}")
    if "spx" not in raw or "ndx" not in raw:
        sys.exit("S&P 500 or Nasdaq-100 prices missing: nothing published.")
    return raw


def build_inputs(raw):
    days = raw["spx"].index
    get = lambda k: raw[k].reindex(days).ffill(limit=5) if k in raw else pd.Series(np.nan, index=days)
    spx, ndx = get("spx"), get("ndx")
    vix, vix3m = get("vix"), get("vix3m")
    spy, rsp, ief = get("spy"), get("rsp"), get("ief")
    hy = get("hy_oas")
    hyg, iei = get("hyg"), get("iei")

    rawin = pd.DataFrame(index=days)
    rawin["mom_spx"] = spx / spx.rolling(125).mean() - 1
    rawin["mom_ndx"] = ndx / ndx.rolling(125).mean() - 1
    rawin["vix"] = vix / vix.rolling(50).mean() - 1
    rawin["term"] = vix / vix3m
    if "hy_oas" in raw and hy.notna().sum() > MIN_PERIODS:
        rawin["credit"] = hy                      # FRED spread: wide = fear
        credit_source = "FRED high-yield spread"
    else:
        # v0.3: junk bonds vs 3-7y Treasuries (matched duration, so rate moves cancel out).
        # v0.2 used IEF (7-10y), which mixed in interest-rate moves the safe-haven input already covers.
        rel = hyg / iei
        rawin["credit"] = -(rel / rel.rolling(50).mean() - 1)   # junk lagging = fear
        credit_source = "HYG vs IEI"
    print(f"     credit input: {credit_source}")
    rawin["safe_haven"] = spy.pct_change(20) - ief.pct_change(20)
    ratio = rsp / spy
    rawin["breadth"] = ratio / ratio.rolling(50).mean() - 1
    return rawin, spx, ndx, credit_source


def score_inputs(rawin):
    scores = pd.DataFrame(index=rawin.index)
    for key, _, _, high_is_fear, _ in INPUTS:
        pct = rawin[key].rolling(WINDOW, min_periods=MIN_PERIODS).rank(pct=True) * 100
        scores[key] = 100 - pct if high_is_fear else pct
    weights = pd.Series({key: w for key, _, _, _, w in INPUTS})
    used = [k for k in weights.index if weights[k] > 0]
    x, w = scores[used], weights[used]
    pulse = (x * w).sum(axis=1, min_count=1) / (x.notna() * w).sum(axis=1)
    pulse = pulse.where(x.notna().sum(axis=1) >= 4)
    return scores, pulse


def turn_signal(pulse):
    recent = pulse.dropna().iloc[-10:]
    if len(recent) < 3:
        return ""
    now, prev = recent.iloc[-1], recent.iloc[-2]
    lo, hi = recent.min(), recent.max()
    if lo < 25 and now >= lo + 10 and now > prev:
        return "Turning up from extreme fear"
    if hi > 75 and now <= hi - 10 and now < prev:
        return "Turning down from extreme greed"
    return ""


def episodes_after(pulse, ndx, threshold, gap=20):
    """First day the reading drops below threshold (after `gap` sessions above it),
    and the Nasdaq-100 return over the next FWD sessions."""
    p = pulse.dropna()
    below = p < threshold
    rets, dates, last_hit = [], [], None
    pos = {d: i for i, d in enumerate(ndx.index)}
    for i, (d, b) in enumerate(below.items()):
        if not b:
            continue
        if last_hit is not None and i - last_hit <= gap:
            last_hit = i
            continue
        last_hit = i
        j = pos.get(d)
        if j is None or j + FWD >= len(ndx):
            continue
        rets.append(ndx.iloc[j + FWD] / ndx.iloc[j] - 1)
        dates.append(d.strftime("%Y-%m-%d"))
    if not rets:
        return {"threshold": threshold, "cases": 0}
    rets = np.array(rets)
    return {
        "threshold": threshold,
        "cases": int(len(rets)),
        "up": int((rets > 0).sum()),
        "avg_return": round(float(rets.mean()) * 100, 1),
        "median_return": round(float(np.median(rets)) * 100, 1),
        "dates": dates,
    }


def month_seasonality(series, month, today):
    m = series.resample("ME").last().pct_change().dropna()
    m = m[m.index < today.to_period("M").start_time]   # completed months only
    m = m[m.index.month == month]
    if m.empty:
        return None
    return {
        "years": int(len(m)),
        "up": int((m > 0).sum()),
        "pct_up": round(float((m > 0).mean()) * 100),
        "avg_return": round(float(m.mean()) * 100, 1),
        "since": int(m.index[0].year),
    }


def year_ago(pulse, ndx, today):
    target = today - pd.DateOffset(years=1)
    p = pulse.dropna()
    p = p[p.index <= target]
    if p.empty:
        return None
    d = p.index[-1]
    out = {"date": d.strftime("%Y-%m-%d"), "score": math.floor(round(float(p.iloc[-1]), 1) + 0.5)}
    j = ndx.index.get_indexer([d])[0]
    if j >= 0 and j + FWD < len(ndx):
        out["ndx_3m_return"] = round(float(ndx.iloc[j + FWD] / ndx.iloc[j] - 1) * 100, 1)
    return out


# Inputs that count in the reading (RSP is only used by the research-only breadth signal)
# The Yahoo inputs every reading needs. HYG and IEI only count when the FRED credit spread is off.
SCORED_TICKERS = ["spx", "ndx", "vix", "vix3m", "spy", "ief"] + ([] if "hy_oas" in FRED else ["hyg", "iei"])
RETRY_WAIT = 15 * 60   # seconds between downloads when a close is missing
RETRIES = 3


def expected_close():
    """The close the data should include now: today's after 16:20 New York time on a trading day,
    otherwise the previous trading day (NYSE calendar from xpost.py)."""
    from zoneinfo import ZoneInfo
    from datetime import timedelta
    from xpost import is_trading_day
    now = datetime.now(ZoneInfo("America/New_York"))
    d = now.date()
    if is_trading_day(d) and (now.hour, now.minute) >= (16, 20):
        return d
    d -= timedelta(days=1)
    while not is_trading_day(d):
        d -= timedelta(days=1)
    return d


def missing_closes(raw, want):
    return [YAHOO[k] for k in SCORED_TICKERS if k not in raw or raw[k].index[-1].date() < want]


def load_fresh():
    """Download, and if any scored input lacks the expected close, wait and try again."""
    import time
    want = expected_close()
    cut = lambda r: {k: v[v.index <= pd.Timestamp(want)] for k, v in r.items()}   # no unfinished intraday bar
    raw = cut(load_data())
    for attempt in range(1, RETRIES + 1):
        stale = missing_closes(raw, want)
        if not stale:
            print(f"     all inputs have the {want} close")
            return raw, []
        if os.environ.get("PULSE_NO_WAIT"):
            break
        print(f"     missing the {want} close for {', '.join(stale)}: waiting {RETRY_WAIT // 60} min (try {attempt}/{RETRIES})")
        time.sleep(RETRY_WAIT)
        raw = cut(load_data())
    stale = missing_closes(raw, want)
    if stale:
        print(f"WARNING: still no {want} close for {', '.join(stale)}; the site updates, but no X post tonight")
    return raw, stale


# Published readings never change. Once a day's close has been published with complete data,
# its reading is saved here and every later run uses the saved value, so the X posts, the site,
# the almanac and the weekly and monthly averages always agree. (Yahoo's closing values can still
# settle after the 16:45 post, and dividend adjustments move old prices a little.)
# A new method version is the one exception: it recalculates everything once, then locks again.
METHOD = "0.3"
LOCKED = os.path.join(DATA_DIR, "locked.json")


def load_locked():
    try:
        with open(LOCKED) as f:
            lk = json.load(f)
        if lk.get("method") == METHOD:
            return lk["s"]
        print(f"Method changed ({lk.get('method')} -> {METHOD}): every reading is recalculated and locked again.")
    except (OSError, ValueError, KeyError):
        print("No locked readings yet.")
    return {}


def main():
    raw, stale = load_fresh()
    # A missing input would recalculate the whole history back to 2003 without it.
    # Keep yesterday's data instead and fail the run, so the problem shows up.
    gone = [YAHOO[k] for k in SCORED_TICKERS if k not in raw] + [s for k, s in FRED.items() if k not in raw]
    if gone:
        sys.exit(f"No data at all for {', '.join(gone)}: nothing published, the existing data is kept.")
    rawin, spx, ndx, credit_source = build_inputs(raw)
    scores, pulse = score_inputs(rawin)
    pulse = pulse.round(1)
    locked = load_locked()
    for d, v in locked.items():
        ts = pd.Timestamp(d)
        if ts in pulse.index:
            pulse.loc[ts] = v

    valid = pulse.dropna()
    if valid.empty:
        sys.exit("No reading could be calculated: nothing published.")
    today = valid.index[-1]
    score = float(valid.iloc[-1])
    if not (0 <= score <= 100):
        sys.exit(f"Score {score} out of range: nothing published.")

    def deg(v):
        """Whole degrees exactly as the site shows them: from the 1-decimal value in history.json,
        with .5 rounded up like JavaScript's Math.round (Python's round() would send 24.5 to 24)."""
        return math.floor(round(float(v), 1) + 0.5)

    def back(n):
        return deg(valid.iloc[-1 - n]) if len(valid) > n else None

    inputs_out = []
    for key, name, desc, _, weight in INPUTS:
        v = scores.loc[today, key]
        inputs_out.append({
            "key": key, "name": name, "description": desc, "weight": weight,
            "score": None if pd.isna(v) else deg(v),
            "rating": None if pd.isna(v) else rating(deg(v)),
        })

    latest = {
        "version": METHOD,
        "updated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ"),
        "date": today.strftime("%Y-%m-%d"),
        "score": deg(score),
        "rating": rating(deg(score)),   # same rounding as the shown score
        "previous_close": back(1),
        "week_ago": back(5),
        "month_ago": back(21),
        "low_30d": deg(valid.iloc[-30:].min()),   # lowest of the last 30 sessions
        "high_30d": deg(valid.iloc[-30:].max()),
        "turn": turn_signal(pulse),
        "credit_source": credit_source,
        "stale_inputs": stale,   # tickers without the expected close: xpost.py skips the post
        "inputs": inputs_out,
        "markets": {
            "spx": round(float(spx.loc[today]), 2),
            "ndx": round(float(ndx.loc[today]), 2),
        },
        "history": {
            "year_ago": year_ago(pulse, ndx, today),
            "after_under_10": episodes_after(pulse, ndx, 10),
            "after_under_25": episodes_after(pulse, ndx, 25),
            "month": {
                "name": today.strftime("%B"),
                "spx": month_seasonality(raw["spx"], today.month, today),
                "ndx": month_seasonality(raw["ndx"], today.month, today),
            },
            "next_month": {
                "name": (today + pd.DateOffset(months=1)).strftime("%B"),
                "spx": month_seasonality(raw["spx"], (today + pd.DateOffset(months=1)).month, today),
                "ndx": month_seasonality(raw["ndx"], (today + pd.DateOffset(months=1)).month, today),
            },
        },
    }

    os.makedirs(DATA_DIR, exist_ok=True)
    # When today's close was already published with complete data (the backup run, holidays),
    # keep latest.json exactly as published: the same reading, input scores and update time.
    try:
        with open(os.path.join(DATA_DIR, "latest.json")) as f:
            old = json.load(f)
        if old["date"] == latest["date"] and not old.get("stale_inputs") and old.get("version") == METHOD:
            latest = old
        elif {k: v for k, v in old.items() if k != "updated_utc"} == {k: v for k, v in latest.items() if k != "updated_utc"}:
            latest["updated_utc"] = old["updated_utc"]
    except (OSError, ValueError, KeyError):
        pass
    with open(os.path.join(DATA_DIR, "latest.json"), "w") as f:
        json.dump(latest, f, indent=2)
    # Lock every finished day up to this close, unless an input is missing its close.
    if not stale:
        added = {d.strftime("%Y-%m-%d"): round(float(v), 1) for d, v in valid.items()
                 if d.strftime("%Y-%m-%d") not in locked}
        if added:
            locked.update(added)
            with open(LOCKED, "w") as f:
                json.dump({"method": METHOD, "s": dict(sorted(locked.items()))}, f, separators=(",", ":"))
            print(f"Locked {len(added)} new reading(s), last {max(added)}.")
    hist = [{"d": d.strftime("%Y-%m-%d"), "s": round(float(v), 1), "n": round(float(ndx.loc[d]), 2)}
            for d, v in valid.items()]
    with open(os.path.join(DATA_DIR, "history.json"), "w") as f:
        json.dump(hist, f, separators=(",", ":"))
    table = scores.round(1).copy()
    table.insert(0, "pulse", pulse.round(1))
    table["spx"] = spx.round(2)
    table["ndx"] = ndx.round(2)
    table["vix_close"] = raw["vix"].reindex(table.index).round(2)   # VIX level, for the market lines in the X posts
    table["ief_close"] = raw["ief"].reindex(table.index).round(2)   # 7-10y Treasury ETF, the "Bonds" arrow in the daily image
    table.dropna(subset=["pulse"]).to_csv(os.path.join(DATA_DIR, "history.csv"), index_label="date")

    print(f"\nWall Street Weather {latest['date']}: {latest['score']} ({latest['rating']}) {latest['turn']}")


if __name__ == "__main__":
    main()
