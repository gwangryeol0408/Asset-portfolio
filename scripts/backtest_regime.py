"""Which market-level 'don't buy now' filter helps most? Long history (~2007 onward).

For each candidate filter (index trend, index drawdown, VIX, breadth, combinations) the entry rules
are re-scored on trades taken only when the filter allows. Also the plain index timing rule
(hold the index above its 200-day line, cash otherwise) vs buy & hold: CAGR and max drawdown.
Writes app/data/pickregime.json.
"""
import bisect
import json
import os
import sys
from datetime import datetime, timezone

import numpy as np

sys.path.insert(0, os.path.dirname(__file__))
import backtest_grid as G  # noqa: E402
import fetch_screen as FS  # noqa: E402
from backtest_pick import download  # noqa: E402

IDX = {"us": "^GSPC", "kr": "^KS11"}
ENTRY = {
    "trend": {"mp": 70, "dd": -15, "br": 0, "tim": "trig", "sepa": False, "ext": None, "atrp": None},
    "all_up": {"mp": 50, "dd": -25, "br": 0, "tim": "any", "sepa": False, "ext": None, "atrp": None},
    "top_mom": {"mp": 90, "dd": -25, "br": 0, "tim": "any", "sepa": False, "ext": None, "atrp": None},
}
EXITS = ["hold63", "hold126", "trail200", "tp10_sl3atr", "sl3atr_h126"]


def series(sym):
    import yfinance as yf
    df = yf.download(sym, period="max", interval="1d", auto_adjust=True, progress=False)
    if hasattr(df.columns, "levels"):
        df.columns = df.columns.get_level_values(0)
    df = df.dropna(subset=["Close"])
    return [(ix.date().isoformat(), float(c)) for ix, c in zip(df.index, df["Close"])]


def features(px, vix=None):
    """date -> dict of market-state flags, using data up to and including that date."""
    d = [x[0] for x in px]
    c = np.array([x[1] for x in px])
    cs = np.concatenate([[0], np.cumsum(c)])
    vx = dict(vix or [])
    out = {}
    for i in range(260, len(c)):
        m200 = (cs[i + 1] - cs[i - 199]) / 200
        m200p = (cs[i - 19] - cs[i - 219]) / 200
        m50 = (cs[i + 1] - cs[i - 49]) / 50
        hi = c[i - 251:i + 1].max()
        out[d[i]] = {"above200": c[i] > m200, "rising200": m200 > m200p, "golden": m50 > m200,
                     "dd10": c[i] >= hi * 0.9, "mom3": c[i] > c[i - 63], "vix": vx.get(d[i])}
    return out


FILTERS = {
    "없음": lambda f, br: True,
    "지수 200일선 위": lambda f, br: f["above200"],
    "지수 200일선 위 + 200일선 상승": lambda f, br: f["above200"] and f["rising200"],
    "지수 50일선>200일선": lambda f, br: f["golden"],
    "지수 고점 대비 -10% 이내": lambda f, br: f["dd10"],
    "지수 3개월 상승": lambda f, br: f["mom3"],
    "시장 폭 50% 이상": lambda f, br: br >= 50,
    "지수 200일선 위 + 시장 폭 50%": lambda f, br: f["above200"] and br >= 50,
    "지수 200일선 위 + 고점 -10% 이내": lambda f, br: f["above200"] and f["dd10"],
    "지수 200일선·50일선 정배열 + 상승": lambda f, br: f["above200"] and f["golden"] and f["rising200"],
    "VIX 25 미만": lambda f, br: f["vix"] is not None and f["vix"] < 25,
    "지수 200일선 위 + VIX 25 미만": lambda f, br: f["above200"] and f["vix"] is not None and f["vix"] < 25,
}


def timing(px, fl):
    """Hold the index while its 200-day filter is on (signal from the previous close), cash otherwise."""
    d = [x[0] for x in px]
    c = np.array([x[1] for x in px])
    start = next(i for i, x in enumerate(d) if x in fl and x >= "2007-01-01")
    r = c[start + 1:] / c[start:-1] - 1
    on = np.array([1.0 if fl.get(d[i], {}).get("above200") else 0.0 for i in range(start, len(c) - 1)])
    yrs = len(r) / 252

    def stat(rr):
        eq = np.cumprod(1 + rr)
        mdd = (eq / np.maximum.accumulate(eq) - 1).min()
        return {"cagr": round((eq[-1] ** (1 / yrs) - 1) * 100, 2), "mdd": round(mdd * 100, 1),
                "years": {y: round((np.prod(1 + rr[[i for i in range(len(rr)) if d[start + 1 + i][:4] == y]]) - 1) * 100, 1)
                          for y in sorted({x[:4] for x in d[start + 1:]})}}
    return {"buyhold": stat(r), "timing200": stat(r * on), "inMarket": round(on.mean() * 100, 1)}


def main():
    us, kr = FS.universes()
    out = {"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "filters": list(FILTERS)}
    ex = [n for n, _ in G.EXITS]
    vix = series("^VIX")
    for key, items in (("us", us), ("kr", kr)):
        px = series(IDX[key])
        fl = features(px, vix if key == "us" else None)
        bars = download(items, "20y")
        Fl, O = G.collect(bars)
        print(key, "samples", len(Fl))
        fk = sorted(fl)

        def st(d, fk=fk, fl=fl):  # latest market state on or before d (bar dates can sit a day early in UTC)
            i = bisect.bisect_right(fk, d) - 1
            return fl[fk[i]] if i >= 0 and (datetime.fromisoformat(d) - datetime.fromisoformat(fk[i])).days <= 5 else None
        F = {k: np.array([f[k] for f in Fl]) for k in ("mp", "dd", "br", "ext", "atrp", "sepa", "brk", "pull")}
        dt = [f["d"] for f in Fl]
        years = np.array([x[:4] for x in dt])
        res = {"timing": timing(px, fl), "rules": {}}
        print(key, "timing", res["timing"]["buyhold"]["cagr"], res["timing"]["buyhold"]["mdd"], res["timing"]["timing200"]["cagr"], res["timing"]["timing200"]["mdd"])
        for fname, fn in FILTERS.items():
            if key == "kr" and "VIX" in fname:
                continue
            allow = np.array([bool(st(d) and fn(st(d), br)) for d, br in zip(dt, F["br"])])
            for en, cfg in ENTRY.items():
                m = G.mask_for(F, cfg) & allow
                row = {}
                for e in EXITS:
                    s = G.stats(O, m, ex.index(e))
                    if s:
                        bad = [y for y in ("2008", "2011", "2015", "2018", "2022")]
                        sb = G.stats(O, m & np.isin(years, bad), ex.index(e))
                        s["badYears"] = sb and {"n": sb["n"], "win": sb["win"], "mean": sb["mean"]}
                        yr = {}
                        for y in sorted(set(years.tolist())):
                            v = G.stats(O, m & (years == y), ex.index(e))
                            yr[y] = v and [v["n"], v["win"], v["mean"]]
                        s["years"] = yr
                    row[e] = s
                res["rules"].setdefault(fname, {})[en] = row
            h = res["rules"][fname]["trend"]["hold63"]
            print(key, fname, h and (h["n"], h["win"], h["mean"], h["badYears"]))
        out[key] = res
    os.makedirs("app/data", exist_ok=True)
    with open("app/data/pickregime.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
