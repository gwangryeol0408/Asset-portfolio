"""Are 'entry signals' on stretched stocks worse? Long history (~2007 onward), production rules and exits.

Stretch at the signal close: ext = % above the 50-day average; extA = that distance in ATRs
(ext / ATR%). Each cap is scored against the uncapped rule in both halves (2007-2016, 2017-2026).
KR trend/high-prob entries include the production volume check. Writes app/data/pickext.json.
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

G.EXITS = BV.G.EXITS
EX = BV.EX
FILTERS = {
    "50일선 대비 +10% 이내": lambda F: F["ext"] <= 10,
    "50일선 대비 +15% 이내": lambda F: F["ext"] <= 15,
    "50일선 대비 +20% 이내": lambda F: F["ext"] <= 20,
    "50일선 대비 +25% 이내": lambda F: F["ext"] <= 25,
    "50일선에서 ATR 3배 이내": lambda F: F["extA"] <= 3,
    "50일선에서 ATR 4배 이내": lambda F: F["extA"] <= 4,
    "50일선에서 ATR 5배 이내": lambda F: F["extA"] <= 5,
    "50일선에서 ATR 6배 이내": lambda F: F["extA"] <= 6,
}


def main():
    us, kr = FS.universes()
    out = {"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "filters": list(FILTERS)}
    for key, items in (("us", us), ("kr", kr)):
        px = RG.series(RG.IDX[key])
        fl = RG.features(px)
        fk = sorted(fl)

        def st(d):
            i = bisect.bisect_right(fk, d) - 1
            return fl[fk[i]] if i >= 0 else None
        bars = BV.download(items)
        Fl, O = G.collect(bars)
        F = {k: np.array([f[k] for f in Fl]) for k in ("mp", "dd", "br", "ext", "atrp", "sepa", "brk", "pull")}
        F["extA"] = F["ext"] / np.maximum(F["atrp"], 1e-9)
        V = BV.vol_features(bars, Fl)
        dt = np.array([f["d"] for f in Fl])
        years = np.array([d[:4] for d in dt])
        gate = np.array([bool(st(d) and (st(d)["golden"] if key == "us" else st(d)["mom3"])) for d in dt])
        volok = (V["rv5"] >= 1.3) if key == "kr" else np.ones(len(Fl), bool)
        print(key, "samples", len(Fl), "ext pct", np.nanpercentile(F["ext"], [25, 50, 75, 90]).round(1),
              "extA pct", np.nanpercentile(F["extA"], [25, 50, 75, 90]).round(2))
        res = {}
        for en, (cfg, exits) in BV.ENTRIES[key].items():
            if en == "all_up":
                continue
            with np.errstate(invalid="ignore"):
                m0 = G.mask_for(F, cfg) & gate & volok
            res[en] = {}
            for e in exits:
                ei = EX.index(e)
                base = BV.row(O, m0, ei, dt, years)
                rows = {"기준 (필터 없음)": base}
                for fname, fn in FILTERS.items():
                    with np.errstate(invalid="ignore"):
                        mf = m0 & np.asarray(fn(F), bool)
                    r = BV.row(O, mf, ei, dt, years)
                    if r:
                        r["verdict"] = BV.verdict(base, r)
                        r["keep"] = round(r["n"] / base["n"] * 100, 1) if base else None
                        # what the excluded (stretched) signals did
                        x = BV.row(O, m0 & ~np.asarray(fn(F), bool), ei, dt, years)
                        r["dropped"] = x and {"n": x["n"], "win": x["win"], "mean": x["mean"], "p10": x["p10"]}
                    rows[fname] = r
                    if r:
                        print(key, en, e, fname, r["n"], r["keep"], r["win"], r["mean"], r["p10"], r["verdict"],
                              "dropped", r["dropped"], {h: (z and (z["win"], z["mean"])) for h, z in r["halves"].items()})
                if base:
                    print(key, en, e, "BASE", base["n"], base["win"], base["mean"], base["p10"],
                          {h: (z and (z["win"], z["mean"])) for h, z in base["halves"].items()})
                res[en][e] = rows
        out[key] = res
    with open("app/data/pickext.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
