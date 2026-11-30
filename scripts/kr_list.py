"""KOSPI / KOSDAQ names ranked by market cap, with fallbacks.

FinanceDataReader's listing has started returning blank (NaN) market caps, which silently turned
"top 200 by market cap" into "first 200 alphabetically". Order of sources:
  1. FDR Marcap, if mostly filled
  2. FDR Close x Stocks
  3. Naver Finance market-cap ranking pages
Returns [(code, name, cap_or_None)] in market-cap order, SPACs and preferred shares removed.
"""
import math
import re
import time
import urllib.request


def _skip(code, name):
    return len(code) != 6 or not code.isdigit() or "스팩" in name or name.endswith("우") or "우B" in name or name.endswith("우(전환)")


def _fin(v):
    try:
        f = float(v)
        return f if math.isfinite(f) and f > 0 else None
    except (TypeError, ValueError):
        return None


def _from_fdr(market):
    import FinanceDataReader as fdr
    df = fdr.StockListing(market)
    rows = []
    for _, r in df.iterrows():
        code, name = str(r.get("Code", "")).strip(), str(r.get("Name", "")).strip()
        cap = _fin(r.get("Marcap"))
        if cap is None:
            c, s = _fin(r.get("Close")), _fin(r.get("Stocks"))
            cap = c * s if c and s else None
        rows.append((code, name, cap))
    good = sum(1 for x in rows if x[2])
    if good < len(rows) * 0.8:
        raise RuntimeError(f"FDR {market}: only {good}/{len(rows)} market caps")
    rows.sort(key=lambda x: -(x[2] or 0))
    return rows


def _from_naver(market, need):
    sosok = 0 if market == "KOSPI" else 1
    rows, seen = [], set()
    for page in range(1, 40):
        url = f"https://finance.naver.com/sise/sise_market_sum.naver?sosok={sosok}&page={page}"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        html = urllib.request.urlopen(req, timeout=20).read().decode("euc-kr", "ignore")
        got = 0
        for code, name in re.findall(r'href="/item/main\.naver\?code=(\d{6})"\s+class="tltle">([^<]+)</a>', html):
            if code not in seen:
                seen.add(code)
                rows.append((code, name.strip(), None))
                got += 1
        if not got:
            break
        if sum(1 for c, n, _ in rows if not _skip(c, n)) >= need:
            break
        time.sleep(0.3)
    if len(rows) < need:
        raise RuntimeError(f"naver {market}: only {len(rows)} rows")
    return rows


def ranked(market, top):
    """Top `top` common stocks of KOSPI or KOSDAQ by market cap."""
    for name, fn in (("fdr", lambda: _from_fdr(market)), ("naver", lambda: _from_naver(market, top))):
        try:
            rows = [x for x in fn() if not _skip(x[0], x[1])][:top]
            print(f"kr list {market}: {len(rows)} via {name}; first {[n for _, n, _ in rows[:3]]}")
            return rows
        except Exception as e:
            print(f"kr list {market} via {name} failed:", e)
    return []
