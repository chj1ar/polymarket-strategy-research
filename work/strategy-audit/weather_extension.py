"""Freeze the pre-July fits and test the remaining same-source LaGuardia settlements."""
import csv,json,math
from collections import defaultdict
from pathlib import Path
from statistics import mean
from datetime import date,timedelta
import evaluate as ev

root=Path('work')
j=json.load(open('outputs/laguardia-backtest.json'))
panel={e['target']:e for e in json.load(open('outputs/polymarket-research-pipeline/example/laguardia-panel.json'))['events']}
days=[r for r in j['days'] if r['day']<ev.SPLIT and panel[r['day']]['resolved_at']<panel[ev.SPLIT]['decision_at']]
center=mean(math.log1p(r['raw_gap']) for r in days)
for r in days:r['gap']=math.log1p(r['raw_gap'])-center
fits={k:ev.fit_weather(days,variable) for k,variable in [('constant',False),('disagreement',True)]}
preds=defaultdict(dict)
with open(next((root/'forecasts').glob('*.csv'))) as f:
    for r in csv.DictReader(f):preds[r['date']][r['model']]=float(r['temp_f'])
rows=[]
for i in range(12):
    day=str(date(2026,8,11)+timedelta(days=i))
    data=ev.market_day(root/'strategy-study'/'event-cache'/'KLGA'/(day+'.json'))
    assert data and 'wunderground.com' in json.load(open(root/'strategy-study'/'event-cache'/'KLGA'/(day+'.json')))['markets'][0]['description'].lower()
    vals=list(preds[day].values());assert len(vals)==2
    data.update(mean=mean(vals),gap=math.log1p(abs(vals[0]-vals[1]))-center,winning=next(i for i,b in enumerate(data['bins']) if b['won']))
    trades=json.load(open(root/'trades'/(day+'.json')))
    assert all(a[0]>=b[0] for a,b in zip(trades,trades[1:]))
    probs=ev.market_trades(data)
    t=data['cutoff'].timestamp()
    covered={r[1] for r in trades if t-21600<=r[0]<=t}
    row=dict(day=day,eligible=probs is not None,complete=all(b['condition'] in covered for b in data['bins']))
    if probs:
        for k,m in fits.items():
            pooled=ev.pool(probs,ev.weather(data,m),.25)
            row[k]=dict(delta_log_loss=ev.logloss(data,pooled)-ev.logloss(data,probs),delta_brier=ev.brier(data,pooled)-ev.brier(data,probs))
    rows.append(row)
s={}
for k,rr in [('eligible',[r for r in rows if r['eligible']]),('complete',[r for r in rows if r['eligible'] and r['complete']])]:
    s[k]=dict(n=len(rr),**{model:{metric:mean(r[model][metric] for r in rr) if rr else None for metric in ['delta_log_loss','delta_brier']} for model in fits})
Path('outputs/audit-laguardia-extension.json').write_text(json.dumps(dict(summary=s,rows=rows),indent=2))
print(s)
