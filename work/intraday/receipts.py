"""Compare the last IEM routine report used by each fast forecast to NOAA's archived receipt."""
from concurrent.futures import ThreadPoolExecutor
from collections import defaultdict
from datetime import datetime,timezone,timedelta
from pathlib import Path
import csv,gzip,io,json,subprocess
from scipy.io import netcdf_file
from obs_fetch import ROOT
OUT=ROOT.parents[1]/'outputs'
def canonical(s):
    return ' '.join(s.replace('METAR ','').rstrip('= ').split())
def read(item):
    h,group=item
    url='https://madis-data.ncep.noaa.gov/madisPublic1/data/archive/'+h.strftime('%Y/%m/%d/point/metar/netcdf/%Y%m%d_%H00.gz')
    cache=ROOT/'madis';cache.mkdir(exist_ok=True)
    path=cache/h.strftime('%Y%m%d_%H.json')
    if not path.exists():
        raw=subprocess.run(['curl','--retry','2','-fsSL','--max-time','40',url],capture_output=True)
        if raw.returncode:return [dict(r,reason='missing NOAA file') for r in group]
        f=netcdf_file(io.BytesIO(gzip.decompress(raw.stdout)),mmap=False)
        records=[]
        for i,st in enumerate(f.variables['stationName'][:]):
            s=st.tobytes().strip(b'\0 ').decode()
            if s not in {'KMIA','KNYC','KMDW','KSFO','KLAX'}:continue
            at=float(f.variables['timeObs'][i]);rt=float(f.variables['timeReceived'][i])
            if max(at,rt)>1e12:continue
            met=f.variables['rawMETAR'][i].tobytes().strip(b'\0 ').decode(errors='replace')
            records.append([s,at,rt,met])
        f.close();path.write_text(json.dumps(records))
    records=json.loads(path.read_text());out=[]
    for r in group:
        exact=[rt for s,at,rt,met in records if s==r['station'] and at==r['observation'] and canonical(met)==canonical(r['raw'])]
        status='unmatched'
        if exact:status='received' if min(exact)<=r['decision'] else 'late'
        out.append(dict(r,reason=status,received=min(exact) if exact else None))
    return out
def main():
    fast=json.loads((OUT/'intraday-temperature-fast-observations.json').read_text())['rows']
    markets={(r['station'],r['day']):r['cutoff'] for r in json.loads((ROOT/'us_quotes.json').read_text())['days']}
    obs={}
    for s in {r['station'] for r in fast}:
        with gzip.open(ROOT/'obs_raw'/f'{s}-2026-metar.gz','rt') as fh:
            for r in csv.DictReader(fh):
                at=datetime.strptime(r['valid'],'%Y-%m-%d %H:%M').replace(tzinfo=timezone.utc).timestamp()
                obs[s,at]=r['metar']
    grouped=defaultdict(list)
    for r in fast:
        s,day=r['station'],r['date'];ts=markets[s,day];at=ts-r['age_minutes']*60
        hour=datetime.fromtimestamp(at,timezone.utc)+timedelta(minutes=15);hour=hour.replace(minute=0,second=0)
        grouped[hour].append(dict(station=s,date=day,decision=ts,observation=at,raw=obs[s,at]))
    with ThreadPoolExecutor(7) as pool: allrows=[r for part in pool.map(read,grouped.items()) for r in part]
    (OUT/'intraday-temperature-receipts.json').write_text(json.dumps(allrows,indent=1))
    from collections import Counter
    print(Counter(x['reason'] for x in allrows))
if __name__=='__main__':main()
