import yfinance as yf
for t in ["^GSPC","^KS11","^IXIC","KRW=X"]:
    dd=yf.download(t,start="2026-10-28",end="2026-12-02",interval="1d",progress=False,auto_adjust=False); dd.columns=[c[0] if isinstance(c,tuple) else c for c in dd.columns]
    c=dd["Close"].dropna()
    a=c[c.index<="2026-10-31"].iloc[-1]; b=c[c.index<="2026-11-30"].iloc[-1]
    print("Q",t,round(float(a),2),round(float(b),2),round((float(b)/float(a)-1)*100,2))
