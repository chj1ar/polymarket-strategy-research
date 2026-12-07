"""US contract outcomes and top-of-book polling, indexed by station-local 14:00."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time
import json
from pathlib import Path
import re
import subprocess
from zoneinfo import ZoneInfo

import duckdb

OUT = Path(__file__).resolve().parent
ARCHIVE = OUT.parent / 'strategy-study' / 'data'
STATIONS = {'nychigh':('KNYC','America/New_York'),'mdwhigh':('KMDW','America/Chicago'),
            'miahigh':('KMIA','America/New_York'),'laxhigh':('KLAX','America/Los_Angeles'),
            'sfohigh':('KSFO','America/Los_Angeles')}
MARKET_RE = re.compile(r'tc-temp-([a-z]+)-(\d{4}-\d{2}-\d{2})-(.*)')

def parts(slug):
    grp=MARKET_RE.fullmatch(slug)
    return grp.groups() if grp else (None,None,None)

def bounds(text):
    # Use settlement wording rather than interpreting "lt" in slugs.
    patterns=[(r'between (-?\d+)F and (-?\d+)F',lambda m:tuple(map(int,m.groups()))),
              (r'less than or equal to (-?\d+)F',lambda m:(None,int(m[1]))),
              (r'greater than or equal to (-?\d+)F',lambda m:(int(m[1]),None))]
    for pat,conv in patterns:
        m=re.search(pat,text)
        if m:return conv(m)
    raise ValueError(text)

def get_event(key):
    folder=OUT/'us_events'
    folder.mkdir(exist_ok=True)
    file=folder/(key+'.json')
    if not file.exists():
        response=subprocess.run(['curl','-fsSL','--retry','2','--retry-delay','1','--max-time','25',
                                 'https://gateway.polymarket.us/v1/events/slug/'+key],capture_output=True)
        if response.returncode:return key,{'error':response.stderr.decode()[:180]}
        obj=json.loads(response.stdout)['event']
        if obj['slug']!=key:raise ValueError(key)
        file.write_text(json.dumps(obj))
    return key,json.loads(file.read_text())

def quote(rec):
    if rec is None:return None
    ts,b,a=rec
    if b is not None and not 0<b<1:b=None
    if a is not None and not 0<a<1:a=None
    if b is not None and a is not None and b>a:b=a=None
    return dict(ts=ts,bid=b,ask=a)

def main(hour=14,filename="us_quotes.json"):
    db=duckdb.connect(config={'threads':4})
    db.execute("set TimeZone='UTC'")
    data=[]
    keys=set()
    for slug, in db.execute("select slug from read_parquet(?) where slug like 'tc-temp-%'",[str(ARCHIVE/'markets.parquet')]).fetchall():
        series,dy,_=parts(slug)
        if series not in STATIONS:continue
        day=date.fromisoformat(dy)
        ts=int(datetime.combine(day,time(hour),ZoneInfo(STATIONS[series][1])).timestamp())
        keys.add((series,dy,ts))
        data.append((slug,day,ts))
    db.execute('create table target(slug varchar, dy date, cutoff bigint)')
    db.executemany('insert into target values(?,?,?)',data)
    qr=db.execute("""
       select q.slug,
              arg_max([epoch(timezone('America/New_York',q.ts)),bid,ask],q.ts) filter(where epoch(timezone('America/New_York',q.ts))<=cutoff),
              arg_min([epoch(timezone('America/New_York',q.ts)),bid,ask],q.ts) filter(where epoch(timezone('America/New_York',q.ts))>=cutoff+30)
       from read_parquet(?,hive_partitioning=true) q join target d on q.slug=d.slug and q.dt=d.dy
       where epoch(timezone('America/New_York',q.ts)) between cutoff-240 and cutoff+270 group by q.slug
    """,[str(ARCHIVE/'quotes'/'**'/'*.parquet')]).fetchall()
    quotes={s:(quote(b),quote(a)) for s,b,a in qr}
    labels={s:y for s,y in db.execute("select slug,y from read_parquet(?) where source='api' and slug like 'tc-temp-%'",[str(ARCHIVE/'labels.parquet')]).fetchall()}
    slugs=['temp-'+series+'-'+day for series,day,_ in sorted(keys)]
    with ThreadPoolExecutor(4) as pool:
        events=dict(pool.map(get_event,slugs))
    days=[];problem=[];counts=Counter()
    for series,day,ts in sorted(keys,key=lambda v:(v[1],v[0])):
        station=STATIONS[series][0]
        key='temp-'+series+'-'+day;e=events[key];bins=[]
        if 'error' in e:
            problem.append(dict(key=key,reason=e['error']));continue
        if not e.get('closed'):
            problem.append(dict(key=key,reason='event not closed'));continue
        for m in e['markets']:
            text=m['description'];slug=m['slug']
            if station not in text or 'Climatological Report' not in text or not m.get('closed'):
                break
            by_side={side['description']:float(side['price']) for side in m['marketSides']}
            if by_side not in [{'Yes':0.,'No':1.},{'Yes':1.,'No':0.}]:
                break
            lo,hi=bounds(text);yes=int(by_side['Yes']);b,a=quotes.get(slug,(None,None))
            if slug in labels:counts['archive_label_match' if labels[slug]==yes else 'archive_label_disagree']+=1
            bins.append(dict(slug=slug,low=lo,high=hi,yes=yes,before=b,after=a))
        else:
            bins.sort(key=lambda x:float('-inf') if x['low'] is None else x['low'])
            if len(bins)>1 and bins[0]['low'] is None and bins[-1]['high'] is None and all(a['high']+1==b['low'] for a,b in zip(bins,bins[1:])) and sum(b['yes'] for b in bins)==1:
                days.append(dict(station=station,day=day,cutoff=ts,series=series,event=key,bins=bins))
                continue
        problem.append(dict(key=key,reason='outcomes or rules unverified'))
    counts['universe_station_days']=len(keys)
    counts['verified_station_days']=len(days)
    for d in days:
        for stage in ['before','after']:
            n=sum(b[stage] is not None and (b[stage]['bid'] is not None or b[stage]['ask'] is not None) for b in d['bins'])
            if n:counts['any_quote_'+stage]+=1
            if n==len(d['bins']):counts['all_bins_quote_'+stage]+=1
    result=dict(method={'archive':'DineshKumar8399/polymarket-orderbook-dataset GitHub release data-2026-09-13. Polymarket US top of book, no size or queue.',
                        'before':f'Most recent poll up to four minutes before or at {hour}:00 local. Invalid endpoints suppressed and crossed quotes rejected.',
                        'after':f'First poll from {hour}:00:30 through {hour}:04:30 local. Missing sides retained.',
                        'settlement':'Official Polymarket US gateway event per slug. NWS Climatological Report (Daily), range endpoints inclusive. Exactly one winner, contiguous full range verified.'},
                coverage=dict(counts),errors=problem,days=days)
    (OUT/filename).write_text(json.dumps(result,indent=1,allow_nan=False))
    print(result['coverage'],len(problem),problem[:2],flush=True)

if __name__=='__main__':main()
