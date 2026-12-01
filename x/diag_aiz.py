import sys, json
sys.path.insert(0, "scripts")
import yfinance as yf
from strategies import evaluate
for t in ["AIZ", "WAB", "GRMN", "TRGP"]:
    d = yf.download(t, period="10y", interval="1d", auto_adjust=False, progress=False)
    d.columns = [c[0] if isinstance(c, tuple) else c for c in d.columns]
    d = d.dropna(subset=["Close"])
    b = [[int(ix.timestamp()), float(r.Open), float(r.High), float(r.Low), float(r.Close), float(r.Volume)] for ix, r in d.iterrows()]
    ev = evaluate(b[-504:])
    c = [x[4] for x in b]; lv = ev["lv"]
    print("=====", t, str(d.index[-1].date()))
    print("px", ev["px"], "chg", ev["chg"], "mom", ev["mom"], "dd52", ev["dd52"], "lv", lv, "vol", ev["vol"])
    print("ma50 gap %.1f%%  ATRx %.1f  ma200 gap %.1f%%" % ((ev["px"]/lv["ma50"]-1)*100, (ev["px"]-lv["ma50"])/lv["atr"], (ev["px"]/lv["ma200"]-1)*100))
    for k, r in ev["s"].items(): print("  ", k, r)
    print("last 15 closes", [round(x, 2) for x in c[-15:]])
    # history: forward returns after past hi52/turtle triggers while above ma50>ma200
    res = []
    for e in range(260, len(b) - 60):
        sub = b[:e + 1]
        hi = max(x[2] for x in sub[-253:-1])
        if sub[-1][4] > hi and sub[-2][4] <= max(x[2] for x in sub[-254:-2]):
            m50 = sum(x[4] for x in sub[-50:]) / 50; m200 = sum(x[4] for x in sub[-200:]) / 200
            if sub[-1][4] > m200 and m50 > m200:
                f = [x[4] for x in b[e + 1:e + 61]]
                res.append(((f[-1] / sub[-1][4] - 1) * 100, (min(f) / sub[-1][4] - 1) * 100, (max(f) / sub[-1][4] - 1) * 100))
    if res:
        n = len(res); w = sum(1 for r in res if r[0] > 0)
        print("past 52w-high breakouts (10y): n", n, "win60d %.0f%%" % (w / n * 100), "mean60d %.1f%%" % (sum(r[0] for r in res) / n),
              "avg worst %.1f%%" % (sum(r[1] for r in res) / n), "hit -12%% %d" % sum(1 for r in res if r[1] <= -12), "hit +15%% %d" % sum(1 for r in res if r[2] >= 15))
