"""Read only Parquet row groups whose ID ranges can contain CPI contracts."""
import concurrent.futures
import json
import struct
import time
import urllib.request
import urllib.error
from extract import ROOT, SLUGS, read
from probe import JOBS, archive_url, connect

def chunk(url, lo, hi):
    for delay in (0, 12, 20):
        if delay:
            time.sleep(delay)
        req = urllib.request.Request(url, headers={'Range':f'bytes={lo}-{hi}'})
        try:
            with urllib.request.urlopen(req, timeout=45) as response:
                assert response.status == 206 and response.headers['content-range'].startswith(f'bytes {lo}-{hi}/')
                data = response.read()
                assert len(data)==hi-lo+1
                return data
        except (OSError, urllib.error.URLError) as exc:
            last = exc
    raise last

def setup(job):
    hour, version = job
    url = archive_url(hour,version)
    slugs = json.loads((ROOT/(SLUGS[hour[:10]]+'.json')).read_text())
    ids = [m['conditionId'].lower() for m in slugs['markets']]
    with urllib.request.urlopen(urllib.request.Request(url,method='HEAD'),timeout=15) as response:
        size=int(response.headers['content-length'])
    final=chunk(url,size-8,size-1)
    assert final[4:]==b'PAR1'
    footer=size-8-struct.unpack('<I',final[:4])[0]
    path=ROOT/(hour+'.sparse')
    with path.open('wb') as stream:
        stream.write(b'PAR1')
        stream.seek(footer)
        stream.write(chunk(url,footer,size-1))
    key='market_id' if version=='pmxt/v1' else 'market'
    with connect() as c:
        rows=c.execute("""WITH stats AS (
              SELECT row_group_id, path_in_schema, lower(stats_min_value) lo, lower(stats_max_value) hi,
                    least(dictionary_page_offset,data_page_offset) start_at,total_compressed_size size
              FROM parquet_metadata(?) )
              SELECT row_group_id,min(start_at),max(start_at+size),
                     max(lo) filter(path_in_schema=?),max(hi) filter(path_in_schema=?)
              FROM stats GROUP BY 1 ORDER BY 1""",[str(path),key,key]).fetchall()
    allow=[]
    for group,start,stop,lo,hi in rows:
        if lo is None or hi is None or any(lo<=i<=hi for i in ids):
            if allow and allow[-1][1]+4096>=start:
                allow[-1]=(allow[-1][0],stop)
            else:
                allow.append((start,stop))
    print(hour,len(rows),len(allow),round(sum(hi-lo for lo,hi in allow)/1e6,1),lo,hi,flush=True)
    return job,path,url,allow

def download(prepared):
    job,path,url,allow=prepared
    hour,ver=job
    if sum(hi-lo for lo,hi in allow)>200_000_000:
        print(hour,'large spread, waiting for full download',flush=True)
        return
    def get(pair):
        lo,hi=pair
        return lo,chunk(url,lo,hi-1)
    with path.open('r+b') as out, concurrent.futures.ThreadPoolExecutor(3) as pool:
        for lo,block in pool.map(get,allow):
            out.seek(lo)
            out.write(block)
    read(job,source_override=str(path))
    if (ROOT/(hour[:10]+'.tape.json')).exists():
        path.unlink()

if __name__=='__main__':
    def process(job):
        try:
            download(setup(job))
        except Exception as exc:
            print(job, str(exc)[:480],flush=True)
    with concurrent.futures.ThreadPoolExecutor(3) as pool:
        list(pool.map(process,JOBS[:6]))
