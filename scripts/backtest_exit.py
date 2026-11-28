"""Which exit / stop rule works best for the Claude trend entry, taken only while the market switch is on?

Entry: composite trend rule (momentum top 30%, within 15% of 52w high, fresh trigger) and the wider
'all uptrend' set, both gated by the market switch (US: S&P 500 50 > 200-day, KR: KOSPI above 3 months ago).
Compares every exit in backtest_grid.EXITS on 2007-2026. Writes app/data/pickexit.json.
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
import fetch_screen as FS  # noqa: E402
from backtest_pick import download  # noqa: E402

BAD = ("2008", "2011", "2015", "2018", "2022")


def main():
    us, kr = FS.universes()
    out = {"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "exits": [n for n, _ in G.EXITS]}
    for key, items in (("us", us), ("kr", kr)):
        px = RG.series(RG.IDX[key])
        fl = RG.features(px)
        fk = sorted(fl)

        def st(d):
            i = bisect.bisect_right(fk, d) - 1
            return fl[fk[i]] if i >= 0 else None
        bars = download(items, "20y")
        Fl, O = G.collect(bars)
        F = {k: np.array([f[k] for f in Fl]) for k in ("mp", "dd", "br", "ext", "atrp", "sepa", "brk", "pull")}
        dt = [f["d"] for f in Fl]
        years = np.array([d[:4] for d in dt])
        gate = np.array([bool(st(d) and (st(d)["golden"] if key == "us" else st(d)["mom3"])) for d in dt])
        res = {}
        for en, cfg in (("trend", RG.ENTRY["trend"]), ("all_up", RG.ENTRY["all_up"])):
            m = G.mask_for(F, cfg) & gate
            rows = {}
            for e, (name, _) in enumerate(G.EXITS):
                a = G.stats(O, m, e)
                if not a:
                    continue
                b = G.stats(O, m & np.isin(years, BAD), e)
                r = O[m, e, 0]
                r = r[~np.isnan(r)]
                a["p5"] = round(float(np.percentile(r, 5)), 1)
                a["worst"] = round(float(r.min()), 1)
                a["bad"] = b and {"mean": b["mean"], "win": b["win"], "p10": b["p10"]}
                a["score"] = round(a["perMonth"] / max(1.0, -a["p10"]) * 10, 3)  # return per month per unit of tail loss
                rows[name] = a
            res[en] = rows
            top = sorted(rows.items(), key=lambda kv: -kv[1]["score"])[:8]
            for n, a in top:
                print(key, en, n, a["n"], a["win"], a["mean"], a["days"], a["perMonth"], a["p10"], a["bad"])
        out[key] = res
    os.makedirs("app/data", exist_ok=True)
    with open("app/data/pickexit.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
