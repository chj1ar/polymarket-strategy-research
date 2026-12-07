"""Aggregate diagnostics without treating subsequent trades as our own fills."""
import json
from collections import Counter
from test_crossing import OUT,block,fee
BASE=OUT.parent
def load(name):return json.loads((BASE/(name+'.json')).read_text())
def key(o):return tuple(o[k] for k in ('slug','side','at','limit'))
out={}
for sc in ['test','fast-observations','noon']:
    j=load('intraday-temperature-'+sc)
    tt=load('intraday-temperature-tape'+('' if sc=='test' else '-'+sc))
    assert all('qualifying_quantity' in t for t in tt)
    tape={key(o):o['qualifying_quantity'] for o in tt}
    rc={(r['station'],r['date']):r['reason'] for r in load('intraday-temperature-receipts')}
    modes={}
    for k in ('weather_order','climate_order','blend_order'):
        details=[]
        for r in j['rows']:
            o=r.get(k,{})
            if o.get('status')=='paper':
                details.append(dict(station=r['station'],date=r['date'],side=o['side'],pnl=o['pnl'],size=tape[key(o)],stressed=o['stressed'],receipt=rc.get((r['station'],r['date'])) if sc=='fast-observations' else None))
        def stats(rr):return dict(n=len(rr),pnl=round(sum(i['pnl'] for i in rr),2),stressed=round(sum(i['stressed'] for i in rr),2))
        modes[k]=dict(all_paper=stats(details),ten_contract_prints=stats([r for r in details if r['size']>=10]))
        if sc=='fast-observations':
            modes[k]['verified_latest_receipt']=stats([r for r in details if r['receipt']=='received'])
            modes[k]['receipt_and_prints']=stats([r for r in details if r['receipt']=='received' and r['size']>=10])
    delta=lambda r:r['weather_order'].get('pnl',0)-r['climate_order'].get('pnl',0)
    out[sc]=dict(modes=modes,incremental_pnl_vs_climate=sum(map(delta,j['rows'])),incremental_per_day_interval=block(j['rows'],delta))
(BASE/'intraday-temperature-execution-summary.json').write_text(json.dumps(out,indent=1))
print(out)
