"""KOSPI / KOSDAQ names ranked by market cap.

FinanceDataReader's KRX listing now comes back with Close / Marcap blank (NaN) but share counts
(Stocks) still filled, which silently turned "top 200 by market cap" into "first 200 alphabetically".
So: use Marcap when it is filled; otherwise market cap = Stocks x last close from Yahoo.
The ranking is cached in <OUT>/data/kr_rank.json (and read back from the previous deploy) for 30 days.
Returns [(code, name, cap)] in market-cap order, SPACs and preferred shares removed.
"""
import json
import math
import os
import sys
import time
import urllib.request
from datetime import datetime, timezone

OUT = sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else "site"
PREV = os.environ.get("PREV_URL", "").rstrip("/")
CACHE = os.path.join(OUT, "data", "kr_rank.json")
MAX_AGE_H = 24 * 30  # market-cap ranking: monthly is enough for a top-200/150 universe
_MEM = {}


def _skip(code, name):
    return len(code) != 6 or not code.isdigit() or "스팩" in name or name.endswith("우") or "우B" in name or "우(전환)" in name


def _fin(v):
    try:
        f = float(v)
        return f if math.isfinite(f) and f > 0 else None
    except (TypeError, ValueError):
        return None


def _age_h(iso):
    try:
        return (datetime.now(timezone.utc) - datetime.fromisoformat(iso)).total_seconds() / 3600
    except Exception:
        return 1e9


def _load_cache():
    for src in ("local", "prev"):
        try:
            if src == "local":
                with open(CACHE, encoding="utf-8") as f:
                    d = json.load(f)
            elif PREV:
                d = json.loads(urllib.request.urlopen(f"{PREV}/kr_rank.json?t={int(time.time())}", timeout=20).read())
            else:
                continue
            if d.get("v") == 3 and _age_h(d.get("updated", "")) < MAX_AGE_H and all(len(d.get(m, [])) > 100 for m in ("KOSPI", "KOSDAQ")):
                if src == "prev":
                    _save(d)
                return d
        except Exception:
            pass
    return None


def _save(d):
    try:
        os.makedirs(os.path.dirname(CACHE), exist_ok=True)
        with open(CACHE, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, separators=(",", ":"))
    except Exception as e:
        print("kr_rank save failed:", e)


def _yahoo_close(syms):
    import yfinance as yf
    px = {}
    for i in range(0, len(syms), 250):
        chunk = syms[i:i + 250]
        try:
            df = yf.download(chunk, period="10d", interval="1d", group_by="ticker", auto_adjust=False,
                             threads=True, progress=False)
        except Exception as e:
            print("yahoo close chunk failed:", e)
            continue
        for s in chunk:
            try:
                d = (df[s] if len(chunk) > 1 else df).dropna(subset=["Close"])
                # suspended / halted names keep a frozen price with zero volume: leave them out
                if len(d) and float(d["Volume"].fillna(0).sum()) > 0:
                    px[s] = float(d["Close"].iloc[-1])
            except Exception:
                pass
    return px


def _verify(rows, suf, n):
    """Cross-check the top names against Yahoo's own market cap; a stale or unadjusted close
    (e.g. after a share consolidation) can push a small company to the top."""
    import yfinance as yf
    from concurrent.futures import ThreadPoolExecutor

    def cap(code):
        try:
            return _fin(yf.Ticker(code + suf).fast_info["market_cap"])
        except Exception:
            return None
    head = rows[:n]
    with ThreadPoolExecutor(8) as ex:
        caps = list(ex.map(lambda x: cap(x[0]), head))
    fixed = 0
    for x, c in zip(head, caps):
        if c and not (1 / 3 < x[2] / c < 3):
            print(f"kr_rank fix {x[1]}: {x[2]:.3g} -> {c:.3g}")
            x[2], fixed = c, fixed + 1
    rows.sort(key=lambda x: -x[2])
    print(f"kr_rank verified top {len(head)}, fixed {fixed}")
    return rows


def _build():
    import FinanceDataReader as fdr
    out = {"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "v": 3}
    for market, suf in (("KOSPI", ".KS"), ("KOSDAQ", ".KQ")):
        df = fdr.StockListing(market)
        rows = []
        for _, r in df.iterrows():
            code, name = str(r.get("Code", "")).strip(), str(r.get("Name", "")).strip()
            if not _skip(code, name):
                rows.append([code, name, _fin(r.get("Marcap")), _fin(r.get("Stocks"))])
        if sum(1 for x in rows if x[2]) < len(rows) * 0.8:
            px = _yahoo_close([x[0] + suf for x in rows if x[3]])
            for x in rows:
                p = px.get(x[0] + suf)
                x[2] = x[3] * p if x[3] and p else None
            src = "shares x yahoo close"
        else:
            src = "KRX marcap"
        rows = [x[:3] for x in rows if x[2]]
        rows.sort(key=lambda x: -x[2])
        if src != "KRX marcap":
            rows = _verify(rows, suf, 300 if market == "KOSPI" else 220)
        print(f"kr_rank {market}: {len(rows)} ranked via {src}; top {[x[1] for x in rows[:5]]}")
        out[market] = rows
    return out


def ranked(market, top):
    """Top `top` common stocks of KOSPI or KOSDAQ by market cap."""
    if "d" not in _MEM:
        d = _load_cache()
        if not d:
            try:
                d = _build()
                if all(len(d.get(m, [])) > 100 for m in ("KOSPI", "KOSDAQ")):
                    _save(d)
            except Exception as e:
                print("kr_rank build failed:", e)
                d = {}
        _MEM["d"] = d
    rows = [tuple(x) for x in _MEM["d"].get(market, [])[:top]]
    print(f"kr list {market}: {len(rows)}; first {[n for _, n, _ in rows[:3]]}")
    return rows
