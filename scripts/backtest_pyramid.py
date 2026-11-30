"""Adding to winners (불타기) on entry signals vs the current exits. 2007-2026, production entries
(market switch on, KR volume check). All variants start with one unit and the 3-step stop (−5/−8/−12%,
a third at a time).

  현재: no adds; a third at +15%, a third at +30%, the rest 20% below the high
  A:    at +10% add half a unit; the whole position's stop then moves to break-even (average cost);
        a third at +30% (from the first price), the rest 20% below the high
  B:    add half a unit at the first new 20-day closing high once +5% up, a quarter unit at the next one
        once +15% up; stop to break-even after an add; a third at +30%, the rest 20% below the high
  A2/B2: same adds, keeping the current +15% / +30% take-profits
  A3:   add like A, no take-profit, the rest 20% below the high
Reported per first-unit capital (profit relative to the first buy) and per total capital put in.
Writes app/data/pickpyramid.json.
"""
import bisect
import json
import os
import sys
from datetime import datetime, timezone

import numpy as np

sys.path.insert(0, os.path.dirname(__file__))
import backtest_grid as G  # noqa: E402
import backtest_regime as RG  # noqa: E402
import backtest_volume as BV  # noqa: E402
import fetch_screen as FS  # noqa: E402

H = {"us": 252, "kr": G.MAXH}
VARIANTS = {
    "현재 (불타기 없음 · +15%/+30% 익절)": {"adds": [], "tps": [15, 30]},
    "A · +10% 절반 추가 → 평균단가 손절 · +30% 익절": {"adds": [("pct", 10, .5)], "tps": [30], "be": "avg"},
    "C · +10% 절반 추가 → 첫 매수가 손절 · +30% 익절": {"adds": [("pct", 10, .5)], "tps": [30], "be": "first"},
    "C2 · +10% 절반 추가 → 첫 매수가 손절 · +15%/+30% 익절": {"adds": [("pct", 10, .5)], "tps": [15, 30], "be": "first"},
    "C3 · +10% 절반 추가 → 첫 매수가 손절 · 익절 없이 고점 −20%": {"adds": [("pct", 10, .5)], "tps": [], "be": "first"},
    "D · +10% 절반 추가 → 3단계 손절 그대로 · +15%/+30% 익절": {"adds": [("pct", 10, .5)], "tps": [15, 30], "be": "none"},
    "E · 신고가마다 절반·1/4 추가 → 첫 매수가 손절 · +15%/+30% 익절": {"adds": [("hi20", 5, .5), ("hi20", 15, .25)], "tps": [15, 30], "be": "first"},
    "F · +15% 절반 추가 → 첫 매수가 손절 · +30% 익절": {"adds": [("pct", 15, .5)], "tps": [30], "be": "first"},
}
STOP_PCT = [5, 8, 12]
STOP_FRAC = [1 / 3, 1 / 2, 1.0]  # share of what is still held: a third of the original each time, then the rest
TP_FRAC = [1 / 3, 1 / 2]          # a third of the original at the first target, another third at the second


def simulate_pyr(b, i, rule):
    """(% of first-unit capital, % of total capital put in, days) or None."""
    v, h = rule["v"], rule["h"]
    if i + h > len(b) - 1:
        return None
    e = b[i][4]
    st = {"qty": 1.0, "cost": e, "real": 0.0, "inv": e}

    def sell(frac, px):
        q = st["qty"] * frac
        avg = st["cost"] / st["qty"]
        st["real"] += q * (px - avg)
        st["cost"] -= q * avg
        st["qty"] -= q

    def done(j):
        return st["real"] / e * 100, st["real"] / st["inv"] * 100, j - i
    adds, tps, ns, nt = list(v["adds"]), list(v["tps"]), 0, 0
    be, peak = False, e
    for j in range(i + 1, i + h + 1):
        o, hi, lo, c = b[j][1], b[j][2], b[j][3], b[j][4]
        if be:  # after an add: one stop for the whole position, at the average cost or at the first buy price
            lv = st["cost"] / st["qty"] if v.get("be", "avg") == "avg" else e
            if lo <= lv:
                sell(1.0, min(lv, o))
                return done(j)
        else:
            while ns < 3 and lo <= e * (1 - STOP_PCT[ns] / 100):
                sell(STOP_FRAC[ns], min(e * (1 - STOP_PCT[ns] / 100), o))
                ns += 1
                if st["qty"] <= 1e-9:
                    return done(j)
        peak = max(peak, hi)
        while adds and ns == 0:  # only add to a position that has not been stopped down
            kind, pct, u = adds[0]
            if kind == "pct" and hi >= e * (1 + pct / 100):
                px = max(e * (1 + pct / 100), o)
            elif kind == "hi20" and j >= 20 and c >= e * (1 + pct / 100) and c > max(x[4] for x in b[j - 20:j]):
                px = c
            else:
                break
            adds.pop(0)
            st["qty"] += u
            st["cost"] += u * px
            st["inv"] += u * px
            be = v.get("be", "avg") != "none"
        while tps and hi >= e * (1 + tps[0] / 100):
            pct = tps.pop(0)
            sell(TP_FRAC[min(nt, 1)], max(e * (1 + pct / 100), o))
            nt += 1
        if c < peak * 0.8:
            sell(1.0, c)
            return done(j)
    sell(1.0, b[i + h][4])
    return done(h + i)


def main():
    us, kr = FS.universes()
    out = {"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "variants": list(VARIANTS)}
    for key, items in (("us", us), ("kr", kr)):
        G.EXITS = [("hold63", {"h": 63})]  # collect needs one exit; the variants are simulated below
        px = RG.series(RG.IDX[key])
        fl = RG.features(px)
        fk = sorted(fl)

        def stf(d):
            k = bisect.bisect_right(fk, d) - 1
            return fl[fk[k]] if k >= 0 else None
        bars = BV.download(items)
        Fl, O = G.collect(bars)
        F = {k: np.array([f[k] for f in Fl]) for k in ("mp", "dd", "br", "ext", "atrp", "sepa", "brk", "pull")}
        V = BV.vol_features(bars, Fl)
        dt = np.array([f["d"] for f in Fl])
        gate = np.array([bool(stf(d) and (stf(d)["golden"] if key == "us" else stf(d)["mom3"])) for d in dt])
        volok = (V["rv5"] >= 1.3) if key == "kr" else np.ones(len(Fl), bool)
        with np.errstate(invalid="ignore"):
            m0 = G.mask_for(F, BV.ENTRIES[key]["trend"][0]) & gate & volok
        idx = {}
        for t, b in bars.items():
            idx[t] = {datetime.fromtimestamp(x[0], timezone.utc).date().isoformat(): n for n, x in enumerate(b)}
        sel = [n for n in np.where(m0)[0]]
        res = {}
        for name, v in VARIANTS.items():
            r1, r2, dd, dts = [], [], [], []
            for n in sel:
                f = Fl[n]
                i = idx[f["t"]].get(f["d"])
                if i is None:
                    continue
                z = simulate_pyr(bars[f["t"]], i, {"v": v, "h": H[key]})
                if z is None:
                    continue
                r1.append(z[0]); r2.append(z[1]); dd.append(z[2]); dts.append(f["d"])
            r1, r2, dts = np.array(r1), np.array(r2), np.array(dts)

            def summ(r, m=None):
                r = r if m is None else r[m]
                if not len(r):
                    return None
                return {"n": int(len(r)), "win": round(float((r > 0).mean() * 100), 1), "mean": round(float(r.mean()), 2),
                        "p10": round(float(np.percentile(r, 10)), 2), "big": round(float((r <= -10).mean() * 100), 1),
                        "avgLoss": round(float(r[r < 0].mean()), 2) if (r < 0).any() else 0.0}
            row = {"first": summ(r1), "total": summ(r2), "days": round(float(np.mean(dd)), 1) if dd else None,
                   "halves": {"2007-2016": summ(r1, dts < "2017"), "2017-2026": summ(r1, dts >= "2017")}}
            res[name] = row
            print(key, name, "first", row["first"], "| total", row["total"], "| days", row["days"],
                  "| halves", {k: (x and (x["win"], x["mean"])) for k, x in row["halves"].items()})
        out[key] = res
    with open("app/data/pickpyramid.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
