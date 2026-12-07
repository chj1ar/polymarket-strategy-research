import concurrent.futures, subprocess
from pathlib import Path
from probe import JOBS, archive_url
lengths = [329135830,693718876,432779069,553140124,261477080,431870100]
jobs = []
for (hour,ver),size in zip(JOBS,lengths):
    for first,last in [(0,size//4-1),(size//4,size//2-1),(size//2,3*size//4-1),(3*size//4,size-1)]:
        jobs.append((hour,ver,first,last,size))

def part(job):
    hour,ver,first,last,size = job
    path = Path('work/cpi') / f'{hour}-{first}.piece'
    if (path.parent / f'{hour}.parquet').exists():
        return
    ret = subprocess.run(['curl','-fsSL','--retry','2','--retry-delay','12','--max-time','240','-r',
                          f'{first}-{last}',archive_url(hour,ver),'-o',str(path)])
    print(hour, first, ret.returncode, path.stat().st_size if path.exists() else 0, flush=True)
    if ret.returncode or path.stat().st_size != last-first+1:
        return
    parts = [(path.parent / f'{hour}-{k}.piece', v-k) for k,v in zip(
        (0,size//4,size//2,3*size//4),(size//4,size//2,3*size//4,size))]
    if all(p.exists() and p.stat().st_size == expected for p,expected in parts):
        with lock:
            target=path.parent / f'{hour}.parquet'
            tmp=target.with_suffix('.joining')
            if not target.exists():
                with tmp.open('wb') as out:
                    for p,_ in parts:
                        with p.open('rb') as stream:
                            import shutil
                            shutil.copyfileobj(stream,out)
                tmp.rename(target)
                print(hour,'combined',flush=True)
                for p,_ in parts:
                    p.unlink()

import threading
lock=threading.Lock()
# Start smaller and newer coverage first.
jobs.sort(key=lambda x: (x[4],x[2]))
with concurrent.futures.ThreadPoolExecutor(16) as pool:
    list(pool.map(part,jobs))
