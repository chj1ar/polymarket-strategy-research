from concurrent.futures import ThreadPoolExecutor
from datetime import date,timedelta
from itertools import combinations
import json
import time
from data import GAMMA, MONTHS, fetch, series, capture_frame, write_json
from baskets import evaluates

def parse(pair):
    asset,target=pair
    slug=f'{asset}-above-on-{MONTHS[target.month-1]}-{target.day}-{target.year}'
    response=fetch(GAMMA+slug)
    if response is None: return
    raw=json.loads(response)
    markets=raw['markets']
    if raw.get('closed') or len(markets)<2 or any(not m.get('acceptingOrders') for m in markets): return
    rules={m['description'] for m in markets}
    if len(rules)!=1 or not all(term in next(iter(rules)) for term in ('final "Close" price higher','Binance','12:00')):
        return
    bins=[]
    for m in markets:
        threshold=float(m['groupItemTitle'].replace(',',''))
        tokens=dict(zip(series(m['outcomes']),series(m['clobTokenIds'])))
        fee=m.get('feeSchedule')
        if m.get('feesEnabled') and not fee: return
        rate=[fee['rate'],fee.get('exponent',1)] if m.get('feesEnabled') else [0,1]
        bins.append(dict(strike=threshold,id=m['conditionId'],yes=tokens['Yes'],no=tokens['No'],
                         fee=rate,min_size=float(m['orderMinSize'])))
    return dict(key=slug,bins=sorted(bins,key=lambda b:b['strike']),rules=next(iter(rules)))

pairs=[(asset,date(2026,11,29)+timedelta(days=i)) for i in range(4)
       for asset in ('bitcoin','ethereum','solana','xrp')]
with ThreadPoolExecutor(5) as pool:
    events=[e for e in pool.map(parse,pairs) if e]
first=capture_frame(events)
time.sleep(30)
second=capture_frame(events)
result=[]
for e in events:
    key=e['key']
    for a,b in combinations(e['bins'],2):
        result.append(evaluates(f"{key}/{a['strike']:g}-{b['strike']:g}",[(a,'yes'),(b,'no')],first[key],second[key]))
write_json('work/strategy-study/nested-result.json',dict(events=[e['key'] for e in events],rows=result))
valid=[r for r in result if r['first_cost'] is not None]
print(len(events),len(result),len(valid),min((r['first_cost'],r['name']) for r in valid),
      [(r['name'],r['first_cost'],r['second_cost']) for r in valid if r['first_cost']<1-1e-9])
