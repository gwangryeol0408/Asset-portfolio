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
    """DataFrame -> [[t, o, h, l, c, v], ...] (missing o/h/l fall back to close, v to 0)."""
    out = []
    if df is None or df.empty:
        return out
    cols = {k: (df[k] if k in df else None) for k in ("Open", "High", "Low", "Close", "Volume")}
    for i, ts in enumerate(df.index):
        c = _f(cols["Close"].iloc[i])
        if c is None:
            continue
        o, h, l = (_f(cols[k].iloc[i]) if cols[k] is not None else None for k in ("Open", "High", "Low"))
        o = c if o is None else o
        h = max(c, o) if h is None else h
        l = min(c, o) if l is None else l
        v = _f(cols["Volume"].iloc[i]) if cols["Volume"] is not None else None
        out.append([int(ts.timestamp()), rnd(o), rnd(h), rnd(l), rnd(c), int(v or 0)])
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
    for b in bars:
        t, o, h, l, c = b[:5]
        v = b[5] if len(b) > 5 else 0
        k = keyfn(datetime.fromtimestamp(t + 12 * 3600, timezone.utc).date())  # +12h: exchange-midnight stamps -> right date
        if k != k0:
            if cur:
                out.append(cur)
            cur, k0 = [t, o, h, l, c, v], k
        else:
            cur[2], cur[3], cur[4], cur[5] = max(cur[2], h), min(cur[3], l), c, cur[5] + v
    if cur:
        out.append(cur)
    return out


def candles(d1, mo):
    return {"d1": d1,
            "w1": aggregate(d1, lambda d: d.isocalendar()[:2]),
            "m1": aggregate(mo or d1, lambda d: (d.year, d.month)),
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
    month = [b for b in d1 if b[0] >= d1[-1][0] - 31 * 86400] if d1 else []
    summary = {"last": lastbar[4], "ts": lastbar[0], "prev": prev,
               "spark": {"d": spark(day), "w": spark(week), "m": spark(month), "y": spark(year)}}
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
        d1.append([t, x, x, x, x, 0])
    allbars = d1
    d1 = d1[-2600:]
    year = [b for b in d1 if b[0] >= d1[-1][0] - 365 * 86400]
    summary = {"last": d1[-1][4], "ts": d1[-1][0], "prev": d1[-2][4],
               "spark": {"d": [], "w": spark(d1[-6:]), "m": spark(d1[-22:]), "y": spark(year)}}
    return summary, {"d1": d1, "w1": aggregate(d1, lambda d: d.isocalendar()[:2]),
                     "m1": aggregate(allbars, lambda d: (d.year, d.month)), "y1": aggregate(allbars, lambda d: d.year)}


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


_PICK = None


def pick_groups():
    """Watchlist groups filled from the latest scan: 'good company x good timing' names, i.e. Claude composite
    picks (high-prob + every trend candidate) that are also on the long-term quality list (fund.json)."""
    global _PICK
    if _PICK is None:
        _PICK = []
        scr = (get_json(f"{PREV}/screen.json") if PREV else None) or {}
        fund = (get_json(f"{PREV}/fund.json") if PREV else None) or {}
        items = fund.get("items") or {}
        for mk, title in (("us", "미국"), ("kr", "한국")):
            sm = scr.get("m", {}).get(mk) or {}
            pk, q = sm.get("pick") or {}, (fund.get("qual") or {}).get(mk) or {}
            hp = {x["t"]: x["n"] for x in pk.get("hp", [])}
            tr = pk.get("allBuy") or {x["t"]: x["n"] for x in pk.get("buy", [])}
            both = [(t, q[t]) for t in {**tr, **hp} if t in q]
            both.sort(key=lambda z: (z[0] not in hp, -((items.get(z[0]) or {}).get("score") or 0)))
            if both:
                off = (sm.get("gate") or {}).get("on") is False
                _PICK.append({"name": f"좋은 기업 × 좋은 타이밍 · {title}" + (" · 신규 매수 중단 중" if off else ""), "auto": True,
                              "tickers": [{"tk": t, "name": n} for t, n in both[:25]]})
    return _PICK


def load_groups():
    try:
        with open("watchlist.json", encoding="utf-8") as f:
            manual = json.load(f).get("groups", [])
    except (FileNotFoundError, ValueError):
        manual = []
    return pick_groups() + manual


def load_watchlist():
    """Tickers to quote: everything held in app/data/portfolio.json plus the watchlist groups."""
    out = []
    try:
        with open("app/data/portfolio.json", encoding="utf-8") as f:
            pf_ = json.load(f)
            out += [h.get("tk", "") for h in pf_.get("holdings", []) + ((pf_.get("ai") or {}).get("positions") or [])]
    except (FileNotFoundError, ValueError):
        pass
    for g in load_groups():
        out += [t.get("tk", "") for t in g.get("tickers", [])]
    try:  # tickers with a price line drawn in the app (Telegram line alerts need their quote)
        with open("app/data/sync.json", encoding="utf-8") as f:
            out += [x.get("tk", "") for x in json.load(f).get("lines", []) if x.get("kind") == "q"]
    except (FileNotFoundError, ValueError):
        pass
    seen, res = set(), []
    for t in (str(x).strip() for x in out):
        if t and not t.startswith(("M-", "CASH")) and t not in seen:
            seen.add(t)
            res.append(t)
    return res


def load_heat():
    try:
        with open("heatmap.json", encoding="utf-8") as f:
            h = json.load(f)
        return {"us": h.get("us", []), "kr": h.get("kr", [])}
    except (FileNotFoundError, ValueError):
        return {"us": [], "kr": []}


def pick_names():
    """Live picks (high-prob + entry signals in markets open for new buys) from the last scan, so the app can
    chart them: {ticker: (yahoo symbol, name)}."""
    scr = (get_json(f"{PREV}/screen.json") if PREV else None) or {}
    out = {}
    for mk in ("us", "kr"):
        sm = scr.get("m", {}).get(mk) or {}
        if (sm.get("gate") or {}).get("on") is False:
            continue
        pk = sm.get("pick") or {}
        for x in (pk.get("hp") or []) + [b for b in (pk.get("buy") or []) if b.get("tier") == 3]:
            t = x.get("t")
            if t and t not in out:
                sym = t + (".KQ" if x.get("x") == "KOSDAQ" else ".KS") if kr_code(t) else t
                out[t] = (sym, x.get("n") or t)
    return dict(list(out.items())[:80])


def heat_quotes(syms, skip):
    """One batched daily download for extra names (light: no intraday spark). syms: {ticker: yahoo symbol}."""
    syms = {tk: s for tk, s in syms.items() if tk not in skip}
    out = {}
    if not syms:
        return out
    try:
        df = yf.download(list(syms.values()), period="2y", interval="1d", group_by="ticker",
                         auto_adjust=False, threads=True, progress=False)
    except Exception as e:
        print("  heat download failed:", e)
        return out
    for tk, s in syms.items():
        try:
            d1 = ohlc(df[s].dropna(how="all"))
        except Exception:
            d1 = []
        if len(d1) < 2:
            continue
        last = d1[-1]
        wk = [b for b in d1 if b[0] >= last[0] - 7 * 86400]
        yr = d1
        out[tk] = {"sym": s, "cur": "KRW" if kr_code(tk) else "USD", "stale": False, "light": True,
                   "last": last[4], "ts": last[0], "prev": d1[-2][4],
                   "spark": {"d": [], "w": [[wk[0][0], wk[0][4]], [last[0], last[4]]], "y": [[yr[0][0], yr[0][4]], [last[0], last[4]]]}}
        write_hist("q_" + tk, {"d1": d1, "w1": aggregate(d1, lambda d: d.isocalendar()[:2]), "y1": aggregate(d1, lambda d: d.year)})
    return out


KST = timezone(timedelta(hours=9))


def accrue(c, today):
    """Mirror of the app's CMA/RP interest: balance as of today (KST date)."""
    rates = sorted([r for r in c.get("rates", []) if r.get("from")], key=lambda r: r["from"])
    amt = float(c.get("amount") or 0)
    if not rates or not c.get("asOf"):
        return amt
    k = 1 if c.get("tax") is False else 0.846
    cmp = c.get("comp") != "simple"
    d = datetime.strptime(c["asOf"], "%Y-%m-%d").date()
    mat = datetime.strptime(c["maturity"], "%Y-%m-%d").date() if c.get("maturity") else None
    bal = amt
    while d < today:
        if mat and d >= mat:
            break
        r = float(rates[0]["rate"])
        for x in rates:
            if x["from"] <= d.isoformat():
                r = float(x["rate"])
        bal += (bal if cmp else amt) * r / 36500 * k
        d += timedelta(days=1)
    return bal


def snapshot(items, quotes):
    """Append one point per trading day to app/data/history.json (committed by the workflow).
    Recorded on the first run after 07:00 KST for the previous KST day (KR + US both closed)."""
    now = datetime.now(KST)
    forced = os.environ.get("SNAPSHOT_DAY")  # testing / manual backfill of a single day
    if forced:
        day = datetime.strptime(forced, "%Y-%m-%d").date()
    else:
        if now.hour < 7:
            return False
        day = (now - timedelta(days=1)).date()
        if day.weekday() >= 5:
            return False
    path = "app/data/history.json"
    try:
        with open(path, encoding="utf-8") as f:
            hist_ = json.load(f)
    except (FileNotFoundError, ValueError):
        hist_ = {"_note": "일별 총자산 기록(장 마감 후 1회).", "points": []}
    existing = next((p for p in hist_["points"] if p.get("d") == day.isoformat()), None)
    if existing and "cls" in existing and not forced:
        return False  # already recorded (older points without the breakdown get upgraded once)
    try:
        with open("app/data/portfolio.json", encoding="utf-8") as f:
            pf = json.load(f)
    except (FileNotFoundError, ValueError):
        return False
    fx_q = items.get("usdkrw", {}).get("last")
    fx = fx_q if (pf.get("fxAuto", True) and fx_q) else float(pf.get("fx") or 0)
    total = cost = 0.0
    by_cls, by_tk = {}, {}
    for h in pf.get("holdings", []):
        tk = h.get("tk")
        man = pf.get("prices", {}).get(tk, {})
        cur = man.get("cur") or quotes.get(tk, {}).get("cur", "KRW")
        p = quotes.get(tk, {}).get("last") or float(man.get("p") or 0)
        r = fx if cur == "USD" else 1
        v = float(h.get("qty") or 0) * p * r
        total += v
        cost += float(h.get("qty") or 0) * float(h.get("avg") or 0) * r
        by_cls[h.get("cls") or "stock"] = by_cls.get(h.get("cls") or "stock", 0) + v
        by_tk[tk] = by_tk.get(tk, 0) + v
    for c in pf.get("cash", []):
        r = fx if c.get("cur") == "USD" else 1
        v = accrue(c, now.date()) * r
        total += v
        cost += float(c.get("amount") or 0) * r
        by_cls["cash"] = by_cls.get("cash", 0) + v
    pt = {"d": day.isoformat(), "total": round(total), "cost": round(cost), "fx": round(fx, 2),
          "cls": {k: round(v) for k, v in by_cls.items()}, "h": {k: round(v) for k, v in by_tk.items()}}
    for k in ("spx", "ndx", "kospi", "kosdaq"):
        if items.get(k, {}).get("last"):
            pt[k] = items[k]["last"]
    if existing:
        hist_["points"].remove(existing)
    hist_["points"].append(pt)
    hist_["points"].sort(key=lambda p: p["d"])
    with open(path, "w", encoding="utf-8") as f:  # one point per line keeps daily commits readable
        f.write('{"_note": ' + json.dumps(hist_.get("_note", ""), ensure_ascii=False) + ', "points": [\n'
                + ",\n".join(json.dumps(p, ensure_ascii=False) for p in hist_["points"]) + "\n]}\n")
    print("snapshot", pt)
    return True


CLOSES = {}  # key/ticker -> daily bars, filled during this run (used by the backtest)


def backtest(quotes):
    """Value of the CURRENT holdings priced at past daily closes (~3y), plus benchmarks.
    Clearly an estimate: it ignores past trades, deposits and interest."""
    try:
        with open("app/data/portfolio.json", encoding="utf-8") as f:
            pf = json.load(f)
    except (FileNotFoundError, ValueError):
        return None
    day = lambda t: datetime.fromtimestamp(t + 12 * 3600, timezone.utc).date().isoformat()
    series = {k: {day(b[0]): b[4] for b in v} for k, v in CLOSES.items() if v}
    if "usdkrw" not in series:
        return None
    start = (datetime.now(timezone.utc) - timedelta(days=3 * 365)).date().isoformat()
    dates = sorted({d for k in ("spx", "kospi") for d in series.get(k, {}) if d >= start})
    if len(dates) < 30:
        return None
    cash = 0.0
    fx_now = quotes and series["usdkrw"][max(series["usdkrw"])]
    for c in pf.get("cash", []):
        cash += float(c.get("amount") or 0) * (fx_now if c.get("cur") == "USD" else 1)
    hold = []
    for h in pf.get("holdings", []):
        tk = h.get("tk")
        cur = pf.get("prices", {}).get(tk, {}).get("cur") or quotes.get(tk, {}).get("cur", "KRW")
        hold.append((tk, float(h.get("qty") or 0), cur, float(pf.get("prices", {}).get(tk, {}).get("p") or 0)))
    first = {k: ser[min(ser)] for k, ser in series.items() if ser}
    last = {}
    pts = []
    for d in dates:
        for k, ser in series.items():
            if d in ser:
                last[k] = ser[d]
        if "usdkrw" not in last:
            continue
        tot, ok = cash, True
        for tk, q, cur, man in hold:
            px = last.get(tk)
            if px is None:
                # not listed yet on this date: hold flat at its first traded price so the
                # listing day doesn't show up as a vertical jump in value or return
                px = first.get(tk, man)
            tot += q * px * (last["usdkrw"] if cur == "USD" else 1)
        pt = {"d": d, "total": round(tot)}
        for k in ("spx", "ndx", "kospi"):
            if k in last:
                pt[k] = last[k]
        pts.append(pt)
    return {"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "note": "현재 보유 수량을 과거 종가에 대입한 추정치(과거 매매·입출금·이자 미반영)", "points": pts}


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
            CLOSES[key] = data.get("d1", [])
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
                CLOSES[tk] = data.get("d1", [])
                break
        if not summary and tk in prev_quotes and "spark" in prev_quotes[tk]:
            quotes[tk] = {**prev_quotes[tk], "stale": True}
            fallback_hist(hk)
        time.sleep(0.4)

    pq = []
    try:
        pn = pick_names()
        light = heat_quotes({t: v[0] for t, v in pn.items()}, set(quotes))
        quotes.update(light)
        pq = [{"tk": t, "name": pn[t][1]} for t in pn if t in quotes]
        print("pick quotes", len(light), "of", len(pn))
    except Exception as e:
        print("pick quotes failed:", e)

    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from strategies import STRATEGIES, evaluate, composite
        scr = (get_json(f"{PREV}/screen.json") if PREV else None) or {}
        cuts = {k: v.get("cut") for k, v in scr.get("m", {}).items()}
        qs = {k: v.get("q") for k, v in scr.get("m", {}).items()}
        sigs = {}
        for tk in tickers:
            if CLOSES.get(tk):
                ev = evaluate(CLOSES[tk], cuts.get("kr" if kr_code(tk) else "us"))
                if ev:
                    ev["cp"] = composite(ev, qs.get("kr" if kr_code(tk) else "us"))
                    sigs[tk] = ev
        os.makedirs(os.path.join(OUT, "data"), exist_ok=True)
        with open(os.path.join(OUT, "data", "signals.json"), "w", encoding="utf-8") as f:
            json.dump({"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "strategies": STRATEGIES, "items": sigs},
                      f, ensure_ascii=False, separators=(",", ":"))
        print("signals", len(sigs))
    except Exception as e:
        print("signals failed:", e)

    snapshot(items, quotes)
    bt = backtest(quotes)
    if bt:
        os.makedirs(os.path.join(OUT, "data"), exist_ok=True)
        with open(os.path.join(OUT, "data", "backtest.json"), "w", encoding="utf-8") as f:
            json.dump(bt, f, ensure_ascii=False, separators=(",", ":"))
        print("backtest points", len(bt["points"]))
    os.makedirs(os.path.join(OUT, "data"), exist_ok=True)
    if os.path.exists("app/data/history.json"):
        with open("app/data/history.json", encoding="utf-8") as f, open(os.path.join(OUT, "data", "history.json"), "w", encoding="utf-8") as g:
            g.write(f.read())
    payload = {"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "order": [i[0] for i in ITEMS], "items": items, "quotes": quotes, "watch": load_groups(), "pq": pq}
    with open(os.path.join(OUT, "data", "market.json"), "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
    print(f"ok {ok}/{len(ITEMS)}")
    print(f"quotes {sum(1 for tk in tickers if tk in quotes and not quotes[tk]['stale'])}/{len(tickers)}")
    if not items:
        sys.exit(1)


if __name__ == "__main__":
    main()
