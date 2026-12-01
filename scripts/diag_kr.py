import json, urllib.request
B = "https://gwangryeol0408.github.io/Asset-portfolio/data/"
g = lambda f: json.loads(urllib.request.urlopen(B + f + "?t=1", timeout=30).read())
scr, fund, mk = g("screen.json"), g("fund.json"), g("market.json")
print("updated", scr.get("updated"), "fx", mk["items"].get("usdkrw", {}).get("last"))
items = fund.get("items", {})
for m in ("us", "kr"):
    sm = scr["m"].get(m) or {}
    print("==", m, "gate", sm.get("gate"), "closed", sm.get("closed"), "hpStats", sm.get("hpStats"))
    pk = sm.get("pick") or {}
    q = (fund.get("qual") or {}).get(m) or {}
    C = []
    for x in pk.get("hp", []):
        C.append(("hp", x))
    for x in pk.get("buy", []):
        if x.get("tier") == 3 and not any(c[1]["t"] == x["t"] for c in C):
            C.append(("tr", x))
    for kind, x in C:
        lv = x.get("lv") or {}
        st = (x["px"] - lv["ma50"]) / lv["atr"] if lv.get("atr") and lv.get("ma50") else None
        ext = (x["px"] / lv["ma50"] - 1) * 100 if lv.get("ma50") else None
        f = items.get(x["t"]) or {}
        good = x["t"] in q
        rank = (3 + (f.get("score") or 50) / 50 if good else 0) + (2 if kind == "hp" else 0) + min(x.get("score") or 0, 10) / 10 + (-1.5 if st and st >= 5 else .5)
        print(f"{rank:5.2f} {kind} {x['t']:8} {x['n'][:22]:22} px {x['px']} atr% {lv.get('atr',0)/x['px']*100:.1f} ext50 {ext and round(ext,1)} stretchA {st and round(st,1)} good {good} fscore {f.get('score')} why {x.get('why')} tim {x.get('tim')} chg {x.get('chg')} vol {x.get('vol')}")
