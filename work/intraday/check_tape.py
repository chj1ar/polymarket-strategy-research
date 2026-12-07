"""Confirm whether public same-slug sales after paper fills printed at qualifying prices."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timedelta
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
import json
import tape_check as tape

tape.fetch_bytes=lru_cache(maxsize=20000)(tape.fetch_bytes)
base=Path('outputs')
def check(p):
    at=p['at'];local=datetime.fromtimestamp(at,tape.ET)
    day=local.date()+timedelta(days=local.hour>=17)
    file=f'{day:%Y%m%d}-time-and-sales.csv'
    lo,_=tape.bracket(file,at)
    _,hi=tape.bracket(file,at+120)
    begin=max(0,lo-512)
    records=list(tape.rows(tape.fetch_bytes(file,begin,min(hi+512,tape.manifest[file])),begin))
    if not records or records[0][1]>at or records[-1][1]<at+120:raise ValueError('partial tape interval')
    qty=Decimal(0);limit=Decimal(str(p['limit']))
    for _,t,slug,price,size in records:
        if at<=t<=at+120 and slug==p['slug']:
            px=Decimal(price)
            if (px if p['side']=='yes' else 1-px)<=limit:qty+=Decimal(size)
    return float(qty)
def audit(p):
    try:return dict(p,qualifying_quantity=check(p))
    except Exception as e:return dict(p,error=str(e))
if __name__=='__main__':
    import sys
    scenario=sys.argv[1] if len(sys.argv)>1 else 'test'
    rows=json.loads((base/f'intraday-temperature-{scenario}.json').read_text())['rows']
    picks={ (o['slug'],o['side'],o['at'],o['limit']):o for r in rows for k in ['weather_order','blend_order','climate_order'] if (o:=r.get(k,{})).get('status')=='paper'}
    with ThreadPoolExecutor(6) as pool:out=list(pool.map(audit,picks.values()))
    (base/('intraday-temperature-tape.json' if scenario=='test' else f'intraday-temperature-tape-{scenario}.json')).write_text(json.dumps(out,indent=1))
    print('checked',len(out),'errors',sum('error' in x for x in out))
