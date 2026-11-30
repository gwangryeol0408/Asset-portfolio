import yfinance as yf
for s in ("000880.KS", "439260.KS", "069960.KS", "004800.KS", "375500.KS", "INTU"):
    for adj in (False, True):
        c = yf.download(s, period="1y", interval="1d", auto_adjust=adj, progress=False)["Close"].dropna().squeeze()
        print(s, "adj" if adj else "raw", "last", round(float(c.iloc[-1]), 1), "max", round(float(c.max()), 1), c.idxmax().date(), "min", round(float(c.min()), 1), c.idxmin().date())
    c = yf.download(s, period="1y", interval="1d", auto_adjust=False, progress=False)["Close"].dropna().squeeze()
    r = c.pct_change().abs()
    print("   biggest daily moves:", [(d.date().isoformat(), round(float(v) * 100)) for d, v in r.nlargest(3).items()])
