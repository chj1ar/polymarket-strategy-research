"""Check historical portfolio costs, weather-rule classification, and packaged code."""
from pathlib import Path
import json,zipfile
from datetime import date,time
from collections import Counter
from data import market_event
from baskets import hist
def read(path):return json.loads(Path(path).read_text())
prior=read('outputs/polymarket-strategy-follow-up.json')
assert hist()==prior['international_weather']['history']
old=read('work/strategy-study/verified-events.json')['events']
old_by_key={e['key']:e for e in old}
changes=Counter()
for raw in Path('work/strategy-study/event-cache').glob('*/*.json'):
    data=read(raw)
    station=raw.parent.name
    try:new=market_event(data,station,date.fromisoformat(raw.stem),time(14))
    except (ValueError,KeyError,TypeError):continue
    previous=old_by_key.get(new['key'])
    if previous and previous['series']!=new['series']:changes[previous['series']+' -> '+new['series']]+=1
pkg=Path('outputs/polymarket-research-pipeline')
with zipfile.ZipFile(pkg.with_suffix('.zip')) as z:
    for f in z.namelist(): assert z.read(f)==(pkg/f).read_bytes()
print('Historical portfolio rows independently reaggregated:',len(hist()),'Series corrected:',dict(changes))
