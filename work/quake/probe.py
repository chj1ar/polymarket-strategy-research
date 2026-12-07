import urllib.request as u,json,concurrent.futures as c
from pathlib import Path
r=Path('work/quake')
urls={}
for k, slug, hour in [('panama','october-5-october-11','2026-10-09T18'),('tibet','october-19-october-25','2026-10-22T15')]:
 urls[k]='https://gamma-api.polymarket.com/events/slug/how-many-6pt5-or-above-earthquakes-worldwide-'+slug
 for cat in ['science','weather']:
  urls[f'{k}-{cat}']=f'https://dl.pendulumflow.com/v3.1/{hour[:10]}/{hour[-2:]}/{hour}.{cat}.parquet'
for e in ['us6000u18k','us6000u19w','us6000u43g']:
 urls[e]=f'https://earthquake.usgs.gov/fdsnws/event/1/query?format=geojson&eventid={e}&includesuperseded=true'
def get(job):
 key,url=job
 try:
  with u.urlopen(url,timeout=20) as a: dat=a.read()
  is_parquet=key.endswith(('science','weather'))
  (r/(key+('.parquet' if is_parquet else '.json'))).write_bytes(dat)
  print(key,len(dat),flush=True)
 except OSError as e: print(key,e,flush=True)
with c.ThreadPoolExecutor(8) as p: list(p.map(get,urls.items()))
