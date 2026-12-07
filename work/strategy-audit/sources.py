"""Cache public retrospective settlements and the retained USGS origin-product chronology."""
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import json,subprocess

root=Path('work/strategy-audit')
def get(url):
    response=subprocess.check_output(['curl','-fLsS','--retry','2','--max-time','25',url])
    return json.loads(response)

def quake(f):
    event=f['id']
    path=root/'origins'/(event+'.json')
    if path.exists(): return
    url=f'https://earthquake.usgs.gov/fdsnws/event/1/query?format=geojson&eventid={event}&includesuperseded=true'
    try:
        products=get(url)['properties']['products'].get('origin',[])
        origins=[]
        for v in products:
            p=v.get('properties',{})
            if v['source']=='us' and v.get('status')=='UPDATE' and p.get('magnitude'):
                origins.append([v['updateTime'],float(p['magnitude']),p.get('latitude'),p.get('longitude')])
        path.write_text(json.dumps(sorted(origins)))
    except Exception as e:print(event,str(e)[:120],flush=True)

def nba(slug):
    path=root/'settlements'/(slug+'.json')
    if not path.exists():
        j=get('https://gamma-api.polymarket.com/events/slug/'+slug)
        m,=[m for m in j['markets'] if m['slug']==slug and m['sportsMarketType']=='moneyline']
        path.write_text(json.dumps({k:m.get(k) for k in ['slug','closed','outcomes','outcomePrices','sportsMarketType','conditionId','closedTime']}))
for name in ['settlements','origins']:(root/name).mkdir(exist_ok=True)
if __name__=='__main__':
    raw=json.load(open('work/quake/usgs.json'))['features']
    cases=[f for f in raw if f['properties']['mag']>=6.3 and f['properties']['type']=='earthquake']
    nba_rows=json.load(open('outputs/nba-independent-signal.json'))['live_diagnostic']['rows']
    with ThreadPoolExecutor(5) as pool:
        list(pool.map(nba,sorted({x['slug'] for x in nba_rows})))
        list(pool.map(quake,cases))
    print('Downloaded',len(list((root/'origins').glob('*.json'))),'of',len(cases),flush=True)
