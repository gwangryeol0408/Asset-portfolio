"""Do volume or valuation filters improve the Claude picks? Long history (~2007 onward).

Same entry rules and market switch as production (high-probability + trend candidates), same exits.
Each candidate filter is scored against the unfiltered rule, split into 2007-2016 and 2017-2026,
so a filter only counts if it helps in both halves.

Volume features (all known at the signal close):
  rv1  : signal-day volume / 50-day average volume (before the signal day)
  rv5  : last 5 days average / 50-day average
  ud   : up-day volume / down-day volume over 50 days (O'Neil accumulation ratio)
  obv  : OBV above its 50-day average
  dry  : 10-day average / 50-day average before the signal day (volume dry-up)
Valuation proxy (dividend payers only, history long enough):
  dyp  : trailing 12-month dividend yield, percentile vs its own last 5 years (high = cheap)
Writes app/data/pickvol.json.
"""
import bisect
import json
import os
import sys
import time
from datetime import datetime, timezone

import numpy as np

sys.path.insert(0, os.path.dirname(__file__))
import backtest_grid as G  # noqa: E402
import backtest_regime as RG  # noqa: E402
import fetch_screen as FS  # noqa: E402

# keep only the exits used in production (faster collect)
G.EXITS = [("hold63", {"h": 63}), ("hold126", {"h": 126}), ("hold252", {"h": 252}),
           ("tp5_sl3atr", {"h": G.MAXH, "sl": 3, "tp": 5}),
           ("sl4atr_trail200_h252", {"h": 252, "sl": 4, "tr": 200}),
           ("trail50_sl3atr", {"h": G.MAXH, "tr": 50, "sl": 3})]
EX = [n for n, _ in G.EXITS]

ENTRIES = {
    "us": {"hp": ({"mp": 90, "dd": -25, "br": 60, "tim": "pull", "sepa": False, "ext": 20, "atrp": None}, ["tp5_sl3atr"]),
           "trend": (RG.ENTRY["trend"], ["sl4atr_trail200_h252", "hold63"]),
           "all_up": (RG.ENTRY["all_up"], ["hold126", "hold252"])},
    "kr": {"hp": ({"mp": 80, "dd": -10, "br": 60, "tim": "trig", "sepa": False, "ext": None, "atrp": None}, ["tp5_sl3atr"]),
           "trend": (RG.ENTRY["trend"], ["trail50_sl3atr", "hold63"]),
           "all_up": (RG.ENTRY["all_up"], ["hold126", "hold252"])},
}

FILTERS = {
    "신호일 거래량 1.5배 이상": lambda V: V["rv1"] >= 1.5,
    "신호일 거래량 2배 이상": lambda V: V["rv1"] >= 2.0,
    "신호일 거래량 1배 미만 (조용한 신호)": lambda V: V["rv1"] < 1.0,
    "신호일 거래량 3배 이상 제외 (과열)": lambda V: V["rv1"] < 3.0,
    "최근 5일 거래량 1.3배 이상": lambda V: V["rv5"] >= 1.3,
    "매집 우위 (상승일/하락일 거래량 1.2 이상)": lambda V: V["ud"] >= 1.2,
    "분산 제외 (상승일/하락일 거래량 0.8 미만 제외)": lambda V: V["ud"] >= 0.8,
    "OBV 50일 평균 위": lambda V: V["obv"] > 0,
    "거래량 마름 후 급증 (VCP)": lambda V: (V["dry"] < 0.75) & (V["rv1"] >= 1.5),
    "배당수익률 5년 중 상위 30% (싼 구간)": lambda V: V["dyp"] >= 0.7,
    "배당수익률 5년 중 하위 30% 제외 (비싼 구간)": lambda V: ~(V["dyp"] <= 0.3),
}
HALVES = [("2007-2016", "1900-01-01", "2017-01-01"), ("2017-2026", "2017-01-01", "2100-01-01")]
BAD = ("2008", "2011", "2015", "2018", "2022")


def download(items, period="20y"):
    import yfinance as yf
    syms = [v["y"] for v in items.values()]
    by_y = {v["y"]: k for k, v in items.items()}
    bars = {}
    for i in range(0, len(syms), 80):
        chunk = syms[i:i + 80]
        try:
            df = yf.download(chunk, period=period, interval="1d", group_by="ticker", auto_adjust=True,
                             actions=True, threads=True, progress=False)
        except Exception as e:
            print("download failed:", e)
            continue
        for s in chunk:
            try:
                d = (df[s] if len(chunk) > 1 else df).dropna(subset=["Close"])
                dv = d["Dividends"] if "Dividends" in d else None
                bars[by_y[s]] = [[int(ix.timestamp()), float(r["Open"]), float(r["High"]), float(r["Low"]), float(r["Close"]),
                                  float(r["Volume"] or 0), float(dv.iloc[j]) if dv is not None and dv.iloc[j] == dv.iloc[j] else 0.0]
                                 for j, (ix, r) in enumerate(d.iterrows())]
            except Exception:
                pass
        time.sleep(1)
    return bars


def vol_features(bars, Fl):
    """Per-sample volume / dividend-yield features, aligned with backtest_grid.collect output."""
    cache = {}
    out = {k: np.full(len(Fl), np.nan) for k in ("rv1", "rv5", "ud", "obv", "dry", "dyp")}
    for n, f in enumerate(Fl):
        k = f["t"]
        if k not in cache:
            b = bars[k]
            c = np.array([x[4] for x in b])
            v = np.array([x[5] for x in b])
            dv = np.array([x[6] for x in b])
            sg = np.sign(np.diff(c, prepend=c[0]))
            obv = np.cumsum(sg * v)
            dates = {datetime.fromtimestamp(x[0], timezone.utc).date().isoformat(): i for i, x in enumerate(b)}
            dcs = np.concatenate([[0], np.cumsum(dv)])
            cache[k] = (c, v, sg, obv, dates, dcs)
        c, v, sg, obv, dates, dcs = cache[k]
        i = dates.get(f["d"])
        if i is None or i < 60:
            continue
        base = v[i - 50:i].mean()
        if base <= 0 or v[i] <= 0:
            continue
        out["rv1"][n] = v[i] / base
        out["rv5"][n] = v[i - 4:i + 1].mean() / base
        up, dn = v[i - 49:i + 1][sg[i - 49:i + 1] > 0].sum(), v[i - 49:i + 1][sg[i - 49:i + 1] < 0].sum()
        out["ud"][n] = up / dn if dn > 0 else 3.0
        out["obv"][n] = 1.0 if obv[i] > obv[i - 49:i + 1].mean() else -1.0
        out["dry"][n] = v[i - 10:i].mean() / base
        if i >= 1260 + 252:
            ttm = lambda j: (dcs[j + 1] - dcs[j + 1 - 252]) / c[j]
            cur = ttm(i)
            past = [ttm(j) for j in range(i - 1260, i, 5)]
            if cur > 0 and sum(1 for p in past if p > 0) > len(past) * 0.8:
                out["dyp"][n] = sum(1 for p in past if p < cur) / len(past)
    return out


def row(O, m, e, dt, years):
    a = G.stats(O, m, e)
    if not a:
        return None
    a["halves"] = {h: (lambda s: s and {"n": s["n"], "win": s["win"], "mean": s["mean"], "perMonth": s["perMonth"]})(
        G.stats(O, m & (dt >= lo) & (dt < hi), e)) for h, lo, hi in HALVES}
    b = G.stats(O, m & np.isin(years, BAD), e)
    a["bad"] = b and {"n": b["n"], "win": b["win"], "mean": b["mean"]}
    return a


def verdict(base, f):
    """'도움' only if the filter beats the base in both halves on mean and win, keeping enough trades."""
    if not base or not f or f["n"] < max(60, base["n"] * 0.15):
        return "표본 부족"
    better = 0
    for h, _, _ in HALVES:
        x, y = base["halves"].get(h), f["halves"].get(h)
        if not x or not y or y["n"] < 25:
            return "표본 부족"
        if y["mean"] >= x["mean"] + 0.25 and y["win"] >= x["win"] - 1:
            better += 1
        elif y["mean"] <= x["mean"] - 0.25:
            better -= 1
    return "도움" if better == 2 else "해로움" if better == -2 else "차이 없음"


def main():
    us, kr = FS.universes()
    out = {"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "filters": list(FILTERS),
           "halves": [h for h, _, _ in HALVES]}
    for key, items in (("us", us), ("kr", kr)):
        px = RG.series(RG.IDX[key])
        fl = RG.features(px)
        fk = sorted(fl)

        def st(d):
            i = bisect.bisect_right(fk, d) - 1
            return fl[fk[i]] if i >= 0 else None
        bars = download(items)
        print(key, "bars", len(bars))
        Fl, O = G.collect(bars)
        print(key, "samples", len(Fl))
        F = {k: np.array([f[k] for f in Fl]) for k in ("mp", "dd", "br", "ext", "atrp", "sepa", "brk", "pull")}
        V = vol_features(bars, Fl)
        dt = np.array([f["d"] for f in Fl])
        years = np.array([d[:4] for d in dt])
        gate = np.array([bool(st(d) and (st(d)["golden"] if key == "us" else st(d)["mom3"])) for d in dt])
        hasv = ~np.isnan(V["rv1"])
        print(key, "with volume", int(hasv.sum()), "with dividend yield", int((~np.isnan(V["dyp"])).sum()))
        res = {}
        for en, (cfg, exits) in ENTRIES[key].items():
            m0 = G.mask_for(F, cfg) & hasv & (gate if en != "all_up" else True)
            res[en] = {}
            for e in exits:
                ei = EX.index(e)
                base = row(O, m0, ei, dt, years)
                rows = {"기준 (필터 없음)": base}
                for fname, fn in FILTERS.items():
                    with np.errstate(invalid="ignore"):
                        mf = m0 & np.asarray(fn(V), bool)
                    r = row(O, mf, ei, dt, years)
                    if r:
                        r["verdict"] = verdict(base, r)
                        r["keep"] = round(r["n"] / base["n"] * 100, 1) if base else None
                    rows[fname] = r
                    if r:
                        print(key, en, e, fname, r["n"], r["win"], r["mean"], r["perMonth"], r["verdict"],
                              {h: (x and (x["n"], x["win"], x["mean"])) for h, x in r["halves"].items()})
                if base:
                    print(key, en, e, "BASE", base["n"], base["win"], base["mean"], base["perMonth"],
                          {h: (x and (x["n"], x["win"], x["mean"])) for h, x in base["halves"].items()})
                res[en][e] = rows
        out[key] = res
    os.makedirs("app/data", exist_ok=True)
    with open("app/data/pickvol.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
