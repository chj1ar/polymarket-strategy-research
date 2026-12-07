"""Compare recorded poll clocks with independent exchange sales, without using settlement labels."""
import duckdb,json
from pathlib import Path
from statistics import mean,median
root=Path('outputs')
a=json.loads((root/'intraday-temperature-tape-prices.json').read_text())
m={(r['station'],r['day']):r for r in json.load(open('work/intraday/us_quotes.json'))['days']}
r={(x['station'],x['date']):x for x in json.load(open(root/'intraday-temperature-test.json'))['rows']}
db=duckdb.connect();db.execute("set timezone='UTC'");db.execute("create table t(slug varchar, stamp bigint, px double)")
for v in a['rows']:
 k=(v['station'],v['date']); ev=m[k];b=next(b for b in ev['bins'] if b['high']==r[k]['cutoff']-1)
 db.execute('insert into t values(?,?,?)',[b['slug'],round(ev['cutoff']-v['age']),v['market']])
rows=db.execute("""with clock as(select *,unnest(range(-8,9)) as h from t), matches as (
select t.slug, stamp,h,px,arg_min([bid,ask],abs(epoch(q.ts)-stamp-h*3600)) as pr
from clock t join read_parquet('work/strategy-study/data/quotes/**/*.parquet',hive_partitioning=true) q on q.slug=t.slug and abs(epoch(q.ts)-stamp-h*3600)<=120 and (bid is not null or ask is not null)
group by all) select h,count(*),avg(greatest(0,pr[1]-px,px-pr[2])),avg((greatest(0,pr[1]-px,px-pr[2])>.05)::int) from matches group by h order by h""").fetchall()
print(rows)
(root/'intraday-temperature-clock-check.json').write_text(json.dumps(dict(columns=['offset_hours','paired','average_distance_outside_book','fraction_outside_by_over_5_cents'],rows=rows),indent=1))
