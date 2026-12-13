"""Step 2 of 2 (see factor_indices.py): monthly rotation tests."""
import pandas as pd, numpy as np, json
R=pd.read_pickle('/tmp/claude-0/pe/R.pkl'); P=pd.read_pickle('/tmp/claude-0/pe/P.pkl'); U=json.load(open('/tmp/claude-0/pe/U.json'))
S=['Nifty 50','Nifty Next 50','Midcap 100','Nifty50 Value 20','Nifty500 Value 50','Nifty100 Quality 30','Nifty100 Low Vol 30','Nifty Alpha 50','Dividend Opp 50','Nifty100 Equal Wt','Alpha Qual Val LowVol 30','Nifty200 Momentum 30']
idx=R.index
RP=P.div(P[U['Nifty 50']],axis=0)
lev=(1+R.fillna(0)).cumprod()
def pick(t,how,k):
    i=idx.get_loc(t); cand={}
    for s in S:
        v=U[s]
        if pd.isna(R[v].iloc[i]) or i<12 or pd.isna(lev[v].iloc[i-12]) or R[v].iloc[max(0,i-12):i+1].isna().any(): continue
        if how=='mom':
            cand[s]=lev[v].iloc[i]/lev[v].iloc[i-12]-1
        elif how=='cheap' and s!='Nifty 50':
            h=RP[v].iloc[:i+1].dropna()
            if len(h)<25: continue
            cand[s]=(h.iloc[:-1]<h.iloc[-1]).mean()
        elif how=='cheapmom' and s!='Nifty 50':
            h=RP[v].iloc[:i+1].dropna()
            if len(h)<25: continue
            m=lev[v].iloc[i]/lev[v].iloc[i-12]-1
            cand[s]=(h.iloc[:-1]<h.iloc[-1]).mean() - (0 if m>0 else 9)   # cheapest among those with positive 12m return
        elif how=='ew': cand[s]=0
        else: continue
    if not cand: return []
    rev = how=='mom'
    return sorted(cand,key=lambda s:cand[s],reverse=rev)[:k] if how!='ew' else list(cand)
def run(start,how,k=1):
    out=[]
    ts=idx[(idx>=start)]
    for a,b in zip(ts[:-1],ts[1:]):
        ch=pick(a,how,k)
        if not ch: out.append(np.nan); continue
        out.append(np.nanmean([R[U[s]].loc[b] for s in ch]))
    return pd.Series(out,index=ts[1:])
def st(r):
    r=r.dropna(); eq=(1+r).cumprod(); yrs=(r.index[-1]-r.index[0]).days/365.25+1/12
    return f"{(eq.iloc[-1]**(1/yrs)-1)*100:5.1f}%/yr  worst fall {(eq/eq.cummax()-1).min()*100:4.0f}%"
for start in ('2019-01-31','2021-11-30','2023-11-30'):
    print('from',start)
    print('  Nifty 50              ',st(R[U['Nifty 50']][R.index>start]))
    print('  Nifty 500             ',st(R['NIFTY 500'][R.index>start]))
    for lab,how,k in [('equal weight all',"ew",0),('cheapest 1 (rel P/E)','cheap',1),('cheapest 3','cheap',3),('momentum top 1','mom',1),('momentum top 3','mom',3),('cheapest 3 w/ 12m>0','cheapmom',3)]:
        print(f"  {lab:22s}",st(run(start,how,k)))
import collections
for how,k in (('cheap',1),('cheapmom',3)):
    ts=idx[idx>='2019-01-31']; prev=None; sw=0; cnt=collections.Counter()
    for a in ts[:-1]:
        ch=tuple(pick(a,how,k)); cnt.update(ch); sw+= (prev is not None and ch!=prev); prev=ch
    print(how,k,'switch months',sw,'of',len(ts)-1, cnt.most_common(8)); print(' now:',pick(idx[-1],how,k))
# yearly for cheapest 3 w/ 12m>0 vs nifty 500
r=run('2019-01-31','cheapmom',3); b=R['NIFTY 500'][R.index>'2019-01-31']
print(pd.DataFrame({'strat':(1+r).groupby(r.index.year).prod()-1,'n500':(1+b).groupby(b.index.year).prod()-1}).round(3)*100)
# excluding Nifty500 Value 50
S.remove('Nifty500 Value 50'); print('ex 500 Value 50:', st(run('2019-01-31','cheapmom',3)), st(run('2019-01-31','cheap',1)))
S.append('Nifty500 Value 50')
def run_every(start,how,k,every):
    out=[]; ts=idx[idx>=start]; ch=None
    for j,(a,b) in enumerate(zip(ts[:-1],ts[1:])):
        if ch is None or j%every==0: ch=pick(a,how,k) or ch
        out.append(np.nanmean([R[U[s]].loc[b] for s in ch]) if ch else np.nan)
    return pd.Series(out,index=ts[1:])
for ev in (1,3,6,12):
    print('every',ev,'months: cheapest1',st(run_every('2019-01-31','cheap',1,ev)),'| cheapest3 12m>0',st(run_every('2019-01-31','cheapmom',3,ev)),'| cheapest3',st(run_every('2019-01-31','cheap',3,ev)))
