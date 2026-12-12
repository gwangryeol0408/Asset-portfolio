import yfinance as yf
t=["AIZ","WAB","GRMN","TRGP","LIN","JNJ","^GSPC","^IXIC","KRW=X"]
d=yf.download(t,start="2026-11-28",end="2026-12-13",progress=False,auto_adjust=False)["Close"]
print(d.round(2).to_string())
for k in ["LIN"]:
    print(k,"div",yf.Ticker(k).dividends.tail(2))
