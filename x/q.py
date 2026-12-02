import yfinance as yf
for t in ["LIN","JNJ","^GSPC"]:
    d=yf.download(t,period="2d",interval="1m",progress=False,auto_adjust=False); d.columns=[c[0] if isinstance(c,tuple) else c for c in d.columns]
    dd=yf.download(t,period="5d",interval="1d",progress=False,auto_adjust=False); dd.columns=[c[0] if isinstance(c,tuple) else c for c in dd.columns]
    ts=d.index[-1]; td=d[d.index.date==ts.date()]
    print(t,"last",round(float(d["Close"].dropna().iloc[-1]),2),"at",ts,"open",round(float(td["Open"].iloc[0]),2),"prevclose",round(float(dd["Close"].iloc[-2]),2))
