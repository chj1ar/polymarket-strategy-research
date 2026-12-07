"""Extract exact candidate row groups from downloaded sparse files."""
from datetime import datetime
import json
from pathlib import Path
import pyarrow.parquet as pq
import pyarrow.compute as pc
import pyarrow as pa
from extract import ROOT, SLUGS
from probe import JOBS

def stats_key(column):
    stats=column.statistics
    if stats and stats.has_min_max:
        decode=lambda x: x.decode() if isinstance(x,bytes) else x
        return decode(stats.min),decode(stats.max)
    return None,None

def extract_selected(job):
    hour,ver=job
    day=hour[:10]
    cutoff=datetime.fromisoformat(hour+':20:30+00:00')
    filename=ROOT/(hour+'.sparse')
    reader=pq.ParquetFile(filename)
    names=reader.schema.names
    event=json.loads((ROOT/(SLUGS[day]+'.json')).read_text())
    ids=[m['conditionId'] for m in event['markets']]
    market_col='market_id' if ver=='pmxt/v1' else 'market'
    ts='timestamp_received'
    predicate_columns=[market_col,ts]
    projection=['update_type','data'] if ver=='pmxt/v1' else [
       'asset_id','event_type','bids','asks','side','price','size','fee_rate_bps','best_bid','best_ask']
    result=[]
    for i in range(reader.num_row_groups):
        group=reader.metadata.row_group(i)
        lo,hi=stats_key(group.column(names.index(market_col)))
        earliest,_=stats_key(group.column(names.index(ts)))
        if earliest and earliest>cutoff or lo and hi and not any(lo<=j<=hi for j in ids):
            continue
        table=reader.read_row_group(i,columns=predicate_columns,use_threads=False)
        id_type=table[market_col].type
        need=pa.array([x.encode() for x in ids] if pa.types.is_binary(id_type) else ids,type=id_type)
        mask=pc.and_(pc.is_in(table[market_col],value_set=need),pc.less_equal(table[ts],pa.scalar(cutoff,type=table[ts].type)))
        selected=table.filter(mask)
        if len(selected)==0:
            continue
        payload=reader.read_row_group(i,columns=projection,use_threads=False).filter(mask)
        for stamp, values in zip(selected[ts].to_pylist(), zip(*(payload[c].to_pylist() for c in projection))):
            result.append([int(stamp.timestamp()*1000),*values])
    result.sort(key=lambda x:x[0])
    (ROOT/(day+'.tape.json')).write_text(json.dumps(result,default=float))
    print(day,len(result),str(result[:1])[:550],flush=True)

if __name__=='__main__':
    import sys
    for job in JOBS:
        if job[0][:10] in sys.argv[1:]:
            extract_selected(job)
