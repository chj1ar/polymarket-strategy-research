from concurrent.futures import ThreadPoolExecutor
from datetime import date, time
from pathlib import Path

from data import STATIONS, days, get_event, market_event, read_json, write_json

folder=Path('work/strategy-study/event-cache')
def collect(item):
    station,target = item
    path=folder/station/(str(target)+'.json')
    try:
        if path.exists():
            raw=read_json(path)
        else:
            raw=get_event(station,target)
            if raw:
                write_json(path,raw)
        if not raw:
            return (station,str(target),"unlisted"), None
        event=market_event(raw,station,target,time(14))
        if event["winner"] is None or not event["resolved_at"]>event["decision_at"]:
            return (station,str(target),"unverified or early settlement"),None
        slug_by_id={market["conditionId"]:market["slug"] for market in raw["markets"]}
        for b in event["bins"]:
            b["slug"]=slug_by_id[b["id"]]
        return None,event
    except (OSError,ValueError,KeyError) as error:
        return (station,str(target),str(error)),None

pairs = [(station,d) for d in days(date(2026,7,22),date(2026,9,12)) for station in STATIONS]
with ThreadPoolExecutor(6) as pool:
    rows=list(pool.map(collect,pairs))
result=dict(events=[e for _,e in rows if e], unavailable=[missing for missing,_ in rows if missing])
write_json('work/strategy-study/verified-events.json',result)
print(len(result["events"]),len(result["unavailable"]),flush=True)
