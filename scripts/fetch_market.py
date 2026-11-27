"""Fetch market indicators + held tickers.

Writes
  <out>/data/market.json        small summary: last, prev close, sparklines (1d/1w/1y)
  <out>/data/h/<key>.json       candle history for the chart sheet: d1 = daily (~10y),
                                w1 = weekly (from daily), y1 = yearly (from monthly, full
                                history); rows are [t, open, high, low, close]

Usage: python scripts/fetch_market.py <out_dir>
Env PREV_URL: base URL of the deployed site's data/ folder; used as a fallback
when a symbol fails this run, so one bad fetch never blanks a card or chart.
"""
import csv
import io
import json
import math
import os
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone

import yfinance as yf

OUT = sys.argv[1] if len(sys.argv) > 1 else "site"
PREV = os.environ.get("PREV_URL", "").rstrip("/")

# id, display name, Yahoo symbol candidates, unit, trades ~24h, note
ITEMS = [
    ("ndx", "나스닥 100", ["^NDX"], "idx", False, ""),
    ("spx", "S&P 500", ["^GSPC"], "idx", False, ""),
    ("dji", "다우존스", ["^DJI"], "idx", False, ""),
    ("kospi", "코스피", ["^KS11"], "idx", False, ""),
    ("kosdaq", "코스닥", ["^KQ11"], "idx", False, ""),
    ("vix", "VIX 변동성", ["^VIX"], "idx", False, ""),
    ("gold", "금", ["GC=F"], "usd", True, "COMEX 금 선물 근월물, 달러/온스"),
    ("wti", "WTI 원유", ["CL=F"], "usd", True, "NYMEX WTI 선물 근월물, 달러/배럴"),
    ("btc", "비트코인", ["BTC-USD"], "usd0", True, "달러 기준"),
    ("usdkrw", "원/달러 환율", ["KRW=X"], "krw", True, ""),
    ("dxy", "달러 인덱스", ["DX-Y.NYB"], "idx", True, ""),
    ("us2y", "미국채 2년", ["2YY=F"], "pct", True, "CBOT 2년 금리 선물 기준 수익률"),
    ("us10y", "미국채 10년", ["^TNX"], "pct", False, ""),
]
FRED_FALLBACK = {"us2y": "DGS2", "us10y": "DGS10"}
SPARK_POINTS = 90


def _f(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) else v


def rnd(v):
    return round(v, 2 if abs(v) >= 100 else 4)


def ohlc(df):
    """DataFrame -> [[t, o, h, l, c], ...] (missing o/h/l fall back to close)."""
    out = []
    if df is None or df.empty:
        return out
    cols = {k: (df[k] if k in df else None) for k in ("Open", "High", "Low", "Close")}
    for i, ts in enumerate(df.index):
        c = _f(cols["Close"].iloc[i])
        if c is None:
            continue
        o, h, l = (_f(cols[k].iloc[i]) if cols[k] is not None else None for k in ("Open", "High", "Low"))
        o = c if o is None else o
        h = max(c, o) if h is None else h
        l = min(c, o) if l is None else l
        out.append([int(ts.timestamp()), rnd(o), rnd(h), rnd(l), rnd(c)])
    return out


def hist(sym, **kw):
    for attempt in range(3):
        try:
            return ohlc(yf.Ticker(sym).history(auto_adjust=False, **kw))
        except Exception as e:  # network hiccup or Yahoo throttling
            print(f"  {sym} {kw} attempt {attempt + 1} failed: {e}")
            time.sleep(3 * (attempt + 1))
    return []


def session_start(bars):
    """Index of the first bar of the latest session (a gap > 3h ends a session)."""
    i = len(bars) - 1
    while i > 0 and bars[i][0] - bars[i - 1][0] < 3 * 3600:
        i -= 1
    return i


def spark(bars):
    """Close-only, down-sampled to ~SPARK_POINTS, always keeping the last point."""
    if not bars:
        return []
    step = max(1, math.ceil(len(bars) / SPARK_POINTS))
    pts = [[b[0], b[4]] for b in bars[::step]]
    if pts[-1][0] != bars[-1][0]:
        pts.append([bars[-1][0], bars[-1][4]])
    return pts


def aggregate(bars, keyfn):
    """Merge bars into larger candles; keyfn maps a bar's local date to its group."""
    out, cur, k0 = [], None, None
    for t, o, h, l, c in bars:
        k = keyfn(datetime.fromtimestamp(t + 12 * 3600, timezone.utc).date())  # +12h: exchange-midnight stamps -> right date
        if k != k0:
            if cur:
                out.append(cur)
            cur, k0 = [t, o, h, l, c], k
        else:
            cur[2], cur[3], cur[4] = max(cur[2], h), min(cur[3], l), c
    if cur:
        out.append(cur)
    return out


def candles(d1, mo):
    return {"d1": d1,
            "w1": aggregate(d1, lambda d: d.isocalendar()[:2]),
            "y1": aggregate(mo or d1, lambda d: d.year)}


def build(sym, h24):
    now = datetime.now(timezone.utc)
    m5 = hist(sym, start=(now - timedelta(days=10)).strftime("%Y-%m-%d"), interval="5m")
    d1 = hist(sym, period="10y", interval="1d")
    mo = hist(sym, period="max", interval="1mo")
    if not (m5 or d1):
        return None, None
    lastbar = (m5 or d1)[-1]
    if m5:
        if h24:
            day = [b for b in m5 if b[0] >= m5[-1][0] - 86400]
            prev = day[0][1]
        else:
            i = session_start(m5)
            day = m5[i:]
            older = [b for b in d1 if b[0] < day[0][0] - 20 * 3600]  # skip today's daily bar
            prev = older[-1][4] if older else (m5[i - 1][4] if i > 0 else day[0][1])
    else:
        day, prev = [], (d1[-2][4] if len(d1) > 1 else lastbar[4])
    src_w = m5 or d1
    week = [b for b in src_w if b[0] >= src_w[-1][0] - 7 * 86400] if src_w else []
    year = [b for b in d1 if b[0] >= d1[-1][0] - 365 * 86400] if d1 else []
    summary = {"last": lastbar[4], "ts": lastbar[0], "prev": prev,
               "spark": {"d": spark(day), "w": spark(week), "y": spark(year)}}
    return summary, candles(d1, mo)


def fred(series_id):
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"
    with urllib.request.urlopen(url, timeout=30) as r:
        rows = list(csv.reader(io.StringIO(r.read().decode())))[1:]
    d1 = []
    for d, v in rows:
        try:
            t = int(datetime.strptime(d, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())
            x = float(v)
        except ValueError:
            continue
        d1.append([t, x, x, x, x])
    allbars = d1
    d1 = d1[-2600:]
    year = [b for b in d1 if b[0] >= d1[-1][0] - 365 * 86400]
    summary = {"last": d1[-1][4], "ts": d1[-1][0], "prev": d1[-2][4],
               "spark": {"d": [], "w": spark(d1[-6:]), "y": spark(year)}}
    return summary, {"d1": d1, "w1": aggregate(d1, lambda d: d.isocalendar()[:2]), "y1": aggregate(allbars, lambda d: d.year)}


def get_json(url):
    try:
        with urllib.request.urlopen(url + "?t=" + str(int(time.time())), timeout=20) as r:
            return json.load(r)
    except Exception as e:
        print("  no previous:", url, e)
        return None


def write_hist(key, data):
    os.makedirs(os.path.join(OUT, "data", "h"), exist_ok=True)
    with open(os.path.join(OUT, "data", "h", key + ".json"), "w", encoding="utf-8") as f:
        json.dump(data, f, separators=(",", ":"))


def fallback_hist(key):
    if PREV:
        old = get_json(f"{PREV}/h/{key}.json")
        if old:
            write_hist(key, old)


def kr_code(t):
    return len(t) == 6 and t[0].isdigit()


def load_groups():
    try:
        with open("watchlist.json", encoding="utf-8") as f:
            return json.load(f).get("groups", [])
    except (FileNotFoundError, ValueError):
        return []


def load_watchlist():
    """Tickers to quote: everything held in app/data/portfolio.json plus the watchlist groups."""
    out = []
    try:
        with open("app/data/portfolio.json", encoding="utf-8") as f:
            out += [h.get("tk", "") for h in json.load(f).get("holdings", [])]
    except (FileNotFoundError, ValueError):
        pass
    for g in load_groups():
        out += [t.get("tk", "") for t in g.get("tickers", [])]
    seen, res = set(), []
    for t in (str(x).strip() for x in out):
        if t and not t.startswith(("M-", "CASH")) and t not in seen:
            seen.add(t)
            res.append(t)
    return res


def main():
    prev_all = (get_json(f"{PREV}/market.json") if PREV else None) or {}
    prev_items, prev_quotes = prev_all.get("items", {}), prev_all.get("quotes", {})

    items, ok = {}, 0
    for key, name, syms, unit, h24, note in ITEMS:
        print("fetch", key)
        summary, data, used = None, None, None
        for s in syms:
            summary, data = build(s, h24)
            if summary:
                used = s
                break
        if not summary and key in FRED_FALLBACK:
            try:
                summary, data = fred(FRED_FALLBACK[key])
                used = "FRED " + FRED_FALLBACK[key]
                note = (note + " · " if note else "") + "FRED 일별 종가"
            except Exception as e:
                print("  fred failed:", e)
        if summary:
            ok += 1
            items[key] = {"name": name, "sym": used, "unit": unit, "note": note, "stale": False, **summary}
            write_hist(key, data)
        elif key in prev_items and "spark" in prev_items[key]:
            items[key] = {**prev_items[key], "stale": True}
            fallback_hist(key)
        time.sleep(0.4)

    quotes, tickers = {}, load_watchlist()
    for tk in tickers:
        print("quote", tk)
        hk = "q_" + tk
        summary = None
        for s in ([tk + ".KS", tk + ".KQ"] if kr_code(tk) else [tk]):
            summary, data = build(s, False)
            if summary:
                quotes[tk] = {"sym": s, "cur": "KRW" if kr_code(tk) else "USD", "stale": False, **summary}
                write_hist(hk, data)
                break
        if not summary and tk in prev_quotes and "spark" in prev_quotes[tk]:
            quotes[tk] = {**prev_quotes[tk], "stale": True}
            fallback_hist(hk)
        time.sleep(0.4)

    os.makedirs(os.path.join(OUT, "data"), exist_ok=True)
    payload = {"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "order": [i[0] for i in ITEMS], "items": items, "quotes": quotes, "watch": load_groups()}
    with open(os.path.join(OUT, "data", "market.json"), "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
    print(f"ok {ok}/{len(ITEMS)}")
    print(f"quotes {sum(1 for q in quotes.values() if not q['stale'])}/{len(tickers)}")
    if not items:
        sys.exit(1)


if __name__ == "__main__":
    main()
