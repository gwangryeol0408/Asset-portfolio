"""Out-of-sample check of the fixed rules on long history (~2007 onward), no re-fitting.

Rules checked (as chosen from 2022-12..2025-06 data):
  hp_us / hp_kr : the high-probability entry + TP 5% / SL 3xATR
  trend         : composite 'entry signal' (mp>=70, dd>=-15, trigger), held 63 / 126 days
  all_up        : every name in a long-term uptrend with positive momentum (reference)
Results per period and per year. Writes app/data/picklong.json.
"""
import json
import os
import sys
from datetime import datetime, timezone

import numpy as np

sys.path.insert(0, os.path.dirname(__file__))
import backtest_grid as G  # noqa: E402
import fetch_screen as FS  # noqa: E402
from backtest_pick import download  # noqa: E402

RULES = {
    "hp_us": ({"mp": 90, "dd": -25, "br": 60, "tim": "pull", "sepa": False, "ext": 20, "atrp": None}, ["tp5_sl3atr", "hold63"]),
    "hp_kr": ({"mp": 80, "dd": -10, "br": 60, "tim": "trig", "sepa": False, "ext": None, "atrp": None}, ["tp5_sl3atr", "hold63"]),
    "hp_us_anyregime": ({"mp": 90, "dd": -25, "br": 0, "tim": "pull", "sepa": False, "ext": 20, "atrp": None}, ["tp5_sl3atr"]),
    "hp_kr_anyregime": ({"mp": 80, "dd": -10, "br": 0, "tim": "trig", "sepa": False, "ext": None, "atrp": None}, ["tp5_sl3atr"]),
    "trend": ({"mp": 70, "dd": -15, "br": 0, "tim": "trig", "sepa": False, "ext": None, "atrp": None}, ["hold63", "hold126", "tp5_sl3atr", "trail200"]),
    "all_up": ({"mp": 50, "dd": -25, "br": 0, "tim": "any", "sepa": False, "ext": None, "atrp": None}, ["hold63", "tp5_sl3atr"]),
}
PERIODS = [("2007-2012", "2007-01-01", "2013-01-01"), ("2013-2019", "2013-01-01", "2020-01-01"),
           ("2020-2022", "2020-01-01", "2022-12-01"), ("2022.12-", "2022-12-01", "2100-01-01"),
           ("전체", "1900-01-01", "2100-01-01")]


def main():
    us, kr = FS.universes()
    out = {"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "periods": [p[0] for p in PERIODS]}
    ex = [n for n, _ in G.EXITS]
    for key, items in (("us", us), ("kr", kr)):
        bars = download(items, "20y")
        print(key, "bars", len(bars))
        Fl, O = G.collect(bars)
        print(key, "samples", len(Fl))
        F = {k: np.array([f[k] for f in Fl]) for k in ("mp", "dd", "br", "ext", "atrp", "sepa", "brk", "pull")}
        dt = np.array([f["d"] for f in Fl])
        res = {"samples": len(Fl), "first": min(dt.tolist()) if len(dt) else None}
        for rid, (cfg, exits) in RULES.items():
            if rid.startswith("hp_") and not rid.startswith("hp_" + key):
                continue
            m = G.mask_for(F, cfg)
            r = {}
            for e in exits:
                ei = ex.index(e)
                per = {}
                for name, a, b in PERIODS:
                    per[name] = G.stats(O, m & (dt >= a) & (dt < b), ei)
                years = {}
                for y in range(2007, 2027):
                    years[str(y)] = G.stats(O, m & (dt >= f"{y}-01-01") & (dt < f"{y + 1}-01-01"), ei)
                r[e] = {"periods": per, "years": years}
            res[rid] = r
            print(key, rid, json.dumps({e: {p: (v and (v["n"], v["win"], v["mean"])) for p, v in r[e]["periods"].items()} for e in r}, ensure_ascii=False))
        out[key] = res
    os.makedirs("app/data", exist_ok=True)
    with open("app/data/picklong.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
