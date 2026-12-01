import yfinance as yf
for t in ["AIZ","WAB","GRMN","TRGP","^GSPC"]:
    d=yf.download(t,period="2d",interval="1m",prepost=False,progress=False,auto_adjust=False)
    d.columns=[c[0] if isinstance(c,tuple) else c for c in d.columns]
    dd=yf.download(t,period="5d",interval="1d",progress=False,auto_adjust=False)
    dd.columns=[c[0] if isinstance(c,tuple) else c for c in dd.columns]
    last=float(d["Close"].dropna().iloc[-1]); ts=d.index[-1]
    today=d[d.index.date==ts.date()]
    print(t, "last", round(last,2), "at", ts, "open", round(float(today["Open"].iloc[0]),2), "hi", round(float(today["High"].max()),2), "lo", round(float(today["Low"].min()),2), "prevclose", round(float(dd["Close"].iloc[-2]),2))
