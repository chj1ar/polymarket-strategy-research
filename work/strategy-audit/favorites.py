"""Repeat all archived US favorite selections using a verified local 14:00 cutoff."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
import json
import favorite
import favorite_bid
import favorite_holdout

out={}
for key,module in [('midpoint',favorite),('bid_discovery',favorite_bid),('bid_earlier',favorite_holdout)]:
    selected=module.select()
    with ThreadPoolExecutor(6) as pool:
        rows=list(pool.map(module.get_outcome,selected['screened']))
    for r in rows:
        local=datetime.fromtimestamp(r['cutoff'],ZoneInfo(module.ZONES[r['station']]))
        assert local.hour==14 and local.minute==0 and str(local.date())==r['day']
        assert r['cutoff']-240<=r['before'][0]<=r['cutoff']
        if r['after']:assert r['cutoff']+30<=r['after'][0]<=r['cutoff']+270
        for side in ['yes','no']:r[side]=module.trade(r,side)
    out[key]=dict(coverage=selected['coverage'],summary={s:module.summarize(rows,s) for s in ['yes','no']},rows=rows)
    print(key,selected['coverage'],out[key]['summary'],flush=True)
Path('outputs/audit-weather-favorites.json').write_text(json.dumps(out,indent=2))
