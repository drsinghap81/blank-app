"""13 Dec 2026: builds a point-in-time NSE daily panel (EQ/BE, incl. delisted) from the cash-20xx branches (cash/cm_YYYY.csv.gz in
/tmp/claude-0/cash), split/bonus adjusted (PREVCLOSE ratio, else a >35% gap snapped to a standard ratio). Output: a pickle of
{symbol: DataFrame O/H/L/C/V}. Used for the weekly cup retest check (claude/weekly-cup-wide-stop-retest-test.md)."""
import pandas as pd, numpy as np, glob
D=pd.concat([pd.read_csv(f,usecols=["Date","SYMBOL","SERIES","OPEN","HIGH","LOW","CLOSE","PREVCLOSE","VALUE"]) for f in sorted(glob.glob('/tmp/claude-0/cash/cm_*.csv.gz'))])
D=D[D.SERIES.isin(["EQ","BE"])]
D["Date"]=pd.to_datetime(D.Date); D=D.sort_values(["SYMBOL","Date"]).drop_duplicates(["SYMBOL","Date"],keep="first")
out={}
for s,x in D.groupby("SYMBOL"):
    if len(x)<300: continue
    c=x.CLOSE.to_numpy(float); pc=x.PREVCLOSE.to_numpy(float)
    r=np.ones(len(c)); r[1:]=np.where((c[:-1]>0)&(pc[1:]>0), pc[1:]/c[:-1], 1.0)
    r=np.where(np.abs(r-1)>0.02, r, 1.0)            # corporate-action adjustment via PREVCLOSE (when NSE adjusts it)
    o=x.OPEN.to_numpy(float)
    std=np.array([a/b for a in range(1,11) for b in range(1,11) if a!=b])
    for i in range(1,len(c)):
        if r[i]!=1.0 or c[i-1]<=0: continue
        g=o[i]/c[i-1]
        if g<0.65 or g>1.6:                            # >35% gap down / >60% up: snap to a standard ratio
            k=std[np.argmin(np.abs(std/g-1))]
            if abs(k/g-1)<0.12: r[i]=k

    f=np.cumprod(r[::-1])[::-1]; f=np.r_[f[1:],1.0]  # factor for each day = product of later ratios
    y=pd.DataFrame({"O":x.OPEN.to_numpy()*f,"H":x.HIGH.to_numpy()*f,"L":x.LOW.to_numpy()*f,"C":c*f},index=x.Date.values)
    y["V"]=x.VALUE.to_numpy()/y.C.to_numpy()/ f   # value / adjusted close ~ adjusted volume
    y["V"]=x.VALUE.to_numpy()/y.C.to_numpy()
    out[s]=y.astype("float64")
pd.to_pickle(out,'/tmp/claude-0/pit/panel.pkl'); print(len(out))
