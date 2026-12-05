import yfinance as yf
for t in ["^GSPC","AIZ","TRGP"]:
    dd=yf.download(t,period="10d",interval="1d",progress=False,auto_adjust=False); dd.columns=[c[0] if isinstance(c,tuple) else c for c in dd.columns]
    print("Q",t,[(str(i.date()),round(float(c),2)) for i,c in dd["Close"].tail(5).items()])
