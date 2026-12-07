from concurrent.futures import ThreadPoolExecutor
from datetime import date, time, timedelta
from pathlib import Path
from math import fsum
import time as clock

from data import STATIONS, capture_frame, get_event, market_event, read_json, write_json

QUANTITY=5
def leg(b, side, frame):
    fee=frame['fees'].get(b['id'])
    quote=frame['quotes'].get(b[side])
    size=frame.get('minimums',{}).get(b['id'],b['min_size'])
    if fee is None or quote is None or quote[2] is None or quote[3]<QUANTITY or size>QUANTITY or (quote[0] and quote[0]>quote[2]):
        return None
    p=quote[2]
    rate,exp=fee
    return p+round(QUANTITY*rate*(p*(1-p))**exp,5)/QUANTITY

def evaluates(name,legs,a,b):
    first=[leg(item,side,a) for item,side in legs]
    second=[leg(item,side,b) for item,side in legs]
    return dict(name=name,at=a['at'],later_at=b['at'],count=len(legs),quoted=sum(v is not None for v in first),
        lower_bound=fsum(v for v in first if v is not None),
        first_cost=fsum(first) if all(v is not None for v in first) else None,
        second_cost=fsum(second) if all(v is not None for v in second) else None)

def scan(events,first,second):
    comparisons=[]
    for e in events:
        a,b=first[e['key']],second[e['key']]
        if len(e['bins'])<2:
            continue
        comparisons.append(evaluates(e['key'],[(item,'yes') for item in e['bins']],a,b))
        for item in e['bins']:
            comparisons.append(evaluates(e['key']+'/'+item.get('label',item['id']),[(item,'yes'),(item,'no')],a,b))
    return comparisons

def live_event(pair):
    station,day=pair
    raw=get_event(station,day)
    if not raw or raw.get('closed') or raw.get('negRiskAugmented') or not raw.get('negRisk'):
        return None
    if not all(m.get('acceptingOrders') for m in raw['markets']):
        return None
    return market_event(raw,station,day,time(14))

def hist():
    panel=read_json('work/polymarket-research/example/laguardia-panel.json')
    return [c for e in panel['events'] if len(e.get('frames',[]))==2
            for c in scan([e],{e['key']:e['frames'][0]},{e['key']:e['frames'][1]})]

def main():
    historical=hist()
    with ThreadPoolExecutor(5) as pool:
        events=[e for e in pool.map(live_event,((s,date(2026,11,28)+timedelta(days=i)) for s in STATIONS for i in range(3))) if e]
    first=capture_frame(events)
    clock.sleep(30)
    second=capture_frame(events)
    live=scan(events,first,second)
    result=dict(quantity=QUANTITY,live_events=len(events),history=historical,live=live)
    write_json('work/strategy-study/baskets-result.json',result)
    for name,items in [('historical',historical),('live',live)]:
        full=[x for x in items if x['first_cost'] is not None]
        candidate=[x for x in full if x['first_cost']<1-1e-9]
        print(name,'considered',len(items),'complete',len(full),'candidates',[(x['name'],x['first_cost'],x['second_cost']) for x in candidate],flush=True)

if __name__=='__main__':
    main()
