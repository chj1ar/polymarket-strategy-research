import concurrent.futures, html, json, re, urllib.request
from pathlib import Path
from extract import SLUGS, ROOT

def get(day):
    url = f'https://www.bls.gov/news.release/archives/cpi_{day[5:7]}{day[8:]}{day[:4]}.htm'
    try:
        with urllib.request.urlopen(url,timeout=12) as r:
            source=html.unescape(re.sub(r'<[^>]+>',' ',r.read().decode(errors='replace')))
        text=' '.join(source.split())
        hit=re.search(r'Consumer Price Index for All Urban Consumers \(CPI-U\) (increased|decreased|was unchanged)(?:\s+(\d+\.\d) percent)?.{0,50}seasonally adjusted',text,re.I)
        if hit is None:
            return day, {'url':url,'headline':None}
        sign= -1 if hit[1].lower()=='decreased' else 1
        return day, {'url':url,'headline':sign*float(hit[2] or 0)}
    except OSError as exc:
        return day, {'url':url,'headline':None,'error':str(exc)}

with concurrent.futures.ThreadPoolExecutor(6) as pool:
    result=dict(pool.map(get,SLUGS))
(ROOT/'official.json').write_text(json.dumps(result,indent=2))
print(json.dumps(result,indent=2))
