"""Long-term quality screen from annual financial statements (yfinance).

Per ticker: operating income trend, dividend-per-share streak and growth, share count change
(buybacks that actually retire shares), buyback years, shareholder yield, ROE, free cash flow,
leverage and payout. Fetched incrementally: each run refreshes the stalest BATCH tickers (data is
refreshed weekly), the rest is carried over from the previously deployed fund.json.
Output: <site>/data/fund.json with per-ticker metrics and ranked lists per market.
"""
import json
import math
import os
import sys
import time
import urllib.request
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(__file__))
import fetch_screen as FS  # noqa: E402
import dart  # noqa: E402

OUT = sys.argv[1] if len(sys.argv) > 1 else "site"
PREV = os.environ.get("PREV_URL", "").rstrip("/")
BATCH = int(os.environ.get("FUND_BATCH", "45"))
BUDGET = float(os.environ.get("FUND_BUDGET", "170"))  # seconds per run
MAX_AGE = 30 * 86400  # US annual statements: monthly catches each company's new 10-K within weeks
DART_AGE = 90 * 86400  # KR: refreshed when a new 사업보고서 year is available (after March), else quarterly
DART_BATCH = int(os.environ.get("DART_BATCH", "40"))  # annual-report data: monthly refresh is plenty


def num(x):
    try:
        v = float(x)
        return None if math.isnan(v) or math.isinf(v) else v
    except (TypeError, ValueError):
        return None


def annual(df, *rows):
    """Values of the first row found, oldest -> newest, NaNs dropped."""
    if df is None or getattr(df, "empty", True):
        return []
    for r in rows:
        if r in df.index:
            s = df.loc[r]
            pairs = sorted(((c, num(v)) for c, v in s.items()), key=lambda p: p[0])
            return [v for _, v in pairs if v is not None]
    return []


def cagr(a, b, n):
    if a is None or b is None or a <= 0 or b <= 0 or n <= 0:
        return None
    return (b / a) ** (1 / n) - 1


def fetch(sym):
    import yfinance as yf
    t = yf.Ticker(sym)
    inc, cf, bs = t.income_stmt, t.cashflow, t.balance_sheet
    divs = t.dividends
    try:
        fi = t.fast_info
        mcap, price = num(fi.get("marketCap")), num(fi.get("lastPrice"))
    except Exception:
        mcap = price = None
    op = annual(inc, "Operating Income", "EBIT")
    fin = len(op) < 3  # banks/insurers: no operating income line, judge on pre-tax income instead
    if fin:
        op = annual(inc, "Pretax Income", "Net Income")
    rev = annual(inc, "Total Revenue")
    ni = annual(inc, "Net Income", "Net Income Common Stockholders")
    fcf = annual(cf, "Free Cash Flow")
    rep = [-v for v in annual(cf, "Repurchase Of Capital Stock", "Common Stock Payments")]
    dvp = [-v for v in annual(cf, "Cash Dividends Paid", "Common Stock Dividend Paid")]
    sh = annual(bs, "Ordinary Shares Number", "Share Issued")
    eq = annual(bs, "Stockholders Equity", "Common Stock Equity")
    debt = annual(bs, "Total Debt")
    # dividend per share by calendar year (complete years only)
    dps = {}
    if divs is not None and len(divs):
        this_year = datetime.now().year
        for ix, v in divs.items():
            y = ix.year
            if y < this_year:
                dps[y] = dps.get(y, 0) + float(v)
    ys = sorted(dps)
    streak = 0
    for i in range(len(ys) - 1, 0, -1):
        if ys[i] - ys[i - 1] == 1 and dps[ys[i]] > dps[ys[i - 1]] * 1.001:
            streak += 1
        else:
            break
    if ys and ys[-1] < datetime.now().year - 1:
        streak = 0  # stopped paying
    ttm = 0.0
    if divs is not None and len(divs):
        cut = divs.index[-1] - __import__("pandas").Timedelta(days=365)
        ttm = float(divs[divs.index > cut].sum())
    m = {"ts": int(time.time()), "fin": fin}
    m["op"] = [round(v) for v in op[-5:]]
    if len(op) >= 3:
        d = [op[i] > op[i - 1] for i in range(1, len(op))]
        m["opUp"], m["opN"] = sum(d), len(d)
        m["opCagr"] = cagr(op[0], op[-1], len(op) - 1)
    if len(rev) >= 3:
        m["revCagr"] = cagr(rev[0], rev[-1], len(rev) - 1)
    m["divStreak"] = streak
    if len(ys) >= 6 and ys[-1] - ys[-6] == 5:
        m["dpsCagr5"] = cagr(dps[ys[-6]], dps[ys[-1]], 5)
    elif len(ys) >= 4:
        m["dpsCagr5"] = cagr(dps[ys[0]] if len(ys) < 6 else dps[ys[-6]], dps[ys[-1]], min(5, len(ys) - 1))
    m["divYears"] = len(ys)
    if len(sh) >= 2:
        m["shChg"] = sh[-1] / sh[0] - 1
        m["shYears"] = len(sh) - 1
    m["buyYears"] = sum(1 for v in rep[-4:] if v > 0)
    m["buyN"] = len(rep[-4:])
    if fcf:
        m["fcfPos"] = sum(1 for v in fcf if v > 0)
        m["fcfN"] = len(fcf)
    if ni and eq and eq[-1] > 0:
        m["roe"] = ni[-1] / eq[-1]
    if debt and eq and eq[-1] > 0:
        m["de"] = debt[-1] / eq[-1]
    if dvp and fcf and fcf[-1] > 0 and not fin:
        m["payout"] = dvp[-1] / fcf[-1]
    if price and ttm:
        m["dy"] = ttm / price
    if mcap and rep:
        m["by"] = sum(rep[-3:]) / len(rep[-3:]) / mcap
    m["mcap"] = mcap
    # raw latest-year values for valuation (저가 매수), priced daily against the current market cap
    m["pxF"], m["fv"] = price, 2
    m["niL"] = ni[-1] if ni else None
    m["eqL"] = eq[-1] if eq else None
    m["fcfL"] = fcf[-1] if fcf else None
    m["revL"] = rev[-1] if rev else None
    for k, v in list(m.items()):
        if isinstance(v, float):
            m[k] = round(v, 4)
    return m


def fetch_kr(code, u):
    """DART statements + Yahoo price/market cap (for yields)."""
    price = mcap = None
    try:
        import yfinance as yf
        fi = yf.Ticker(u["y"]).fast_info
        mcap, price = num(fi.get("marketCap")), num(fi.get("lastPrice"))
    except Exception:
        pass
    return dart.fetch(code, u["n"], price, mcap)


def price_snapshot(uni, prev):
    """Daily closes for the whole universe (1 year): last price, 52-week high/low, 200-day average.
    Valuation moves with price, so the 저가 매수 list is repriced once a day while fundamentals stay monthly."""
    from datetime import timedelta
    day = (datetime.now(timezone.utc) + timedelta(hours=9)).date().isoformat()
    pv = prev.get("px") or {}
    if pv.get("day") == day and len(pv.get("v", {})) > len(uni) * 0.8:
        return pv
    import yfinance as yf
    lst, out = [(k, u["y"]) for k, u in uni.items()], {}
    for i in range(0, len(lst), 200):
        chunk = lst[i:i + 200]
        try:
            df = yf.download([y for _, y in chunk], period="1y", interval="1d", auto_adjust=False, group_by="ticker",
                             threads=True, progress=False)
        except Exception as e:
            print("price snapshot chunk failed:", e)
            continue
        for k, y in chunk:
            try:
                c = (df[y] if len(chunk) > 1 else df)["Close"].dropna()
            except Exception:
                continue
            if len(c) < 60:
                continue
            ma = float(c.iloc[-200:].mean()) if len(c) >= 200 else None
            out[k] = [round(float(c.iloc[-1]), 4), round(float(c.max()), 4), round(float(c.min()), 4), round(ma, 4) if ma else None]
    print("price snapshot", day, len(out), "of", len(uni))
    return {"day": day, "v": out} if len(out) > len(uni) * 0.5 else (pv or {"day": day, "v": out})


def value_lists(items, uni, pxs):
    """저가 매수: earnings improving while the stock is cheap and well off its high.
    Gate: profitable, operating (pre-tax for banks) profit up >= 5% in the latest year, PER cheaper than 60%
    of the market's profitable names, >= 10% below the 52-week high, cash flow mostly positive.
    Score 100: cheapness 50 (PER 15, price/operating profit 15, PBR 10, FCF yield 10), improvement 30
    (latest-year growth 15, multi-year trend 10, ROE 5), price position 20 (off the high 12, vs 200-day 8)."""
    cand, allper = {"us": [], "kr": []}, {"us": [], "kr": []}
    for k, m in items.items():
        if k not in uni or m.get("err") or m.get("fv", 0) < 2 or not m.get("mcap") or not m.get("pxF"):
            continue
        p = pxs.get(k)
        if not p:
            continue
        px, hi, lo, ma = p
        cap = m["mcap"] * px / m["pxF"]
        ni, eq, fcf, ops, mk = m.get("niL"), m.get("eqL"), m.get("fcfL"), m.get("op") or [], uni[k]["m"]
        if not ni or ni <= 0 or cap <= 0:
            continue
        per = cap / ni
        if not 2 <= per <= 80:  # outliers, or statements in another currency than the share price
            continue
        allper[mk].append(per)
        if len(ops) < 2 or ops[-1] <= 0 or ops[-2] <= 0:
            continue
        g1 = ops[-1] / ops[-2] - 1
        cand[mk].append({"t": k, "n": m["n"], "x": m["x"], "fin": m.get("fin"), "per": per,
                         "pbr": cap / eq if eq and eq > 0 else None, "pop": cap / ops[-1],
                         "fcfy": fcf / cap if fcf is not None and not m.get("fin") else None,
                         "dy": (m.get("dy") or 0) * m["pxF"] / px if m.get("dy") else None,
                         "g1": g1, "opCagr": m.get("opCagr"), "roe": m.get("roe"), "dd": (px / hi - 1) * 100,
                         "ma": (px / ma - 1) * 100 if ma else None, "px": px, "lo": (px / lo - 1) * 100,
                         "cashok": m.get("fin") or not m.get("fcfN") or m["fcfPos"] >= m["fcfN"] - 1})
    out = {}
    for mk, L in cand.items():
        mp = sorted(allper[mk])
        cheaper = lambda v: sum(1 for x in mp if x > v) / len(mp) if mp else 0  # share of the market priced higher
        rank = lambda key, low=True: (lambda vals: (lambda v: (sum(1 for x in vals if (x > v if low else x < v)) / len(vals)) if v is not None and vals else 0))(
            [z[key] for z in L if z[key] is not None])
        rk = {key: rank(key, low) for key, low in (("per", True), ("pop", True), ("pbr", True), ("fcfy", False))}
        res = []
        for z in L:
            z["perRank"] = cheaper(z["per"])
            ok = z["g1"] >= 0.05 and z["perRank"] >= 0.6 and z["dd"] <= -10 and z["cashok"] and (z["roe"] or 0) > 0
            if not ok:
                continue
            sc = (rk["per"](z["per"]) * 15 + rk["pop"](z["pop"]) * 15 + rk["pbr"](z["pbr"]) * 10
                  + (rk["fcfy"](z["fcfy"]) * 10 if z["fcfy"] is not None else 5)
                  + min(z["g1"], 0.3) / 0.3 * 15 + max(0, min(z["opCagr"] or 0, 0.2)) / 0.2 * 10 + max(0, min(z["roe"] or 0, 0.2)) / 0.2 * 5
                  + min(-z["dd"], 40) / 40 * 12 + (min(max(-(z["ma"] or 0), 0), 20) / 20 * 8))
            chips = [f"PER {z['per']:.1f}배 (시장 하위 {max(1, round((1 - z['perRank']) * 100))}%)",
                     f"{'세전이익' if z['fin'] else '영업이익'} 전년 대비 +{z['g1'] * 100:.0f}%"]
            if z["pbr"] is not None and z["pbr"] < 1:
                chips.append(f"PBR {z['pbr']:.2f}배")
            if z["fcfy"] is not None and z["fcfy"] >= 0.06:
                chips.append(f"FCF수익률 {z['fcfy'] * 100:.0f}%")
            if z["dy"] and z["dy"] >= 0.03:
                chips.append(f"배당 {z['dy'] * 100:.1f}%")
            z.update({"score": round(sc, 1), "chips": chips})
            for k2 in ("per", "pbr", "pop", "fcfy", "dy", "g1", "opCagr", "roe", "dd", "ma", "lo", "perRank"):
                if isinstance(z.get(k2), float):
                    z[k2] = round(z[k2], 4)
            del z["cashok"]
            res.append(z)
        res.sort(key=lambda z: -z["score"])
        out[mk] = res[:60]
        print("value", mk, len(res), "qualified of", len(L), "candidates;", [(z["t"], z["n"], z["score"], round(z["per"], 1), round(z["dd"])) for z in res[:8]])
    return out


def score(m):
    """0-100; also returns chips and whether the name qualifies for the long-term list."""
    s, chips = 0.0, []
    up, n, oc = m.get("opUp"), m.get("opN"), m.get("opCagr")
    if n:
        s += up / n * 15 + max(0, min(oc or 0, 0.2)) / 0.2 * 10
        lbl = "세전이익" if m.get("fin") else "영업이익"
        if up == n:
            chips.append(f"{lbl} {n}년 연속 증가")
        elif oc and oc > 0:
            chips.append(f"{lbl} 연 {oc * 100:.0f}% 증가" if oc < 1 else f"{lbl} 급증(흑자 확대)")
    st, dg = m.get("divStreak", 0), m.get("dpsCagr5")
    s += min(st, 10) * 1.5 + max(0, min(dg or 0, 0.15)) / 0.15 * 10
    if st >= 3:
        chips.append(f"배당 {st}년 연속 증가")
    if dg and dg > 0.03:
        chips.append(f"배당 연 {dg * 100:.0f}% 성장")
    sc, sy = m.get("shChg"), m.get("shYears") or 1
    if sc is not None:
        s += max(0, min(-sc / sy, 0.03)) / 0.03 * 12
        if sc <= -0.02:
            chips.append(f"주식 수 {sy}년 {sc * 100:.0f}%")
    if m.get("buyN"):
        s += m["buyYears"] / m["buyN"] * 8
        if m["buyYears"] >= 3:
            chips.append(f"자사주 매입 {m['buyYears']}년")
    roe = m.get("roe")
    if roe is not None:
        s += max(0, min(roe, 0.25)) / 0.25 * 10
        if roe >= 0.15:
            chips.append(f"ROE {roe * 100:.0f}%")
    if m.get("fin"):
        s += 5  # free cash flow is not meaningful for banks
    elif m.get("fcfN"):
        s += 5 * (m["fcfPos"] == m["fcfN"])
    de = m.get("de")
    if m.get("fin"):
        s += 7  # bank leverage (deposits) is not comparable to industrial debt
    elif de is not None:
        s += 10 if de < 0.5 else 7 if de < 1 else 3 if de < 2 else 0
    po = m.get("payout")
    if po is not None and 0 <= po <= 0.8:
        s += 5
    shy = (m.get("dy") or 0) + max(0, m.get("by") or 0)
    if shy >= 0.03:
        chips.append(f"주주환원율 {shy * 100:.1f}%")
    ok = (n is not None and n >= 2 and (oc or 0) > 0 and up >= n - 1
          and (m.get("fin") or (m.get("fcfN") and m["fcfPos"] >= m["fcfN"] - 1))
          and (st >= 3 or (sc is not None and sc <= -0.03) or shy >= 0.03 or m.get("buyYears", 0) >= 3))
    steady = ok and up == n and st >= 5 and (sc is None or sc <= 0)
    return round(s, 1), chips, ok, steady, round(shy, 4)


def main():
    t0 = time.time()
    prev = {}
    if PREV:
        try:
            with urllib.request.urlopen(f"{PREV}/fund.json?t={int(t0)}", timeout=30) as r:
                prev = json.load(r)
        except Exception as e:
            print("no previous fund.json:", e)
    items = prev.get("items", {})
    us, kr = FS.universes()
    uni = {**{k: {**v, "m": "us"} for k, v in us.items()}, **{k: {**v, "m": "kr"} for k, v in kr.items()}}
    use_dart = bool(dart.KEY)
    if use_dart:
        try:
            ts = time.time()
            dart.corp_codes(os.path.join(OUT, "data"), PREV)
            print(f"dart codes {time.time() - ts:.0f}s")
        except Exception as e:
            print("DART unavailable, Korean names stay on Yahoo:", e)
            use_dart = False

    print(f"fund setup {time.time() - t0:.0f}s")
    t0 = time.time()  # the time budget covers fetching only, not the setup above (DART code list, universes)

    def is_stale(k):
        it = items.get(k) or {}
        if use_dart and uni[k]["m"] == "kr":
            return (it.get("src") != "dart" or it.get("dv", 0) < 2 or (not it.get("err") and it.get("fv", 0) < 2) or (it.get("fy") or 0) < dart.last_fy()
                    or time.time() - it.get("ts", 0) > DART_AGE)
        return time.time() - it.get("ts", 0) > MAX_AGE or (not it.get("err") and it.get("fv", 0) < 2)
    stale = sorted([k for k in uni if is_stale(k)],
                   key=lambda k: (items.get(k) or {}).get("ts", 0))
    qu, qk = [k for k in stale if uni[k]["m"] == "us"], [k for k in stale if uni[k]["m"] == "kr"]
    todo = [x for pair in __import__("itertools").zip_longest(qk, qu) for x in pair if x]
    done = 0

    def store(k, m):
        items[k] = {**m, "n": uni[k]["n"], "x": uni[k]["x"], "m": uni[k]["m"]}

    def failed(k, e):
        print("fund failed", k, str(e)[:120])
        items[k] = {"ts": int(time.time()), "n": uni[k]["n"], "x": uni[k]["x"], "m": uni[k]["m"], "err": 1,
                    **({"src": "dart", "dv": 2} if use_dart and uni[k]["m"] == "kr" else {})}

    # Korean names via DART: slow per call from GitHub's runners, so several companies run in parallel
    if use_dart and qk:
        from concurrent.futures import ThreadPoolExecutor, wait
        ex = ThreadPoolExecutor(5)
        futs = {ex.submit(fetch_kr, k, uni[k]): k for k in qk[:DART_BATCH]}
        fin_, _ = wait(futs, timeout=BUDGET * 0.6)
        for f in fin_:
            k = futs[f]
            try:
                store(k, f.result())
                done += 1
            except dart.DartLimit as e:
                print("fund:", e)
                use_dart = False
            except Exception as e:
                failed(k, e)
        ex.shutdown(wait=False, cancel_futures=True)
        print(f"fund dart {len(fin_)}/{len(futs)} in {time.time() - t0:.0f}s")
        todo = [k for k in qu]
    for k in todo[:BATCH]:
        if time.time() - t0 > BUDGET:
            break
        try:
            if use_dart and uni[k]["m"] == "kr":
                store(k, fetch_kr(k, uni[k]))
            else:
                store(k, fetch(uni[k]["y"]))
            done += 1
        except dart.DartLimit as e:
            print("fund:", e)
            use_dart = False
        except Exception as e:
            msg = str(e)
            failed(k, e)
            if "Rate" in msg or "Too Many" in msg:
                break
    lists = {"us": [], "kr": []}
    for k, m in items.items():
        if k not in uni or m.get("err"):
            continue
        sc, chips, ok, steady, shy = score(m)
        m["score"], m["chips"], m["shy"] = sc, chips, shy
        if ok:
            lists[uni[k]["m"]].append({"t": k, "n": m["n"], "x": m["x"], "score": sc, "steady": steady, "chips": chips,
                                       "opCagr": m.get("opCagr"), "divStreak": m.get("divStreak"), "dpsCagr5": m.get("dpsCagr5"),
                                       "shChg": m.get("shChg"), "shYears": m.get("shYears"), "roe": m.get("roe"),
                                       "shy": shy, "dy": m.get("dy"), "op": m.get("op"), "fin": m.get("fin")})
    qual = {mk: {z["t"]: z["n"] for z in lists[mk]} for mk in lists}  # every qualifying name, for monthly change alerts
    for mk in lists:
        lists[mk].sort(key=lambda z: (-z["steady"], -z["score"]))
        lists[mk] = lists[mk][:80]
    cov = {mk: sum(1 for k, v in items.items() if v.get("m") == mk and k in uni and not v.get("err")) for mk in ("us", "kr")}
    tot = {mk: sum(1 for v in uni.values() if v["m"] == mk) for mk in ("us", "kr")}
    try:
        pxs = price_snapshot(uni, prev)
        value = value_lists(items, uni, pxs.get("v", {}))
    except Exception as e:
        print("value list failed:", e)
        pxs, value = prev.get("px") or {}, prev.get("value") or {}
    os.makedirs(os.path.join(OUT, "data"), exist_ok=True)
    with open(os.path.join(OUT, "data", "fund.json"), "w", encoding="utf-8") as f:
        json.dump({"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "coverage": cov, "universe": tot,
                   "lists": lists, "qual": qual, "items": items, "px": pxs, "value": value,
                   "dart": sum(1 for k, v in items.items() if v.get("m") == "kr" and k in uni and v.get("src") == "dart" and not v.get("err"))}, f, ensure_ascii=False, separators=(",", ":"))
    for mk in lists:
        print("fund top", mk, [(z["t"], z["score"], z["steady"], z["chips"][:3]) for z in lists[mk][:6]])
    for k in os.environ.get("FUND_DEBUG", "086790,055550,105560,005930").split(","):
        m = items.get(k)
        if m:
            print("fund debug", k, m.get("n"), {x: m.get(x) for x in ("fin", "opUp", "opN", "opCagr", "divStreak", "shChg", "fcfPos", "fcfN", "roe", "score", "err")},
                  "qualified" if k in qual.get(m.get("m"), {}) else "not qualified")
    print("fund qualified", {mk: len(v) for mk, v in qual.items()})
    try:
        with open(os.path.join(OUT, "data", "screen.json"), encoding="utf-8") as f:
            scr = json.load(f)
        for mk in ("us", "kr"):
            pk = (scr.get("m", {}).get(mk) or {}).get("pick") or {}
            names = set(pk.get("allBuy", {})) | {x["t"] for x in pk.get("hp", [])}
            print("fund overlap", mk, [(t, qual[mk][t]) for t in names if t in qual.get(mk, {})])
    except Exception as e:
        print("overlap log failed:", e)
    src = {mk: sum(1 for k, v in items.items() if v.get("m") == mk and k in uni and v.get("src") == "dart") for mk in ("kr",)}
    print("fund refreshed", done, "coverage", cov, "of", tot, "listed", {k: len(v) for k, v in lists.items()}, "dart", src, "use_dart", use_dart)


if __name__ == "__main__":
    main()
