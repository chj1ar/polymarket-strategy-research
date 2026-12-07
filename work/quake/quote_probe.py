import json
from datetime import datetime,timezone
from pathlib import Path
import duckdb

root=Path(__file__).resolve().parent
results=root.parents[1]/'outputs/polymarket-earthquake-candidate.json'
report=json.loads(results.read_text())
samples=[]
for key,event_id in [('panama','us6000u18k'),('tibet','us6000u43g')]:
    event=json.loads((root/(key+'.json')).read_text())
    props=json.loads((root/(event_id+'.json')).read_text())['properties']
    first=min((v for v in props['products']['origin'] if v['source']=='us' and float(v['properties']['magnitude'])>=7),key=lambda v:v['updateTime'])
    cutoff=first['updateTime']+20*60*1000
    ids=[bytes.fromhex(m['conditionId'][2:]) for m in event['markets']]
    tokens={m['conditionId'][2:].upper():[int(x) for x in json.loads(m['clobTokenIds'])] for m in event['markets']}
    path=root/(key+'-weather.parquet')
    labels={m['conditionId'][2:].upper():m['groupItemTitle'] for m in event['markets']}
    clause=','.join('?' for _ in ids)
    with duckdb.connect() as conn:
        quotes=conn.execute(f"""select hex(market), hex(asset_id), event_type, epoch_ms(timestamp)+recv_lag_ms,
                         best_bid::double, best_ask::double, mirror_dropped
                        from read_parquet(?)
                        where market in ({clause}) and event_type in ('best_bid_ask','price_change')
                          and epoch_ms(timestamp)+recv_lag_ms <= ?
                          and best_bid is not null and best_ask is not null
                        order by 4, row_ordinal""",[str(path),*ids,cutoff]).fetchall()
    bins={}
    for market,token,_,stamp,bid,ask,mirror in quotes:
        idx=tokens[market].index(int(token,16))
        if idx==0 or mirror:
            bins[labels[market]]={'yes_bid':bid if idx==0 else round(1-ask,4),
                                   'yes_ask':ask if idx==0 else round(1-bid,4),
                                   'quote_timestamp_utc':datetime.fromtimestamp(stamp/1000,timezone.utc).isoformat()}
    sample={'event_id':event_id,'market_slug':event['slug'],'first_us_origin_product':datetime.fromtimestamp(first['updateTime']/1000,timezone.utc).isoformat(),
            'first_us_origin_product_magnitude':float(first['properties']['magnitude']),
            'probe_timestamp_utc':datetime.fromtimestamp(cutoff/1000,timezone.utc).isoformat(),
            'quoted_buckets':bins,'updates_with_bid_ask_by_probe':len(quotes)}
    samples.append(sample)
    print(event_id,sample['probe_timestamp_utc'],len(bins),len(quotes))
report['quote_probe']={'method':'Latest archived best bid and ask 20 minutes after first retained US origin product showing M7+. Archived quotes were checked for existence only. Displayed depth, expected value and fills were not evaluated. USGS product creation is a timestamp proxy for feed availability.',
                       'samples':samples}
results.write_text(json.dumps(report,indent=2)+'\n')
