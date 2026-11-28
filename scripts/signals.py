"""Rule-based technical signals for held and watched tickers, from daily bars [ts, o, h, l, c, v]."""


def sma(xs, n):
    return sum(xs[-n:]) / n if len(xs) >= n else None


def ema_series(xs, n):
    k, out, e = 2 / (n + 1), [], None
    for x in xs:
        e = x if e is None else x * k + e * (1 - k)
        out.append(e)
    return out


def rsi(closes, n=14):
    if len(closes) <= n:
        return None
    gains = losses = 0.0
    for i in range(1, n + 1):
        d = closes[i] - closes[i - 1]
        gains += max(d, 0)
        losses += max(-d, 0)
    ag, al = gains / n, losses / n
    for i in range(n + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        ag = (ag * (n - 1) + max(d, 0)) / n
        al = (al * (n - 1) + max(-d, 0)) / n
    return 100.0 if al == 0 else 100 - 100 / (1 + ag / al)


def signal(bars):
    closes = [b[4] for b in bars if b and b[4] is not None]
    if len(closes) < 60:
        return None
    c = closes[-1]
    reasons, score = [], 0

    def add(pts, text):
        nonlocal score
        score += pts
        reasons.append({"t": text, "s": pts})

    r = rsi(closes[-250:])
    if r is not None:
        if r < 30:
            add(2, f"RSI {r:.0f} 과매도")
        elif r < 40:
            add(1, f"RSI {r:.0f} 약세권")
        elif r > 70:
            add(-2, f"RSI {r:.0f} 과매수")
        elif r > 60:
            add(-1, f"RSI {r:.0f} 강세권")

    m20, m60, m200 = sma(closes, 20), sma(closes, 60), sma(closes, 200)
    if m200:
        add(1 if c > m200 else -1, "200일선 위" if c > m200 else "200일선 아래")
    # 20/60 cross within the last 10 sessions
    cross = None
    for k in range(1, 11):
        if len(closes) < 60 + k:
            break
        a1, b1 = sma(closes[:-k], 20), sma(closes[:-k], 60)
        a0, b0 = sma(closes[:len(closes) - k + 1], 20), sma(closes[:len(closes) - k + 1], 60)
        if a1 <= b1 and a0 > b0:
            cross = "g"
            break
        if a1 >= b1 and a0 < b0:
            cross = "d"
            break
    if cross == "g":
        add(2, "20·60일선 골든크로스")
    elif cross == "d":
        add(-2, "20·60일선 데드크로스")

    e12, e26 = ema_series(closes, 12), ema_series(closes, 26)
    macd = [a - b for a, b in zip(e12, e26)]
    sig = ema_series(macd, 9)
    hist = [a - b for a, b in zip(macd, sig)]
    if len(hist) > 3:
        if hist[-1] > 0 and min(hist[-4:-1]) <= 0:
            add(1, "MACD 상향 전환")
        elif hist[-1] < 0 and max(hist[-4:-1]) >= 0:
            add(-1, "MACD 하향 전환")

    if m20:  # Envelope 20, ±20% (the user's broker setting)
        if c <= m20 * 0.8:
            add(2, "엔벨로프 하단 이탈")
        elif c >= m20 * 1.2:
            add(-2, "엔벨로프 상단 돌파")
        w = closes[-20:]
        sd = (sum((x - m20) ** 2 for x in w) / 20) ** 0.5
        if sd and c < m20 - 2 * sd:
            add(1, "볼린저 하단 아래")
        elif sd and c > m20 + 2 * sd:
            add(-1, "볼린저 상단 위")

    hi52 = max(closes[-252:])
    label = "강한 매수" if score >= 3 else "매수" if score >= 1 else "강한 매도" if score <= -3 else "매도" if score <= -1 else "관망"
    rnd = lambda v: None if v is None else round(v, 4)
    return {"score": score, "label": label, "price": rnd(c), "rsi": None if r is None else round(r, 1),
            "ma20": rnd(m20), "ma60": rnd(m60), "ma200": rnd(m200),
            "dd52": round((c / hi52 - 1) * 100, 1) if hi52 else None,
            "chg20": round((c / closes[-21] - 1) * 100, 1) if len(closes) > 21 else None,
            "reasons": reasons}
