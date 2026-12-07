"""Rebuild weekly count forecasts using the contract clock and archived USGS origin versions."""
import json,math
from collections import Counter
from dataclasses import replace
from datetime import datetime,timedelta,timezone
from pathlib import Path
from statistics import mean
from zoneinfo import ZoneInfo
from aftershock_test import Event,Window,catalog,between,pmf,forecast,score,year_bootstrap,MODELS,distance,DAY,LAG
from execution_test import evaluate_fills

ROOT=Path('work/strategy-audit')
ET=ZoneInfo('America/New_York')
UTC=timezone.utc
events=catalog(6.3)
origins={e.id:json.loads((ROOT/'origins'/(e.id+'.json')).read_text()) for e in events}
def utc(epoch):return datetime.fromtimestamp(epoch/1000,UTC)

def make(start,end,asof):
    windows=[]
    while start<end:
        lo,hi=start.astimezone(UTC),(start+7*DAY).astimezone(UTC)
        week=between(events,lo,hi)
        final=[e for e in week if e.magnitude>=6.5]
        choices=[]
        for e in week:
            if asof:
                first=next((t for t,m,*_ in origins[e.id] if m>=7 and utc(t)>=e.t),None)
                if first is None:continue
                decision=utc(first)+LAG
                prior=[v for v in origins[e.id] if utc(v[0])<=decision]
                t,m,lat,lon=prior[-1]
                if m<7:continue
                event=replace(e,magnitude=m,lat=math.radians(float(lat)),lon=math.radians(float(lon)))
            else:
                if e.magnitude<7:continue
                decision=e.t+LAG;event=e
            if decision<=hi-DAY:choices.append((decision,event))
        if choices:
            d,trig=min(choices,key=lambda x:x[0])
            if asof:
                known=0
                for e in week:
                    if e.t>d:continue
                    available=[v for v in origins[e.id] if utc(v[0])<=d]
                    if available and available[-1][1]>=6.5:known+=1
            else:known=sum(e.t<d for e in final)
            w=Window(lo,hi,trig,d,trig.magnitude,known,tuple(e for e in final if e.t>=d))
            windows.append((w,len(final)))
        start+=7*DAY
    return windows

def fit(history,start,end):
    days=sum(w.days for w,_ in history)
    following=sum(len(w.future) for w,_ in history)
    nearby=sum(distance(w.trigger,e)<=300 for w,_ in history for e in w.future)
    return dict(global_rate=sum(start<=e.t<end and e.magnitude>=6.5 for e in events)/((end.astimezone(UTC)-start.astimezone(UTC))/DAY),
                post_trigger_rate=following/days,nonlocal_rate=(following-nearby)/days,aftershock_scale=nearby/sum(w.kernel for w,_ in history))
def compare(test,params):
    rows=[]
    for w,total in test:
        pre=forecast(w,params)
        rows.append(dict(week=w.start.isoformat(),id=w.trigger.id,magnitude=w.magnitude,known=w.known_count,settled=total,
                         decision=w.decision.isoformat(),labels_revised=w.total!=total,
                         scores={m:score(pmf(pre[m],w.known_count),total) for m in MODELS}))
    deltas=[r['scores']['aftershock']['log_loss']-r['scores']['post_trigger_rate']['log_loss'] for r in rows]
    return dict(n=len(rows),revised=sum(r['labels_revised'] for r in rows),mean_loss={m:mean(r['scores'][m]['log_loss'] for r in rows) for m in MODELS},
                delta=mean(deltas),delta_year_block_interval=year_bootstrap(rows,'post_trigger_rate'),rows=rows)
start,split,end,last=[datetime.fromisoformat(d).replace(tzinfo=ET) for d in ['2015-01-05','2022-01-03','2026-09-28','2026-11-23']]
result={'downloaded_origin_histories':len(origins),'scope':'Retained US origin UPDATE products for catalog earthquakes with final M>=6.3. Product time proxies receipt. Deleted or further downgraded events can be missing. Event week uses final origin time.'}
for asof,key in [(False,'eastern_final_catalog'),(True,'eastern_as_reported')]:
    train=make(start,split,asof);test=make(split,end,asof)
    params=fit(train,start,split)
    result[key]=dict(training_windows=len(train),holdout=compare(test,params))
    if not asof:continue
    recent=make(end,last,True)
    refit=fit(train+test,start,end)
    old=json.load(open('outputs/polymarket-aftershock-test.json'))['polymarket_replay']['cases']
    replays=[]
    for w,total in recent:
        case=next((c for c in old if c['event_id']==w.trigger.id),None)
        raw=dict(id=w.trigger.id,decision=w.decision.isoformat(),settled=total,known=w.known_count)
        if case and case['decision_utc']==w.decision.isoformat():
            assert total==case['total']
            probs={m:pmf(lam,w.known_count) for m,lam in forecast(w,refit).items()}
            outs=[dict(o,probabilities={m:probs[m][o['index']] for m in MODELS}) for o in case['outcomes']]
            raw['paired_scores']={m:score(probs[m],total) for m in MODELS}
            raw['reselected']={}
            for fee in [0,.01,.05]:
                choices=[]
                for o in outs:
                    for side in ['yes','no']:
                        q=o['books'][side]['at_signal'];p=o['probabilities']['aftershock']
                        p=p if side=='yes' else 1-p
                        if not 1e-6<p<1-1e-6 or (q.get('ask_size') or 0)<o['size']:continue
                        a=q['ask'];cost=a+fee*a*(1-a)
                        choices.append((p-cost,o['label'],side,cost,a,o))
                edge,label,side,cost,ask,o=max(choices,key=lambda c:c[0]);later=o['books'][side]['after_30s']
                fills=edge>=.01 and (later.get('ask_size') or 0)>=o['size'] and later['ask']<=ask
                win=(min(6,total)==o['index'])==(side=='yes')
                raw['reselected'][str(fee)]=dict(edge=edge,bucket=label,side=side,filled=fills,pnl=o['size']*(win-cost) if fills else 0)
        replays.append(raw)
    result['matched_contract_period']=replays
Path('outputs/audit-earthquakes.json').write_text(json.dumps(result,indent=2))
print([(k,v['training_windows'],v['holdout']['n'],v['holdout']['delta'],v['holdout']['delta_year_block_interval']) for k,v in result.items() if isinstance(v,dict)])
print(replays)
