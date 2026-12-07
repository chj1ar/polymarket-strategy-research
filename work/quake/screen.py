"""Count historical candidate triggers, using final catalog magnitudes for screening only."""
import json, math
from datetime import datetime,timedelta,timezone
from pathlib import Path
from zoneinfo import ZoneInfo
import re

folder=Path(__file__).resolve().parent
raw=json.loads((folder/'usgs.json').read_text())
records=[]
for f in raw['features']:
    p=f['properties']
    if p['type']=='earthquake' and p['mag']>=6.5:
        dt=datetime.fromtimestamp(p['time']/1000,timezone.utc)
        lon,lat,_=f['geometry']['coordinates']
        records.append((dt,p['mag'],math.radians(lat),math.radians(lon),f['id']))

def km(a,b):
    dlat=(a[2]-b[2])/2
    dlon=(a[3]-b[3])/2
    h=math.sin(dlat)**2+math.cos(a[2])*math.cos(b[2])*math.sin(dlon)**2
    return 12_742*math.asin(min(1,math.sqrt(h)))

def evaluate(start,end):
    current=start
    results=[]
    while current<end:
        stop=current+timedelta(days=7)
        values=[q for q in records if current<=q[0]<stop]
        trigger=next((q for q in values if q[1]>=7 and q[0]<=stop-timedelta(days=1)),None)
        if trigger:
            nearby=[x for x in values if x[0]>trigger[0] and km(x,trigger)<=300]
            results.append({'week':current.date().isoformat(),'origin_time_utc':trigger[0].isoformat(),
                            'magnitude':trigger[1], 'event_id':trigger[4],
                            'later_nearby_6p5_event_ids':[x[4] for x in nearby],
                            'later_nearby_6p5_distances_km':[round(km(x,trigger),1) for x in nearby]})
        current=stop
    return {'weeks':(end-start).days//7,'triggers':len(results),
            'with_later_nearby_6p5':sum(bool(x['later_nearby_6p5_event_ids']) for x in results),
            'details':results}

def utc(s):
    return datetime.fromisoformat(s).replace(tzinfo=timezone.utc)

long=evaluate(utc('2015-01-05'),utc('2026-09-28'))
series=json.loads((folder/'series.json').read_text())
visible={e['slug']:e for e in series['events']}
# Use the same recurring worldwide contract wording and completed UTC weeks.
prefix='how-many-6pt5-or-above-earthquakes-worldwide-'
def parse_window(desc):
    pattern=r'between (\w+ \d+, \d{4}), 12:00 AM (ET|UTC) and (\w+ \d+, \d{4}), 11:59 PM (ET|UTC)'
    start,tz,end,closing_tz=re.search(pattern,desc).groups()
    assert tz==closing_tz
    zone=ZoneInfo('America/New_York') if tz=='ET' else timezone.utc
    first=datetime.strptime(start,'%B %d, %Y').replace(tzinfo=zone)
    last=datetime.strptime(end,'%B %d, %Y').replace(tzinfo=zone)+timedelta(days=1)
    return first.astimezone(timezone.utc),last.astimezone(timezone.utc),tz

closed=[]
for slug,e in visible.items():
    if not slug.startswith(prefix) or not e.get('closed',False):
        continue
    prop=json.loads((folder/(slug+'.json')).read_text())
    start,end,tz=parse_window(prop['description'])
    sample=evaluate(start,end)
    mb=prop['markets']
    asserted=[m['groupItemTitle'] for m in mb if json.loads(m['outcomePrices'])==['1','0']]
    count=sum(start<=q[0]<end for q in records)
    assert asserted==[str(count) if count<=5 else 'more than 5'], (slug, asserted,count)
    closed.append({'slug':slug,'window_timezone':tz,'start_utc':start.isoformat(),'end_utc':end.isoformat(),
                   'settled_count':count,'triggers':sample['details']})
closed.sort(key=lambda x:x['start_utc'])
weeks={'closed_contracts':len(closed),'contract_details':closed,
       'triggers':sum(len(x['triggers']) for x in closed)}
weeks['with_later_nearby_6p5']=sum(bool(t['later_nearby_6p5_event_ids']) for x in closed for t in x['triggers'])
out={'specification':'First USGS earthquake of M7.0+ each UTC Monday-to-Sunday week, at least 24h before Monday UTC. Describe M6.5+ events within 300km after the trigger until end of week. Current preferred magnitudes are used retrospectively.',
     'catalog':'https://earthquake.usgs.gov/fdsnws/event/1/query?format=geojson&starttime=2015-01-01&endtime=2026-11-30&minmagnitude=6.0&orderby=time-asc',
     'older_period':long,'recent_period':weeks}
result=folder.parents[1]/'outputs/polymarket-earthquake-candidate.json'
result.write_text(json.dumps(out,indent=2)+'\n')
print({k:v for k,v in long.items() if k!='details'})
print({k:v for k,v in weeks.items() if k!='contract_details'})
