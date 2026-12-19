"""Portfolio backtest (US): 6 slots, day by day, with and without replacing holdings by new candidates.

Until now every test scored trades one by one. This one runs an account: candidates come from the same scan as
production (trend / high-prob entries, market switch = S&P 500 50MA > 200MA), ranked like the app's '오늘' list
(high-prob bonus, momentum percentile, stretched penalty; the fundamentals bonus is not available historically).
Each new position gets equity / 6. Costs: 0.07% fee + 0.10% slippage per side.

Exit sets
  simple (live AI account, 1 share): stop -8% (all), sold 20% below the high since buying (high-prob: 25%,
         plus 30-session time stop if not +3%), max hold 1y (high-prob 6m)
  staged: stop -5/-8/-12% 1/3 each, 1/3 at +15/+30% (high-prob +5/+10%), rest as above
Rotation variants (only when all slots are full, only while the market switch is on, best candidate first)
  see VARIANTS below.
Writes app/data/research_rotation.json
"""
import bisect
import json
import os
import sys
from collections import defaultdict
from datetime import datetime, timezone

import numpy as np

sys.path.insert(0, os.path.dirname(__file__))
import backtest_grid as G  # noqa: E402
import backtest_regime as RG  # noqa: E402
import backtest_volume as BV  # noqa: E402
import fetch_screen as FS  # noqa: E402

SLOTS, COST = 6, 0.0017
CLOSE_EXEC = False
TUNE = None  # simple-rule parameters for the tuning test: {"s": stop %, "g": trail %, "t": full take-profit % or None, "a": trail arms after +a%}
NEXT_OPEN = False
ATRF = None  # entry filter on ATR%: {"m": "skip"|"half", "x": ATR% threshold}
EARN, EDATES = None, {}  # entry filter on the next earnings report: {"m": "skip"|"half", "n": calendar days}; EDATES[t] = (first known, sorted iso dates)
NOISE, RNG = 0.0, np.random.default_rng(0)  # random rank jitter to measure path luck
JIT = None  # fixed jitter per (date, ticker), so every rule faces the same luck
SELL_OPEN = False  # rotation / switch-off sales fill at the next open (like the buys), not at the signal close
SECT, _CACHE = {}, {}
HALVES = (("2008–2016", "2008-01-01", "2016-12-31"), ("2017–2026", "2017-01-01", "2026-12-31"))

VARIANTS = {"기준: 교체 없음": {}}
VARIANTS["A 최하위 수익 종목 → 1위 후보 (매번)"] = {"rot": "worst", "every": 1}
VARIANTS["A 최하위 수익 종목 → 1위 후보 (주 1회)"] = {"rot": "worst", "every": 5}
VARIANTS["A 최하위 수익 종목 → 1위 후보 (월 1회)"] = {"rot": "worst", "every": 21}
for n in (10, 20, 40, 60):
    for x in (0, 3, 5):
        VARIANTS[f"B {n}일 이상 보유 & +{x}% 미만만 교체"] = {"rot": "stale", "n": n, "x": x, "every": 1}
for m in (0.5, 1.0, 2.0):
    VARIANTS[f"C 후보 점수가 +{m} 이상 높을 때 교체"] = {"rot": "rank", "m": m, "every": 1}
VARIANTS["D 50일선 아래로 꺾인 종목 → 후보 (후보 있을 때)"] = {"rot": "ma50", "every": 1}
VARIANTS["D' 50일선 아래면 후보 없어도 매도"] = {"rot": "ma50", "every": 1, "force": True}
VARIANTS["E 손실 중(−3% 미만) 종목만 교체"] = {"rot": "loss", "x": -3, "every": 1}
VARIANTS["F B(20일,+3%) + 주 1회 제한"] = {"rot": "stale", "n": 20, "x": 3, "every": 5}
VARIANTS["F B(40일,+5%) + 월 1회 제한"] = {"rot": "stale", "n": 40, "x": 5, "every": 21}


def rank_of(f):
    st = f["atrp"] > 0 and f["ext"] / f["atrp"] >= 5
    return (2 if f["kind"] == "hp" else 0) + f["mp"] / 100 + (-1.5 if st else 0.5)


def run(bars, cands, gate, exitset, v, dates):
    if _CACHE.get("id") != id(bars):
        _CACHE.update(id=id(bars), idx={k: {x[0]: i for i, x in enumerate(b)} for k, b in bars.items()},
                      css={k: np.concatenate([[0], np.cumsum([x[4] for x in b])]) for k, b in bars.items()})
    idx, css = _CACHE["idx"], _CACHE["css"]
    cash, pos, trades, curve, last_rot, buys = 1.0, {}, [], [], -999, []

    def sell_px(k, j):
        return bars[k][j + 1][1] if SELL_OPEN and j + 1 < len(bars[k]) else bars[k][j][4]
    for di, ts in enumerate(dates):
        d = datetime.fromtimestamp(ts, timezone.utc).date().isoformat()
        # 1) exits on today's bar
        for k in list(pos):
            p = pos[k]
            i = idx[k].get(ts)
            if i is None:
                continue
            o, hi, lo, c = bars[k][i][1:5]
            p["days"] += 1
            sold = []
            opened = []
            if CLOSE_EXEC:
                if p.get("pend"):  # sell at today's open what yesterday's close triggered
                    for fr, why in p.pop("pend"):
                        fr = min(fr, p["left"])
                        opened.append((o, fr, why))
                        p["left"] -= fr
                hi = lo = c  # levels are judged on the close only
            if p["left"] <= 1e-9:
                pass
            elif exitset == "staged":
                while p["stops"] and lo <= p["stops"][0][0]:
                    lv, fr = p["stops"].pop(0)
                    sold.append((min(lv, o), min(fr, p["left"]) if p["stops"] else p["left"], "손절"))
                    p["left"] -= sold[-1][1]
                while p["left"] > 1e-9 and p["tps"] and hi >= p["tps"][0][0]:
                    lv, fr = p["tps"].pop(0)
                    sold.append((max(lv, o), min(fr, p["left"]), "익절"))
                    p["left"] -= sold[-1][1]
            elif TUNE:
                if lo <= p["e"] * (1 - TUNE["s"] / 100):
                    sold.append((min(p["e"] * (1 - TUNE["s"] / 100), o), p["left"], "손절"))
                    p["left"] = 0
                elif TUNE["t"] and hi >= p["e"] * (1 + TUNE["t"] / 100):
                    sold.append((max(p["e"] * (1 + TUNE["t"] / 100), o), p["left"], "익절"))
                    p["left"] = 0
            elif lo <= p["e"] * 0.92:
                sold.append((min(p["e"] * 0.92, o), p["left"], "손절"))
                p["left"] = 0
            p["pk"] = max(p["pk"], hi)
            if p["left"] > 1e-9:
                g = 0.25 if p["kind"] == "hp" else 0.20
                armed = True
                if TUNE and exitset == "simple":
                    g = (TUNE.get("h", TUNE["g"]) if p["kind"] == "hp" else TUNE["g"]) / 100
                    armed = p["pk"] >= p["e"] * (1 + TUNE["a"] / 100)
                why = ("보호선" if armed and c < p["pk"] * (1 - g) else
                       "시간" if p["kind"] == "hp" and p["days"] == 30 and c < p["e"] * 1.03 else
                       "만기" if p["days"] >= (126 if p["kind"] == "hp" else 252) else "")
                if not why and v.get("rot") == "ma50" and v.get("force") and i >= 50 and c < (css[k][i + 1] - css[k][i - 49]) / 50:
                    why = "50일선"
                if why:
                    sold.append((c, p["left"], why))
                    p["left"] = 0
            if CLOSE_EXEC:  # today's triggers wait for tomorrow's open; they are still held tonight
                for _, fr, why in sold:
                    p["left"] += fr
                    p.setdefault("pend", []).append((fr, why))
                sold = []
            sold = opened + sold
            for px, fr, _ in sold:
                cash += p["q"] * fr * px * (1 - COST)
                p["got"] += p["q"] * fr * px * (1 - COST)
            if p["left"] <= 1e-9:
                trades.append({"d0": p["d0"], "d1": d, "ret": (p["got"] / p["cost"] - 1) * 100, "kind": p["kind"]})
                del pos[k]

        def mark():
            v_ = cash
            for k_, p_ in pos.items():
                j = idx[k_].get(ts)
                px_ = bars[k_][j][4] if j is not None else p_["lastc"]
                p_["lastc"] = px_
                v_ += p_["q"] * p_["left"] * px_
            return v_

        eq = mark()
        if v.get("gexit") and pos and not gate(d):
            for k_ in list(pos):
                p_ = pos.pop(k_)
                j = idx[k_].get(ts)
                c_ = sell_px(k_, j) if j is not None else p_["lastc"]
                cash += p_["q"] * p_["left"] * c_ * (1 - COST)
                p_["got"] += p_["q"] * p_["left"] * c_ * (1 - COST)
                trades.append({"d0": p_["d0"], "d1": d, "ret": (p_["got"] / p_["cost"] - 1) * 100, "kind": p_["kind"]})
        # 2) entries / rotation on scan days while the switch is on
        cl = [f for f in cands.get(d, []) if f["t"] not in pos and idx[f["t"]].get(ts) is not None]
        if cl and gate(d):
            jit = {f["t"]: JIT[(d, f["t"])] if JIT else NOISE * RNG.random() for f in cl}
            cl.sort(key=lambda f: -(f["rank"] + jit[f["t"]]))
            for f in cl:
                if v.get("sec") and sum(1 for k_ in pos if SECT.get(k_) == SECT.get(f["t"])) >= v["sec"]:
                    continue
                if v.get("new") and sum(1 for x_ in buys if x_ > di - 5) >= v["new"]:
                    break
                if len(pos) >= SLOTS:
                    rot = v.get("rot")
                    if not rot or di - last_rot < v.get("every", 1):
                        break
                    held = []
                    for k_, p_ in pos.items():
                        j = idx[k_].get(ts)
                        if j is None:
                            continue
                        c_ = bars[k_][j][4]
                        r_ = (c_ / p_["e"] - 1) * 100
                        ok = (rot == "worst" or (rot == "stale" and p_["days"] >= v["n"] and r_ < v["x"])
                              or (rot == "rank" and f["rank"] >= p_["rank"] + v["m"])
                              or (rot == "loss" and r_ < v["x"])
                              or (rot == "ma50" and j >= 50 and c_ < (css[k_][j + 1] - css[k_][j - 49]) / 50))
                        if ok:
                            held.append((r_ if rot != "rank" else p_["rank"], k_, sell_px(k_, j)))
                    if not held:
                        break
                    _, k_, c_ = min(held)
                    p_ = pos.pop(k_)
                    cash += p_["q"] * p_["left"] * c_ * (1 - COST)
                    p_["got"] += p_["q"] * p_["left"] * c_ * (1 - COST)
                    trades.append({"d0": p_["d0"], "d1": d, "ret": (p_["got"] / p_["cost"] - 1) * 100, "kind": p_["kind"], "rot": 1})
                    last_rot = di
                i = idx[f["t"]][ts]
                e = bars[f["t"]][i][4]
                if NEXT_OPEN:  # orders go in after the close and fill at the next session's open
                    if i + 1 >= len(bars[f["t"]]):
                        continue
                    e = bars[f["t"]][i + 1][1]
                if ATRF and ATRF["m"] == "skip" and f["atrp"] > ATRF["x"]:
                    continue
                near = False
                if EARN and f["t"] in EDATES:
                    k0, ed = EDATES[f["t"]]
                    if d >= k0:
                        j_ = bisect.bisect_right(ed, d)
                        near = j_ < len(ed) and (datetime.fromisoformat(ed[j_]) - datetime.fromisoformat(d)).days <= EARN["n"]
                if near and EARN["m"] == "skip":
                    continue
                half = f["st"] or (ATRF and ATRF["m"] == "half" and f["atrp"] > ATRF["x"]) or (near and EARN["m"] == "half")
                amt = min(eq / SLOTS * (0.5 if half else 1), cash)
                if amt <= eq * 0.02:
                    break
                cash -= amt
                buys.append(di)
                q = amt * (1 - COST) / e
                tp = (5, 10) if f["kind"] == "hp" else (15, 30)
                pos[f["t"]] = {"e": e, "q": q, "left": 1.0, "pk": e, "days": 0, "kind": f["kind"], "d0": d, "rank": f["rank"],
                               "cost": amt, "got": 0.0, "lastc": e,
                               "stops": [(e * .95, 1 / 3), (e * .92, 1 / 3), (e * .88, 1 / 3)],
                               "tps": [(e * (1 + tp[0] / 100), 1 / 3), (e * (1 + tp[1] / 100), 1 / 3)]}
        curve.append((d, mark(), len(pos)))
    return curve, trades


def summarize(curve, trades):
    out = {}
    for name, a, b in (("전체", "0000", "9999"),) + HALVES:
        cv = [(d, v, n) for d, v, n in curve if a <= d <= b]
        if len(cv) < 250:
            continue
        vals = np.array([v for _, v, _ in cv])
        yrs = len(cv) / 252
        peak = np.maximum.accumulate(vals)
        tr = [t for t in trades if a <= t["d1"] <= b]
        rr = np.array([t["ret"] for t in tr]) if tr else np.array([0.0])
        out[name] = {"cagr": round(((vals[-1] / vals[0]) ** (1 / yrs) - 1) * 100, 2), "mdd": round(float((vals / peak - 1).min() * 100), 1),
                     "trades": len(tr), "perYear": round(len(tr) / yrs, 1), "win": round(float((rr > 0).mean() * 100), 1),
                     "mean": round(float(rr.mean()), 2), "big": round(float((rr <= -10).mean() * 100), 1),
                     "rot": sum(1 for t in tr if t.get("rot")), "inv": round(float(np.mean([n for _, _, n in cv]) / SLOTS * 100), 0)}
    return out


def prep(bars):
    """Candidates by date for the current G.OFFSET (production features only; exits are simulated in the account loop)."""
    G.EXITS = [("x", {"h": 1})]
    G.simulate = lambda b, cs, i, atr, rule: (0.0, 1) if i + 1 < len(b) else None
    Fl, _ = G.collect(bars)
    F = {k: np.array([f[k] for f in Fl]) for k in ("mp", "dd", "br", "ext", "atrp", "sepa", "brk", "pull")}
    with np.errstate(invalid="ignore"):
        m_hp = G.mask_for(F, BV.ENTRIES["us"]["hp"][0])
        m_tr = G.mask_for(F, BV.ENTRIES["us"]["trend"][0])
    cands = defaultdict(list)
    for j, f in enumerate(Fl):
        kind = "hp" if m_hp[j] else "tr" if m_tr[j] else None
        if not kind:
            continue
        f = dict(f, kind=kind)
        f["st"] = kind == "tr" and f["atrp"] > 0 and f["ext"] / f["atrp"] >= 5
        f["rank"] = rank_of(f)
        cands[f["d"]].append(f)
    return cands


W = {}  # shared with the worker processes (fork)


def w_prep(o):
    G.OFFSET = o
    return dict(prep(W["bars"]))


def w_cfg(name):
    """One rule set over every scan start x luck seed; the first seed of each scan start has no jitter."""
    global NEXT_OPEN, SLOTS, TUNE, ATRF, EARN, JIT, SELL_OPEN
    c = W["cfgs"][name]
    NEXT_OPEN, SLOTS, SELL_OPEN = True, 6, True
    TUNE, ATRF, EARN = c.get("tune"), c.get("atr"), c.get("earn")
    gt = W["gates"][c.get("gate", "golden")]
    out = []
    for o, cands in enumerate(W["cands"]):
        for sd in range(W["seeds"]):
            JIT = W["jit"][o][sd]
            s = summarize(*run(W["bars"], cands, gt, c.get("ex", "simple"), c.get("v", {}), W["dates"]))
            out.append({h: [s[h][k] for k in ("cagr", "mdd", "win", "big", "perYear")] for h in s})
    return name, out


def phase_test(bars, us, px, dates):
    """Every finalist again, averaged over the 3 possible scan starts x luck seeds (a single run swings too much to rank rules)."""
    import csv
    import io
    import multiprocessing as mp
    import time
    for r in csv.DictReader(io.StringIO(FS.get(FS.SP500_CSV).decode("utf-8"))):
        SECT[r["Symbol"].strip()] = r.get("GICS Sector") or "?"
    for k in bars:
        SECT.setdefault(k, "NDX")
    fl = RG.features(px)
    fk = sorted(fl)

    def mk(fn):
        ok_ = [bool(fn(fl[x])) for x in fk]

        def g(d):
            k = bisect.bisect_right(fk, d) - 1
            return k >= 0 and ok_[k]
        return g
    W.update(bars=bars, dates=dates, seeds=int(os.environ.get("SEEDS", "10")),
             gates={"golden": mk(lambda f: f["golden"]), "both": mk(lambda f: f["golden"] and f["above200"]), "a200": mk(lambda f: f["above200"])})
    check = os.environ.get("PHASE_TEST") == "3"  # second look at the finalists: fresh luck seeds and neighbouring values
    cl_ = np.array([v for _, v in px])
    cs_ = np.concatenate([[0], np.cumsum(cl_)])
    di_ = {d: i for i, (d, _) in enumerate(px)}
    for n_ in (100, 150, 200, 250):
        ab = {d: cl_[di_[d]] > (cs_[di_[d] + 1] - cs_[di_[d] + 1 - n_]) / n_ for d in fk}
        okn = [bool(fl[d]["golden"] and ab[d]) for d in fk]
        W["gates"][f"g{n_}"] = lambda d, okn=okn: (lambda k: k >= 0 and okn[k])(bisect.bisect_right(fk, d) - 1)
    ctx = mp.get_context("fork")
    with ctx.Pool(3) as p:
        W["cands"] = p.map(w_prep, range(G.STEP))
    print("candidates per scan start", [sum(len(x) for x in c.values()) for c in W["cands"]], flush=True)
    W["jit"] = []
    for o, cands in enumerate(W["cands"]):
        rng = np.random.default_rng((900 if check else 100) + o)
        keys = sorted((d, f["t"]) for d, x in cands.items() for f in x)
        W["jit"].append([dict.fromkeys(keys, 0.0)] + [dict(zip(keys, 0.3 * rng.random(len(keys)))) for _ in range(W["seeds"] - 1)])
    B = lambda n, x: {"rot": "stale", "n": n, "x": x, "every": 1}
    T = lambda s, g, t, a=0: {"s": s, "g": g, "h": g + 5, "t": t, "a": a}
    base = "기준(1주 규칙)"
    C = {base: {}}
    for s_ in (5, 6, 8, 10):
        for g_ in (10, 12, 15, 20):
            for t_ in (None, 15, 20, 30):
                for a_ in (0, 10):
                    C[f"손절−{s_} 보호선−{g_} 익절{'+' + str(t_) if t_ else '없음'}{' 보호선+10%후' if a_ else ''}"] = {"tune": T(s_, g_, t_, a_)}
    for n_, x_ in ((10, 0), (10, 3), (20, 0), (20, 3)):
        C[f"기준 + 교체B {n_}일 +{x_}%"] = {"v": B(n_, x_)}
        C[f"손절−8 보호선−15 익절없음 + 교체B {n_}일 +{x_}%"] = {"tune": T(8, 15, None), "v": B(n_, x_)}
        C[f"손절−6 보호선−20 익절없음 + 교체B {n_}일 +{x_}%"] = {"tune": T(6, 20, None), "v": B(n_, x_)}
    for x_ in (3, 4, 5):
        C[f"기준 + ATR {x_}% 초과 건너뛰기"] = {"atr": {"m": "skip", "x": x_}}
        C[f"기준 + ATR {x_}% 초과 절반"] = {"atr": {"m": "half", "x": x_}}
    if os.environ.get("PHASE_TEST") == "2":
        import yfinance as yf
        tk = sorted({f["t"] for c in W["cands"] for x in c.values() for f in x})
        for t_ in tk:
            for _ in range(2):
                try:
                    df = yf.Ticker(us[t_]["y"]).get_earnings_dates(limit=100)
                    ds = sorted({ix.date().isoformat() for ix in df.index}) if df is not None and len(df) else []
                    if ds:
                        EDATES[t_] = (ds[0], ds)
                    break
                except Exception as e:
                    print("earn fail", t_, str(e)[:80], flush=True)
                    time.sleep(3)
            time.sleep(0.3)
        print("earnings tickers", len(EDATES), "of", len(tk), flush=True)
        for n_ in (3, 7, 14):
            C[f"기준 + 실적 {n_}일 이내 건너뛰기"] = {"earn": {"m": "skip", "n": n_}}
    for n_ in (1, 2, 3):
        C[f"기준 + 같은 업종 최대 {n_}종목"] = {"v": {"sec": n_}}
        C[f"기준 + 새 매수 5거래일에 {n_}종목까지"] = {"v": {"new": n_}}
    C["기준 + 교체B 10일 +0% + 같은 업종 최대 2종목"] = {"v": dict(B(10, 0), sec=2)}
    for g_, lab in (("golden", "50>200"), ("both", "50>200 & 지수 200일선 위"), ("a200", "지수 200일선 위")):
        if g_ != "golden":
            C[f"스위치 {lab}"] = {"gate": g_}
        C[f"스위치 {lab} + 꺼지면 전량 매도"] = {"gate": g_, "v": {"gexit": 1}}
        C[f"스위치 {lab} + 꺼지면 전량 매도 + 교체B 10일 +0%"] = {"gate": g_, "v": dict(B(10, 0), gexit=1)}
    C["3단계 규칙(3주 이상)"] = {"ex": "staged"}
    C["3단계 규칙(3주 이상) + 교체B 10일 +0%"] = {"ex": "staged", "v": B(10, 0)}
    if check:
        C = {base: {}, "기준 + 교체B 10일 +0%": {"v": B(10, 0)}}
        for x_ in (2, 2.5, 3, 3.5, 4):
            C[f"기준 + ATR {x_}% 초과 건너뛰기"] = {"atr": {"m": "skip", "x": x_}}
        for n_ in (100, 150, 200, 250):
            C[f"스위치 50>200 & 지수 {n_}일선 위"] = {"gate": f"g{n_}"}
        for x_ in (2.5, 3, 3.5):
            C[f"스위치 50>200 & 지수 200일선 위 + ATR {x_}% 초과 건너뛰기"] = {"gate": "g200", "atr": {"m": "skip", "x": x_}}
        C["스위치 50>200 & 지수 200일선 위 + 교체B 10일 +0%"] = {"gate": "g200", "v": B(10, 0)}
    W["cfgs"] = C
    raw = {}
    _CACHE.clear()
    run(bars, {}, W["gates"]["golden"], "simple", {}, dates[:2])  # fill the index cache once before forking
    with ctx.Pool(os.cpu_count()) as p:
        for n, o in p.imap_unordered(w_cfg, list(C)):
            raw[n] = o
            print("done", len(raw), len(C), n, flush=True)
    H = ["전체"] + [h for h, _, _ in HALVES]
    A = {n: {h: np.array([x[h] for x in o]) for h in H} for n, o in raw.items()}
    rows = {}
    for n in C:
        r = {}
        for h in H:
            a, b = A[n][h], A[base][h]
            md = np.median(a, axis=0)
            r[h] = {"cagr": round(float(md[0]), 2), "cagrP20": round(float(np.percentile(a[:, 0], 20)), 2), "mdd": round(float(md[1]), 1),
                    "mddP20": round(float(np.percentile(a[:, 1], 20)), 1), "win": round(float(md[2]), 1), "big": round(float(md[3]), 1),
                    "perYear": round(float(md[4]), 1), "dCagr": round(float(np.median(a[:, 0] - b[:, 0])), 2),
                    "dMdd": round(float(np.median(a[:, 1] - b[:, 1])), 1), "pCagr": round(float((a[:, 0] > b[:, 0]).mean() * 100)),
                    "pMdd": round(float((a[:, 1] > b[:, 1]).mean() * 100)),
                    "byStart": [[round(float(z), 1) for z in np.median(q[:, :2], axis=0)] for q in np.split(a, G.STEP)]}
        r["pass"] = all(r[h]["cagr"] > rows.get(base, r)[h]["cagr"] and r[h]["mdd"] >= rows.get(base, r)[h]["mdd"]
                        and r[h]["big"] <= rows.get(base, r)[h]["big"] for h in H[1:])
        rows[n] = r
        print("phase", "PASS" if r["pass"] else "-", n, {h: tuple(r[h][k] for k in ("cagr", "mdd", "win", "big", "dCagr", "dMdd", "pCagr", "pMdd")) for h in H}, flush=True)
    print("base by scan start", {h: rows[base][h]["byStart"] for h in H}, flush=True)
    return rows


def main():
    us, _ = FS.universes()
    bars = BV.download(us)
    print("bars", len(bars), flush=True)
    if os.environ.get("PHASE_TEST"):
        ref = max(bars, key=lambda k: len(bars[k]))
        dates = [x[0] for x in bars[ref]][260:]
        px = RG.series(RG.IDX["us"])
        d0 = datetime.fromtimestamp(dates[0], timezone.utc).date().isoformat()
        res = {"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "note": "중앙값: 훑는 시작일 3가지 x 순위 흔들기",
               "spx": summarize([(d, v, 0) for d, v in px if d >= d0], []), "rows": phase_test(bars, us, px, dates)}
        with open(f"app/data/research_{datetime.now(timezone.utc).date().isoformat()}{'b' if os.environ['PHASE_TEST'] == '3' else ''}.json", "w", encoding="utf-8") as f:
            json.dump(res, f, ensure_ascii=False, indent=1)
        return
    cands = prep(bars)
    print("candidates", sum(len(x) for x in cands.values()), "days", len(cands), flush=True)
    px = RG.series(RG.IDX["us"])
    fl = RG.features(px)
    fk = sorted(fl)

    def gate(d):
        k = bisect.bisect_right(fk, d) - 1
        return k >= 0 and fl[fk[k]]["golden"]
    ref = max(bars, key=lambda k: len(bars[k]))
    dates = [x[0] for x in bars[ref]][260:]
    # S&P 500 buy-and-hold for reference
    spx = [(d, v) for d, v in px if d >= datetime.fromtimestamp(dates[0], timezone.utc).date().isoformat()]
    res = {"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "spx": summarize([(d, v, 0) for d, v in spx], []),
           "rows": {}}
    global SLOTS, CLOSE_EXEC, NEXT_OPEN, TUNE, ATRF, NOISE, RNG, EARN, EDATES
    if os.environ.get("EARN_TEST"):  # skip / halve new buys when an earnings report is due within n calendar days; live 1-share rule, next-open entries
        NEXT_OPEN, SLOTS = True, 6
        import time
        import yfinance as yf
        tk = sorted({f["t"] for x in cands.values() for f in x})
        for n_, t_ in enumerate(tk):
            for _ in range(2):
                try:
                    df = yf.Ticker(us[t_]["y"]).get_earnings_dates(limit=100)
                    ds = sorted({ix.date().isoformat() for ix in df.index}) if df is not None and len(df) else []
                    if ds:
                        EDATES[t_] = (ds[0], ds)
                    break
                except Exception as e:
                    print("earn fail", t_, str(e)[:80], flush=True)
                    time.sleep(3)
            time.sleep(0.4)
            if n_ % 100 == 0:
                print("earn", n_, len(tk), len(EDATES), flush=True)
        H = [h for h, _, _ in HALVES]
        allc = [(d_, f["t"]) for d_, x in cands.items() for f in x]
        cov = {h: round(100 * float(np.mean([t_ in EDATES and EDATES[t_][0] <= d_ for d_, t_ in allc if a <= d_ <= b])), 1) for h, a, b in HALVES}
        print("earnings tickers", len(EDATES), "of", len(tk), "candidate coverage %", cov, flush=True)
        cfgs = {"기준(현재 1주 규칙)": None, "실적 3일 이내 매수 건너뛰기": {"m": "skip", "n": 3}, "실적 7일 이내 매수 건너뛰기": {"m": "skip", "n": 7},
                "실적 14일 이내 매수 건너뛰기": {"m": "skip", "n": 14}, "실적 7일 이내 절반만 매수": {"m": "half", "n": 7},
                "실적 14일 이내 절반만 매수": {"m": "half", "n": 14}}
        rows = {}
        for name, ev in cfgs.items():
            EARN, TUNE, ATRF, NOISE = ev, None, None, 0.0
            curve, trades = run(bars, cands, gate, "simple", {}, dates)
            r = summarize(curve, trades)
            js = []
            for sd in range(10):
                NOISE, RNG = 0.3, np.random.default_rng(sd)
                c2, t2 = run(bars, cands, gate, "simple", {}, dates)
                js.append(summarize(c2, t2))
            r["jit"] = {h: {"cagrMed": round(float(np.median([j[h]["cagr"] for j in js])), 2),
                            "cagrP20": round(float(np.percentile([j[h]["cagr"] for j in js], 20)), 2),
                            "mddMed": round(float(np.median([j[h]["mdd"] for j in js])), 1),
                            "mddP20": round(float(np.percentile([j[h]["mdd"] for j in js], 20)), 1),
                            "bigMed": round(float(np.median([j[h]["big"] for j in js])), 1),
                            "winMed": round(float(np.median([j[h]["win"] for j in js])), 1)} for h in ["전체"] + H}
            rows[name] = r
            print("earn", name, "| raw", {h: (r[h]["cagr"], r[h]["mdd"], r[h]["win"], r[h]["big"]) for h in ["전체"] + H},
                  "| jit", {h: (q["cagrMed"], q["cagrP20"], q["mddMed"], q["mddP20"], q["winMed"], q["bigMed"]) for h, q in r["jit"].items()}, flush=True)
        res["rows"], res["coverage"] = rows, cov
        with open("app/data/research_2026-12-12.json", "w", encoding="utf-8") as f:
            json.dump(res, f, ensure_ascii=False, indent=1)
        return
    if os.environ.get("ROBUST_TEST"):  # exact live rule as base, tuned sets with the hp +5 gap, ATR entry filter; each run 1 + 12 jittered seeds
        NEXT_OPEN, SLOTS = True, 6
        at = np.array([f["atrp"] for x in cands.values() for f in x])
        print("candidate ATR% pct 25/50/75/90", [round(float(np.percentile(at, q)), 2) for q in (25, 50, 75, 90)], flush=True)
        cfgs = {"기준(현재 1주 규칙)": (None, {}, None)}
        for s_, g_, t_ in ((8, 15, 15), (8, 12, 15), (8, 10, 20), (8, 15, None), (6, 12, None), (6, 15, None), (8, 20, 15), (8, 12, 20), (8, 10, 15)):
            cfgs[f"손절−{s_} 보호선−{g_}(고확률−{g_ + 5}) 익절{'+' + str(t_) if t_ else '없음'}"] = ({"s": s_, "g": g_, "h": g_ + 5, "t": t_, "a": 0}, {}, None)
        for nn, xx in ((10, 0), (10, 3), (20, 0), (20, 3)):
            cfgs[f"기준 + 교체B {nn}일 +{xx}%"] = (None, {"rot": "stale", "n": nn, "x": xx, "every": 1}, None)
            cfgs[f"손절−8 보호선−15 익절+15 + 교체B {nn}일 +{xx}%"] = ({"s": 8, "g": 15, "h": 20, "t": 15, "a": 0}, {"rot": "stale", "n": nn, "x": xx, "every": 1}, None)
        for m_ in ("skip", "half"):
            for x_ in (3, 4, 5):
                cfgs[f"기준 + ATR {x_}% 초과 {'건너뛰기' if m_ == 'skip' else '절반'}"] = (None, {}, {"m": m_, "x": x_})
        H = [h for h, _, _ in HALVES]
        rows = {}
        for name, (tu, v, af) in cfgs.items():
            TUNE, ATRF = tu, af
            NOISE = 0.0
            curve, trades = run(bars, cands, gate, "simple", v, dates)
            r = summarize(curve, trades)
            js = []
            for sd in range(12):
                NOISE, RNG = 0.3, np.random.default_rng(sd)
                c2, t2 = run(bars, cands, gate, "simple", v, dates)
                js.append(summarize(c2, t2))
            r["jit"] = {h: {"cagrMed": round(float(np.median([j[h]["cagr"] for j in js])), 2),
                            "cagrP20": round(float(np.percentile([j[h]["cagr"] for j in js], 20)), 2),
                            "mddMed": round(float(np.median([j[h]["mdd"] for j in js])), 1),
                            "mddP20": round(float(np.percentile([j[h]["mdd"] for j in js], 20)), 1),
                            "bigMed": round(float(np.median([j[h]["big"] for j in js])), 1),
                            "winMed": round(float(np.median([j[h]["win"] for j in js])), 1)} for h in ["전체"] + H}
            rows[name] = r
            print("robust", name, "| raw", {h: (r[h]["cagr"], r[h]["mdd"], r[h]["win"], r[h]["big"]) for h in ["전체"] + H},
                  "| jit", {h: (q["cagrMed"], q["cagrP20"], q["mddMed"], q["mddP20"], q["winMed"], q["bigMed"]) for h, q in r["jit"].items()}, flush=True)
        res["rows"] = rows
        with open("app/data/research_2026-12-05.json", "w", encoding="utf-8") as f:
            json.dump(res, f, ensure_ascii=False, indent=1)
        return
    if os.environ.get("GATE_TEST"):  # market switch variants on the live setup (1-share rule + rotation B, next-open entries)
        NEXT_OPEN, SLOTS = True, 6
        G_ = {
            "현재: 50일선>200일선": lambda f: f["golden"],
            "지수 200일선 위": lambda f: f["above200"],
            "50>200 그리고 지수 200일선 위": lambda f: f["golden"] and f["above200"],
            "50>200 그리고 고점 −10% 이내": lambda f: f["golden"] and f["dd10"],
            "지수 3개월 상승": lambda f: f["mom3"],
            "50>200 그리고 3개월 상승": lambda f: f["golden"] and f["mom3"],
        }
        rows = {}
        for gname, fn in G_.items():
            def g2(d, fn=fn):
                k = bisect.bisect_right(fk, d) - 1
                return k >= 0 and fn(fl[fk[k]])
            for vname, v in (("교체B", {"rot": "stale", "n": 10, "x": 0, "every": 1}),
                             ("교체B+꺼지면 전량매도", {"rot": "stale", "n": 10, "x": 0, "every": 1, "gexit": 1})):
                curve, trades = run(bars, cands, g2, "simple", v, dates)
                r = summarize(curve, trades)
                rows[f"{gname}|{vname}"] = r
                a_ = r["전체"]
                on = sum(1 for d_ in fk if fn(fl[d_])) / len(fk) * 100
                print("gate", gname, "|", vname, "CAGR", a_["cagr"], "MDD", a_["mdd"], "win", a_["win"], "mean", a_["mean"], "inv", a_["inv"],
                      "on%", round(on), {h: (r[h]["cagr"], r[h]["mdd"]) for h, _, _ in HALVES if h in r}, flush=True)
        res["rows"] = rows
        with open("app/data/research_gate.json", "w", encoding="utf-8") as f:
            json.dump(res, f, ensure_ascii=False, indent=1)
        return
    if os.environ.get("TUNE_TEST"):  # 1-share rule tuning (intraday stops via broker orders, next-open entries, 6 slots)
        NEXT_OPEN, SLOTS = True, 6
        grid = [{"s": 8, "g": 20, "t": None, "a": 0}]
        for s_ in (5, 6, 8, 10):
            for g_ in (10, 12, 15, 20):
                for t_ in (None, 15, 20, 30):
                    grid.append({"s": s_, "g": g_, "t": t_, "a": 0})
        for s_ in (6, 8):
            for g_ in (10, 12, 15, 20):
                for t_ in (None, 20):
                    grid.append({"s": s_, "g": g_, "t": t_, "a": 10})
        lab = lambda P: f"손절−{P['s']} 보호선−{P['g']} 익절{'+' + str(P['t']) if P['t'] else '없음'}{' 보호선+10%후' if P['a'] else ''}"
        rows = {}
        for P in grid:
            if lab(P) in rows:
                continue
            TUNE = P
            curve, trades = run(bars, cands, gate, "simple", {}, dates)
            rows[lab(P)] = summarize(curve, trades)
        base = rows[lab(grid[0])]
        H = [h for h, _, _ in HALVES]

        def ok(r):
            return all(r[h]["cagr"] >= base[h]["cagr"] - 0.3 and r[h]["mdd"] >= base[h]["mdd"] for h in H) and r["전체"]["big"] <= base["전체"]["big"]
        def show(n, r):
            a_ = r["전체"]
            print("tune", n, "CAGR", a_["cagr"], "MDD", a_["mdd"], "win", a_["win"], "mean", a_["mean"], "big", a_["big"], "/yr", a_["perYear"],
                  {h: (r[h]["cagr"], r[h]["mdd"]) for h in H}, flush=True)
        show("BASE " + lab(grid[0]), base)
        good = sorted([(r["전체"]["mdd"], r["전체"]["cagr"], n) for n, r in rows.items() if ok(r)], reverse=True)
        print("passing", len(good), "of", len(rows), flush=True)
        for _, _, n in good[:12]:
            show(n, rows[n])
        top_cagr = sorted(rows.items(), key=lambda x: -x[1]["전체"]["cagr"])[:5]
        top_mdd = sorted(rows.items(), key=lambda x: -x[1]["전체"]["mdd"])[:5]
        for n, r in top_cagr:
            show("TOPCAGR " + n, r)
        for n, r in top_mdd:
            show("TOPMDD " + n, r)
        # rotation B on the three best passing sets (or the three lowest-drawdown sets)
        picks = [n for _, _, n in good[:3]] or [n for n, _ in top_mdd[:3]]
        byname = {lab(P): P for P in grid}
        for n in picks:
            TUNE = byname[n]
            for nn, xx in ((10, 0), (10, 3), (20, 0), (20, 3)):
                curve, trades = run(bars, cands, gate, "simple", {"rot": "stale", "n": nn, "x": xx, "every": 1}, dates)
                r = summarize(curve, trades)
                rows[f"{n} + 교체B {nn}일 +{xx}%"] = r
                show(f"ROT {n} + B{nn}/{xx}", r)
        res["rows"] = rows
        with open("app/data/research_tune.json", "w", encoding="utf-8") as f:
            json.dump(res, f, ensure_ascii=False, indent=1)
        return
    if os.environ.get("EXEC_TEST"):
        NEXT_OPEN = True  # intraday levels (stop orders) vs close-judged, next-open fills (fractional orders)
        for n, ex, ce in ((6, "staged", False), (6, "staged", True), (6, "simple", False), (6, "simple", True),
                          (4, "staged", True), (3, "staged", True), (6, "simple|B10", False), (6, "simple|B10", True)):
            SLOTS, CLOSE_EXEC = n, ce
            e_, v_ = (ex.split("|")[0], VARIANTS["B 10일 이상 보유 & +0% 미만만 교체"]) if "|" in ex else (ex, {})
            curve, trades = run(bars, cands, gate, e_, v_, dates)
            s = summarize(curve, trades)
            res["rows"][f"{n}|{ex}|{'close' if ce else 'intraday'}"] = s
            a = s.get("전체", {})
            print("exec", n, ex, "종가판단-다음날시가" if ce else "장중-즉시", "CAGR", a.get("cagr"), "MDD", a.get("mdd"), "win", a.get("win"),
                  "mean", a.get("mean"), "big", a.get("big"), {h: (s[h]["cagr"], s[h]["mdd"]) for h, _, _ in HALVES if h in s}, flush=True)
        with open("app/data/research_exec.json", "w", encoding="utf-8") as f:
            json.dump(res, f, ensure_ascii=False, indent=1)
        return
    sl_list = [int(x) for x in os.environ.get("SLOTS_LIST", "").split(",") if x]
    if sl_list:  # position-count check: baseline (and the best rotation) at several slot counts
        for n in sl_list:
            SLOTS = n
            for ex, name in (("staged", "기준: 교체 없음"), ("simple", "기준: 교체 없음"), ("simple", "B 10일 이상 보유 & +0% 미만만 교체")):
                curve, trades = run(bars, cands, gate, ex, VARIANTS[name], dates)
                s = summarize(curve, trades)
                res["rows"][f"{n}|{ex}|{name}"] = s
                a = s.get("전체", {})
                print(f"slots{n}", ex, name, "CAGR", a.get("cagr"), "MDD", a.get("mdd"), "win", a.get("win"), "mean", a.get("mean"),
                      "inv", a.get("inv"), {h: (s[h]["cagr"], s[h]["mdd"]) for h, _, _ in HALVES if h in s}, flush=True)
        with open("app/data/research_slots.json", "w", encoding="utf-8") as f:
            json.dump(res, f, ensure_ascii=False, indent=1)
        return
    for ex in ("simple", "staged"):
        for name, v in VARIANTS.items():
            if ex == "staged" and v and not name.startswith(("B 20일 이상 보유 & +3%", "B 40일 이상 보유 & +5%", "A 최하위 수익 종목 → 1위 후보 (주 1회)", "D 50일선")):
                continue
            curve, trades = run(bars, cands, gate, ex, v, dates)
            s = summarize(curve, trades)
            res["rows"][f"{ex}|{name}"] = s
            a = s.get("전체", {})
            print(ex, name, "CAGR", a.get("cagr"), "MDD", a.get("mdd"), "n", a.get("trades"), "/yr", a.get("perYear"), "win", a.get("win"),
                  "mean", a.get("mean"), "big", a.get("big"), "rot", a.get("rot"), "inv", a.get("inv"),
                  {h: (s[h]["cagr"], s[h]["mdd"]) for h, _, _ in HALVES if h in s}, flush=True)
    print("SPX", res["spx"], flush=True)
    with open("app/data/research_rotation.json", "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
