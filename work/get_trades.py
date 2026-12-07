from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import datetime as dt
from zoneinfo import ZoneInfo
import json
import requests
import time

def fetch(path):
    dest=Path("work/trades")/path.name
    if dest.exists():
        return
    event=json.loads(path.read_text())
    target=dt.date.fromisoformat(path.stem)
    cutoff=int(dt.datetime.combine(target-dt.timedelta(days=1),dt.time(18,50),ZoneInfo("America/New_York")).timestamp())
    trades=[]
    cursor=None
    for page in range(24):
        params=dict(event_id=event["id"],limit=1000)
        if cursor: params["cursor"]=cursor
        for attempt in range(3):
            try:
                result=requests.get("https://data-api.polymarket.com/v2/trades",params=params,timeout=15)
                result.raise_for_status()
                payload=result.json()
                break
            except requests.RequestException as exc:
                if attempt==2:
                    print(path.stem,exc,flush=True)
                    return
                time.sleep(2**attempt)
        batch=payload["data"]
        trades.extend([t[k] for k in ("timestamp","condition_id","outcome","price","size","side")] for t in batch if abs(t["timestamp"]-cutoff)<=6*3600)
        next_cursor=payload["pagination"]["next_cursor"]
        if not batch or not next_cursor or batch[-1]["timestamp"] < cutoff-6*3600:
            dest.write_text(json.dumps(trades))
            print(path.stem,page+1,len(trades),flush=True)
            return
        if next_cursor==cursor: break
        cursor=next_cursor
    print(path.stem,"incomplete pages",flush=True)

if __name__=="__main__":
    Path("work/trades").mkdir(exist_ok=True)
    with ThreadPoolExecutor(6) as pool:
        list(pool.map(fetch,sorted(Path("work/events").glob("*.json"),reverse=True)))
