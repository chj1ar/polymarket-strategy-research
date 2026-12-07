"""Build 14:00 local routine-observation features with independent NWS daily CLI targets."""
import csv
import gzip
import io
import json
import math
import re
import time
from concurrent.futures import ThreadPoolExecutor
from collections import Counter, defaultdict
from datetime import date, datetime, time as dt_time, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
RAW = ROOT / 'obs_raw'
UTC = timezone.utc
ZONES = {'KNYC':'America/New_York','KLGA':'America/New_York','KMIA':'America/New_York',
         'KMDW':'America/Chicago','KORD':'America/Chicago','KLAX':'America/Los_Angeles',
         'KSFO':'America/Los_Angeles','KSEA':'America/Los_Angeles','KATL':'America/New_York'}
YEARS = range(2021, 2027)
ASOS = 'https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py'
CLI = 'https://mesonet.agron.iastate.edu/json/cli.py'
CLOUD = {'CLR':0,'SKC':0,'NSC':0,'FEW':.1875,'SCT':.4375,'BKN':.75,'OVC':1,'VV':1}
SIX_HOUR = re.compile(r'(?:^| )1([01])(\d{3})(?= |$)')

def fetch(job):
    kind,site,year=job
    path=RAW / f'{site}-{year}-{kind}.gz'
    if path.exists():return
    if kind=='cli':
        url=CLI+'?'+urlencode({'station':site,'year':year})
    else:
        # May–September target dates, padded for UTC offsets. Include Oct/Nov in 2026.
        final_month,final_day=(12,1) if year==2026 else (10,2)
        query={'station':site[1:],'data':['tmpf','dwpf','drct','sknt','skyc1','skyc2','skyc3','skyc4','metar'],
               'year1':year,'month1':4,'day1':30,'year2':year,'month2':final_month,'day2':final_day,
               'tz':'Etc/UTC','format':'onlycomma','latlon':'no','elev':'no','missing':'M','trace':'T','direct':'no','report_type':3}
        url=ASOS+'?'+urlencode(query,doseq=True)
    for attempt in range(3):
        try:
            with urlopen(url,timeout=75) as f:payload=f.read()
            if kind=='cli':
                assert json.loads(payload)['results'],(site,year,'no CLI reports')
            else:
                assert payload.startswith(b'station,valid,') and payload.count(b'\n')>100,(url,payload[:80])
            tmp=path.with_suffix('.tmp')
            tmp.write_bytes(gzip.compress(payload))
            tmp.replace(path)
            return
        except Exception:
            if attempt==2:raise
            time.sleep(1+2*attempt)

def number(x):
    return None if x in ('M','',None) else float(x)

def rounded_f(x):
    return int(math.floor(x+.5))

def parse_one(site,year,lag_minutes=10,hour=14):
    zone=ZoneInfo(ZONES[site])
    # US CLI day is local standard time, including dates during daylight saving.
    std=timezone(datetime(year,1,15,tzinfo=zone).utcoffset())
    cli=json.loads(gzip.decompress((RAW/f'{site}-{year}-cli.gz').read_bytes()))
    cli_by={r['valid']:r for r in cli['results']}
    rows=csv.DictReader(io.StringIO(gzip.decompress((RAW/f'{site}-{year}-metar.gz').read_bytes()).decode()))
    obs=defaultdict(dict)
    for row in rows:
        valid=datetime.strptime(row['valid'],'%Y-%m-%d %H:%M').replace(tzinfo=UTC)
        if row['station']!=site[1:] or number(row['tmpf']) is None:continue
        raw=row['metar']
        if ' COR ' in ' '+raw+' ' or ' SPECI ' in ' '+raw+' ':continue
        key=str(valid.astimezone(std).date())
        if valid in obs[key]:
            # Exclude any timestamp with competing recorded versions.
            obs[key][valid]=None
            continue
        obs[key][valid]=row
    records=[]
    for label,raw in sorted(obs.items()):
        if not (f'{year}-05-01'<=label<=(f'{year}-11-29' if year==2026 else f'{year}-09-30')):continue
        target=date.fromisoformat(label)
        boundary=datetime.combine(target,dt_time(0),std).astimezone(UTC)
        decision=datetime.combine(target,dt_time(hour),zone).astimezone(UTC)
        available=[(t,r) for t,r in sorted(raw.items()) if r and t<=decision-timedelta(minutes=lag_minutes)]
        # Require substantial daily coverage, including at least one recent report and no multi-hour outage.
        if len(available)<9 or (decision-available[-1][0])>timedelta(minutes=100):continue
        if available[0][0]-boundary>timedelta(minutes=100):continue
        if any(b[0]-a[0]>timedelta(minutes=130) for a,b in zip(available,available[1:])):continue
        t,r=available[-1];last=number(r['tmpf']);max_hourly=max(number(v['tmpf']) for _,v in available)
        prior_t,prior=min(available,key=lambda item:abs((item[0]-t)+timedelta(hours=2)))
        change=last-number(prior['tmpf']) if abs((prior_t-t)+timedelta(hours=2))<=timedelta(minutes=40) else None
        high6=[]
        for t1,x in available:
            # Guard half-hour slack for six-hour synoptic extrema near the standard-day boundary.
            if t1-timedelta(hours=6,minutes=30)<boundary:continue
            remarks=x['metar'].partition(' RMK ')[2]
            hit=SIX_HOUR.search(remarks)
            if hit:
                c=int(hit[2])/10*(-1 if hit[1]=='1' else 1);high6.append(32+1.8*c)
        cover=[CLOUD[v] for k,v in r.items() if k.startswith('skyc') and v in CLOUD]
        direction=number(r['drct']);speed=number(r['sknt'])
        u=v=None
        if speed==0:u=v=0.
        elif direction is not None and speed is not None:u=-speed*math.sin(math.radians(direction));v=-speed*math.cos(math.radians(direction))
        cli=cli_by.get(label,{})
        high=number(cli.get('high'))
        all_reports=[(ts,x) for ts,x in sorted(raw.items()) if x]
        records.append(dict(station=site,date=label,decision_utc=decision.isoformat(),last_obs_utc=t.isoformat(),
            obs_count=len(available),max_age_minutes=(decision-t).total_seconds()/60,
            max_f=rounded_f(max_hourly),max_reported_f=rounded_f(max([max_hourly,*high6])),
            latest_f=last,change_2h_f=change,wind_u_kt=u,wind_v_kt=v,cloud_fraction=max(cover) if cover else None,
            dewpoint_f=number(r['dwpf']),six_hour_max_f=round(max(high6),2) if high6 else None,
            cli_high_f=int(high) if high is not None else None,cli_product_id=cli.get('product'),
            full_day_hourly_max_f=rounded_f(max(number(x['tmpf']) for _,x in all_reports))))
    return records

def main():
    RAW.mkdir(parents=True,exist_ok=True)
    with ThreadPoolExecutor(5) as pool:
        list(pool.map(fetch,[(kind,site,year) for year in reversed(YEARS) for site in ZONES for kind in ['cli','metar']]))
    rows=[day for site in ZONES for year in YEARS for day in parse_one(site,year)]
    path=ROOT/'obs_days.json';path.write_text(json.dumps(rows,separators=(',',':')))
    print({s:sum(r['station']==s and r['cli_high_f'] is not None for r in rows) for s in ZONES},flush=True)
if __name__=='__main__':main()
