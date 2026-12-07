"""Check the two opportunities against raw bid/ask messages on both clocks."""
import json
import duckdb
from audit import ROOT,BASE,ms
from pilot import iso

def trace(meta,signal):
    rows=[]
    trades={}
    stamp=ms(signal)
    for suffix,side in [('',0),('-spread-away-1pt5',1)]:
        market=next(m for m in meta['markets'] if m['slug']==meta['slug']+suffix)
        asset=f"{int(json.loads(market['clobTokenIds'])[side]):064X}"
        qry=f"""
        select epoch_ms(timestamp) as venue,venue+recv_lag_ms+
               if(hex(asset_id)='{asset}',0,twin_recv_delta_ns//1000000) as recv,
               sequence::bigint+if(hex(asset_id)='{asset}',0,twin_seq_delta) as seq,
               if(hex(asset_id)='{asset}',best_ask,1-best_bid)::double ask,
               if(hex(asset_id)='{asset}',best_bid,1-best_ask)::double bid
        from '{ROOT}/03.parquet' join '{ROOT}/03-sports.nba.provenance.parquet' using(row_ordinal)
        where market=from_hex('{market["conditionId"][2:]}') and is_primary_copy
          and (hex(asset_id)='{asset}' or mirror_dropped)
          and (best_bid is not null or best_ask is not null)
          and venue between {stamp-120000} and {stamp+15000}
        """
        rows.append(duckdb.sql(qry).fetchall())
        trade_query=f"""
          select epoch_ms(timestamp),recv_lag_ms,side,price::double,size::double
          from '{ROOT}/03.parquet' where market=from_hex('{market["conditionId"][2:]}')
            and hex(asset_id)='{asset}' and event_type='last_trade_price'
            and epoch_ms(timestamp) between {stamp-1000} and {stamp+1200} order by timestamp
        """
        trades[market['slug']]=[dict(venue_utc=iso(ts),received_utc=iso(ts+lag),side=s,price=p,size=n)
                                for ts,lag,s,p,n in duckdb.sql(trade_query).fetchall()]
    output={}
    for clock,idx in [('receive',1),('venue',0)]:
        vals=[[],[]]
        for i,events in enumerate(rows):
            for row in sorted(events,key=lambda r:(r[idx],r[2])):
                if vals[i] and vals[i][-1][0]==row[idx]:vals[i].pop()
                vals[i].append((row[idx],row[3],row[4],row[0],row[1]))
        checks=[]
        def asof(t):
            return [next(v for v in reversed(vs) if v[0]<=t) for vs in vals]
        for delay in [0,25,50,56,100,250,1000,3000,4621]:
            states=asof(stamp+delay)
            checks.append(dict(after_receive_signal_ms=delay,legs=[dict(ask=s[1],bid=s[2],venue=iso(s[3]),recv=iso(s[4])) for s in states]))
        target=[.46,.51] if 'ind-chi' in meta['slug'] else [.001,.99]
        times=sorted(set(s[0] for vs in vals for s in vs if stamp-1000<=s[0]<=stamp+6000))
        runs=[]
        for t,end in zip(times,times[1:]):
            s=asof(t)
            if all(v[1] and v[1]<=lim for v,lim in zip(s,target)):
                if runs and runs[-1][1]==t:runs[-1][1]=end
                else:runs.append([t,end])
        output[clock]=dict(samples=checks,price_only_intervals=[dict(start_utc=iso(a),end_utc=iso(b),duration_ms=b-a) for a,b in runs])
    output['trade_prints_near_signal']=trades
    return output

if __name__=='__main__':
    result={}
    for f in ROOT.glob('*-gamma.json'):
        meta=json.loads(f.read_text())
        for teams,signal in [('ind-chi','2026-11-29T03:18:14.597+00:00'),('okc-mil','2026-11-29T03:16:16.145+00:00')]:
            if teams in meta['slug']:result[teams]=trace(meta,signal)
    (BASE/'nba-linked-audit-clocks.json').write_text(json.dumps(result,indent=2))
