"""Fetch market indicators and write <out>/data/market.json.

Usage: python scripts/fetch_market.py <out_dir>
Env PREV_URL: URL of the currently deployed market.json, used as a fallback
when a symbol fails this run (so one bad fetch never blanks a card).
"""
import csv
import io
import json
import math
import os
import sys
import time
import urllib.request
from datetime import datetime, timezone

import yfinance as yf

OUT = sys.argv[1] if len(sys.argv) > 1 else "site"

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


def _f(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) else v


def clean(df, hl=False):
    """[[ts, close]] or, with hl, [[ts, close, high, low, open]] (daily candles + indicators)."""
    out = []
    if df is None or df.empty:
        return out
    highs = df["High"] if hl and "High" in df else None
    lows = df["Low"] if hl and "Low" in df else None
    opens = df["Open"] if hl and "Open" in df else None
    for i, (ts, c) in enumerate(zip(df.index, df["Close"])):
        v = _f(c)
        if v is None:
            continue
        nd = 2 if abs(v) >= 100 else 4  # keep the file small: cents are enough above 100
        row = [int(ts.timestamp()), round(v, nd)]
        if hl:
            h = _f(highs.iloc[i]) if highs is not None else None
            l = _f(lows.iloc[i]) if lows is not None else None
            o = _f(opens.iloc[i]) if opens is not None else None
            row += [round(h if h is not None else v, nd), round(l if l is not None else v, nd), round(o if o is not None else v, nd)]
        out.append(row)
    return out


def hist(sym, period, interval, hl=False):
    for attempt in range(3):
        try:
            return clean(yf.Ticker(sym).history(period=period, interval=interval, auto_adjust=False), hl)
        except Exception as e:  # network hiccup or Yahoo throttling
            print(f"  {sym} {period}/{interval} attempt {attempt + 1} failed: {e}")
            time.sleep(3 * (attempt + 1))
    return []


def session_start(pts):
    """Index of the first bar of the latest session (gap > 3h ends a session)."""
    i = len(pts) - 1
    while i > 0 and pts[i][0] - pts[i - 1][0] < 3 * 3600:
        i -= 1
    return i


def build(sym, h24):
    intraday = hist(sym, "5d", "5m")
    week = hist(sym, "5d", "30m")
    year = hist(sym, "2y", "1d", hl=True)  # 2y so 200-day MA / Ichimoku are complete over the 1y view
    if not intraday and not year:
        return None
    last = (intraday or year)[-1]
    if intraday:
        if h24:
            cut = intraday[-1][0] - 86400
            day = [p for p in intraday if p[0] >= cut]
            prev = day[0][1]
        else:
            i = session_start(intraday)
            day = intraday[i:]
            start = day[0][0]
            older = [p for p in year if p[0] < start - 20 * 3600]  # skip today's daily bar (stamped ~9-14h before the open)
            prev = older[-1][1] if older else (intraday[i - 1][1] if i > 0 else day[0][1])
    else:
        day, prev = [], (year[-2][1] if len(year) > 1 else last[1])
    return {"last": last[1], "ts": last[0], "prev": prev,
            "ranges": {"d": day, "w": week or year[-6:], "y": year}}


def fred(series_id):
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"
    with urllib.request.urlopen(url, timeout=30) as r:
        rows = list(csv.reader(io.StringIO(r.read().decode())))[1:]
    pts = []
    for d, v in rows:
        try:
            pts.append([int(datetime.strptime(d, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()), float(v)])
        except ValueError:
            continue
    year = pts[-260:]
    return {"last": year[-1][1], "ts": year[-1][0], "prev": year[-2][1],
            "ranges": {"d": [], "w": year[-6:], "y": year}}


def load_prev():
    url = os.environ.get("PREV_URL")
    if not url:
        return {}
    try:
        with urllib.request.urlopen(url + "?t=" + str(int(time.time())), timeout=20) as r:
            return json.load(r)
    except Exception as e:
        print("no previous data:", e)
        return {}


def kr_code(t):
    return len(t) == 6 and t[0].isdigit()


def load_watchlist():
    """Tickers to quote: everything held in app/data/portfolio.json plus extras in watchlist.json."""
    out = []
    try:
        with open("app/data/portfolio.json", encoding="utf-8") as f:
            pf = json.load(f)
        out += [h.get("tk", "") for h in pf.get("holdings", [])]
    except (FileNotFoundError, ValueError):
        pass
    try:
        with open("watchlist.json", encoding="utf-8") as f:
            out += json.load(f).get("tickers", [])
    except (FileNotFoundError, ValueError):
        pass
    seen, res = set(), []
    for t in (str(x).strip() for x in out):
        if t and not t.startswith("M-") and not t.startswith("CASH") and t not in seen:
            seen.add(t)
            res.append(t)
    return res


def fetch_quotes(prev_quotes):
    quotes = {}
    for tk in load_watchlist():
        print("quote", tk)
        cands = [tk + ".KS", tk + ".KQ"] if kr_code(tk) else [tk]
        data = None
        for s in cands:
            data = build(s, False)
            if data:
                quotes[tk] = {"sym": s, "cur": "KRW" if kr_code(tk) else "USD", "stale": False, **data}
                break
        if not data and tk in prev_quotes:
            quotes[tk] = {**prev_quotes[tk], "stale": True}
        time.sleep(0.4)
    return quotes


def main():
    prev_all = load_prev()
    prev_items = prev_all.get("items", {})
    items, ok = {}, 0
    for key, name, syms, unit, h24, note in ITEMS:
        print("fetch", key)
        data, used = None, None
        for s in syms:
            data = build(s, h24)
            if data:
                used = s
                break
        if not data and key in FRED_FALLBACK:
            try:
                data, used = fred(FRED_FALLBACK[key]), "FRED " + FRED_FALLBACK[key]
                note = (note + " · " if note else "") + "FRED 일별 종가"
            except Exception as e:
                print("  fred failed:", e)
        if data:
            ok += 1
            items[key] = {"name": name, "sym": used, "unit": unit, "note": note, "stale": False, **data}
        elif key in prev_items:
            items[key] = {**prev_items[key], "stale": True}
        time.sleep(0.5)
    quotes = fetch_quotes(prev_all.get("quotes", {}))
    print(f"quotes {sum(1 for q in quotes.values() if not q['stale'])}/{len(load_watchlist())}")
    os.makedirs(os.path.join(OUT, "data"), exist_ok=True)
    payload = {"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "order": [i[0] for i in ITEMS], "items": items, "quotes": quotes}
    with open(os.path.join(OUT, "data", "market.json"), "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
    print(f"ok {ok}/{len(ITEMS)}")
    if ok == 0 and not items:
        sys.exit(1)


if __name__ == "__main__":
    main()
