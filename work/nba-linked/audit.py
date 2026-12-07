"""Replay linked NBA markets from receive-time-ordered token events. Prices use integer ticks."""
import argparse
from bisect import bisect_left
from collections import Counter, defaultdict
from datetime import datetime
from itertools import groupby
import json
from pathlib import Path
import duckdb
from pilot import ROOT, rules

SCALE = 10000
BASE = ROOT.parents[1] / 'outputs'
def ms(s):
    return round(datetime.fromisoformat(s).timestamp()*1000)

def ladder(book, top, rate):
    levels = sorted((p,n) for p,n in book.items() if p>=top and n>0)
    quantities, costs, fees = [0.0], [0.0], [0.0]
    for tick,n in levels:
        p=tick/SCALE
        quantities.append(quantities[-1]+n)
        costs.append(costs[-1]+n*p)
        fees.append(fees[-1]+n*rate*p*(1-p))
    return quantities,costs,fees

def interpolate(x, xs, ys):
    i=bisect_left(xs,x)
    if i==0 or xs[i]==x: return ys[i]
    return ys[i-1]+(x-xs[i-1])*(ys[i]-ys[i-1])/(xs[i]-xs[i-1])

def optimum(a,b,minimum):
    # min(n1,n2) is the guaranteed payout. For a given floor, buy only
    # as many extra shares as the per-leg cash and quantity minimums require.
    if any(l[1][-1]<1 or l[0][-1]<minimum for l in (a,b)): return None
    floors=[max(minimum,interpolate(1,l[1],l[0])) for l in (a,b)]
    limit=min(a[0][-1],b[0][-1])
    points=sorted({minimum,limit,*floors,*a[0],*b[0]})
    best=None
    for n in points:
        if n<minimum or n>limit: continue
        qty=[max(f,n) for f in floors]
        spend=sum(interpolate(q,l[0],l[1])+interpolate(q,l[0],l[2]) for q,l in zip(qty,(a,b)))
        gain=min(qty)-spend
        if not best or gain>best[0]: best=(gain,*qty)
    return best

def run(g,mode,root,fixed_shares=None):
    a0,pairs,_=rules(json.loads((root/(g['espn_event']+'-gamma.json')).read_text()))
    assets={f'{k:064X}':(f'{v[0]:064X}',v[2]) for k,v in a0.items()}
    legs=[tuple(f'{p[k]:064X}' for k in ('moneyline','spread')) for p in pairs]
    tracked=set(x for l in legs for x in l)
    routes=defaultdict(set)
    for i,l in enumerate(legs):
        for x in l: routes[x].add(i)
    start,stop=map(ms,(g['start_utc'],g['stop_utc']))
    hour=g['stop_utc'][11:13]
    conn=duckdb.connect()
    conn.execute("set threads=2")
    markets=','.join("from_hex('"+c+"')" for c in sorted({v[1] for v in a0.values()}))
    seeded=mode=='seeded'
    depth=defaultdict(dict); top={}; anchored=set(); seen=set()
    if seeded:
        for x,ask,reported in conn.execute(f"""select hex(asset_id),asks,(best_ask*10000)::int from '{root}/{hour}-opening_state.parquet' where market in ({markets}) and book_source='snapshot'""").fetchall():
            depth[x]={int(v['price']*SCALE):float(v['size']) for v in ask or [] if v['size']>0}
            top[x]=reported if reported is not None else min(depth[x],default=SCALE)
            anchored.add(x)
    query=f"""
    with source as (
      select l.*,sequence,p.twin_seq_delta,p.twin_recv_delta_ns from '{root}/{hour}.parquet' l
      join '{root}/{hour}-sports.nba.provenance.parquet' p using(row_ordinal)
      where market in ({markets}) and event_type in ('price_change','best_bid_ask','book')
      {'and is_primary_copy' if mode!='merged' else ''}
    )
    select epoch_ms(timestamp)+recv_lag_ms+if(twin,twin_recv_delta_ns//1000000,0) as ts,
      hex(asset_id), twin, event_type, if(twin,bids,asks),
      if(twin,side='BUY',side='SELL'), (10000*if(twin,1-price,price))::int,
      size::double,(10000*if(twin,1-best_bid,best_ask))::int
    from source cross join (values(false),(true)) t(twin)
    where (not twin or mirror_dropped) and ts<={stop}
    order by ts,sequence::bigint+if(twin,twin_seq_delta,0),row_ordinal
    """
    cur=conn.execute(query)
    def rows():
        while batch:=cur.fetchmany(8192): yield from batch
    counts=[Counter() for p in pairs]; windows=[defaultdict(list) for p in pairs]
    quotes=[None]*len(pairs); cache={}
    def evaluate(i):
        a,b=legs[i]
        def best(x):
            t=top.get(x,SCALE)
            return (t,depth[x].get(t,0)) if 0<t<SCALE else (SCALE,0)
        (pa,na),(pb,nb)=best(a),best(b)
        if min(na,nb)<=0: return ('missing_depth' if max(pa,pb)<SCALE else 'missing_ask',{})
        minimum=pairs[i]['quantity']; flags={}
        for x in (a,b):
            if x not in cache:cache[x]=None
        good_size=min(na,nb)>=minimum
        cls='covered' if good_size else 'small_top'
        if pa+pb>=SCALE: return cls,flags
        p,q=pa/SCALE,pb/SCALE
        edge=1-p-q-assets[a][1]*p*(1-p)-assets[b][1]*q*(1-q)
        if edge<=1e-10:return cls,flags
        if good_size:
            flags['top']=[p,q,na,nb,minimum*edge]
            if min(p,q)*min(na,nb)>=1:flags['cash_top']=flags['top']
        if a in anchored and b in anchored:
            for x,t in [(a,pa),(b,pb)]:
                if cache[x] is None:cache[x]=ladder(depth[x],t,assets[x][1])
            result=optimum(cache[a],cache[b],minimum)
            if result and result[0]>1e-8:flags['sweep']=[p,q,*result]
            if fixed_shares is not None and fixed_shares >= minimum:
                ladders = [cache[a], cache[b]]
                if all(qty[-1] >= fixed_shares for qty, _, _ in ladders):
                    spends = [interpolate(fixed_shares, qty, dollars) for qty, dollars, _ in ladders]
                    if min(spends) >= 1:
                        fees = [interpolate(fixed_shares, qty, fees) for qty, _, fees in ladders]
                        margin = fixed_shares - sum(spends) - sum(fees)
                        if margin > 1e-8:
                            flags["fixed_size"] = [p,q,margin]
            if not good_size or minimum*max(p,q)>1:
                relaxed=optimum(cache[a],cache[b],0.01)
            else: relaxed=result
            if relaxed and relaxed[0]>1e-8:flags['cash_only']=[p,q,*relaxed]
        return cls,flags
    def integrate(i,left,right):
        if right<=left:return
        cls,flags=quotes[i]
        counts[i][cls]+=right-left
        for k,v in flags.items():
            runs=windows[i][k]
            if runs and runs[-1]['end']==left and v[:2]==runs[-1]['entry'][:2]:
                runs[-1]['end']=right
                if k=='sweep' and v[2]>runs[-1]['peak'][2]:runs[-1]['peak']=v
            else:runs.append(dict(start=left,end=right,entry=v,peak=v))
    since=[start]*len(pairs); init=False
    for ts,group in groupby(rows(),lambda r:r[0]):
        if not init and ts>=start:
            quotes=[evaluate(i) for i in range(len(pairs))];init=True
        changed=set()
        for _,orig,twin,kind,levels,sell,price,size,reported in group:
            x=assets[orig][0] if twin else orig
            if x not in tracked:continue
            seen.add(x)
            old=top.get(x)
            edit=False
            if kind=='book':
                depth[x]={(SCALE-int(v['price']*SCALE) if twin else int(v['price']*SCALE)):float(v['size']) for v in levels or [] if v['size']>0}
                anchored.add(x);edit=True
                top[x]=reported if reported is not None else min(depth[x],default=SCALE)
            if kind=='price_change' and sell and price is not None:
                edit=depth[x].get(price,0)!=size
                if size:depth[x][price]=size
                else:depth[x].pop(price,None)
            if reported is not None:top[x]=reported
            if edit or old!=top.get(x):
                cache.pop(x,None)
                if init:changed.update(routes[x])
        for i in changed:
            integrate(i,since[i],ts);quotes[i]=evaluate(i);since[i]=ts
    if not init:quotes=[evaluate(i) for i in range(len(pairs))]
    for i in range(len(pairs)):integrate(i,since[i],stop)
    conn.close()
    result=[]
    for p,legs_i,c,w in zip(pairs,legs,counts,windows):
        assert sum(c.values())==stop-start
        result.append(dict(market=p['market'],time_ms=c,seen_in_hour=[x in seen for x in legs_i],runs=w))
    print(mode,g['game'],sum('covered' in c for c in counts),sum(bool(w.get('sweep')) for w in windows),flush=True)
    return dict(game=g['game'],pairs=result)

if __name__=='__main__':
    ap=argparse.ArgumentParser()
    ap.add_argument('mode',choices=['primary','seeded','merged'])
    ap.add_argument('--pilot',type=Path,default=BASE/'polymarket-nba-linked-pilot.json')
    ap.add_argument('--root',type=Path,default=ROOT)
    ap.add_argument('--out',type=Path)
    args=ap.parse_args()
    games=json.loads(args.pilot.read_text())['games']
    records=[run(g,args.mode,args.root) for g in games]
    out=args.out or BASE/f'nba-linked-audit-{args.mode}.json'
    out.write_text(json.dumps(records,indent=1))
