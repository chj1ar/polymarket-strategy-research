"""Verify price/quantity against a pinned mirror of the public US exchange prints."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import json,subprocess
import duckdb
from test_crossing import ROOT,OUT
BASE=OUT.parent
REV='1615ffde59550b993c8a213e656cea7837479147'
DIR=ROOT/'tape';DIR.mkdir(exist_ok=True)
def day_file(day):
    dest=DIR/(day+'.parquet')
    if dest.exists():return
    with TemporaryDirectory() as temp:
        p=Path(temp)/'data.parquet'
        url='https://huggingface.co/datasets/TimeSeventeen/Polymarket-US/resolve/'+REV+'/daily/'+day.replace('-','_')+'.parquet'
        subprocess.run(['curl','-fLsS','--retry','2','--max-time','75',url,'-o',str(p)],check=True)
        with duckdb.connect(config={'threads':1}) as db:
            db.execute(f"""copy (select epoch(transaction_time::timestamptz) ts,symbol,price,quantity from '{p}' where symbol like 'tc-temp-%') to '{dest}' (format parquet)""")
def main():
    results={k:json.loads((BASE/f'intraday-temperature-{k}.json').read_text()) for k in ('test','fast-observations','noon')}
    with ThreadPoolExecutor(5) as pool:list(pool.map(day_file,sorted({r['date'] for j in results.values() for r in j['rows']})))
    db=duckdb.connect()
    def amount(day,slug,start,side,price):
        return db.execute(f"""select coalesce(sum(quantity),0),count(*) from '{DIR}/{day}.parquet' where symbol=? and ts between ? and ? and ({'price' if side=='yes' else '1-price'})<=?+1e-8""",[slug,start,start+120,price]).fetchone()
    for k,j in results.items():
        items={}
        for r in j['rows']:
            for col in ('weather_order','climate_order','blend_order'):
                o=r.get(col,{})
                if o.get('status')!='paper':continue
                key=(o['slug'],o['side'],o['at'],o['limit'])
                if key in items:continue
                n,trades=amount(r['date'],o['slug'],o['at'],o['side'],o['limit'])
                items[key]=dict(o,qualifying_quantity=n,qualifying_prints=trades,source_revision=REV)
        (BASE/('intraday-temperature-tape.json' if k=='test' else f'intraday-temperature-tape-{k}.json')).write_text(json.dumps(list(items.values()),indent=1))
    old=json.loads((BASE/'audit-weather-favorites.json').read_text())
    trades=[]
    for trial in old.values():
        for r in trial['rows']:
            if r['yes']['status']!='paper fill':continue
            day_file(r['day'])
            n,t=amount(r['day'],r['slug'],r['after'][0],'yes',r['yes']['entry'])
            trades.append(dict(slug=r['slug'],start=r['after'][0],quantity_at_price_or_better=n,qualifying_prints=t,source_revision=REV))
    (BASE/'audit-weather-favorite-tape.json').write_text(json.dumps(trades,indent=1))
if __name__=='__main__':main()
