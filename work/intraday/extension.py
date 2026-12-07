"""Unseen September 13–30 US contracts, same fast analogue fit; independent tape forecast comparison."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date,datetime,time,timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
import json
import duckdb
from us_quotes import get_event,bounds,STATIONS
from obs_fetch import parse_one
from test_crossing import scores,features,fit,distribution,ROOT
from mirror_tape import day_file,DIR,BASE
def main():
    days=[str(date(2026,9,13)+timedelta(i)) for i in range(18)]
    with ThreadPoolExecutor(5) as pool:list(pool.map(day_file,days))
    with ThreadPoolExecutor(5) as pool:markets=dict(pool.map(get_event,['temp-'+k+'-'+d for d in days for k in STATIONS]))
    db=duckdb.connect();rows=[];matched=0;eligible=0;contracts=0;details=[]
    for slug,(s,zone) in STATIONS.items():
        tr=[r for y in range(2021,2025) for r in parse_one(s,y,2) if features(r) is not None and r['cli_high_f'] is not None]
        model=fit(tr)
        obs={r['date']:r for r in parse_one(s,2026,2) if features(r) is not None}
        for d in days:
            event=markets['temp-'+slug+'-'+d]
            if 'error' in event:continue
            bins=[]
            for m in event['markets']:
                if s not in m['description'] or 'Climatological Report' not in m['description'] or not m['closed']:break
                lo,hi=bounds(m['description']);prices={o['description']:float(o['price']) for o in m['marketSides']}
                if sorted(prices.values())!=[0.,1.]:break
                bins.append((lo,hi,m['slug'],int(prices['Yes'])))
            else:
                bins.sort(key=lambda b: -1000 if b[0] is None else b[0])
                if not bins or sum(b[-1] for b in bins)!=1 or bins[0][0] is not None or bins[-1][1] is not None or any(a[1]+1!=b[0] for a,b in zip(bins,bins[1:])):continue
                contracts+=1;r=obs.get(d)
                if not r:continue
                matched+=1;v=r['max_f'];b=next(b for b in bins if (b[0] is None or v>=b[0]) and (b[1] is None or v<=b[1]))
                if b[1] is None:continue
                eligible+=1;ts=datetime.fromisoformat(r['decision_utc']).timestamp()
                p,base=distribution(r,model)(lambda t:(b[0] is None or t>=b[0]) and t<=b[1])
                trade=db.execute(f"select ts,price from '{DIR}/{d}.parquet' where symbol=? and ts>=? and ts<? order by ts desc limit 1",[b[2],ts-600,ts]).fetchone()
                if trade:
                    rows.append(dict(date=d,station=s,slug=b[2],p=p,climate=base,market=trade[1],age=ts-trade[0],y=b[3]))
    result=dict(dates=days,verified_contract_days=contracts,weather_matched=matched,finite_brackets=eligible,rows=rows,bracket_forecast_vs_last_trade=scores(rows,'p','market','y'),weather_vs_climate=scores(rows,'p','climate','y'))
    (BASE/'intraday-temperature-september-extension.json').write_text(json.dumps(result,indent=1))
    print({k:v for k,v in result.items() if k not in ['dates','rows']})
if __name__=='__main__':main()
