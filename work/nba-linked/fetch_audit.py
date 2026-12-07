from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess,json,urllib.request
root=Path(__file__).resolve().parent
def download(job):
 h,s=job
 url=f'https://dl.pendulumflow.com/v3.1/2026-11-29/{h}/2026-11-29T{h}.{s}.parquet'
 file=root/f'{h}-{s}.parquet'
 code=subprocess.call(['curl','-fsSL','--retry','1','--max-time','300',url,'-o',str(file)])
 print(h,s,code,flush=True)
if __name__=='__main__':
 with ThreadPoolExecutor(6) as p:list(p.map(download,[(h,s) for h in ['03','01','00'] for s in ['sports.nba.provenance','opening_state']]))
