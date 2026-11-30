"""Staged stops: sell part of the position at a 1st (and 2nd) stop, the rest at the final stop.

Same entries as production (high-prob and entry signals, market switch on, KR volume check),
2007-2026, scored per market against the current single stop:
  US trend: 4xATR stop + close below the 200-day line, max 1 year
  KR trend: 3xATR stop + close below the 50-day line, max 6 months
  high-prob (both): +5% target, 3xATR stop, max 6 months
Each variant keeps the line-based exit and the target (where used); only the stop part changes.
A leg is (fraction, level) with level "p7" = 7% below entry, "a2" = 2xATR below entry. The last leg
takes whatever is left (100% exit). Stops fill at the level, or at the open if it gaps below.
Writes app/data/pickscale.json.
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

LEGS = {  # name: [(fraction, level), ...]  (fractions of the original position; last leg = the rest)
    "단일 · 현재 방식": None,
    "단일 · −8%": [(1, "p8")],
    "단일 · −10%": [(1, "p10")],
    "단일 · −12%": [(1, "p12")],
    "단일 · ATR 2배": [(1, "a2")],
    "단일 · ATR 3배": [(1, "a3")],
    "단일 · ATR 4배": [(1, "a4")],
    "2단계 · −5% 절반 → 현재 손절": [(.5, "p5"), (.5, None)],
    "2단계 · −7% 절반 → 현재 손절": [(.5, "p7"), (.5, None)],
    "2단계 · −10% 절반 → 현재 손절": [(.5, "p10"), (.5, None)],
    "2단계 · ATR 2배 절반 → 현재 손절": [(.5, "a2"), (.5, None)],
    "2단계 · ATR 2배 1/3 → 현재 손절": [(1 / 3, "a2"), (2 / 3, None)],
    "2단계 · −7% 절반 → −12%": [(.5, "p7"), (.5, "p12")],
    "2단계 · ATR 2배 절반 → ATR 3배": [(.5, "a2"), (.5, "a3")],
    "3단계 · −5% / −10% / −15%": [(1 / 3, "p5"), (1 / 3, "p10"), (1 / 3, "p15")],
    "3단계 · −5% / −8% / −12%": [(1 / 3, "p5"), (1 / 3, "p8"), (1 / 3, "p12")],
    "3단계 · −7% / −12% / 현재 손절": [(1 / 3, "p7"), (1 / 3, "p12"), (1 / 3, None)],
    "3단계 · ATR 1.5 / 2.5 / 3.5배": [(1 / 3, "a1.5"), (1 / 3, "a2.5"), (1 / 3, "a3.5")],
    "3단계 · ATR 2 / 3 / 4배": [(1 / 3, "a2"), (1 / 3, "a3"), (1 / 3, "a4")],
    "3단계 · −5% / ATR 2배 / 현재 손절": [(1 / 3, "p5"), (1 / 3, "a2"), (1 / 3, None)],
    "3단계 · −5% / −8% / −12% · 매도선 없음": [(1 / 3, "p5"), (1 / 3, "p8"), (1 / 3, "p12")],
    "3단계 · −5% / −8% / −12% · 매도선 없음 · 고점 대비 −20% 정리": [(1 / 3, "p5"), (1 / 3, "p8"), (1 / 3, "p12")],
}
STOP3 = [(1 / 3, "p5"), (1 / 3, "p8"), (1 / 3, "p12")]
TP_VARIANTS = {  # high-prob exits, all with the 3-step stop; dd = sell the rest 20% (or 10%) below the high
    "+5% 전부 (현재)": {"tp": 5},
    "+5% 절반 → 나머지 고점 −20%": {"tps": [(.5, 5)], "dd": 20},
    "+5% 1/3 → +10% 1/3 → 나머지 고점 −20%": {"tps": [(1 / 3, 5), (1 / 3, 10)], "dd": 20},
    "+8% 전부": {"tp": 8},
    "+10% 전부": {"tp": 10},
    "+5% 절반 → 나머지 고점 −10%": {"tps": [(.5, 5)], "dd": 10},
    "+5% 1/3 → +10% 1/3 → 나머지 고점 −10%": {"tps": [(1 / 3, 5), (1 / 3, 10)], "dd": 10},
    "익절 없이 고점 −20%만": {"dd": 20},
}
TP_TREND = {  # entry-signal exits, all with the 3-step stop
    "고점 −20%만 (현재)": {"dd": 20},
    "+5% 1/3 → +10% 1/3 → 나머지 고점 −20%": {"tps": [(1 / 3, 5), (1 / 3, 10)], "dd": 20},
    "+10% 1/3 → +20% 1/3 → 나머지 고점 −20%": {"tps": [(1 / 3, 10), (1 / 3, 20)], "dd": 20},
    "+10% 절반 → 나머지 고점 −20%": {"tps": [(.5, 10)], "dd": 20},
    "+15% 1/3 → +30% 1/3 → 나머지 고점 −20%": {"tps": [(1 / 3, 15), (1 / 3, 30)], "dd": 20},
    "+20% 1/3 → +40% 1/3 → 나머지 고점 −20%": {"tps": [(1 / 3, 20), (1 / 3, 40)], "dd": 20},
    "+20% 절반 → 나머지 고점 −20%": {"tps": [(.5, 20)], "dd": 20},
    "+30% 절반 → 나머지 고점 −20%": {"tps": [(.5, 30)], "dd": 20},
}
MODE = os.environ.get("SCALE_MODE", "")
ONLY = os.environ.get("SCALE_ONLY")  # comma list of variant names to run (quick checks)
if ONLY:
    LEGS = {k: v for k, v in LEGS.items() if k in ONLY.split("|") or k == "단일 · 현재 방식"}
BASES = {  # production rules per (market, entry); 'sl' = ATR multiple of the current single stop
    ("us", "trend"): {"h": 252, "sl": 4, "tr": 200},
    ("kr", "trend"): {"h": G.MAXH, "sl": 3, "tr": 50},
    ("us", "hp"): {"h": G.MAXH, "sl": 3, "tp": 5},
    ("kr", "hp"): {"h": G.MAXH, "sl": 3, "tp": 5},
}


def level(e, atr, spec, base):
    if spec is None:
        return e - base["sl"] * atr
    v = float(spec[1:])
    return e * (1 - v / 100) if spec[0] == "p" else e - v * atr


def simulate_staged(b, cs, i, atr, rule):
    """(pct return of the whole position, days until fully out)."""
    base, legs = rule["base"], rule["legs"]
    if legs is None:
        return G._simulate(b, cs, i, atr, base)
    e = b[i][4]
    h = base["h"]
    if i + h > len(b) - 1:
        return None
    stops = sorted([(level(e, atr, spec, base), fr) for fr, spec in legs], key=lambda z: -z[0])
    tp = e * (1 + base["tp"] / 100) if base.get("tp") else None
    tps = sorted(base.get("tps") or [], key=lambda z: z[1])
    left, pnl, peak = 1.0, 0.0, e
    end = i + h
    for j in range(i + 1, end + 1):
        o, hi, lo, c = b[j][1], b[j][2], b[j][3], b[j][4]
        while stops and lo <= stops[0][0]:
            lv, fr = stops.pop(0)
            fr = min(fr, left) if stops else left
            pnl += fr * (min(lv, o) / e - 1)
            left -= fr
            if left <= 1e-9:
                return pnl * 100, j - i
        while tps and hi >= e * (1 + tps[0][1] / 100):
            fr, pct = tps.pop(0)
            lv_ = e * (1 + pct / 100)
            fr = min(fr, left)
            pnl += fr * (max(lv_, o) / e - 1)
            left -= fr
            if left <= 1e-9:
                return pnl * 100, j - i
        if tp and hi >= tp:
            return (pnl + left * (max(tp, o) / e - 1)) * 100, j - i
        if base.get("dd"):
            peak = max(peak, hi)
            if c < peak * (1 - base["dd"] / 100):
                return (pnl + left * (c / e - 1)) * 100, j - i
        if base.get("tr") and j >= base["tr"]:
            m = (cs[j + 1] - cs[j + 1 - base["tr"]]) / base["tr"]
            if c < m:
                return (pnl + left * (c / e - 1)) * 100, j - i
    return (pnl + left * (b[end][4] / e - 1)) * 100, end - i


def main():
    us, kr = FS.universes()
    out = {"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "variants": list(LEGS)}
    G._simulate = G.simulate
    G.simulate = simulate_staged
    for key, items in (("us", us), ("kr", kr)):
        def base_for(en, name):
            b = dict(BASES[(key, en)])
            if "매도선 없음" in name:
                b.pop("tr", None)
            if "고점 대비" in name:
                b["dd"] = 20
            return b
        ENS = ("hp",) if MODE == "tp" else ("trend",) if MODE == "tptrend" else ("trend", "hp")
        if MODE == "tptrend":
            G.EXITS = [(f"trend|{name}", {"base": {"h": BASES[(key, "trend")]["h"], **v}, "legs": STOP3}) for name, v in TP_TREND.items()]
        elif MODE == "tp":
            G.EXITS = [(f"hp|{name}", {"base": {"h": G.MAXH, **v}, "legs": STOP3}) for name, v in TP_VARIANTS.items()]
        else:
            G.EXITS = [(f"{en}|{name}", {"base": base_for(en, name), "legs": legs}) for en in ENS for name, legs in LEGS.items()]
        px = RG.series(RG.IDX[key])
        fl = RG.features(px)
        fk = sorted(fl)

        def st(d):
            i = bisect.bisect_right(fk, d) - 1
            return fl[fk[i]] if i >= 0 else None
        bars = BV.download(items)
        Fl, O = G.collect(bars)
        F = {k: np.array([f[k] for f in Fl]) for k in ("mp", "dd", "br", "ext", "atrp", "sepa", "brk", "pull")}
        V = BV.vol_features(bars, Fl)
        dt = np.array([f["d"] for f in Fl])
        years = np.array([d[:4] for d in dt])
        gate = np.array([bool(st(d) and (st(d)["golden"] if key == "us" else st(d)["mom3"])) for d in dt])
        volok = (V["rv5"] >= 1.3) if key == "kr" else np.ones(len(Fl), bool)
        names = [n for n, _ in G.EXITS]
        res = {}
        for en in ENS:
            cfg = BV.ENTRIES[key][en][0]
            with np.errstate(invalid="ignore"):
                m0 = G.mask_for(F, cfg) & gate & volok
            rows = {}
            for name in (TP_VARIANTS if MODE == "tp" else TP_TREND if MODE == "tptrend" else LEGS):
                ei = names.index(f"{en}|{name}")
                r = BV.row(O, m0, ei, dt, years)
                if not r:
                    continue
                rr = O[m0, ei, 0]
                rr = rr[~np.isnan(rr)]
                r["avgLoss"] = round(float(rr[rr < 0].mean()), 2) if (rr < 0).any() else 0.0
                r["avgWin"] = round(float(rr[rr > 0].mean()), 2) if (rr > 0).any() else 0.0
                r["bigLoss"] = round(float((rr <= -10).mean() * 100), 1)  # share of trades losing 10% or more
                rows[name] = r
                print(key, en, name, "n", r["n"], "win", r["win"], "mean", r["mean"], "pm", r["perMonth"], "p10", r["p10"],
                      "avgLoss", r["avgLoss"], "avgWin", r["avgWin"], "big", r["bigLoss"],
                      {h: (z and (z["win"], z["mean"])) for h, z in r["halves"].items()})
            res[en] = rows
        out[key] = res
    with open("app/data/pickscale_tp.json" if MODE == "tp" else "app/data/pickscale_tptrend.json" if MODE == "tptrend" else "app/data/pickscale.json" if not ONLY else "app/data/pickscale_line.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
