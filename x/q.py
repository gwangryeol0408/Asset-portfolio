import yfinance as yf
t=["AIZ","WAB","GRMN","TRGP","LIN","JNJ"]
d=yf.download(t,start="2026-12-07",end="2026-12-13",progress=False,auto_adjust=False)["Low"]
print(d.round(2).to_string())
