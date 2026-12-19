"""Grid search over entry filters x exit rules for the Claude composite, with a train/test split.

Train: first ~2/3 of the dates; Test: the rest. A rule is reported only with its out-of-sample result.
Writes app/data/pickgrid.json.
"""
import itertools
import json
import os
import sys
from datetime import datetime, timezone

import numpy as np

sys.path.insert(0, os.path.dirname(__file__))
from strategies import evaluate, mom_pct  # noqa: E402
import fetch_screen as FS  # noqa: E402
from backtest_pick import download, pct  # noqa: E402

STEP, COOLDOWN, MAXH = 3, 20, 126
OFFSET = 0  # scan start shift (0..STEP-1), used to average out which days get scanned
SPLIT = "2025-07-01"

EXITS = [("hold21", {"h": 21}), ("hold63", {"h": 63}), ("hold126", {"h": 126})]
for k in (2, 3, 4):
    for h in (63, 126):
        EXITS.append((f"sl{k}atr_h{h}", {"h": h, "sl": k}))
for tp in (5, 10, 15, 20):
    for k in (2, 3, 4):
        EXITS.append((f"tp{tp}_sl{k}atr", {"h": MAXH, "sl": k, "tp": tp}))
EXITS += [("chand3", {"h": MAXH, "ch": 3}), ("chand4", {"h": MAXH, "ch": 4}), ("chand5", {"h": MAXH, "ch": 5}),
          ("chand3_h252", {"h": 252, "ch": 3}), ("chand4_h252", {"h": 252, "ch": 4}),
          ("sl3atr_trail200", {"h": MAXH, "sl": 3, "tr": 200}), ("sl4atr_trail200_h252", {"h": 252, "sl": 4, "tr": 200}),
          ("sl8pct_h126", {"h": MAXH, "slp": 8}), ("sl15pct_h126", {"h": MAXH, "slp": 15})]
EXITS += [("trail50", {"h": MAXH, "tr": 50}), ("trail50_sl3atr", {"h": MAXH, "tr": 50, "sl": 3}),
          ("trail200", {"h": MAXH, "tr": 200}), ("tp10_trail50", {"h": MAXH, "tr": 50, "tp": 10})]


def simulate(b, cs, i, atr, rule):
    """Return (pct return, holding days) for entering at close[i]."""
    e = b[i][4]
    sl = e - rule["sl"] * atr if rule.get("sl") else e * (1 - rule["slp"] / 100) if rule.get("slp") else None
    tp = e * (1 + rule["tp"] / 100) if rule.get("tp") else None
    h = rule["h"]
    if i + h > len(b) - 1:
        return None
    end = i + h
    hh = e
    for j in range(i + 1, end + 1):
        o, hi, lo, c = b[j][1], b[j][2], b[j][3], b[j][4]
        if rule.get("ch"):  # chandelier: trail k x ATR below the highest high since entry
            cst = hh - rule["ch"] * atr
            if lo <= cst:
                return (min(cst, o) / e - 1) * 100, j - i
            hh = max(hh, hi)
        if sl and lo <= sl:
            return (min(sl, o) / e - 1) * 100, j - i
        if tp and hi >= tp:
            return (max(tp, o) / e - 1) * 100, j - i
        if rule.get("tr") and j >= rule["tr"]:
            m = (cs[j + 1] - cs[j + 1 - rule["tr"]]) / rule["tr"]
            if c < m:
                return (c / e - 1) * 100, j - i
    return (b[end][4] / e - 1) * 100, end - i


def collect(bars):
    keys = [k for k, b in bars.items() if len(b) > 400]
    ref = max(keys, key=lambda k: len(bars[k]))
    dates = [x[0] for x in bars[ref]]
    idx = {k: {x[0]: i for i, x in enumerate(bars[k])} for k in keys}
    css = {}
    for k in keys:
        cs = [0.0]
        for x in bars[k]:
            cs.append(cs[-1] + x[4])
        css[k] = cs
    F, O, last = [], [], {}
    for di in range(260 + OFFSET, len(dates) - 22, STEP):
        d = dates[di]
        alive = [(k, idx[k][d]) for k in keys if idx[k].get(d, 0) >= 253]
        if len(alive) < 50:
            continue
        moms = [(bars[k][i - 21][4] / bars[k][i - 252][4] - 1) * 100 for k, i in alive]
        q = [pct(moms, j / 10) for j in range(11)]
        above = sum(1 for k, i in alive if bars[k][i][4] > (css[k][i + 1] - css[k][i + 1 - 200]) / 200)
        breadth = above / len(alive) * 100
        for (k, i), mom in zip(alive, moms):
            cs, b = css[k], bars[k]
            c = b[i][4]
            m200 = (cs[i + 1] - cs[i + 1 - 200]) / 200
            m50 = (cs[i + 1] - cs[i + 1 - 50]) / 50
            if not (c > m200 and m50 > m200):
                continue
            hi = max(x[2] for x in b[i - 251:i + 1])
            if c < hi * 0.75:
                continue
            mp = mom_pct(mom, q)
            if mp is None or mp < 50 or mom <= 0:
                continue
            if last.get(k, -999) > di - COOLDOWN:
                continue
            ev = evaluate(b[max(0, i - 399):i + 1])
            if not ev:
                continue
            s = ev["s"]
            atr = ev["lv"]["atr"]
            outs = []
            for _, rule in EXITS:
                r = simulate(b, cs, i, atr, rule)
                outs.append(r if r else (np.nan, np.nan))
            if all(np.isnan(o[0]) for o in outs[:1]):
                continue
            last[k] = di
            r14 = None
            F.append({"d": datetime.fromtimestamp(d, timezone.utc).date().isoformat(), "t": k, "mp": mp,
                      "dd": (c / hi - 1) * 100, "ext": (c / m50 - 1) * 100, "atrp": atr / c * 100, "br": breadth,
                      "sepa": s["sepa"]["st"] == "buy",
                      "brk": s["turtle"]["trig"] == "buy" or s["hi52"]["trig"] == "buy" or s["sepa"]["trig"] == "buy",
                      "pull": s["rsi2"]["trig"] == "buy", "r14": r14})
            O.append(outs)
    return F, np.array(O, dtype=float)  # O: N x E x 2


FILTERS = {
    "mp": [50, 70, 80, 90],
    "dd": [-25, -15, -10, -5],
    "br": [0, 40, 50, 60],
    "tim": ["any", "trig", "brk", "pull"],
    "sepa": [False, True],
    "ext": [None, 5, 10, 20],
    "atrp": [None, 2, 3, 4],
}


def mask_for(F, cfg):
    m = np.ones(len(F["mp"]), bool)
    m &= F["mp"] >= cfg["mp"]
    m &= F["dd"] >= cfg["dd"]
    m &= F["br"] >= cfg["br"]
    if cfg["tim"] == "trig":
        m &= F["brk"] | F["pull"]
    elif cfg["tim"] == "brk":
        m &= F["brk"]
    elif cfg["tim"] == "pull":
        m &= F["pull"]
    if cfg["sepa"]:
        m &= F["sepa"]
    if cfg["ext"] is not None:
        m &= F["ext"] <= cfg["ext"]
    if cfg["atrp"] is not None:
        m &= F["atrp"] <= cfg["atrp"]
    return m


def stats(O, m, e):
    r, hd = O[m, e, 0], O[m, e, 1]
    ok = ~np.isnan(r)
    r, hd = r[ok], hd[ok]
    if len(r) == 0:
        return None
    return {"n": int(len(r)), "win": round(float((r > 0).mean() * 100), 1), "mean": round(float(r.mean()), 2),
            "median": round(float(np.median(r)), 2), "p10": round(float(np.percentile(r, 10)), 1),
            "days": round(float(hd.mean()), 1), "perMonth": round(float(r.mean() / max(hd.mean(), 1) * 21), 2)}


def search(Flist, O, min_n):
    F = {k: np.array([f[k] for f in Flist]) for k in ("mp", "dd", "br", "ext", "atrp", "sepa", "brk", "pull")}
    dt = np.array([f["d"] for f in Flist])
    tr, te = dt < SPLIT, dt >= SPLIT
    base = {k: v[0] for k, v in FILTERS.items()}
    results = []
    for combo in itertools.product(*FILTERS.values()):
        cfg = dict(zip(FILTERS.keys(), combo))
        m = mask_for(F, cfg)
        if (m & tr).sum() < min_n:
            continue
        for e, (name, _) in enumerate(EXITS):
            a = stats(O, m & tr, e)
            if not a or a["n"] < min_n:
                continue
            results.append((cfg, name, e, a))
    # all candidates and reference rows, each with its test-period result
    def pack(cfg, name, e, a):
        return {"cfg": cfg, "exit": name, "train": a, "test": stats(O, mask_for(F, cfg) & te, e),
                "all": stats(O, mask_for(F, cfg), e)}
    hi_win = sorted([r for r in results if r[3]["win"] >= 80], key=lambda r: -r[3]["perMonth"])[:15]
    bal = sorted([r for r in results if r[3]["win"] >= 65], key=lambda r: -r[3]["perMonth"])[:15]
    best_ret = sorted(results, key=lambda r: -r[3]["perMonth"])[:10]
    cur = {"mp": 70, "dd": -15, "br": 0, "tim": "trig", "sepa": False, "ext": None, "atrp": None}
    ref = [pack(cur, n, e, stats(O, mask_for(F, cur) & tr, e)) for e, (n, _) in enumerate(EXITS)]
    return {"n": len(Flist), "train_n": int(tr.sum()), "test_n": int(te.sum()),
            "win80": [pack(*r) for r in hi_win], "win65": [pack(*r) for r in bal],
            "bestReturn": [pack(*r) for r in best_ret], "current": ref}


def main():
    us, kr = FS.universes()
    out = {"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "split": SPLIT,
           "exits": [n for n, _ in EXITS], "filters": FILTERS}
    for key, items, mn in (("us", us, 150), ("kr", kr, 80)):
        bars = download(items, "5y")
        Flist, O = collect(bars)
        print(key, "samples", len(Flist))
        out[key] = search(Flist, O, mn)
        for r in out[key]["win80"][:5]:
            print(key, "win80", r["cfg"], r["exit"], r["train"], r["test"])
    os.makedirs("app/data", exist_ok=True)
    with open("app/data/pickgrid.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1, default=str)


if __name__ == "__main__":
    main()
