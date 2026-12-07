"""Retrieve one combined routine-report archive per summer, split to the collector cache."""
from obs_fetch import *
from urllib.error import HTTPError
from test_crossing import STATIONS
for y in YEARS:
    sites=[s for s in STATIONS if not (RAW/f'{s}-{y}-metar.gz').exists()]
    if not sites:continue
    m,d=(12,1) if y==2026 else (10,2)
    query={'station':[s[1:] for s in sites],'data':['tmpf','dwpf','drct','sknt','skyc1','skyc2','skyc3','skyc4','metar'],'year1':y,'month1':4,'day1':30,'year2':y,'month2':m,'day2':d,'tz':'Etc/UTC','format':'onlycomma','latlon':'no','elev':'no','missing':'M','trace':'T','direct':'no','report_type':3}
    for i in range(5):
        try:
            with urlopen(ASOS+'?'+urlencode(query,doseq=True),timeout=95) as f:lines=f.read().splitlines(keepends=True)
            assert lines[0].startswith(b'station,valid'),str(lines[:1])[:80]
            for s in sites:
                sub=[v for v in lines[1:] if v.startswith((s[1:]+',').encode())]
                assert len(sub)>1000,(s,len(sub))
                (RAW/f'{s}-{y}-metar.gz').write_bytes(gzip.compress(b''.join([lines[0],*sub])))
            print(y,sites,flush=True);break
        except HTTPError as e:
            print(e,e.headers.get('Retry-After'),flush=True)
            time.sleep(max(12,int(e.headers.get('Retry-After','15'))))
    time.sleep(5)
