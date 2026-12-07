"""Frozen local-14:00 station analogue forecast and US market comparison."""
import json
import math
import random
from collections import Counter, defaultdict
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_EVEN
from statistics import mean, pstdev
from obs_fetch import ROOT, parse_one

STATIONS = ('KNYC','KMDW','KMIA','KLAX','KSFO')
OUT = ROOT.parents[1] / 'outputs' / 'intraday-temperature-test.json'

def features(r):
    latest=r['latest_f']
    if any(r[k] is None for k in ('dewpoint_f','change_2h_f','wind_u_kt','wind_v_kt','cloud_fraction')):
        return
    day=date.fromisoformat(r['date'])
    return ((day-date(day.year,5,1)).days,latest,r['max_f']-latest,r['change_2h_f'],
            latest-r['dewpoint_f'],r['cloud_fraction'],r['wind_u_kt'],r['wind_v_kt'])

def fit(rows):
    x=[features(r) for r in rows]
    scales=[pstdev(c) or 1 for c in zip(*x)]
    return [(tuple(v/s for v,s in zip(f,scales)),r['cli_high_f']-r['max_f']) for r,f in zip(rows,x)],scales

def distribution(r,model):
    samples,scales=model
    query=[x/s for x,s in zip(features(r),scales)]
    distances=[(sum((x-y)**2 for x,y in zip(vec,query)),i,inc) for i,(vec,inc) in enumerate(samples)]
    nearest=[t[2] for t in sorted(distances)[:60]]
    baseline=[t[2] for t in distances]
    def probability(predicate):
        base=(sum(predicate(r['max_f']+i) for i in baseline)+.5)/(len(baseline)+1)
        return (sum(predicate(r['max_f']+i) for i in nearest)+2*base)/62,base
    return probability

def interval(bins,cut):
    if not all(b['before'] and any(b['before'][k] is not None for k in ('bid','ask')) for b in bins): return
    bounds=[(b['before']['bid'] or 0,b['before']['ask'] or 1) for b in bins]
    # Check feasibility of the entire mutually exclusive book.
    if sum(p for p,_ in bounds)>1+1e-8 or sum(q for _,q in bounds)<1-1e-8:return
    x,y=bounds[:cut],bounds[cut:]
    lo=max(0,sum(p for p,_ in y),1-sum(q for _,q in x))
    hi=min(1,sum(q for _,q in y),1-sum(p for p,_ in x))
    if lo<=hi+1e-8:return lo,hi

def fee(price):
    p=Decimal(str(round(price,8)))
    return float((10*Decimal('.06')*p*(1-p)).quantize(Decimal('.01'),rounding=ROUND_HALF_EVEN))

def order(b,p):
    q=b['before'] or {};later=b['after'] or {}
    options=[]
    for side,chance,key in [('yes',p,'ask'),('no',1-p,'bid')]:
        raw=q.get(key)
        if raw is None:continue
        a=raw if side=='yes' else 1-raw
        options.append((chance-a-fee(a)/10,side,a,key))
    if not options:return dict(status='missing')
    edge,side,a,key=max(options)
    if edge<.02:return dict(status='no_signal')
    detail=dict(side=side,limit=round(a,6),slug=b['slug'],edge=edge)
    x=later.get(key)
    if x is None or (x if side=='yes' else 1-x)>a+1e-8:return dict(detail,status='miss')
    win=(side=='yes')==bool(b['yes']);cost=10*a+fee(a)
    stress=min(1,a+.01)
    return dict(detail,status='paper',won=win,cost=cost,pnl=10*win-cost,stressed=10*(win-stress)-fee(stress),at=later['ts'])

def block(rows,fn):
    groups=defaultdict(list)
    for r in rows:groups[r['date']].append(fn(r))
    ds=sorted(groups);n=len(ds)
    if n<5:return
    blocks=[(sum(groups[d]),len(groups[d])) for d in ds]
    rng=random.Random(1414);arr=[]
    for _ in range(1500):
        ix=[(i+j)%n for i in rng.choices(range(n),k=math.ceil(n/5)) for j in range(5)][:n]
        arr.append(sum(blocks[i][0] for i in ix)/sum(blocks[i][1] for i in ix))
    return [sorted(arr)[37],sorted(arr)[1462]]

def scores(rows,p,q,y):
    if not rows:return dict(n=0)
    def loss(r,k):
        prob=min(1-1e-6,max(1e-6,r[k]))
        return -math.log(prob if r[y] else 1-prob)
    def brier(r,k):return (r[k]-r[y])**2
    return dict(n=len(rows),dates=len(set(r['date'] for r in rows)),brier_model=mean(brier(r,p) for r in rows),
                brier_reference=mean(brier(r,q) for r in rows),logloss_model=mean(loss(r,p) for r in rows),
                logloss_reference=mean(loss(r,q) for r in rows),brier_delta_interval=block(rows,lambda r:brier(r,p)-brier(r,q)))

def orders(rows,k):
    rr=[r for r in rows if k in r];a=[r[k] for r in rr];fills=[t for t in a if t['status']=='paper']
    return dict(status=Counter(t['status'] for t in a),wins=sum(t['won'] for t in fills),cost=sum(t['cost'] for t in fills),
                pnl=sum(t['pnl'] for t in fills),stressed=sum(t['stressed'] for t in fills),
                mean_pnl_per_evaluated_row_interval=block(rr,lambda r:r[k].get('pnl',0)))

def main(lag_minutes=10,output=OUT,hour=14,quote_file="us_quotes.json"):
    allrows=[r for s in STATIONS for y in range(2021,2027) for r in parse_one(s,y,lag_minutes,hour)]
    usable=[r for r in allrows if features(r) is not None and r['cli_high_f'] is not None]
    train={s:[r for r in usable if r['date']<'2025' and r['station']==s] for s in STATIONS}
    models={s:fit(rr) for s,rr in train.items()};physical=[]
    for r in usable:
        if not r['date'].startswith('2025'):continue
        p,q=distribution(r,models[r['station']])(lambda t:t>=r['max_f']+2)
        physical.append(dict(station=r['station'],date=r['date'],p=p,q=q,y=r['cli_high_f']>=r['max_f']+2))
    index={(r['station'],r['date']):r for r in allrows if features(r) is not None}
    archive=json.loads((ROOT/quote_file).read_text());rows=[];counts=Counter()
    for d in archive['days']:
        counts['market_days']+=1
        s=d['station'];r=index.get((s,d['day']))
        if not r:continue
        counts['weather_matched']+=1
        assert datetime.fromisoformat(r['decision_utc']).timestamp()==d['cutoff']
        def owns(b,t):return (b['low'] is None or t>=b['low']) and (b['high'] is None or t<=b['high'])
        bins=d['bins'];ix=next(i for i,b in enumerate(bins) if owns(b,r['max_f']))
        b=bins[ix];winner=next(i for i,b in enumerate(bins) if b['yes'])
        if r['cli_high_f'] is not None:counts['cli_settlement_agrees' if owns(bins[winner],r['cli_high_f']) else 'cli_settlement_differs']+=1
        if b['high'] is None:continue
        pr=distribution(r,models[s]);p,q=pr(lambda t:t>b['high']);bp,bq=pr(lambda t:owns(b,t))
        a=dict(date=d['day'],station=s,cutoff=b['high']+1,max_f=r['max_f'],age_minutes=r['max_age_minutes'],cross=p,climate=q,outcome=winner>ix,
               bracket=bp,bracket_outcome=b['yes'],weather_order=order(b,bp),climate_order=order(b,bq))
        rng=interval(bins,ix+1)
        if rng:a.update(market=sum(rng)/2,width=rng[1]-rng[0])
        quote=b['before'] or {}
        if quote.get('bid') is not None and quote.get('ask') is not None:
            mid=(quote['bid']+quote['ask'])/2;a.update(mid=mid,blend_order=order(b,.25*bp+.75*mid))
        rows.append(a)
    def summarize(rr):
        paired=[r for r in rr if 'market' in r]
        return dict(station_days=len(rr),crossing=scores(paired,'cross','market','outcome'),
            range_width=mean(r['width'] for r in paired) if paired else None,
            narrow=scores([r for r in paired if r['width']<=.10000001],'cross','market','outcome'),
            bracket=scores([r for r in rr if 'mid' in r],'bracket','mid','bracket_outcome'),
            orders={k:orders(rr,k) for k in ('weather_order','climate_order','blend_order')})
    dates=sorted({r['date'] for r in rows});split=dates[len(dates)//2]
    out=dict(decision_local_hour=hour,report_lag_minutes=lag_minutes,training={s:len(rr) for s,rr in train.items()},weather_days_with_coverage=len(allrows),complete_weather_and_label=len(usable),
             physical=scores(physical,'p','q','y'),physical_by_station={s:scores([r for r in physical if r['station']==s],'p','q','y') for s in STATIONS},
             coverage=counts,archive_coverage=archive['coverage'],market=summarize(rows),by_station={s:summarize([r for r in rows if r['station']==s]) for s in STATIONS},
             chronological_split=split,halves=[summarize([r for r in rows if (r['date']<split)==early]) for early in (True,False)],rows=rows,scientific_days=physical)
    output.write_text(json.dumps(out,indent=1,allow_nan=False))
    print({k:out[k] for k in ('training','physical','coverage','market')})
if __name__=='__main__':main()
