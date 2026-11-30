import urllib.request, re
import FinanceDataReader as fdr
df = fdr.StockListing("KOSPI")
print("cols", list(df.columns)); print(df.head(3).to_string())
for mk in ("KRX", "KOSPI200", "KRX-MARCAP"):
    try:
        d = fdr.StockListing(mk); print(mk, len(d), list(d.columns)); print(d.head(2).to_string())
    except Exception as e:
        print(mk, "fail", e)
try:
    h = urllib.request.urlopen(urllib.request.Request("https://finance.naver.com/sise/sise_market_sum.naver?sosok=0&page=1", headers={"User-Agent": "Mozilla/5.0"}), timeout=20).read().decode("euc-kr", "ignore")
    i = h.find("code=005930"); print("naver len", len(h), "idx", i); print(h[max(0, i-300):i+200])
except Exception as e:
    print("naver fail", e)
