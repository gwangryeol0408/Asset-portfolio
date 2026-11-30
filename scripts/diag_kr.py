import FinanceDataReader as fdr, yfinance as yf
df=fdr.StockListing("KOSPI"); r=df[df.Name.str.contains("DH오토넥스")]; print(r[["Code","Name","Stocks"]].to_string())
c=r.Code.iloc[0]; h=yf.Ticker(c+".KS").history(period="1y"); print(h["Close"].iloc[::25].to_string()); print(h.tail(3).to_string())
try: print("fast", yf.Ticker(c+".KS").fast_info["market_cap"], yf.Ticker(c+".KS").fast_info["shares"])
except Exception as e: print(e)
