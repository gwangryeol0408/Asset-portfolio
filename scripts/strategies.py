"""Published / well-known technical trading rules, evaluated on daily bars [ts, o, h, l, c, v].

Each rule returns {"st": "buy"|"sell"|"none", "trig": "buy"|"sell"|None, "ago": sessions since the
trigger (0 = latest bar), "info": short text}. A trigger counts only within the last RECENT sessions.
"""

RECENT = 3

STRATEGIES = [
    {"id": "faber", "name": "200일선 추세추종", "who": "Meb Faber (2007)",
     "ref": "A Quantitative Approach to Tactical Asset Allocation",
     "focus": "가격이 장기 이동평균(10개월≈200일) 위에 있는지",
     "buy": "종가가 200일선을 상향 돌파", "sell": "종가가 200일선을 하향 이탈"},
    {"id": "cross", "name": "골든·데드크로스", "who": "Brock·Lakonishok·LeBaron (1992)",
     "ref": "Simple Technical Trading Rules and the Stochastic Properties of Stock Returns",
     "focus": "단기(50일)와 장기(200일) 이동평균의 교차",
     "buy": "50일선이 200일선을 상향 교차", "sell": "50일선이 200일선을 하향 교차"},
    {"id": "turtle", "name": "터틀 돌파", "who": "Richard Dennis · 터틀 트레이더스",
     "ref": "Donchian 채널 돌파 (System 2)",
     "focus": "가격이 일정 기간 고점·저점을 뚫는 추세 시작",
     "buy": "종가가 직전 55일 최고가 돌파", "sell": "종가가 직전 20일 최저가 이탈"},
    {"id": "rsi2", "name": "RSI(2) 눌림목", "who": "Larry Connors (2008)",
     "ref": "Short Term Trading Strategies That Work",
     "focus": "장기 상승 추세 속 단기 과매도 반등",
     "buy": "200일선 위 + RSI(2) 10 미만", "sell": "200일선 아래 + RSI(2) 90 초과"},
    {"id": "mom", "name": "12-1 모멘텀", "who": "Jegadeesh·Titman (1993)",
     "ref": "Returns to Buying Winners and Selling Losers",
     "focus": "최근 1개월을 뺀 12개월 수익률 상위·하위",
     "buy": "12-1개월 수익률 상위 10% (양수)", "sell": "12-1개월 수익률 하위 10% (음수)"},
    {"id": "hi52", "name": "52주 신고가", "who": "George·Hwang (2004)",
     "ref": "The 52-Week High and Momentum Investing",
     "focus": "52주 최고가에 대한 근접도 — 신고가는 추가 상승 경향",
     "buy": "종가가 52주 신고가 경신", "sell": "종가가 52주 신저가 경신"},
    {"id": "sepa", "name": "트렌드 템플릿", "who": "Mark Minervini",
     "ref": "Trade Like a Stock Market Wizard (2013)",
     "focus": "이동평균 정배열 + 52주 고점 근처의 2단계 상승 국면",
     "buy": "8개 조건 모두 충족(새로 진입)", "sell": "템플릿 종목이 50일선 이탈"},
]


def _sma(xs, n, end=None):
    end = len(xs) if end is None else end
    return sum(xs[end - n:end]) / n if end >= n else None


def _rsi(xs, n, end):
    if end < n * 6:
        return None
    seg = xs[max(0, end - n * 25):end]
    ag = al = None
    for i in range(1, len(seg)):
        d = seg[i] - seg[i - 1]
        g, l = max(d, 0), max(-d, 0)
        if ag is None:
            ag, al = g, l
        else:
            ag, al = (ag * (n - 1) + g) / n, (al * (n - 1) + l) / n
    return 100.0 if not al else 100 - 100 / (1 + ag / al)


def _last_trigger(fn, n):
    """fn(end) -> 'buy'|'sell'|None evaluated on the bar ending at index end-1."""
    for k in range(RECENT):
        t = fn(n - k)
        if t:
            return t, k
    return None, None


def evaluate(bars, mom_cut=None):
    """mom_cut = (p90, p10) of the universe's 12-1 momentum, if known."""
    b = [x for x in bars if x and x[4] is not None]
    if len(b) < 210:
        return None
    c = [x[4] for x in b]
    h = [x[2] if x[2] is not None else x[4] for x in b]
    lo = [x[3] if x[3] is not None else x[4] for x in b]
    n = len(c)
    out = {}

    def put(k, st, trig, ago, info):
        out[k] = {"st": st, "trig": trig, "ago": ago, "info": info}

    # 1. 200-day trend
    def f_faber(e):
        m0, m1 = _sma(c, 200, e), _sma(c, 200, e - 1)
        if m0 and m1:
            if c[e - 2] <= m1 and c[e - 1] > m0:
                return "buy"
            if c[e - 2] >= m1 and c[e - 1] < m0:
                return "sell"
    m200 = _sma(c, 200)
    t, k = _last_trigger(f_faber, n)
    put("faber", "buy" if c[-1] > m200 else "sell", t, k, f"200일선 대비 {(c[-1] / m200 - 1) * 100:+.1f}%")

    # 2. 50/200 cross
    def f_cross(e):
        a0, b0, a1, b1 = _sma(c, 50, e), _sma(c, 200, e), _sma(c, 50, e - 1), _sma(c, 200, e - 1)
        if a1 and b1:
            if a1 <= b1 and a0 > b0:
                return "buy"
            if a1 >= b1 and a0 < b0:
                return "sell"
    m50 = _sma(c, 50)
    t, k = _last_trigger(f_cross, n)
    put("cross", "buy" if m50 > m200 else "sell", t, k, "정배열(50>200)" if m50 > m200 else "역배열(50<200)")

    # 3. Turtle 55/20 breakout
    def f_turtle(e):
        if c[e - 1] > max(h[e - 56:e - 1]):
            return "buy"
        if c[e - 1] < min(lo[e - 21:e - 1]):
            return "sell"
    t, k = _last_trigger(f_turtle, n)
    st = "none"
    for e in range(n, n - 120, -1):  # position state = most recent breakout side
        s = f_turtle(e)
        if s:
            st = s
            break
    hi55 = max(h[-56:-1])
    put("turtle", st, t, k, f"55일 고점 대비 {(c[-1] / hi55 - 1) * 100:+.1f}%")

    # 4. Connors RSI(2)
    r2 = _rsi(c, 2, n)

    def f_rsi2(e):
        r = _rsi(c, 2, e)
        m = _sma(c, 200, e)
        if r is None or not m:
            return None
        if c[e - 1] > m and r < 10:
            return "buy"
        if c[e - 1] < m and r > 90:
            return "sell"
    t, k = _last_trigger(f_rsi2, n)
    put("rsi2", t or "none", t, k, f"RSI(2) {r2:.0f}" if r2 is not None else "")

    # 5. 12-1 momentum
    mom = (c[-22] / c[-253] - 1) * 100 if n >= 253 else None
    st = "none"
    if mom is not None and mom_cut:
        p90, p10 = mom_cut
        st = "buy" if mom >= p90 and mom > 0 else "sell" if mom <= p10 and mom < 0 else "none"
    put("mom", st, None, None, "" if mom is None else f"12-1개월 {mom:+.0f}%")

    # 6. 52-week high / low
    def f_hi(e):
        if e < 253:
            return None
        if c[e - 1] >= max(h[e - 252:e - 1]):
            return "buy"
        if c[e - 1] <= min(lo[e - 252:e - 1]):
            return "sell"
    t, k = _last_trigger(f_hi, n)
    hi52, lo52 = max(h[-252:]), min(lo[-252:])
    near = c[-1] / hi52
    put("hi52", t or ("buy" if near >= 0.95 else "none"), t, k, f"52주 고점 대비 {(near - 1) * 100:+.1f}%")

    # 7. Minervini trend template
    def tmpl(e):
        if e < 253:
            return False
        p = c[e - 1]
        a50, a150, a200, a200m = _sma(c, 50, e), _sma(c, 150, e), _sma(c, 200, e), _sma(c, 200, e - 21)
        h52, l52 = max(h[e - 252:e]), min(lo[e - 252:e])
        return (p > a150 and p > a200 and a150 > a200 and a200 > a200m and a50 > a150 and a50 > a200
                and p > a50 and p >= l52 * 1.3 and p >= h52 * 0.75)

    def f_sepa(e):
        if tmpl(e) and not tmpl(e - 1):
            return "buy"
        a50 = _sma(c, 50, e)
        if a50 and c[e - 1] < a50 and c[e - 2] >= _sma(c, 50, e - 1) and any(tmpl(e - j) for j in range(2, 22)):
            return "sell"
    ok = tmpl(n)
    t, k = _last_trigger(f_sepa, n)
    put("sepa", "buy" if ok else "none", t, k, "8개 조건 충족" if ok else "조건 미충족")

    chg = (c[-1] / c[-2] - 1) * 100
    tr = [max(h[i], c[i - 1]) - min(lo[i], c[i - 1]) for i in range(n - 20, n)]
    r4 = lambda v: round(v, 4)
    lv = {"atr": r4(sum(tr) / 20), "ma50": r4(m50), "ma200": r4(m200), "low20": r4(min(lo[-21:-1]))}
    return {"px": round(c[-1], 4), "chg": round(chg, 2), "mom": None if mom is None else round(mom, 1),
            "dd52": round((near - 1) * 100, 1), "lv": lv, "s": out, "vol": vol_stats(b)}


def vol_stats(b):
    """Volume read on the latest bar: rv5 = 5-day avg / prior 50-day avg, ud = up-day / down-day volume (50 days).
    None when the series carries no volume."""
    if len(b) < 60:
        return None
    v = [float(x[5] or 0) if len(x) > 5 else 0.0 for x in b]
    base = sum(v[-55:-5]) / 50
    if base <= 0 or v[-1] <= 0:
        return None
    up = sum(v[i] for i in range(len(b) - 50, len(b)) if b[i][4] > b[i - 1][4])
    dn = sum(v[i] for i in range(len(b) - 50, len(b)) if b[i][4] < b[i - 1][4])
    rv5 = sum(v[-5:]) / 5 / base
    return {"rv5": round(rv5, 2), "rv1": round(v[-1] / base, 2), "ud": round(up / dn, 2) if dn else 3.0, "ok": rv5 >= 1.3}


def mom_pct(mom, q):
    """Percentile (0-100) of a 12-1 momentum value given the universe's 11 deciles q[0..10]."""
    if mom is None or not q:
        return None
    if mom <= q[0]:
        return 0.0
    for i in range(1, len(q)):
        if mom <= q[i]:
            lo, hi = q[i - 1], q[i]
            return round((i - 1 + ((mom - lo) / (hi - lo) if hi > lo else 0)) * 10, 1)
    return 100.0


def composite(ev, q):
    """Claude's combined view: trend filter -> momentum filter -> entry timing.

    Buy candidates must be in a long-term uptrend (above the 200-day, 50 > 200) with 12-1 momentum
    in the top 30% of their market and price within 15% of the 52-week high; fresh breakout or
    pullback triggers then rank them. The avoid list is the mirror image.
    """
    s, mp, dd = ev["s"], mom_pct(ev.get("mom"), q), ev.get("dd52")
    up = s["faber"]["st"] == "buy" and s["cross"]["st"] == "buy"
    down = s["faber"]["st"] == "sell" and s["cross"]["st"] == "sell"
    tim_b = [k for k in ("turtle", "hi52", "rsi2", "sepa") if s[k]["trig"] == "buy"]
    tim_s = [k for k in ("turtle", "hi52", "faber", "cross") if s[k]["trig"] == "sell"]
    why = []
    if up and mp is not None and mp >= 70 and (ev.get("mom") or 0) > 0 and dd is not None and dd >= -15:
        score = 0.4 * mp + 30 * (1 + dd / 15) + (10 if s["sepa"]["st"] == "buy" else 0) + (20 if tim_b else 0)
        why = ["상승 추세(200일선·정배열)", f"모멘텀 상위 {max(1, round(100 - mp))}%", f"52주 고점 {dd:+.0f}%"]
        if s["sepa"]["st"] == "buy":
            why.append("트렌드 템플릿 충족")
        return {"v": "buy", "tier": 3 if tim_b else 2, "score": round(score, 1), "why": why, "tim": tim_b, "mp": mp}
    if down and mp is not None and mp <= 30 and (ev.get("mom") or 0) < 0:
        score = 0.4 * (100 - mp) + min(30, -dd) + (20 if tim_s else 0)
        why = ["하락 추세(200일선 아래·역배열)", f"모멘텀 하위 {max(1, round(mp))}%", f"52주 고점 {dd:+.0f}%"]
        return {"v": "sell", "tier": 3 if tim_s else 2, "score": round(score, 1), "why": why, "tim": tim_s, "mp": mp}
    v = "hold" if up else "weak" if down else "mixed"
    return {"v": v, "tier": 0, "score": 0, "why": [], "tim": tim_b or tim_s, "mp": mp}


# High-probability rule found by grid search (train 2022-12..2025-06, checked on 2025-07..2026-11).
# Exit for both: sell 1/3 at +5%, 1/3 at +10%, the rest 20% below the high (pickscale_tp.json: 2-4x the average
# return of selling everything at +5%, same big-loss rate); 3-step stop −5/−8/−12% (1/3 each); max 126 sessions.
# Trend entries: same 3-step stop; 1/3 at +15%, 1/3 at +30%, the rest 20% below the high since buying
# (pickscale_tptrend.json: win rate 43→58% US, 39→56% KR for a lower average return).
# Staged-stop test (app/data/pickscale.json): a 4xATR stop returned more, but the 3-step stop cuts trades losing
# 10%+ to ~1% — chosen to avoid big losses. HP_STATS below are for the 3-step stop.
HP_RULES = {
    "us": {"mp": 90, "br": 60, "pull": True, "ext": 20},   # momentum top 10% + RSI(2) pullback in a broad uptrend
    "kr": {"mp": 80, "br": 60, "dd": -10, "trig": True},   # momentum top 20% near 52w high + fresh breakout/pullback
}
# long-run check 2008-2026 (app/data/picklong.json); the 2025-26 test alone showed 78% / 87%
# KR adds a volume check (5-day avg volume >= 1.3 x the prior 50-day avg): app/data/pickvol.json,
# 2007-2026 win 75% -> 81%, mean +0.8% -> +1.8%, better in both halves. Volume did not help the US rule.
# 2026-12 exit update (app/data/research_2026-12b.json): the rest is sold 25% (US) / 20% (KR) below the high and
# anything not up 3% after 30 sessions is sold; better per month in both halves with fewer 10%+ losses.
HP_STATS = {"us": {"win": 52, "mean": 1.9, "days": 50, "n": 1259}, "kr": {"win": 48, "mean": 2.4, "days": 22, "n": 195}}
HP_EXIT = {"us": {"dd": 25, "ts": (30, 3)}, "kr": {"dd": 20, "ts": (30, 3)}}
VOL_RULE = {"kr": 1.3}  # markets where a trend/high-prob entry needs volume confirmation


def high_prob(ev, q, breadth, market):
    """True when the market's high-probability entry rule fires on the latest bar(s)."""
    r = HP_RULES.get(market)
    s, lv, mp = ev["s"], ev["lv"], mom_pct(ev.get("mom"), q)
    if not r or mp is None or breadth is None or (ev.get("mom") or 0) <= 0:
        return False
    if not (s["faber"]["st"] == "buy" and s["cross"]["st"] == "buy" and ev["dd52"] >= -25):
        return False
    if mp < r["mp"] or breadth < r["br"]:
        return False
    if r.get("dd") is not None and ev["dd52"] < r["dd"]:
        return False
    brk = any(s[k]["trig"] == "buy" for k in ("turtle", "hi52", "sepa"))
    pull = s["rsi2"]["trig"] == "buy"
    if r.get("pull") and not pull:
        return False
    if r.get("trig") and not (brk or pull):
        return False
    if r.get("ext") is not None and (ev["px"] / lv["ma50"] - 1) * 100 > r["ext"]:
        return False
    if market in VOL_RULE and not (ev.get("vol") or {}).get("ok"):
        return False
    return True
