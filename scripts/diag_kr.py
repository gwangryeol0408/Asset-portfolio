import sys, os
sys.path.insert(0, "scripts")
import dart as D
cc = D.corp_codes()
for code in ("055550", "005930"):
    c = cc[code]
    for y in (2025, 2022):
        for fs in ("CFS", "OFS"):
            raw = D._get("fnlttSinglAcntAll.json", corp_code=c, bsns_year=y, reprt_code="11011", fs_div=fs)
            import json; d = json.loads(raw)
            rows = d.get("list") or []
            print(code, y, fs, d.get("status"), d.get("message"), len(rows))
            if rows:
                for r in rows:
                    nm = r.get("account_nm", "")
                    if any(w in nm for w in ("영업이익", "법인세", "예수", "부채총계", "보험계약")):
                        print("   ", r.get("sj_div"), r.get("account_id"), nm, r.get("thstrm_amount"), r.get("frmtrm_amount"), r.get("bfefrmtrm_amount"))
                break
