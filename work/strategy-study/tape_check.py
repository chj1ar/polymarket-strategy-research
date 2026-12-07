from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timedelta,time
from decimal import Decimal
from urllib.request import Request,urlopen
from zoneinfo import ZoneInfo
from pathlib import Path
import csv
import io

from data import stamp,read_json,write_json

ROOT=Path('work/strategy-study')
ET=ZoneInfo('America/New_York')
BASE='https://www.polymarketexchange.com/files/time-and-sales/'
manifest={f['filename']:f['size'] for f in read_json(ROOT/'tape-manifest.json')['files']}

def fetch_bytes(filename,start,stop):
    req=Request(BASE+filename,headers={'Range':f'bytes={start}-{stop-1}','User-Agent':'market-research/1'})
    with urlopen(req,timeout=18) as response:
        if response.status!=206 or not response.headers['Content-Range'].startswith(f'bytes {start}-'):
            raise ValueError('Unexpected range response')
        return response.read()

def rows(data,start):
    cursor=start
    segments=data.splitlines(keepends=True)
    for index,line in enumerate(segments):
        offset=cursor
        cursor+=len(line)
        if (index==0 and start!=0) or not line.endswith(b'\n') or not line.startswith(b'20'):
            continue
        parts=next(csv.reader([line.decode()]))
        if len(parts)==4:
            yield offset,stamp(parts[0]),parts[1],parts[2],parts[3]

def bracket(filename,target):
    low,high=0,manifest[filename]
    while high-low>24000:
        center=(low+high)//2
        sample=fetch_bytes(filename,center,min(manifest[filename],center+1024))
        offset,at,*_=next(rows(sample,center))
        if at<target:
            low=offset
        else:
            high=offset
    return low,high

def audit(candidate):
    start=candidate['after'][0]
    end=start+120
    local=datetime.fromtimestamp(start,ET)
    date=local.date() + timedelta(days=local.time()>=time(17))
    filename=f'{date:%Y%m%d}-time-and-sales.csv'
    try:
        lo,_=bracket(filename,start)
        _,hi=bracket(filename,end)
        lo=max(0,lo-512)
        hi=min(manifest[filename],hi+512)
        section=fetch_bytes(filename,lo,hi)
        records=[(at,slug,price,quantity) for _,at,slug,price,quantity in rows(section,lo)]
        if not records or records[0][0]>start or records[-1][0]<end:
            raise ValueError('Tape does not bracket the entire interval')
        market=[(at,price,quantity) for at,slug,price,quantity in records if slug==candidate['slug'] and start<=at<=end]
        matched=sum((Decimal(q) for _,price,q in market if Decimal(price)<=Decimal(str(candidate['yes']['entry']))),Decimal(0))
        return dict(slug=candidate['slug'],start=start,tape=filename,rows=len(market),quantity_at_price_or_better=float(matched))
    except (OSError,ValueError,StopIteration,KeyError) as error:
        return dict(slug=candidate['slug'],start=start,tape=filename,error=str(error))

if __name__=='__main__':
    base=read_json(ROOT/'favorite-bid-result.json')['rows']+read_json(ROOT/'favorite-holdout-result.json')['rows']
    with ThreadPoolExecutor(5) as pool:
        result=list(pool.map(audit,(r for r in base if r['yes']['status']=='paper fill')))
    write_json(ROOT/'tape-quantity-check.json',result)
    print('Scored',len(result),'readable',sum('error' not in r for r in result),
          'some size',sum(r.get('quantity_at_price_or_better',0)>0 for r in result),
          '10 or more',sum(r.get('quantity_at_price_or_better',0)>=10 for r in result),flush=True)
