"""5·25·75-day moving-average pullback strategy (from a YouTube strategy the user shared).

Entry: 5 > 25 > 75 MA, all three rising; price closed below the 5-day MA (pullback) and today closes back
above it with a bullish candle (close > open). Skip if any pullback close fell below the 75-day MA.
Stop: lowest low of the pullback. Target: 3x the risk. Half take-profit at an overhead resistance
(a recent big bullish candle's high or the 60-day high) that sits between entry and target.
Size: risk 2% of the account per trade -> position weight = 2% / stop distance.
"""

RISK = 2.0      # % of account lost if the stop is hit
LOOK = 15       # longest pullback considered (sessions)
SIG_DAYS = 3    # signals from the last 3 sessions are listed


def _ma(c, n, i):
    return sum(c[i - n + 1:i + 1]) / n


def _atr(b, i, n=14):
    tr = [max(b[j][2], b[j - 1][4]) - min(b[j][3], b[j - 1][4]) for j in range(i - n + 1, i + 1)]
    return sum(tr) / n


def _state(b, i):
    """Trend state on bar i: aligned and rising."""
    c = [x[4] for x in b]
    if i < 80:
        return None
    m5, m25, m75 = _ma(c, 5, i), _ma(c, 25, i), _ma(c, 75, i)
    p5, p25, p75 = _ma(c, 5, i - 5), _ma(c, 25, i - 5), _ma(c, 75, i - 5)
    return {"m5": m5, "m25": m25, "m75": m75, "ok": m5 > m25 > m75 and m5 > p5 and m25 > p25 and m75 > p75}


def _pullback(b, i):
    """Consecutive sessions before i that closed below their own 5-day MA."""
    c = [x[4] for x in b]
    days = []
    j = i - 1
    while j > i - 1 - LOOK and j >= 80 and c[j] < _ma(c, 5, j):
        days.append(j)
        j -= 1
    return days[::-1]


def _vol(b, i):
    v = [x[5] for x in b[i - 20:i]]
    avg = sum(v) / len(v) if v else 0
    return round(b[i][5] / avg, 2) if avg else None


def _levels(b, i, pb):
    e = b[i][4]
    sl = min(min(b[j][3] for j in pb), b[i][3])
    risk = e - sl
    if risk <= 0:
        return None
    tp = e + 3 * risk
    atr = _atr(b, i)
    lo = max(0, i - 60)
    res = [b[j][2] for j in range(lo, i) if b[j][4] - b[j][1] >= 1.5 * atr]  # big bullish candles
    res.append(max(x[2] for x in b[lo:i]))
    res = sorted(r for r in res if e * 1.01 < r < tp)
    sp = risk / e * 100
    return {"e": round(e, 4), "sl": round(sl, 4), "tp": round(tp, 4), "half": round(res[0], 4) if res else None,
            "be": round(e + risk, 4), "slp": round(sp, 2), "w": round(min(100.0, RISK / sp * 100), 1)}


def evaluate(b):
    """Returns {"sig": {...}} for a recent entry signal, {"watch": {...}} while in a clean pullback, else None."""
    n = len(b)
    if n < 90:
        return None
    c = [x[4] for x in b]
    for ago in range(SIG_DAYS):
        i = n - 1 - ago
        st = _state(b, i)
        if not st or not st["ok"]:
            continue
        if not (c[i] > _ma(c, 5, i) and c[i] > b[i][1]):
            continue
        pb = _pullback(b, i)
        if not pb or any(c[j] < _ma(c, 75, j) for j in pb):
            continue
        lv = _levels(b, i, pb)
        if not lv:
            continue
        now = c[-1]
        hit = None
        for j in range(i + 1, n):
            if b[j][3] <= lv["sl"]:
                hit = "손절"
                break
            if b[j][2] >= lv["tp"]:
                hit = "목표"
                break
        return {"sig": {**lv, "ago": ago, "pb": len(pb), "vr": _vol(b, i), "now": round(now, 4),
                        "since": round((now / lv["e"] - 1) * 100, 2), "hit": hit}}
    i = n - 1
    st = _state(b, i)
    if st and st["ok"] and c[i] < _ma(c, 5, i):
        # current run of closes below the 5-day MA, ending today
        run = []
        j = i
        while j > i - LOOK and c[j] < _ma(c, 5, j):
            run.append(j)
            j -= 1
        if run and all(c[k] >= _ma(c, 75, k) for k in run):
            sl = min(b[k][3] for k in run)
            return {"watch": {"px": round(c[i], 4), "m5": round(st["m5"], 4), "m75": round(st["m75"], 4), "sl": round(sl, 4),
                              "gap5": round((st["m5"] / c[i] - 1) * 100, 2), "pb": len(run), "vr": _vol(b, i),
                              "slp": round((c[i] - sl) / c[i] * 100, 2)}}
    return None
