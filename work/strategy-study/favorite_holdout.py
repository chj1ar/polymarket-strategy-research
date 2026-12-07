from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time
from decimal import Decimal, ROUND_HALF_EVEN
from collections import defaultdict
from zoneinfo import ZoneInfo
from pathlib import Path
import json
import math
import re

import duckdb
from data import read_json,write_json,fetch,stamp
from backtest import block_ci

ROOT=Path('work/strategy-study')
ZONES={
    'nychigh':'America/New_York','mdwhigh':'America/Chicago','miahigh':'America/New_York',
    'laxhigh':'America/Los_Angeles','sfohigh':'America/Los_Angeles',
}
QUANTITY=10
RATE=Decimal('.06')
ONE=Decimal(1)
SQL="""
WITH nearby AS (
  SELECT d.slug,d.event,d.target,d.series,d.cutoff,timezone('UTC',timezone('America/New_York',q.ts)) as ts,q.bid,q.ask
  FROM read_parquet('work/strategy-study/data/quotes/**/*.parquet',hive_partitioning=true) q
  JOIN decisions d ON d.slug=q.slug AND d.target=q.dt
  WHERE q.dt BETWEEN DATE '2026-07-10' AND DATE '2026-07-17'
  AND timezone('UTC',timezone('America/New_York',q.ts)) BETWEEN d.cutoff-INTERVAL 4 MINUTE AND d.cutoff+INTERVAL 270 SECOND
  AND (q.bid IS NOT NULL OR q.ask IS NOT NULL) AND (q.bid IS NULL OR q.ask IS NULL OR q.bid<=q.ask) AND q.segment=1
)
SELECT slug,event,target,series,epoch(cutoff),
    arg_max([epoch(ts),bid,ask],ts) FILTER (WHERE ts<=cutoff) AS before,
    arg_min([epoch(ts),bid,ask],ts) FILTER (WHERE ts>=cutoff+INTERVAL 30 SECOND) AS after
FROM nearby GROUP BY ALL
"""

def bracket(part):
    near=re.fullmatch(r'gte(-?\d+)lt(-?\d+)f',part)
    if near:
        a,b=map(int,near.groups())
        return a,b
    above=re.fullmatch(r'gte(-?\d+)f',part)
    if above:
        return int(above[1]),math.inf
    below=re.fullmatch(r'lt(-?\d+)f',part)
    if below:
        return -math.inf,int(below[1])-1
    raise ValueError(part)

def select():
    with duckdb.connect(config={'threads':4}) as db:
        db.execute("set TimeZone='UTC'")
        slugs=db.execute("select slug from read_parquet(?) where category='climate' and slug like 'tc-temp-%'",
                         [str(ROOT/'data/markets.parquet')]).fetchall()
        universe=defaultdict(list)
        for (slug,) in slugs:
            m=re.fullmatch(r'(tc-temp-([a-z]+)-(\d{4}-\d{2}-\d{2}))-(.+)',slug)
            if m and m[2] in ZONES and '2026-07-10'<=m[3]<='2026-07-17':
                universe[m[1]].append((slug,m[2],m[3],bracket(m[4])))
        data=[]
        counts={}
        for event, markets in universe.items():
            ordered=sorted(m[-1] for m in markets)
            if ordered[0][0]!=-math.inf or ordered[-1][1]!=math.inf:
                continue
            if any(a[1]+1!=b[0] for a,b in zip(ordered,ordered[1:])):
                continue
            counts[event]=len(markets)
            for slug,series,target,_ in markets:
                cutoff=datetime.combine(date.fromisoformat(target),time(14),ZoneInfo(ZONES[series]))
                data.append((slug,event,target,series,cutoff.timestamp()))
        db.execute("create table decisions(slug varchar,event varchar,target date,series varchar,cutoff timestamp)")
        db.executemany("insert into decisions values (?,?,?, ?,cast(to_timestamp(?) as timestamp))",data)
        readings=defaultdict(list)
        for slug,event,target,series,cutoff,before,after in db.execute(SQL).fetchall():
            if before:
                readings[event].append(dict(slug=slug,station=series,day=str(target),cutoff=cutoff,before=before,after=after))
    screened=[]
    coverage=defaultdict(int)
    for key,count in counts.items():
        q=readings[key]
        coverage['events']+=1
        if len(q) != count or not any(r['before'][1] is not None for r in q):
            continue
        coverage['quoted_events']+=1
        favorite=max((r for r in q if r['before'][1] is not None),key=lambda v:(v['before'][1],v['slug']))
        p=favorite['before'][1]
        if not .75<=p<=.95:
            continue
        favorite.update(signal_bid=p,coverage=f'{len(q)}/{count}',full_coverage=len(q)==count)
        screened.append(favorite)
    return dict(coverage=coverage, screened=sorted(screened,key=lambda c:(c['day'],c['station'])))

def get_outcome(candidate):
    slug=candidate['slug']
    path=ROOT/'us-candidates'/(slug+'.json')
    if path.exists():
        raw=read_json(path)
    else:
        reply=fetch('https://gateway.polymarket.us/v1/market/slug/'+slug)
        raw=json.loads(reply).get('market') if reply else None
        if raw:
            write_json(path,raw)
    if not raw or raw.get('slug')!=slug:
        return candidate
    finals={s['description']:Decimal(s['price']) for s in raw['marketSides']}
    if raw['closed'] and set(finals)=={'Yes','No'} and set(finals.values())=={Decimal(0),ONE} and stamp(raw['startDate']) < candidate['cutoff'] < stamp(raw['endDate']):
        candidate.update(winner='yes' if finals['Yes'] else 'no',description=raw['description'],scheduled_end=raw['endDate'],status=raw.get('status'))
    return candidate

def fee(p):
    return (QUANTITY*RATE*p*(ONE-p)).quantize(Decimal('.01'),rounding=ROUND_HALF_EVEN)

def trade(c,side):
    if c['after'] is None:
        return {'status':'no later quote'}
    index = 2 if side=='yes' else 1
    if c['before'][index] is None or c['after'][index] is None:
        return {'status':'unavailable side'}
    sent = Decimal(str(c['before'][index]))
    filled = Decimal(str(c['after'][index]))
    if side=='no':
        sent,filled=ONE-sent,ONE-filled
    if filled>sent:
        return {'status':'missed limit'}
    if 'winner' not in c:
        return {'status':'unverified outcome','entry':float(filled)}
    cost=QUANTITY*filled+fee(filled)
    payout=Decimal(QUANTITY if c['winner']==side else 0)
    stressed=min(ONE,filled+Decimal('.01'))
    return dict(status='paper fill',won=c['winner']==side,entry=float(filled),cost=float(cost),
                pnl=float(payout-cost),stressed_pnl=float(payout-QUANTITY*stressed-fee(stressed)))

def summarize(rows,side):
    from collections import Counter
    fills=[r for r in rows if r[side]['status']=='paper fill']
    cost=sum(r[side]['cost'] for r in fills)
    pnl=sum(r[side]['pnl'] for r in fills)
    stressed=sum(r[side]['stressed_pnl'] for r in fills)
    return dict(eligible_signals=len(rows),statuses=Counter(r[side]['status'] for r in rows),fills=len(fills),
                winning=sum(r[side]['won'] for r in fills),cost=cost,pnl=pnl,roi=pnl/cost if cost else None,
                stressed_pnl=stressed,average_entry=sum(r[side]['entry'] for r in fills)/len(fills) if fills else None,
                stressed_95pct_pnl=block_ci([(r['day'],r[side]['stressed_pnl']) for r in fills]))

def main():
    selected=select()
    print('Coverage',selected['coverage'],'candidates',len(selected['screened']),flush=True)
    with ThreadPoolExecutor(5) as pool:
        rows=list(pool.map(get_outcome,selected['screened']))
    for c in rows:
        for side in ('yes','no'):
            c[side]=trade(c,side)
    report=dict(coverage=selected['coverage'],summary={side:summarize(rows,side) for side in ('yes','no')},
        complete_coverage={side:summarize([c for c in rows if c['full_coverage']],side) for side in ('yes','no')},
        by_city={series:summarize([c for c in rows if c['station']==series],'no') for series in ZONES},rows=rows)
    write_json(ROOT/'favorite-holdout-result.json',report)
    print(json.dumps({k:v for k,v in report.items() if k!='rows'},indent=2),flush=True)

if __name__=='__main__':
    main()
