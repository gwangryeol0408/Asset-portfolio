"""Korean fundamentals from OpenDART (금융감독원 전자공시), for the long-term quality screen.

Replaces Yahoo for KR names, which misses dividend history and mixes common/preferred share counts.
Per company (annual reports, 사업보고서):
  - fnlttSinglAcntAll x2  -> 6 years of income statement, balance sheet, cash flow (consolidated, else separate)
  - alotMatter x4         -> 12 years of dividend per common share and total cash dividends
  - stockTotqySttus x3    -> common shares outstanding (issued - treasury) over 4 years
Returns the same metric dict as fetch_fund.fetch(), so scoring is shared.
Needs env DART_API_KEY. Daily limit is 20,000 calls; a company costs 9.
"""
import io
import json
import math
import os
import time
import urllib.parse
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

KEY = os.environ.get("DART_API_KEY", "").strip()
BASE = "https://opendart.fss.or.kr/api"
_CORP = {}


class DartLimit(Exception):
    pass


def _get(path, **params):
    params["crtfc_key"] = KEY
    url = f"{BASE}/{path}?{urllib.parse.urlencode(params)}"
    for i in range(3):
        try:
            with urllib.request.urlopen(url, timeout=30) as r:
                return r.read()
        except Exception:
            if i == 2:
                raise
            time.sleep(1 + i)


def _json(path, **params):
    d = json.loads(_get(path, **params))
    st = d.get("status")
    if st == "020":
        raise DartLimit("DART daily limit reached")
    if st in ("010", "011", "012", "901"):
        raise DartLimit(f"DART key problem: {st} {d.get('message')}")
    return d.get("list") or [] if st == "000" else []


def corp_codes(cache_dir=None, prev_url=""):
    """stock code (6 digits) -> DART corp_code. The full list is a slow ~30 MB download, so it is cached
    as data/dart_corp.json (carried over from the previous deploy) and refreshed weekly."""
    if not _CORP and cache_dir:
        path = os.path.join(cache_dir, "dart_corp.json")
        for src in ("local", "prev"):
            try:
                if src == "local":
                    with open(path, encoding="utf-8") as f:
                        d = json.load(f)
                elif prev_url:
                    with urllib.request.urlopen(f"{prev_url}/dart_corp.json?t={int(time.time())}", timeout=20) as r:
                        d = json.load(r)
                else:
                    continue
                if time.time() - d.get("ts", 0) < 7 * 86400 and len(d.get("map", {})) > 1000:
                    _CORP.update(d["map"])
                    if src == "prev":
                        with open(path, "w", encoding="utf-8") as f:
                            json.dump(d, f)
                    break
            except Exception:
                pass
    if not _CORP:
        z = zipfile.ZipFile(io.BytesIO(_get("corpCode.xml")))
        import xml.etree.ElementTree as ET
        root = ET.fromstring(z.read(z.namelist()[0]))
        for el in root.iter("list"):
            sc = (el.findtext("stock_code") or "").strip()
            if len(sc) == 6:
                _CORP[sc] = el.findtext("corp_code").strip()
        print("dart corp codes:", len(_CORP))
        if cache_dir:
            try:
                os.makedirs(cache_dir, exist_ok=True)
                with open(os.path.join(cache_dir, "dart_corp.json"), "w", encoding="utf-8") as f:
                    json.dump({"ts": int(time.time()), "map": _CORP}, f)
            except Exception as e:
                print("dart corp cache write failed:", e)
    return _CORP


def amt(s):
    if s is None:
        return None
    s = str(s).replace(",", "").strip()
    if s in ("", "-"):
        return None
    neg = s.startswith("(") and s.endswith(")")
    try:
        v = float(s.strip("()"))
    except ValueError:
        return None
    return -v if neg else v


def last_fy():
    now = datetime.now()
    return now.year - 1 if now.month >= 4 else now.year - 2


# account ids first, then Korean names (contains), per statement type
ACC = {
    "op": (("IS", "CIS"), ["dart_OperatingIncomeLoss"], ["영업이익"], ["영업이익률"]),
    "rev": (("IS", "CIS"), ["ifrs-full_Revenue"], ["매출액", "영업수익", "수익(매출액)"], []),
    "pre": (("IS", "CIS"), ["ifrs-full_ProfitLossBeforeTax"], ["법인세비용차감전"], []),
    "ni": (("IS", "CIS"), ["ifrs-full_ProfitLossAttributableToOwnersOfParent", "ifrs-full_ProfitLoss"], ["지배기업", "당기순이익"], ["비지배"]),
    "eq": (("BS",), ["ifrs-full_EquityAttributableToOwnersOfParent", "ifrs-full_Equity"], ["지배기업", "자본총계"], ["비지배"]),
    "liab": (("BS",), ["ifrs-full_Liabilities"], ["부채총계"], []),
    "cfo": (("CF",), ["ifrs-full_CashFlowsFromUsedInOperatingActivities"], ["영업활동"], []),
    "capex": (("CF",), ["ifrs-full_PurchaseOfPropertyPlantAndEquipment"], ["유형자산의 취득", "유형자산의취득", "유형자산 취득"], ["처분"]),
    "rep": (("CF",), ["ifrs-full_PaymentsToAcquireOrRedeemEntitysShares"], ["자기주식의 취득", "자기주식의취득", "자기주식 취득", "자기주식취득"], ["처분"]),
    "dvp": (("CF",), ["ifrs-full_DividendsPaidClassifiedAsFinancingActivities", "ifrs-full_DividendsPaid"], ["배당금의 지급", "배당금지급", "배당금 지급"], ["수취", "수입"]),
}


def _pick(rows, key):
    sjs, ids, names, bad = ACC[key]
    rs = [r for r in rows if r.get("sj_div") in sjs]
    for i in ids:
        for r in rs:
            if r.get("account_id") == i:
                return r
    for n in names:
        for r in rs:
            nm = (r.get("account_nm") or "").replace(" ", "")
            if n.replace(" ", "") in nm and not any(b in nm for b in bad):
                return r
    return None


FIN_IDS = ("ifrs-full_DepositsFromCustomers", "ifrs-full_InsuranceContractsIssuedThatAreLiabilities", "ifrs-full_InsuranceContractsLiabilities")


def _report(cc, y):
    for fs in ("CFS", "OFS"):
        rows = _json("fnlttSinglAcntAll.json", corp_code=cc, bsns_year=y, reprt_code="11011", fs_div=fs)
        if rows:
            return rows
    return []


def statements(cc, fy):
    """{year: {key: value}} for up to 6 years from two annual reports, plus '_fin' (bank/insurer balance sheet)."""
    out, fin = {}, False
    for i, ys in enumerate(((fy,), (fy - 3, fy - 2))):  # the older report is sometimes missing: fall back a year
        rows = []
        for y in ys:
            rows = _report(cc, y)
            if rows:
                break
        if not rows:
            continue
        if i == 0:
            liab = amt((_pick(rows, "liab") or {}).get("thstrm_amount")) or 0
            dep = sum(abs(amt(r.get("thstrm_amount")) or 0) for r in rows if r.get("sj_div") == "BS" and r.get("account_id") in FIN_IDS)
            fin = liab > 0 and dep > liab * 0.2
        for key in ACC:
            r = _pick(rows, key)
            if not r:
                continue
            for off, col in ((0, "thstrm_amount"), (1, "frmtrm_amount"), (2, "bfefrmtrm_amount")):
                v = amt(r.get(col))
                if v is not None:
                    out.setdefault(y - off, {}).setdefault(key, v)
    return out, fin


def dividends(cc, fy):
    """{year: (dps common, total cash dividends)} for up to 12 years."""
    out = {}
    for y in (fy, fy - 3, fy - 6, fy - 9):
        rows = _json("alotMatter.json", corp_code=cc, bsns_year=y, reprt_code="11011")
        dps = [r for r in rows if "주당" in (r.get("se") or "") and "현금배당금" in (r.get("se") or "")
               and (r.get("stock_knd") or "보통주").startswith("보통")]
        tot = [r for r in rows if "현금배당금총액" in (r.get("se") or "")]
        for off, col in ((0, "thstrm"), (1, "frmtrm"), (2, "lwfr")):
            d = amt(dps[0].get(col)) if dps else None
            t = amt(tot[0].get(col)) if tot else None
            if (d or t) and (y - off) not in out:
                out[y - off] = (d or 0.0, t or 0.0)
        if not rows and y < fy - 3:
            break
    return out


def shares(cc, fy):
    """{year: common shares outstanding (issued - treasury)}."""
    out = {}
    for y in (fy, fy - 2, fy - 4):
        rows = _json("stockTotqySttus.json", corp_code=cc, bsns_year=y, reprt_code="11011")
        com = [r for r in rows if (r.get("se") or "").startswith("보통")] or [r for r in rows if "합계" in (r.get("se") or "")]
        if com:
            v = amt(com[0].get("distb_stock_co")) or amt(com[0].get("istc_totqy"))
            if v:
                out[y] = v
    return out


def cagr(a, b, n):
    if a is None or b is None or a <= 0 or b <= 0 or n <= 0:
        return None
    return (b / a) ** (1 / n) - 1


FIN_WORDS = ("금융지주", "은행", "보험", "증권", "카드", "캐피탈", "생명", "화재", "금융")


def fetch(code, name, price=None, mcap=None):
    cc = corp_codes().get(code)
    if not cc:
        raise ValueError("no DART corp code")
    fy = last_fy()
    with ThreadPoolExecutor(3) as ex:
        fS, fD, fH = ex.submit(statements, cc, fy), ex.submit(dividends, cc, fy), ex.submit(shares, cc, fy)
        (st, fin_bs), dv, sh = fS.result(), fD.result(), fH.result()
    if not st:
        raise ValueError("no annual statements")
    ys = sorted(st)
    col = lambda k: [st[y][k] for y in ys if k in st[y]]
    op = col("op")
    fin = fin_bs or any(w in name for w in FIN_WORDS) or len(op) < 3
    if fin:
        op = col("pre") or op
    m = {"ts": int(time.time()), "fin": fin, "src": "dart", "dv": 2, "fy": fy}
    m["op"] = [round(v) for v in op[-5:]]
    if len(op) >= 3:
        d = [op[i] > op[i - 1] for i in range(1, len(op))]
        m["opUp"], m["opN"] = sum(d), len(d)
        m["opCagr"] = cagr(op[0], op[-1], len(op) - 1)
    rev = col("rev")
    if len(rev) >= 3:
        m["revCagr"] = cagr(rev[0], rev[-1], len(rev) - 1)
    # dividend streak: a year counts as an increase if DPS rose, or DPS fell sharply while the total paid
    # rose (a stock split, e.g. Samsung 50:1 in 2018)
    dy_ = sorted(y for y in dv if dv[y][0] > 0 or dv[y][1] > 0)
    inc = {}
    for a, b in zip(dy_, dy_[1:]):
        if b - a != 1:
            continue
        (d0, t0), (d1, t1) = dv[a], dv[b]
        inc[b] = (d0 > 0 and d1 > d0 * 1.001) or (d0 > 0 and 0 < d1 < d0 * 0.4 and t1 > t0 * 1.001)
    streak = 0
    for y in sorted(inc, reverse=True):
        if inc[y]:
            streak += 1
        else:
            break
    if not dy_ or dy_[-1] < fy:
        streak = 0  # no dividend in the latest year
    m["divStreak"], m["divYears"] = streak, len(dy_)
    split = any(dv[b][0] < dv[a][0] * 0.4 for a, b in zip(dy_, dy_[1:]) if dv[a][0] > 0 and dv[b][0] > 0)
    use = 1 if split else 0  # after a split, grow on total cash dividends instead of DPS
    win = [y for y in dy_ if y >= fy - 5]
    if len(win) >= 4 and dv[win[0]][use] > 0:
        m["dpsCagr5"] = cagr(dv[win[0]][use], dv[win[-1]][use], win[-1] - win[0])
    hy = sorted(sh)
    if len(hy) >= 2:
        m["shChg"] = sh[hy[-1]] / sh[hy[0]] - 1
        m["shYears"] = hy[-1] - hy[0]
    rep = [abs(v) for v in col("rep")]
    m["buyYears"] = sum(1 for v in rep[-4:] if v > 0)
    m["buyN"] = min(4, len([y for y in ys if "cfo" in st[y]]))
    fcf = [st[y]["cfo"] - abs(st[y].get("capex", 0)) for y in ys if "cfo" in st[y]]
    if fcf:
        m["fcfPos"] = sum(1 for v in fcf if v > 0)
        m["fcfN"] = len(fcf)
    last = st[ys[-1]]
    eq = last.get("eq")
    if last.get("ni") is not None and eq and eq > 0:
        m["roe"] = last["ni"] / eq
    if last.get("liab") is not None and eq and eq > 0:
        m["de"] = last["liab"] / eq / 2  # liabilities/equity (부채비율) halved to sit on the debt/equity bands used for US
        m["liabEq"] = last["liab"] / eq
    dvp = abs(last.get("dvp") or 0)
    if dvp and fcf and fcf[-1] > 0 and not fin:
        m["payout"] = dvp / fcf[-1]
    if price and dv.get(fy) and dv[fy][0]:
        m["dy"] = dv[fy][0] / price
    if mcap and rep:
        m["by"] = sum(rep[-3:]) / len(rep[-3:]) / mcap
    m["mcap"] = mcap
    m["pxF"], m["fv"] = price, 2
    m["niL"], m["eqL"], m["fcfL"], m["revL"] = last.get("ni"), eq, (fcf[-1] if fcf else None), last.get("rev")
    for k, v in list(m.items()):
        if isinstance(v, float):
            m[k] = None if math.isnan(v) or math.isinf(v) else round(v, 4)
    return m
