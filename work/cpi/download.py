import concurrent.futures, subprocess
from pathlib import Path
from probe import JOBS, archive_url
def get(job):
    hour, ver = job
    path = Path('work/cpi') / f'{hour}.parquet'
    if path.exists():
        return
    temp = path.with_suffix('.partial')
    code = subprocess.call(['curl','-fsSL','--max-time','150',archive_url(hour,ver),'-o',str(temp)])
    if not code:
        temp.rename(path)
    print(hour, code, flush=True)
with concurrent.futures.ThreadPoolExecutor(4) as p:
    list(p.map(get, reversed(JOBS)))
