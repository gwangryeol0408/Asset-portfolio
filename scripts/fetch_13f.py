"""Latest two 13F-HR filings for a few well-known managers, from SEC EDGAR.

Writes app/data/13f.json (committed, so the quarterly data and the CUSIP->ticker
cache survive between runs) and copies it into the site folder given as argv[1].
SEC is only re-queried when the cached file is more than a day old.
"""
import json
import os
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

MANAGERS = [
    ("buffett", "워런 버핏", 1067983),
    ("druckenmiller", "스탠리 드러켄밀러", 1536411),
    ("tepper", "데이비드 테퍼", 1656456),
    ("klarman", "세스 클라먼", 1061768),
    ("wood", "캐시 우드", 1697748),
]
UA = {"User-Agent": "AssetPortfolio gwangryeol0408@users.noreply.github.com", "Accept": "application/json, text/xml, */*"}
PATH = "app/data/13f.json"


def get(url, data=None, headers=None):
    req = urllib.request.Request(url, data=data, headers=headers or UA)
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


def filings(cik):
    sub = json.loads(get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json"))
    rec = sub["filings"]["recent"]
    out, seen = [], set()
    for i, form in enumerate(rec["form"]):
        if form != "13F-HR" or rec["reportDate"][i] in seen:
            continue
        seen.add(rec["reportDate"][i])
        out.append({"acc": rec["accessionNumber"][i], "filed": rec["filingDate"][i], "period": rec["reportDate"][i]})
        if len(out) == 2:
            break
    return sub.get("name", ""), out


def holdings(cik, acc):
    base = f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace('-', '')}"
    idx = json.loads(get(base + "/index.json"))
    xmls = [it for it in idx["directory"]["item"] if it["name"].lower().endswith(".xml") and it["name"].lower() != "primary_doc.xml"]
    xmls.sort(key=lambda it: ("info" not in it["name"].lower(), -int(it.get("size") or 0)))
    time.sleep(0.3)
    root = ET.fromstring(get(f"{base}/{xmls[0]['name']}"))
    tag = lambda e: e.tag.rsplit("}", 1)[-1]
    agg = {}
    for row in root.iter():
        if tag(row) != "infoTable":
            continue
        f = {}
        for e in row.iter():
            f[tag(e)] = (e.text or "").strip()
        if f.get("putCall"):
            continue  # options are reported by notional; leave them out
        cu = f.get("cusip", "").upper()
        x = agg.setdefault(cu, {"n": f.get("nameOfIssuer", ""), "cusip": cu, "v": 0, "sh": 0})
        x["v"] += float(f.get("value") or 0)
        x["sh"] += float(f.get("sshPrnamt") or 0)
    return agg


def figi(cusips, cache):
    need = [c for c in cusips if c and c not in cache]
    for i in range(0, len(need), 10):
        chunk = need[i:i + 10]
        body = json.dumps([{"idType": "ID_CUSIP", "idValue": c} for c in chunk]).encode()
        try:
            res = json.loads(get("https://api.openfigi.com/v3/mapping", body, {"Content-Type": "application/json"}))
        except Exception as e:
            print("  openfigi failed:", e)
            break
        for c, r in zip(chunk, res):
            d = (r.get("data") or [])
            us = [x for x in d if x.get("exchCode") in ("US", "UN", "UW", "UQ", "UA", "UR")] or d
            cache[c] = us[0].get("ticker", "") if us else ""
        time.sleep(2.6)  # 25 requests/minute without an API key
    return cache


def build(prev):
    cache = dict(prev.get("cusipMap", {}))
    out = []
    for mid, person, cik in MANAGERS:
        print("13F", mid)
        try:
            firm, fl = filings(cik)
            time.sleep(0.3)
            old = next((m for m in prev.get("managers", []) if m["id"] == mid), None)
            if old and fl and old.get("acc") == fl[0]["acc"]:
                out.append(old)  # same filing as last time: reuse
                continue
            cur = holdings(cik, fl[0]["acc"])
            pre = holdings(cik, fl[1]["acc"]) if len(fl) > 1 else {}
        except Exception as e:
            body = getattr(e, "read", lambda: b"")()[:300]
            print("  failed:", e, body.decode("utf-8", "ignore").replace("\n", " ")[:300])
            old = next((m for m in prev.get("managers", []) if m["id"] == mid), None)
            if old:
                out.append(old)
            continue
        tot = sum(x["v"] for x in cur.values()) or 1
        rows = []
        for cu, x in cur.items():
            p = pre.get(cu)
            if not p:
                chg, d = "new", None
            else:
                d = (x["sh"] / p["sh"] - 1) * 100 if p["sh"] else None
                chg = "add" if d and d > 0.5 else "cut" if d and d < -0.5 else "same"
            rows.append({**x, "w": round(x["v"] / tot * 100, 2), "chg": chg, "dsh": None if d is None else round(d, 1)})
        exits = [{**p, "w": 0, "chg": "exit", "dsh": -100.0, "v": 0, "pv": p["v"]} for cu, p in pre.items() if cu not in cur]
        rows.sort(key=lambda r: -r["v"])
        ptot = sum(p["v"] for p in pre.values()) or 1
        for r in rows:  # value-weighted change, used to rank this quarter's buys and sells
            p = pre.get(r["cusip"])
            r["flow"] = round((r["sh"] - (p["sh"] if p else 0)) * (r["v"] / r["sh"] if r["sh"] else 0))
        for e in exits:
            e["flow"] = -round(e["pv"])
            e["pw"] = round(e["pv"] / ptot * 100, 2)
        top = rows[:15]
        buys = sorted([r for r in rows if r["chg"] in ("new", "add")], key=lambda r: -r["flow"])[:10]
        sells = sorted([r for r in rows if r["chg"] == "cut"] + exits, key=lambda r: r["flow"])[:10]
        figi({r["cusip"] for r in top + buys + sells}, cache)
        slim = lambda r: {k: r.get(k) for k in ("n", "cusip", "w", "chg", "dsh", "flow", "pw")} | {"t": cache.get(r["cusip"], ""), "v": round(r["v"])}
        out.append({"id": mid, "person": person, "firm": firm, "cik": cik, "acc": fl[0]["acc"], "period": fl[0]["period"],
                    "filed": fl[0]["filed"], "prevPeriod": fl[1]["period"] if len(fl) > 1 else None,
                    "total": round(tot), "count": len(rows),
                    "top": [slim(r) for r in top], "buys": [slim(r) for r in buys], "sells": [slim(r) for r in sells]})
    # securities that two or more managers bought (new or added) in their latest quarter
    seen = {}
    for m in out:
        for r in m["buys"]:
            k = r["t"] or r["cusip"]
            x = seen.setdefault(k, {"n": r["n"], "t": r["t"], "who": []})
            if m["id"] not in x["who"]:
                x["who"].append(m["id"])
    cons = sorted([x for x in seen.values() if len(x["who"]) >= 2], key=lambda x: -len(x["who"]))
    return {"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "managers": out,
            "consensus": cons, "cusipMap": cache}


def main():
    site = sys.argv[1] if len(sys.argv) > 1 else None
    prev = {}
    if os.path.exists(PATH):
        with open(PATH, encoding="utf-8") as f:
            prev = json.load(f)
    fresh = False
    try:
        age = datetime.now(timezone.utc) - datetime.fromisoformat(prev["updated"])
        fresh = age.total_seconds() < 86400 and prev.get("managers")
    except (KeyError, ValueError):
        pass
    if not fresh:
        data = build(prev)
        if data["managers"]:
            with open(PATH, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=0)
            prev = data
    if site and prev:
        os.makedirs(os.path.join(site, "data"), exist_ok=True)
        with open(os.path.join(site, "data", "13f.json"), "w", encoding="utf-8") as f:
            json.dump({k: v for k, v in prev.items() if k != "cusipMap"}, f, ensure_ascii=False, separators=(",", ":"))


if __name__ == "__main__":
    main()
