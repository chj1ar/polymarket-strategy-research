import concurrent.futures
from extract import ROOT, SLUGS, read
from probe import JOBS, archive_url, connect
from sparse import chunk
from datetime import datetime
import json

def process(job):
    hour, version=job
    path=ROOT/(hour+'.sparse')
    market=json.loads((ROOT/(SLUGS[hour[:10]]+'.json')).read_text())
    ids=[b['conditionId'] for b in market['markets']]
    url=archive_url(hour,version)
    end=hour+':20:30+00:00'
    cutoff=datetime.fromisoformat(end)
    with connect() as c:
        c.execute('SET disable_parquet_prefetching=true')
        stats=c.execute("""SELECT row_group_id,row_group_num_rows,path_in_schema,
               least(dictionary_page_offset,data_page_offset),
               total_compressed_size,stats_min_value,stats_max_value
               FROM parquet_metadata(?) ORDER BY row_group_id, column_id""",[str(path)]).fetchall()
        groups={}
        starts=[]
        position=0
        for g,count,col,offset,size,lo,hi in stats:
            if g not in groups:
                groups[g]={}
                starts.append(position)
                position+=count
            groups[g][col]=offset,size,lo,hi
        def load(cols):
            ranges=[(groups[g][col][0],groups[g][col][1]) for g,col in cols]
            def get(pair):
                off,n=pair
                return off,chunk(url,off,off+n-1)
            with path.open('r+b') as stream, concurrent.futures.ThreadPoolExecutor(3) as pool:
                for off,data in pool.map(get,ranges):
                    stream.seek(off)
                    stream.write(data)
        eligible=set()
        for g,group in groups.items():
            _,_,min_date,_=group['timestamp_received']
            _,_,lo,hi=group['market_id']
            if min_date[:19] <= end[:19].replace("T"," ") and any(lo<=i<=hi for i in ids):
                eligible.add(g)
        print(hour,'first-stage groups',len(eligible),flush=True)
        load([(g,col) for g in eligible for col in ('market_id','timestamp_received')])
        import bisect
        slots=','.join('?' for _ in ids)
        selected=c.execute(f"""SELECT file_row_number FROM read_parquet(?,file_row_number=true)
                     WHERE market_id IN ({slots}) AND timestamp_received<=?::timestamptz""",
                     [str(path),*ids,end]).fetchall()
        actual={bisect.bisect_right(starts,i)-1 for (i,) in selected}
        print(hour,'matching groups',len(actual),len(selected),flush=True)
        # Restrict file row numbers explicitly to the groups whose payload was retrieved.
        load([(g,col) for g in actual for col in ('data','update_type')])
        result=[]
        for g in sorted(actual):
            start=starts[g]
            stop=starts[g+1] if g+1<len(starts) else position
            result.extend(c.execute(f"""SELECT epoch_ms(timestamp_received),update_type,data
                    FROM read_parquet(?,file_row_number=true)
                    WHERE file_row_number>=? AND file_row_number<?
                    AND market_id IN ({slots}) AND timestamp_received<=?::timestamptz""",
                    [str(path),start,stop,*ids,end]).fetchall())
    result.sort(key=lambda r:r[0])
    (ROOT/(hour[:10]+'.tape.json')).write_text(json.dumps(result))
    print(hour,len(result),str(result[:1])[:750],flush=True)
if __name__=='__main__':
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        list(pool.map(process,JOBS[:2]))
