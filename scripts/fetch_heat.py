"""Market-wide heatmap data: S&P 500 (all constituents) and KOSPI (top 200 by market cap).

Writes <out>/data/heat.json:
  {"updated", "meta_updated",
   "us": {"title", "sectors": [{"name", "items": [{"t", "n", "c", "p", "d", "w", "y"}]}]},
   "kr": {...}}
  t ticker/code, n display name, c market cap, p last price, d/w/y % change (1 day / 1 week / 1 year)

Prices refresh at most once every ~50 min (cheaper on Yahoo); market caps and sectors
(the "meta") refresh weekly. Anything that fails falls back to the previously deployed file.
"""
import csv
import io
import json
import math
import os
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone

import yfinance as yf

OUT = sys.argv[1] if len(sys.argv) > 1 else "site"
PREV = os.environ.get("PREV_URL", "").rstrip("/")
NOW = datetime.now(timezone.utc)
SP500_CSV = "https://raw.githubusercontent.com/datasets/s-and-p-500-companies/main/data/constituents.csv"
KR_TOP = 200

SECTOR_KO = {
    # GICS (S&P 500 list) and Yahoo sector names
    "Information Technology": "정보기술", "Technology": "정보기술",
    "Communication Services": "커뮤니케이션",
    "Consumer Discretionary": "경기소비재", "Consumer Cyclical": "경기소비재",
    "Consumer Staples": "필수소비재", "Consumer Defensive": "필수소비재",
    "Financials": "금융", "Financial Services": "금융",
    "Health Care": "헬스케어", "Healthcare": "헬스케어",
    "Industrials": "산업재", "Energy": "에너지", "Utilities": "유틸리티",
    "Materials": "소재", "Basic Materials": "소재", "Real Estate": "부동산",
}


def get(url, timeout=30):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return r.read()


def load_prev():
    if not PREV:
        return None
    try:
        return json.loads(get(f"{PREV}/heat.json?t={int(time.time())}", 20))
    except Exception as e:
        print("no previous heat.json:", e)
        return None


def age_minutes(iso):
    try:
        return (NOW - datetime.fromisoformat(iso)).total_seconds() / 60
    except Exception:
        return 1e9


def clean(v):
    """NaN/inf -> None so the file stays valid JSON for the browser."""
    if isinstance(v, float):
        return v if math.isfinite(v) else None
    if isinstance(v, dict):
        return {k: clean(x) for k, x in v.items()}
    if isinstance(v, list):
        return [clean(x) for x in v]
    return v


def write(data):
    for m in ("us", "kr"):
        h = data.get(m) or {}
        its = [x for sc in h.get("sectors", []) for x in sc.get("items", [])]
        print(f"heat check {m}: title={h.get('title')!r} sectors={len(h.get('sectors', []))} items={len(its)}",
              "bad_c=", sum(1 for x in its if not isinstance(x.get("c"), (int, float)) or not math.isfinite(x["c"]) or x["c"] <= 0),
              "bad_p=", sum(1 for x in its if not isinstance(x.get("p"), (int, float)) or not math.isfinite(x["p"])),
              "sample=", json.dumps(its[:2], ensure_ascii=False, default=str)[:400])
    os.makedirs(os.path.join(OUT, "data"), exist_ok=True)
    with open(os.path.join(OUT, "data", "heat.json"), "w", encoding="utf-8") as f:
        json.dump(clean(data), f, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


# ---------- universes ----------
def us_universe():
    rows = list(csv.DictReader(io.StringIO(get(SP500_CSV).decode("utf-8"))))
    out = []
    for r in rows:
        sym = r.get("Symbol", "").strip()
        if sym:
            out.append({"t": sym, "y": sym.replace(".", "-"), "n": sym,
                        "s": SECTOR_KO.get(r.get("GICS Sector", ""), r.get("GICS Sector", "기타"))})
    print("S&P 500 constituents:", len(out))
    return out


def kr_universe():
    """Top KOSPI names by market cap (kr_list: FDR, else Naver ranking); caps filled later if missing."""
    sys.path.insert(0, os.path.dirname(__file__))
    from kr_list import ranked
    rows = ranked("KOSPI", KR_TOP)
    if len(rows) < KR_TOP // 2:
        raise RuntimeError("KOSPI list too short")
    out = [{"t": c, "y": c + ".KS", "n": n, **({"c": cap} if cap else {})} for c, n, cap in rows]
    print("KOSPI top:", len(out))
    return out


def kr_fallback():
    try:
        with open("heatmap.json", encoding="utf-8") as f:
            h = json.load(f)
    except Exception:
        return []
    return [{"t": x["tk"], "y": x["tk"] + ".KS", "n": x["name"], "s": g["name"]}
            for g in h.get("kr", []) for x in g.get("tickers", [])]


# ---------- meta (caps + sectors), weekly ----------
def fill_meta(items, need_sector, prev_meta):
    for i, it in enumerate(items):
        pm = prev_meta.get(it["t"], {})
        if not (num(it.get("c")) or 0) > 0:
            it.pop("c", None)
        if "c" not in it and (num(pm.get("c")) or 0) > 0:
            it["c"] = pm["c"]
        if need_sector and pm.get("s"):
            it["s"] = pm["s"]
        if it.get("c") and (it.get("s") or not need_sector):
            continue
        try:
            tk = yf.Ticker(it["y"])
            if not it.get("c"):
                it["c"] = float(tk.fast_info["market_cap"] or 0)
            if need_sector and not it.get("s"):
                sec = (tk.info or {}).get("sector", "")
                it["s"] = SECTOR_KO.get(sec, sec or "기타")
        except Exception as e:
            print("  meta failed", it["t"], e)
        if i % 50 == 0:
            print("  meta", i, "/", len(items))
        time.sleep(0.15)
    return items


# ---------- prices ----------
def changes(items):
    syms = [it["y"] for it in items]
    df = yf.download(syms, period="1y", interval="1d", group_by="ticker",
                     auto_adjust=False, threads=True, progress=False)
    ok = 0
    for it in items:
        try:
            c = df[it["y"]]["Close"].dropna()
        except Exception:
            continue
        if len(c) < 2:
            continue
        last, prev = float(c.iloc[-1]), float(c.iloc[-2])
        wk = float(c.iloc[-6]) if len(c) > 6 else float(c.iloc[0])
        mo = float(c.iloc[-22]) if len(c) > 22 else float(c.iloc[0])
        yr = float(c.iloc[0])
        it.update(p=round(last, 2), d=round((last / prev - 1) * 100, 2), w=round((last / wk - 1) * 100, 2),
                  m=round((last / mo - 1) * 100, 2), y=round((last / yr - 1) * 100, 2))
        ok += 1
    print("prices", ok, "/", len(items))
    return items


def num(v):
    """Finite float or None (handles numpy types, strings, NaN)."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def group(items, title):
    sec = {}
    fin = lambda v: num(v) is not None
    caps = sorted(num(it.get("c")) for it in items if (num(it.get("c")) or 0) > 0)
    fill = caps[len(caps) // 4] if caps else 1.0  # unknown cap -> small tile instead of dropping the name
    nocap = 0
    for it in items:
        if not fin(it.get("p")):
            continue
        it["p"] = num(it["p"])
        if (num(it.get("c")) or 0) <= 0:
            it["c"], nocap = fill, nocap + 1
        else:
            it["c"] = num(it["c"])
        for k in ("d", "w", "m", "y"):
            it[k] = num(it.get(k))
        sec.setdefault(it.get("s") or "기타", []).append(
            {k: it[k] for k in ("t", "n", "c", "p", "d", "w", "m", "y")})
    sectors = [{"name": k, "items": sorted(v, key=lambda x: -x["c"])} for k, v in sec.items()]
    sectors.sort(key=lambda s: -sum(x["c"] for x in s["items"]))
    print(f"group {title}: {len(items)} in, {sum(len(x['items']) for x in sectors)} out, {nocap} without market cap")
    return {"title": title, "sectors": sectors}


def main():
    sys.path.insert(0, os.path.dirname(__file__))
    import mkt_hours as MH
    prev = load_prev()
    has_m = bool(prev) and any("m" in x for s in prev.get("us", {}).get("sectors", [])[:1] for x in s["items"][:1])
    kr_ok = bool(prev) and prev.get("kv") == 5 and sum(len(x.get("items", [])) for x in prev.get("kr", {}).get("sectors", [])) > 0
    built = (prev or {}).get("built") or {}
    # each market refreshes every run while it trades, once more after its close, then rests
    redo = {"us", "kr"}
    if prev and has_m and kr_ok and not os.environ.get("HEAT_FORCE"):
        redo = {m for m in ("us", "kr") if m not in prev or MH.needs_refresh(m, built.get(m))}
    if not redo:
        print("heat: both markets closed and settled, carried over")
        write(prev)
        return
    print("heat refresh", sorted(redo))
    meta_fresh = prev and age_minutes(prev.get("meta_updated", "")) < 7 * 24 * 60
    prev_meta = {}
    if meta_fresh:
        for m in ("us", "kr"):
            for s in prev.get(m, {}).get("sectors", []):
                for x in s["items"]:
                    prev_meta[x["t"]] = {"c": x.get("c"), "s": s["name"]}
    out = {"updated": NOW.isoformat(timespec="seconds"), "kv": 5, "built": dict(built),
           "meta_updated": prev.get("meta_updated") if meta_fresh else NOW.isoformat(timespec="seconds")}
    try:
        if "us" not in redo:
            raise KeyError("carried")
        us = fill_meta(us_universe(), False, prev_meta)
        out["us"] = group(changes(us), "S&P 500")
        out["built"]["us"] = NOW.isoformat(timespec="seconds")
    except Exception as e:
        if str(e) != "'carried'":
            print("US heat failed:", e)
        if prev and "us" in prev:
            out["us"] = prev["us"]
    try:
        if "kr" not in redo:
            raise KeyError("carried")
        try:
            kr, title = kr_universe(), f"코스피 시가총액 상위 {KR_TOP}"
            need_sector = True
        except Exception as e:
            print("KOSPI list failed, using fallback list:", e)
            kr, title, need_sector = kr_fallback(), "코스피 주요 종목", False
        kr = fill_meta(kr, need_sector, prev_meta)
        out["kr"] = group(changes(kr), title)
        out["built"]["kr"] = NOW.isoformat(timespec="seconds")
    except Exception as e:
        if str(e) != "'carried'":
            print("KR heat failed:", e)
        if prev and "kr" in prev:
            out["kr"] = prev["kr"]
    if "us" not in out and "kr" not in out:
        if prev:
            write(prev)
        sys.exit(0)
    write(out)
    print("heat written:", {m: sum(len(s["items"]) for s in out[m]["sectors"]) for m in ("us", "kr") if m in out})


if __name__ == "__main__":
    main()
