from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, time
from pathlib import Path
from zoneinfo import ZoneInfo
import duckdb
import json
import re

NY = ZoneInfo("America/New_York")
UTC = ZoneInfo("UTC")
ARCHIVE = "https://dl.pendulumflow.com/pmxt/v2/"
SQL = """
SELECT epoch_ms(timestamp_received), asset_id, event_type, bids, asks, side, price::double, size::double
FROM read_parquet(?)
WHERE market IN ({conditions})
AND event_type IN ('book','price_change')
AND timestamp_received <= ?::timestamptz
ORDER BY timestamp_received
"""

def market_day(path):
    day = date.fromisoformat(path.stem)
    event = json.loads(path.read_text())
    bins = []
    for m in event["markets"]:
        if not m.get("closed") or "KLGA" not in m.get("description", "").upper():
            return
        labels = m.get("groupItemTitle", "")
        numbers = [int(x) for x in re.findall(r"\d+", labels)]
        if not numbers:
            return
        low = None if "below" in labels else numbers[0] - 0.5
        high = None if "higher" in labels or "above" in labels else numbers[-1] + 0.5
        tokens = dict(zip(json.loads(m["outcomes"]),json.loads(m["clobTokenIds"])))
        # Gamma reports the current rate even for resolved markets. Apply the
        # documented historical international weather rate to July/August fills.
        fee = 0.05 if m.get("feesEnabled") else 0
        bins.append(dict(condition=m["conditionId"], yes=tokens["Yes"], no=tokens["No"], low=low, high=high, won=float(json.loads(m["outcomePrices"])[0])==1, fee=float(fee), label=labels, minimum=m.get("orderMinSize",5)))
    bins.sort(key=lambda b:float("-inf") if b["low"] is None else b["low"])
    if not bins or sum(b["won"] for b in bins)!=1 or bins[0]["low"] is not None or bins[-1]["high"] is not None:
        return
    if any(a["high"] != b["low"] for a,b in zip(bins,bins[1:])):
        return
    cutoff = datetime.combine(day-timedelta(days=1),time(18,50),NY).astimezone(UTC)
    fill_time = cutoff+timedelta(seconds=30)
    url = ARCHIVE+f"polymarket_orderbook_{cutoff:%Y-%m-%dT%H}.parquet"
    return dict(day=str(day),bins=bins, url=url, cutoff=cutoff, fill_time=fill_time)

def view(state):
    quotes={}
    for token, (bids,asks) in state.items():
        b=max(bids,default=None)
        a=min(asks,default=None)
        quotes[token]=[b,bids.get(b),a,asks.get(a)]
    return quotes

def ladder(text):
    levels = json.loads(text or "[]")
    pairs = ((q["price"], q["size"]) if isinstance(q,dict) else q[:2] for q in levels)
    return {float(price):float(size) for price,size in pairs if float(size)>0}

def run(day):
    name=day["day"]
    dest=Path("work/books")/(name+".json")
    if dest.exists():
        return
    try:
        with duckdb.connect(config={"threads":1}) as conn:
            conn.execute("LOAD './work/duck_ext/httpfs.duckdb_extension'")
            conn.execute("SET http_timeout=25; SET http_retries=1")
            source = day["url"]
            local = Path("work/hour")/(source.rsplit("/",1)[-1])
            if local.exists():
                source = str(local)
            conditions = [b["condition"].encode() for b in day["bins"]]
            placeholders = ",".join("?" for _ in conditions)
            rows = conn.execute(SQL.format(conditions=placeholders),[source,*conditions,day["fill_time"]]).fetchall()
        state={}
        signal=None
        threshold=day["cutoff"].timestamp()*1000
        for stamp,token,typ,bids,asks,side,price,size in rows:
            if stamp>threshold and signal is None:
                signal=view(state)
            if typ=="book":
                state[token]=(ladder(bids),ladder(asks))
            elif token in state and side in ("BUY","SELL") and price is not None and size is not None:
                levels=state[token][side=="SELL"]
                if size>0: levels[price]=size
                else: levels.pop(price,None)
        result=dict(day,signal=signal if signal is not None else view(state),fill=view(state),messages=len(rows))
        dest.write_text(json.dumps(result,default=str))
        print(name,len(rows),len(result["signal"]),flush=True)
    except Exception as e:
        print(name,type(e).__name__,str(e)[:350],flush=True)

if __name__=="__main__":
    import sys
    start=sys.argv[1] if len(sys.argv)>1 else "2026-05-01"
    end=sys.argv[2] if len(sys.argv)>2 else "2026-08-10"
    days=[day for p in sorted(Path("work/events").glob("*.json"),reverse=True)
          if start<=p.stem<=end and (day:=market_day(p))]
    print("Eligible events:",len(days),flush=True)
    with ThreadPoolExecutor(int(sys.argv[3]) if len(sys.argv)>3 else 8) as pool:
        list(pool.map(run,days))
