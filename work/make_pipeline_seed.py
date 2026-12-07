from pathlib import Path
from datetime import date, time, datetime, timedelta, timezone
from data import market_event,read_json,stamp,write_json
import collections
old=read_json('outputs/laguardia-backtest.json')
events=[]
for prior in old["days"]:
    day=prior["day"]
    raw=read_json(f'work/events/{day}.json')
    event=market_event(raw,'KLGA',date.fromisoformat(day),time(18,50))
    assert event["winner"]==prior["winning"],(day,event["winner"],prior["winning"])
    assert [b["id"] for b in event["bins"]]==[b["condition"] for b in prior["bins"]]
    init=datetime.combine(date.fromisoformat(day)-timedelta(days=1),time(12),timezone.utc).timestamp()
    event["forecasts"]={k:dict(model=k,value=v,issued_at=init,available_at=init+4*3600) for k,v in prior["forecasts"].items()}
    event["legacy_trade_probabilities"]=prior["market"]
    file=Path("work/books")/(day+".json")
    if file.exists():
        book=read_json(file)
        assert stamp(book["cutoff"])==event["decision_at"]
        assert stamp(book["fill_time"])==event["decision_at"]+30
        event["frames"]=[dict(at=stamp(book[f]),quotes=book[k],
                         source="PMXT via Pendulum Flow (CC BY 4.0) "+book["url"],
                         fees={b["id"]:[0.05,1] for b in event["bins"]})
                         for f,k in (("cutoff","signal"),("fill_time","fill"))]
    events.append(event)
write_json('work/polymarket-research/example/laguardia-panel.json',
           dict(schema_version=1,events=events,source="Previous LaGuardia research, Polymarket, IEM and PMXT via Pendulum Flow"))
print(len(events),collections.Counter(e["series"] for e in events))
