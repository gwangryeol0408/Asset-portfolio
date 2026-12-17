"""Market scan: run the rules in strategies.py over S&P 500, Nasdaq-100, KOSPI top 200, KOSDAQ top 150.

Daily bars only change once a day, so the scan re-runs when the previous screen.json is older
than MAX_AGE_H; a market is rescanned only after its own new close, otherwise carried over. Output: <site>/data/screen.json
"""
import csv
import io
import json
import os
import sys
import time
import urllib.request
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(__file__))
SCAN_VER = 7  # 2: KR volume confirmation (app/data/pickvol.json); 3: KR universe fixed to real market-cap ranking
from strategies import STRATEGIES, HP_STATS, VOL_RULE, composite, evaluate, high_prob  # noqa: E402
import ma_pullback  # noqa: E402

OUT = sys.argv[1] if len(sys.argv) > 1 else "site"
PREV = os.environ.get("PREV_URL", "").rstrip("/")
MAX_AGE_H = 24 * 4  # safety net only: a market is rescanned after each of its own closes
SP500_CSV = "https://raw.githubusercontent.com/datasets/s-and-p-500-companies/main/data/constituents.csv"
NDX_API = "https://api.nasdaq.com/api/quote/list-type/nasdaq100"
KEEP = 40


def get(url, headers=None, timeout=30):
    req = urllib.request.Request(url, headers=headers or {"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def write(data):
    os.makedirs(os.path.join(OUT, "data"), exist_ok=True)
    with open(os.path.join(OUT, "data", "screen.json"), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))


def universes():
    us, kr = {}, {}
    try:
        for r in csv.DictReader(io.StringIO(get(SP500_CSV).decode("utf-8"))):
            s = r.get("Symbol", "").strip()
            if s:
                us[s] = {"t": s, "y": s.replace(".", "-"), "n": r.get("Security", s), "x": "S&P500"}
    except Exception as e:
        print("sp500 list failed:", e)
    try:
        js = json.loads(get(NDX_API, {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}))
        for r in js["data"]["data"]["rows"]:
            s = r["symbol"].strip()
            if s in us:
                us[s]["x"] = "S&P500·NDX"
            else:
                us[s] = {"t": s, "y": s.replace(".", "-"), "n": r.get("companyName", s), "x": "NDX"}
    except Exception as e:
        print("nasdaq100 list failed:", e)
    try:
        from kr_list import ranked
        for mk, suf, top in (("KOSPI", ".KS", 200), ("KOSDAQ", ".KQ", 150)):
            for code, name, _ in ranked(mk, top):
                kr[code] = {"t": code, "y": code + suf, "n": name, "x": mk}
    except Exception as e:
        print("kr list failed:", e)
    print("universe us", len(us), "kr", len(kr))
    return us, kr


def download(items):
    import yfinance as yf
    syms = [v["y"] for v in items.values()]
    by_y = {v["y"]: k for k, v in items.items()}
    bars = {}
    for i in range(0, len(syms), 80):
        chunk = syms[i:i + 80]
        try:
            df = yf.download(chunk, period="2y", interval="1d", group_by="ticker", auto_adjust=False,
                             threads=True, progress=False)
        except Exception as e:
            print("download failed:", e)
            continue
        for s in chunk:
            try:
                d = df[s] if len(chunk) > 1 else df
                d = d.dropna(subset=["Close"])
                bars[by_y[s]] = [[int(ix.timestamp()), float(r["Open"]), float(r["High"]), float(r["Low"]), float(r["Close"]),
                                  float(r["Volume"]) if r["Volume"] == r["Volume"] else 0.0]
                                 for ix, r in d.iterrows()]
            except Exception:
                pass
        time.sleep(1)
    return bars


def pct(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, max(0, int(q * (len(xs) - 1))))] if xs else None


def regime(bars, days=126):
    """Market breadth: share of names above their 200-day and 50-day averages, now and for the last ~6 months."""
    a200, a50, n = [0] * days, [0] * days, [0] * days
    for b in bars.values():
        c = [x[4] for x in b]
        if len(c) < 200 + days:
            continue
        cs = [0.0]
        for v in c:
            cs.append(cs[-1] + v)
        L = len(c)
        for j in range(days):
            i = L - days + j  # bar index
            m200 = (cs[i + 1] - cs[i + 1 - 200]) / 200
            m50 = (cs[i + 1] - cs[i + 1 - 50]) / 50
            n[j] += 1
            a200[j] += c[i] > m200
            a50[j] += c[i] > m50
    h200 = [round(a200[j] / n[j] * 100, 1) if n[j] else None for j in range(days)]
    h50 = [round(a50[j] / n[j] * 100, 1) if n[j] else None for j in range(days)]
    now = h200[-1]
    label = None if now is None else "strong" if now >= 60 else "weak" if now < 40 else "neutral"
    return {"b200": now, "b50": h50[-1], "hist": h200, "label": label}


GATE = {"us": ("^GSPC", "S&P500 50일선 > 200일선"), "kr": ("^KS11", "코스피 3개월 전보다 상승")}


def gate(market):
    """New-buy switch from the long-run test (app/data/pickregime.json):
    US: S&P 500 50-day average above its 200-day; KR: KOSPI above its level 63 sessions ago."""
    import yfinance as yf
    sym, rule = GATE[market]
    df = yf.download(sym, period="2y", interval="1d", auto_adjust=True, progress=False)
    if hasattr(df.columns, "levels"):
        df.columns = df.columns.get_level_values(0)
    df = df.dropna(subset=["Close"])
    d = [ix.date().isoformat() for ix in df.index]
    c = [float(x) for x in df["Close"]]
    on = []
    for i in range(len(c)):
        if i < 200:
            on.append(None)
        elif market == "us":
            on.append(sum(c[i - 49:i + 1]) / 50 > sum(c[i - 199:i + 1]) / 200)
        else:
            on.append(c[i] > c[i - 63])
    now = on[-1]
    since = d[-1]
    for i in range(len(on) - 1, -1, -1):
        if on[i] != now:
            break
        since = d[i]
    i = len(c) - 1
    val = ({"m50": round(sum(c[i - 49:i + 1]) / 50, 2), "m200": round(sum(c[i - 199:i + 1]) / 200, 2)} if market == "us"
           else {"c": round(c[i], 2), "c63": round(c[i - 63], 2)})
    return {"on": bool(now), "rule": rule, "since": since, "asof": d[-1], "px": round(c[-1], 2), **val}


def scan(items, bars, market="us"):
    moms = []
    for k, b in bars.items():
        cl = [x[4] for x in b]
        if len(cl) >= 253:
            moms.append((cl[-22] / cl[-253] - 1) * 100)
    cut = (pct(moms, 0.9), pct(moms, 0.1)) if len(moms) > 20 else None
    q = [pct(moms, i / 10) for i in range(11)] if len(moms) > 20 else None
    res = {}
    for k, b in bars.items():
        ev = evaluate(b, cut)
        if ev:
            res[k] = ev
    hits = {}
    for s in STRATEGIES:
        sid = s["id"]
        side = {"buy": [], "sell": []}
        for k, ev in res.items():
            r = ev["s"].get(sid)
            if not r:
                continue
            if sid == "mom":
                if r["st"] in side:
                    side[r["st"]].append((k, ev, r))
            elif r["trig"] in side:
                side[r["trig"]].append((k, ev, r))
        for sd, lst in side.items():
            if sid == "mom":
                lst.sort(key=lambda z: -z[1]["mom"] if sd == "buy" else z[1]["mom"])
            else:
                lst.sort(key=lambda z: (z[2]["ago"], -abs(z[1]["chg"])))
            side[sd] = [{"t": k, "n": items[k]["n"], "x": items[k]["x"], "px": ev["px"], "chg": ev["chg"],
                         "ago": r["ago"], "info": r["info"]} for k, ev, r in lst[:KEEP]]
        hits[sid] = {**side, "nb": sum(1 for ev in res.values() if (ev["s"].get(sid) or {}).get("trig" if sid != "mom" else "st") == "buy"),
                     "ns": sum(1 for ev in res.values() if (ev["s"].get(sid) or {}).get("trig" if sid != "mom" else "st") == "sell")}
    # names where most rules agree (state, not just fresh triggers)
    agree = []
    for k, ev in res.items():
        nb = sum(1 for r in ev["s"].values() if r["st"] == "buy")
        ns = sum(1 for r in ev["s"].values() if r["st"] == "sell")
        agree.append({"t": k, "n": items[k]["n"], "x": items[k]["x"], "px": ev["px"], "chg": ev["chg"], "nb": nb, "ns": ns,
                      "on": [sid for sid, r in ev["s"].items() if r["st"] == "buy"],
                      "off": [sid for sid, r in ev["s"].items() if r["st"] == "sell"]})
    top = sorted([a for a in agree if a["nb"] >= 5], key=lambda a: (-a["nb"], a["ns"]))[:25]
    bot = sorted([a for a in agree if a["ns"] >= 4], key=lambda a: (-a["ns"], a["nb"]))[:25]
    rg = regime(bars)
    pick = {"buy": [], "sell": [], "hp": []}
    for k, ev in res.items():
        cp = composite(ev, q)
        if high_prob(ev, q, rg["b200"], market):
            px, atr = ev["px"], ev["lv"]["atr"]
            pick["hp"].append({"t": k, "n": items[k]["n"], "x": items[k]["x"], "px": px, "chg": ev["chg"], "lv": ev["lv"],
                               "tp": round(px * 1.05, 4), "sl": round(px * 0.88, 4), "why": cp["why"] or [],
                               "tim": [x for x in ("turtle", "hi52", "sepa", "rsi2") if ev["s"][x]["trig"] == "buy"],
                               "score": cp.get("score", 0), "mp": cp.get("mp"), "vol": ev.get("vol")})
        vo = ev.get("vol") or {}
        if cp["v"] == "buy":
            if vo.get("ok"):
                cp["why"] = cp["why"] + [f"거래량 동반 (5일 평균 {vo['rv5']:.1f}배)"]
            elif cp["tier"] == 3 and market in VOL_RULE:  # KR: entry waits for volume (pickvol.json)
                cp["tier"] = 2
                cp["why"] = cp["why"] + ["거래량 확인 대기"]
        if cp["v"] in ("buy", "sell"):
            pick[cp["v"]].append({"t": k, "n": items[k]["n"], "x": items[k]["x"], "px": ev["px"], "chg": ev["chg"], "lv": ev["lv"], **cp})
    pick["allBuy"] = {z["t"]: z["n"] for z in pick["buy"]}  # every trend candidate, before the top-30 cut
    for sd in ("buy", "sell"):
        pick[sd].sort(key=lambda z: (-z["tier"], -z["score"]))
        pick[sd] = pick[sd][:30]
    pick["hp"].sort(key=lambda z: -(z["mp"] or 0))
    ma3 = {"sig": [], "watch": []}
    for k, b in bars.items():
        try:
            r = ma_pullback.evaluate(b)
        except Exception:
            r = None
        if r:
            sd = "sig" if "sig" in r else "watch"
            ma3[sd].append({"t": k, "n": items[k]["n"], "x": items[k]["x"], **r[sd]})
    ma3["sig"].sort(key=lambda z: (z["ago"], -(z["vr"] or 0)))
    ma3["watch"].sort(key=lambda z: -(z["vr"] or 0))
    ma3["sig"], ma3["watch"] = ma3["sig"][:40], ma3["watch"][:40]
    pick["ma3"] = ma3
    print(market, "ma3 sig", len(ma3["sig"]), [z["t"] for z in ma3["sig"][:8]], "watch", len(ma3["watch"]), flush=True)
    return {"hpStats": HP_STATS.get(market), "n": len(res), "cut": cut, "q": q, "hits": hits, "agreeBuy": top, "agreeSell": bot, "pick": pick, "regime": rg}


def closed_day(market):
    """Latest daily bar of the market index whose session has closed (KR 16:00 KST, US 16:30 ET)."""
    import yfinance as yf
    from datetime import timedelta
    df = yf.download(GATE[market][0], period="10d", interval="1d", progress=False)
    days = [ix.date() for ix in df.dropna(how="all").index]
    now = datetime.now(timezone.utc)
    for d in reversed(days):
        close_utc = (datetime(d.year, d.month, d.day, 7, 0, tzinfo=timezone.utc) if market == "kr"
                     else datetime(d.year, d.month, d.day, 21, 30, tzinfo=timezone.utc))
        if now >= close_utc + timedelta(minutes=20):
            return d.isoformat()
    return None


def main():
    prev = None
    if PREV:
        try:
            prev = json.loads(get(f"{PREV}/screen.json?t={int(time.time())}"))
        except Exception as e:
            print("no previous screen.json:", e)
    redo = {"us", "kr"}  # markets to rescan
    if prev and prev.get("updated"):
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(prev["updated"])).total_seconds() / 3600
        closed = {}
        for mk in ("us", "kr"):
            try:
                closed[mk] = closed_day(mk)
            except Exception as e:
                print("closed day failed:", e)
        pm = prev.get("m", {})
        if os.environ.get("FORCE_SCREEN") != "1" and prev.get("ver") == SCAN_VER and age < MAX_AGE_H:
            # signals are close-based: rescan a market only after its own new close
            redo = {mk for mk in ("us", "kr") if mk not in pm or "gate" not in pm[mk]
                    or (closed.get(mk) and closed[mk] > (pm[mk].get("closed") or ""))}
        if not redo:
            print(f"screen: no new close ({age:.1f}h old), carried over")
            write(prev)
            return
        print("screen rescan", sorted(redo), {mk: closed.get(mk) for mk in redo})
    us, kr = universes()
    data = {"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "strategies": STRATEGIES, "m": {}, "ver": SCAN_VER}
    for key, items in (("us", us), ("kr", kr)):
        if key not in redo or not items:
            if prev and key in prev.get("m", {}):
                data["m"][key] = prev["m"][key]
            continue
        bars = download(items)
        print(key, "bars", len(bars))
        data["m"][key] = scan(items, bars, key)
        try:
            data["m"][key]["closed"] = closed_day(key)
        except Exception:
            data["m"][key]["closed"] = ((prev or {}).get("m", {}).get(key) or {}).get("closed")
        try:
            data["m"][key]["gate"] = gate(key)
        except Exception as e:
            print("gate failed:", e)
            if prev and (prev.get("m", {}).get(key) or {}).get("gate"):
                data["m"][key]["gate"] = prev["m"][key]["gate"]
        pk = data["m"][key]["pick"]
        print(key, "gate", data["m"][key].get("gate"), "regime", data["m"][key]["regime"]["b200"], "hp", len(pk["hp"]), [x["t"] for x in pk["hp"][:10]], "t3", sum(1 for x in pk["buy"] if x["tier"] == 3))
    if not data["m"] and prev:
        write(prev)
        return
    write(data)


if __name__ == "__main__":
    main()
