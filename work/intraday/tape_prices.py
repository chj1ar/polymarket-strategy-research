"""Independent prior-trade check using exchange time and sales for the forecast bracket."""
from datetime import datetime,timedelta
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import mean
import json
from check_tape import tape
from test_crossing import scores
root=Path('outputs')
def grab(ts):
    local=datetime.fromtimestamp(ts,tape.ET)
    # West Coast 14:00 coincides with 17:00 Eastern tape rollover.
    day=local.date()+timedelta(days=local.hour>=17 and local.minute>0)
    file=f'{day:%Y%m%d}-time-and-sales.csv'
    try:
        start=ts-600;lo,_=tape.bracket(file,start);_,hi=tape.bracket(file,ts-1)
        begin=max(0,lo-512);end=min(tape.manifest[file],hi+512)
        data=list(tape.rows(tape.fetch_bytes(file,begin,end),begin))
        if not data or data[0][1]>start or (data[-1][1]<ts-1 and end!=tape.manifest[file]):raise ValueError('incomplete')
        return ts,{slug:(at,float(px)) for _,at,slug,px,qty in data if start<=at<ts}
    except Exception as e:return ts,str(e)
if __name__=='__main__':
    result=[]
    markets={(d['station'],d['day']):d for d in json.load(open('work/intraday/us_quotes.json'))['days']}
    rows=json.loads((root/'intraday-temperature-test.json').read_text())['rows']
    times={markets[r['station'],r['date']]['cutoff'] for r in rows}
    with ThreadPoolExecutor(6) as pool:prints=dict(pool.map(grab,sorted(times)))
    for r in rows:
        m=markets[r['station'],r['date']];ts=m['cutoff']
        b=next(b for b in m['bins'] if b['high']==r['cutoff']-1)
        data=prints[ts]
        if isinstance(data,str) or b['slug'] not in data:continue
        at,px=data[b['slug']]
        result.append(dict(station=r['station'],date=r['date'],bracket=r['bracket'],market=px,age=ts-at,y=b['yes']))
    summary=dict(groups=len(prints),errors={str(k):v for k,v in prints.items() if isinstance(v,str)},
                 comparison=scores(result,'bracket','market','y'),rows=result)
    (root/'intraday-temperature-tape-prices.json').write_text(json.dumps(summary,indent=1))
    print(summary['comparison'],len(summary['errors']))
