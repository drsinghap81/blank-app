"""13 Dec 2026 (Amritpal: "Do 1"): NSE factor indices vs Nifty, and rotating between them by P/E relative to Nifty 50 (vs each index own history) or by 12-month momentum. Step 1 of 2; reads month-end data from tools/research/sector_pe.py output (log lines parsed into /tmp/claude-0/pe/D.pkl). See claude/factor-index-rotation-test.md."""
import pandas as pd, numpy as np
D=pd.read_pickle('/tmp/claude-0/pe/D.pkl')
D.loc[D.ix=='NIFTY QUALITY 30','ix']='NIFTY100 QUALITY 30'
D=D.drop_duplicates(['d','ix'])
C=D.pivot(index='d',columns='ix',values='c'); P=D.pivot(index='d',columns='ix',values='pe').where(lambda x:x>0); Y=D.pivot(index='d',columns='ix',values='dy')
C=C[C.index>='2015-11-01']; P=P.loc[C.index]; Y=Y.loc[C.index]
gap=(C.index.to_series().diff().dt.days/30.4).round().fillna(1)
R=C.pct_change()+ (Y.shift(1)/100/12).mul(gap,axis=0).fillna(0)   # approx total return incl. dividends
U={'Nifty 50':'NIFTY 50','Nifty Next 50':'NIFTY NEXT 50','Nifty 500':'NIFTY 500','Midcap 100':'NIFTY MIDCAP 100','Smallcap 100':'NIFTY SMALLCAP 100',
'Nifty50 Value 20':'NIFTY50 VALUE 20','Nifty500 Value 50':'NIFTY500 VALUE 50','Nifty100 Quality 30':'NIFTY100 QUALITY 30','Nifty200 Quality 30':'NIFTY200 QUALITY 30',
'Midcap150 Quality 50':'NIFTY MIDCAP150 QUALITY 50','Nifty200 Momentum 30':'NIFTY200 MOMENTUM 30','Nifty Alpha 50':'NIFTY ALPHA 50','Nifty100 Alpha 30':'NIFTY100 ALPHA 30',
'Nifty100 Low Vol 30':'NIFTY100 LOW VOLATILITY 30','Quality Low-Vol 30':'NIFTY QUALITY LOW-VOLATILITY 30','Alpha Low-Vol 30':'NIFTY ALPHA LOW-VOLATILITY 30',
'Alpha Qual Val LowVol 30':'NIFTY ALPHA QUALITY VALUE LOW-VOLATILITY 30','Dividend Opp 50':'NIFTY DIVIDEND OPPORTUNITIES 50','Nifty100 Equal Wt':'NIFTY100 EQUAL WEIGHT','Nifty50 Equal Wt':'NIFTY50 EQUAL WEIGHT'}
def stats(r):
    r=r.dropna(); 
    if len(r)<12: return None
    eq=(1+r).cumprod(); yrs=(r.index[-1]-r.index[0]).days/365.25+1/12
    return (eq.iloc[-1]**(1/yrs)-1)*100, (eq/eq.cummax()-1).min()*100
def win(a,b='2026-12-31'):
    out={}
    for k,v in U.items():
        r=R[v][(R.index>a)&(R.index<=b)]
        if r.isna().sum()>2 or len(r.dropna())< (len(r)-2): continue
        out[k]=stats(r)
    return out
W=[('Aug 2018-Nov 2026','2018-08-01'),('Aug 2020-Nov 2026','2020-09-01'),('Dec 2021-Nov 2026 (5y)','2021-12-01'),('Dec 2023-Nov 2026 (3y)','2023-12-01'),('Dec 2025-Nov 2026 (1y)','2025-12-01')]
res={lab:win(a) for lab,a in W}
names=[k for k in U if k in res['Aug 2020-Nov 2026']]
print(f"{'index':26s}"+''.join(f"{l[:16]:>20s}" for l,_ in W))
for k in names:
    print(f"{k:26s}"+''.join(f"{(f'{res[l][k][0]:5.1f}% {res[l][k][1]:5.0f}%' if k in res[l] and res[l][k] else '-'):>20s}" for l,_ in W))
# P/E now and percentile vs own consolidated history
print()
for k in names:
    v=U[k]; p=P[v][P.index>='2021-04-01'].dropna()
    if len(p): print(f"{k:26s} PE now {p.iloc[-1]:5.1f} median {p.median():5.1f} pct {100*(p<p.iloc[-1]).mean():3.0f}%  DY {Y[v].dropna().iloc[-1]:.2f}")
R.to_pickle('/tmp/claude-0/pe/R.pkl'); P.to_pickle('/tmp/claude-0/pe/P.pkl')
import json; json.dump(U,open('/tmp/claude-0/pe/U.json','w'))
