"""Score a simple mainshock hazard against count-and-time baselines."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from bisect import bisect_left
import json
import math
from pathlib import Path
import random
from statistics import mean

DAY=timedelta(days=1)
LAG=timedelta(minutes=20)
ROOT=Path(__file__).resolve().parent
OUTPUT=ROOT.parents[1]/'outputs/polymarket-aftershock-test.json'
START=datetime(2015,1,5,tzinfo=timezone.utc)
SPLIT=datetime(2022,1,3,tzinfo=timezone.utc)
END=datetime(2026,9,28,tzinfo=timezone.utc)
TAIL=6
MODELS=('global_rate','post_trigger_rate','aftershock')

@dataclass(frozen=True)
class Event:
    id: str
    t: datetime
    magnitude: float
    lat: float
    lon: float

def catalog(threshold=6.5):
    raw=json.loads((ROOT/'usgs.json').read_text())
    catalog=[]
    for f in raw['features']:
        p=f['properties']
        if p['type']=='earthquake' and p['mag']>=threshold:
            lon,lat,_=f['geometry']['coordinates']
            catalog.append(Event(f['id'],datetime.fromtimestamp(p['time']/1000,timezone.utc),
                                 p['mag'],math.radians(lat),math.radians(lon)))
    return sorted(catalog,key=lambda e:e.t)

def distance(a,b):
    h=math.sin((a.lat-b.lat)/2)**2+math.cos(a.lat)*math.cos(b.lat)*math.sin((a.lon-b.lon)/2)**2
    return 12_742*math.asin(min(1,math.sqrt(h)))

def between(items,start,end):
    return [x for x in items if start<=x.t<end]

@dataclass(frozen=True)
class Window:
    start: datetime
    end: datetime
    trigger: Event
    decision: datetime
    magnitude: float
    known_count: int
    future: tuple

    @property
    def days(self):
        return (self.end-self.decision)/DAY

    @property
    def kernel(self):
        # Reasenberg–Jones form. The model fixes b = p = 1 and c = 0.05 days.
        t0=(self.decision-self.trigger.t)/DAY
        t1=(self.end-self.trigger.t)/DAY
        return 10**(self.magnitude-7)*math.log((t1+.05)/(t0+.05))

    @property
    def total(self):
        return self.known_count+len(self.future)

def windows(items,start,end):
    out=[]
    for i in range((end-start).days//7):
        lo=start+i*7*DAY
        hi=lo+7*DAY
        entries=between(items,lo,hi)
        trigger=next((e for e in entries if e.magnitude>=7 and e.t+LAG<=hi-DAY),None)
        if trigger:
            decision=trigger.t+LAG
            out.append(Window(lo,hi,trigger,decision,trigger.magnitude,
                              sum(e.t<decision for e in entries),tuple(e for e in entries if e.t>=decision)))
    return out

def fits(items,history,start,end):
    days=sum(w.days for w in history)
    future_count=sum(len(w.future) for w in history)
    local_count=sum(distance(w.trigger,e)<=300 for w in history for e in w.future)
    return dict(global_rate=len(between(items,start,end))/((end-start)/DAY),
                post_trigger_rate=future_count/days,
                nonlocal_rate=(future_count-local_count)/days,
                aftershock_scale=local_count/sum(w.kernel for w in history),
                training_triggers=len(history),training_nearby_events=local_count)

def forecast(w,params):
    return {'global_rate': params['global_rate']*w.days,
            'post_trigger_rate':params['post_trigger_rate']*w.days,
            'aftershock':params['nonlocal_rate']*w.days+params['aftershock_scale']*w.kernel}

def pmf(lam,known):
    out=[0.0]*7
    term=math.exp(-lam)
    for future in range(max(0,TAIL-known)):
        out[known+future]=term
        term*=lam/(future+1)
    out[TAIL]=max(0,1-sum(out))
    return out

def score(probs,total):
    idx=min(total,TAIL)
    return {'log_loss':-math.log(max(1e-12,probs[idx])),
            'brier':sum((p-(i==idx))**2 for i,p in enumerate(probs))}

def row(w,params):
    forecast_means=forecast(w,params)
    probs={m:pmf(lam,w.known_count) for m,lam in forecast_means.items()}
    return dict(week=w.start.isoformat(),event_id=w.trigger.id,magnitude=w.magnitude,
                decision_utc=w.decision.isoformat(),hours_remaining=w.days*24,
                known_count=w.known_count,total=w.total,
                nearby_count=sum(distance(w.trigger,e)<=300 for e in w.future),
                means_remaining=forecast_means,probabilities=probs,
                scores={m:score(p,w.total) for m,p in probs.items()})

def year_bootstrap(rows,baseline):
    blocks={}
    for r in rows:
        delta=r['scores']['aftershock']['log_loss']-r['scores'][baseline]['log_loss']
        blocks.setdefault(r['week'][:4],[]).append(delta)
    groups=list(blocks.values())
    rng=random.Random(20261129)
    draws=[]
    for _ in range(5000):
        blocks=rng.choices(groups,k=len(groups))
        draws.append(sum(map(sum,blocks))/sum(map(len,blocks)))
    draws.sort()
    return [draws[125],draws[4874]]

def summarize(rows):
    return dict(n=len(rows), nearby_trigger_weeks=sum(r['nearby_count']>0 for r in rows),
                model_means={m:{metric:mean(r['scores'][m][metric] for r in rows)
                                for metric in ('log_loss','brier')} for m in MODELS},
                paired_delta_year_bootstrap={m:year_bootstrap(rows,m) for m in MODELS[:2]})

def main():
    items=catalog()
    train=windows(items,START,SPLIT)
    test=windows(items,SPLIT,END)
    params=fits(items,train,START,SPLIT)
    rows=[row(w,params) for w in test]
    robust=summarize([r for r in rows if r['magnitude']>=7.1])
    result={'protocol':{'signal':'One per UTC week, first M7.0+ earthquake with 24h remaining at origin plus 20 minutes.',
                        'train_start':START.isoformat(),'test_start':SPLIT.isoformat(),'test_end_exclusive':END.isoformat(),
                        'models':{'global_rate':'Poisson fitted to all training calendar days',
                                  'post_trigger_rate':'Poisson fitted to remaining time in qualifying training weeks',
                                  'aftershock':'Poisson nonlocal rate plus 300 km local productivity term proportional to 10^(M-7) and with 1/(elapsed_days+0.05) decay. Rate and scale fit from the respective training event counts.'},
                        'historical_limit':'Uses later preferred catalog magnitudes, times and locations. Historical origin plus 20 minutes is a timing convention. Scientific hindcast, with no historical information advantage assumed.',
                        'interval_limit':'Descriptive intervals based on resampling only five calendar-year blocks.',
                        'contracts':'Probabilities for total counts 0 through 5, and 6 or more.'},
            'training_parameters':params,'holdout':summarize(rows),'omit_borderline_m7_0_sensitivity':robust,'rows':rows}
    OUTPUT.write_text(json.dumps(result,indent=2,allow_nan=False)+'\n')
    print(json.dumps({k:result[k] for k in ['training_parameters','holdout','omit_borderline_m7_0_sensitivity']},indent=2))

if __name__=='__main__':
    main()
