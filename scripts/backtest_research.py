"""Research check (2026-12): two exit ideas on top of the production rules.

Production exits (3-step stop -5/-8/-12% 1/3 each):
  trend: 1/3 at +15%, 1/3 at +30%, the rest 20% below the high since buying; max 1y US / 6m KR
  high-prob: 1/3 at +5%, 1/3 at +10%, the rest 20% below the high; max 6m
Idea A (breakeven stop): once the price has risen X%, the remaining stops move up to the entry (or above).
Idea B (time stop): if the trade is not up Y% after N sessions, sell what is left at that close.
Same entries/market switch/KR volume check as production. Writes app/data/research_2026-12.json.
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

STOP3 = [(1 / 3, 5), (1 / 3, 8), (1 / 3, 12)]
TPS = {"trend": [(1 / 3, 15), (1 / 3, 30)], "hp": [(1 / 3, 5), (1 / 3, 10)]}
VARIANTS = {
    "현재 규칙": {},
    "A · +10% 닿으면 손절 → 본전": {"be": [(10, 0)]},
    "A · 1차 익절 후 손절 → 본전": {"be": [("tp1", 0)]},
    "A · +10% 본전, +20% → +10%": {"be": [(10, 0), (20, 10)]},
    "A · +5% 닿으면 손절 → −3%": {"be": [(5, -3)]},
    "B · 20일 뒤 0% 미만이면 정리": {"ts": (20, 0)},
    "B · 40일 뒤 +5% 미만이면 정리": {"ts": (40, 5)},
    "B · 60일 뒤 +5% 미만이면 정리": {"ts": (60, 5)},
    "A+B · +10% 본전 + 40일 +5% 미만 정리": {"be": [(10, 0)], "ts": (40, 5)},
}

if os.environ.get("RESEARCH_MODE") == "grid":  # combinations of time stop x trailing x take-profit levels
    TSS = {"없음": None, "30일 0%": (30, 0), "40일 0%": (40, 0), "40일 +5%": (40, 5), "60일 +5%": (60, 5), "30일 +3%": (30, 3)}
    VARIANTS = {}
    for tpn in ("기본", "높게"):
        for dd in (15, 20, 25):
            for tsn, ts in TSS.items():
                VARIANTS[f"익절 {tpn} · 고점 −{dd}% · 시간 {tsn}"] = {"tpn": tpn, "dd": dd, "ts": ts}
    TP_HI = {"trend": [(1 / 3, 20), (1 / 3, 40)], "hp": [(1 / 3, 5), (1 / 3, 15)]}
OUT = "app/data/research_2026-12" + ("b" if os.environ.get("RESEARCH_MODE") == "grid" else "") + ".json"


def simulate(b, cs, i, atr, rule):
    v, en, h = rule["v"], rule["en"], rule["h"]
    if v.get("tpn") == "높게":
        v = {**v, "tps": TP_HI[en]}
    e = b[i][4]
    if i + h > len(b) - 1:
        return None
    stops = sorted([(e * (1 - p / 100), fr) for fr, p in STOP3], key=lambda z: -z[0])
    tps = sorted(v.get("tps") or TPS[en], key=lambda z: z[1])
    ddp = 1 - v.get("dd", 20) / 100
    tp1 = tps[0][1]
    be = list(v.get("be") or [])
    ts = v.get("ts")
    left, pnl, peak = 1.0, 0.0, e
    for j in range(i + 1, i + h + 1):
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
            fr = min(fr, left)
            pnl += fr * (max(e * (1 + pct / 100), o) / e - 1)
            left -= fr
            if left <= 1e-9:
                return pnl * 100, j - i
        peak = max(peak, hi)
        if c < peak * ddp:
            return (pnl + left * (c / e - 1)) * 100, j - i
        if ts and j - i == ts[0] and c / e - 1 < ts[1] / 100:
            return (pnl + left * (c / e - 1)) * 100, j - i
        # raise stops at the close, effective from the next session
        for trig, newp in list(be):
            t = tp1 if trig == "tp1" else trig
            if peak >= e * (1 + t / 100):
                floor = e * (1 + newp / 100)
                if stops:
                    stops = [(max(lv, floor), fr) for lv, fr in stops]
                else:
                    stops = [(floor, left)]
                be.remove((trig, newp))
    return (pnl + left * (b[i + h][4] / e - 1)) * 100, h


def main():
    us, kr = FS.universes()
    out = {"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "variants": list(VARIANTS)}
    G.simulate = simulate
    for key, items in (("us", us), ("kr", kr)):
        H = {"trend": 252 if key == "us" else G.MAXH, "hp": G.MAXH}
        G.EXITS = [(f"{en}|{n}", {"v": v, "en": en, "h": H[en]}) for en in ("trend", "hp") for n, v in VARIANTS.items()]
        px = RG.series(RG.IDX[key])
        fl = RG.features(px)
        fk = sorted(fl)

        def st(d):
            k = bisect.bisect_right(fk, d) - 1
            return fl[fk[k]] if k >= 0 else None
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
        for en in ("trend", "hp"):
            cfg = BV.ENTRIES[key][en][0]
            with np.errstate(invalid="ignore"):
                m0 = G.mask_for(F, cfg) & gate & volok
            rows = {}
            for name in VARIANTS:
                ei = names.index(f"{en}|{name}")
                r = BV.row(O, m0, ei, dt, years)
                if not r:
                    continue
                rr = O[m0, ei, 0]
                rr = rr[~np.isnan(rr)]
                r["bigLoss"] = round(float((rr <= -10).mean() * 100), 1)
                r["avgLoss"] = round(float(rr[rr < 0].mean()), 2) if (rr < 0).any() else 0.0
                r["avgWin"] = round(float(rr[rr > 0].mean()), 2) if (rr > 0).any() else 0.0
                rows[name] = r
                print(key, en, name, "n", r["n"], "win", r["win"], "mean", r["mean"], "pm", r["perMonth"], "days", r["days"],
                      "big", r["bigLoss"], "avgL", r["avgLoss"], "avgW", r["avgWin"],
                      {hh: (z and (z["win"], z["mean"], z["perMonth"])) for hh, z in r["halves"].items()}, flush=True)
            res[en] = rows
            base = rows.get("익절 기본 · 고점 −20% · 시간 없음") or rows.get("현재 규칙")
            good = []
            for name, r in rows.items():
                if r is base:
                    continue
                ok = all((r["halves"][hh] or {}).get("perMonth", -9) >= (base["halves"][hh] or {}).get("perMonth", 9) + 0.05 for hh in base["halves"])
                if ok and r["mean"] >= base["mean"] - 0.2 and r["bigLoss"] <= base["bigLoss"]:
                    good.append((r["perMonth"], name))
            good.sort(reverse=True)
            print("BEST", key, en, good[:5], flush=True)
        out[key] = res
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
