"""Historical check of the Claude composite pick.

Every STEP trading days over the last ~4 years, re-run the composite on data up to that day and
record new 'entry signal' (tier 3), 'condition met' (tier 2) and 'avoid' names, then measure
forward returns after 21 / 63 / 126 trading days, against the equal-weight average of the whole
universe on the same dates. Also a version with the first stop (max(entry-2ATR, -8%)) applied.

Caveat: the universe is today's index members (survivorship bias favours both picks and benchmark).
Writes app/data/pickbt.json.
"""
import json
import os
import statistics as st
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(__file__))
from strategies import composite, evaluate  # noqa: E402
import fetch_screen as FS  # noqa: E402

H = (21, 63, 126)
STEP = 3
COOLDOWN = 20  # an entry per name at most once every 20 sessions


def pct(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, max(0, int(q * (len(xs) - 1))))]


def fwd(b, i, h, stop=None):
    """Return from close[i] to close[i+h]; with stop, exit at the stop on the first low below it."""
    if i + h >= len(b):
        return None
    e = b[i][4]
    if stop:
        for j in range(i + 1, i + h + 1):
            if b[j][3] <= stop:
                return (min(stop, b[j][1]) / e - 1) * 100  # gap below the stop fills at the open
    return (b[i + h][4] / e - 1) * 100


def summarize(rows, bench):
    out = {}
    for h in H:
        k = str(h)
        r = [x["r"][k] for x in rows if x["r"].get(k) is not None]
        rs = [x["rs"][k] for x in rows if x["rs"].get(k) is not None]
        bm = [bench[(x["d"], h)] for x in rows if x["r"].get(k) is not None and (x["d"], h) in bench]
        if not r:
            continue
        out[k] = {"n": len(r), "mean": round(st.mean(r), 2), "median": round(st.median(r), 2),
                  "win": round(sum(1 for v in r if v > 0) / len(r) * 100, 1),
                  "p10": round(pct(r, 0.1), 1), "p90": round(pct(r, 0.9), 1),
                  "stopMean": round(st.mean(rs), 2) if rs else None,
                  "stopWin": round(sum(1 for v in rs if v > 0) / len(rs) * 100, 1) if rs else None,
                  "bench": round(st.mean(bm), 2) if bm else None,
                  "excess": round(st.mean(r) - st.mean(bm), 2) if bm else None}
    return out


def run(items, bars):
    keys = [k for k, b in bars.items() if len(b) > 400]
    # align on a common calendar: use the longest series' dates
    ref = max(keys, key=lambda k: len(bars[k]))
    dates = [x[0] for x in bars[ref]]
    idx = {k: {x[0]: i for i, x in enumerate(bars[k])} for k in keys}
    start = 260
    picks = {"t3": [], "t2": [], "avoid": []}
    bench, last = {}, {}
    breadth = []
    for di in range(start, len(dates) - 1, STEP):
        d = dates[di]
        moms, alive = [], []
        for k in keys:
            i = idx[k].get(d)
            if i is None or i < 253:
                continue
            c = bars[k]
            moms.append((c[i - 21][4] / c[i - 252][4] - 1) * 100)
            alive.append((k, i))
        if len(moms) < 50:
            continue
        q = [pct(moms, j / 10) for j in range(11)]
        for h in H:
            fr = [fwd(bars[k], i, h) for k, i in alive]
            fr = [x for x in fr if x is not None]
            if fr:
                bench[(d, h)] = st.mean(fr)
        above = 0
        for k, i in alive:
            b = bars[k][:i + 1]
            cl = [x[4] for x in b[-200:]]
            m200 = sum(cl) / 200
            if b[-1][4] > m200:
                above += 1
            m50 = sum(cl[-50:]) / 50
            hi = max(x[2] for x in b[-252:])
            up = b[-1][4] > m200 and m50 > m200 and b[-1][4] >= hi * 0.85
            dn = b[-1][4] < m200 and m50 < m200
            if not (up or dn):
                continue
            ev = evaluate(b[-400:])
            if not ev:
                continue
            cp = composite(ev, q)
            if cp["v"] not in ("buy", "sell"):
                continue
            bucket = "avoid" if cp["v"] == "sell" else ("t3" if cp["tier"] == 3 else "t2")
            if bucket != "t2" and last.get((k, bucket), -999) > di - COOLDOWN:
                continue
            if bucket == "t2" and (di - start) % 21:  # sample 'waiting' names monthly only
                continue
            last[(k, bucket)] = di
            stop = max(b[-1][4] - 2 * ev["lv"]["atr"], b[-1][4] * 0.92)
            picks[bucket].append({"d": d, "t": k, "r": {str(h): fwd(bars[k], i, h) for h in H},
                                  "rs": {str(h): fwd(bars[k], i, h, stop if bucket != "avoid" else None) for h in H}})
        breadth.append(round(above / len(alive) * 100, 1))
    res = {b: summarize(v, bench) for b, v in picks.items()}
    # entry-signal results split by market regime (share of names above their 200-day line)
    regime = {"strong": [], "neutral": [], "weak": []}
    bd = {}
    j = 0
    for di in range(start, len(dates) - 1, STEP):
        if j < len(breadth):
            bd[dates[di]] = breadth[j]
        j += 1
    for x in picks["t3"]:
        v = bd.get(x["d"])
        if v is None:
            continue
        regime["strong" if v >= 60 else "weak" if v < 40 else "neutral"].append(x)
    res["t3_by_regime"] = {k: summarize(v, bench) for k, v in regime.items()}
    res["period"] = [datetime.fromtimestamp(dates[start], timezone.utc).date().isoformat(),
                     datetime.fromtimestamp(dates[-1], timezone.utc).date().isoformat()]
    res["universe"] = len(keys)
    # yearly breakdown for entry signals at 63 days
    yr = {}
    for x in picks["t3"]:
        y = datetime.fromtimestamp(x["d"], timezone.utc).year
        yr.setdefault(y, []).append(x)
    res["t3_by_year"] = {str(y): summarize(v, bench).get("63") for y, v in sorted(yr.items())}
    return res


def main():
    import yfinance as yf  # noqa: F401  (used by FS.download)
    FS_PERIOD = "5y"
    us, kr = FS.universes()
    out = {"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "step": STEP}
    for key, items in (("us", us), ("kr", kr)):
        bars = download(items, FS_PERIOD)
        print(key, "bars", len(bars))
        out[key] = run(items, bars)
        print(key, json.dumps(out[key].get("t3"), ensure_ascii=False))
    os.makedirs("app/data", exist_ok=True)
    with open("app/data/pickbt.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)


def download(items, period):
    import time
    import yfinance as yf
    syms = [v["y"] for v in items.values()]
    by_y = {v["y"]: k for k, v in items.items()}
    bars = {}
    for i in range(0, len(syms), 80):
        chunk = syms[i:i + 80]
        try:
            df = yf.download(chunk, period=period, interval="1d", group_by="ticker", auto_adjust=True,
                             threads=True, progress=False)
        except Exception as e:
            print("download failed:", e)
            continue
        for s in chunk:
            try:
                d = (df[s] if len(chunk) > 1 else df).dropna(subset=["Close"])
                bars[by_y[s]] = [[int(ix.timestamp()), float(r["Open"]), float(r["High"]), float(r["Low"]), float(r["Close"]), 0]
                                 for ix, r in d.iterrows()]
            except Exception:
                pass
        time.sleep(1)
    return bars


if __name__ == "__main__":
    main()
