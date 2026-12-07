"""Measure read-only Polymarket request and public market-stream timing."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.client import HTTPSConnection
import json
from pathlib import Path
import time
from urllib.request import urlopen

import websocket


ROOT = Path(__file__).resolve().parents[2]


def stats(values):
    if not values:
        return {"n": 0}
    values = sorted(values)
    result = {"n": len(values), "min": round(values[0], 3), "max": round(values[-1], 3)}
    for label, frac in (("p50", .5), ("p90", .9), ("p95", .95), ("p99", .99)):
        point = frac * (len(values)-1)
        low = int(point)
        result[label] = round(values[low] + (values[min(low+1,len(values)-1)]-values[low])*(point-low), 3)
    return result


def latency(host, path, count=36):
    conn = HTTPSConnection(host, timeout=5)
    rows = []
    for index in range(count):
        warm = conn.sock is not None
        started = time.perf_counter_ns()
        try:
            conn.request("GET",path,headers={"User-Agent":"read-only-paper-latency/1"})
            response = conn.getresponse()
            response.read()
            ms = (time.perf_counter_ns()-started)/1e6
            rows.append(dict(warm=warm, ms=ms, status=response.status,
                             cache=response.getheader("CF-Cache-Status")))
        except OSError as exc:
            rows.append(dict(warm=warm,error=type(exc).__name__))
            conn.close()
        if index < count-1:
            time.sleep(.35)
    conn.close()
    return dict(host=host,path=path,
                warm_ms=stats([r["ms"] for r in rows if r["warm"] and "ms" in r]), samples=rows)


def parse_ms(value):
    if isinstance(value, (float,int)) or value.isdecimal():
        return float(value)
    return datetime.fromisoformat(value.replace("Z","+00:00")).timestamp()*1000


def stream():
    slug = "nba-bos-det-2026-12-05"
    with urlopen("https://gamma-api.polymarket.com/events/slug/"+slug, timeout=6) as response:
        meta = json.load(response)
    relevant = [m for m in meta["markets"] if m.get("acceptingOrders")
                and m.get("sportsMarketType") in ("moneyline", "spreads")]
    assets = [a for m in relevant for a in json.loads(m["clobTokenIds"])]
    ws = websocket.create_connection("wss://ws-subscriptions-clob.polymarket.com/ws/market",timeout=3)
    rows, ping_ms = [], []
    seen = set()
    try:
        ws.send(json.dumps({"assets_ids":assets,"type":"market"}))
        connected = time.monotonic()
        next_ping = connected+1
        ping_sent = None
        while time.monotonic()-connected < 36:
            if time.monotonic() >= next_ping:
                ping_sent = time.perf_counter_ns()
                ws.send("PING")
                next_ping += 10
            try:
                frame = ws.recv()
            except websocket.WebSocketTimeoutException:
                continue
            wall = time.time_ns()/1e6
            if frame == "PONG" and ping_sent is not None:
                ping_ms.append((time.perf_counter_ns()-ping_sent)/1e6)
                ping_sent = None
                continue
            if not frame or frame[0] not in "[{":
                continue
            payload = json.loads(frame)
            for message in payload if isinstance(payload,list) else [payload]:
                kind = message.get("event_type")
                # Omit the initial book dump and avoid counting one bundled update repeatedly.
                if kind not in ("price_change","best_bid_ask") or "timestamp" not in message:
                    continue
                stamp = parse_ms(message["timestamp"])
                key = stamp, message.get("market"), kind
                if key in seen:
                    continue
                seen.add(key)
                rows.append(dict(kind=kind,exchange_ms=stamp,received_ms=wall,age_ms=wall-stamp))
    finally:
        ws.close()
    return dict(event=slug, subscribed_outcomes=len(assets), age_ms=stats([r["age_ms"] for r in rows]),
                heartbeat_rtt_ms=stats(ping_ms), ping_ms=ping_ms, samples=rows)


def main():
    started = datetime.now(timezone.utc).isoformat()
    jobs = {
        "us_market_proxy": (latency,"gateway.polymarket.us","/v1/events/slug/temp-laxhigh-2026-12-05"),
        "us_authenticated_api_proxy": (latency,"api.polymarket.us","/v1/orders"),
        "international_clob": (latency,"clob.polymarket.com","/time"),
        "international_authenticated_api_proxy": (latency,"clob.polymarket.com","/data/orders"),
        "international_market_stream": (stream,),
    }
    results = {}
    with ThreadPoolExecutor(len(jobs)) as pool:
        tasks = {name:pool.submit(function,*args) for name,(function,*args) in jobs.items()}
        for name, task in tasks.items():
            try:
                results[name] = task.result()
            except (OSError,ValueError,websocket.WebSocketException) as error:
                results[name] = {"error":str(error)}
    (ROOT/"outputs"/"polymarket-read-only-latency.json").write_text(
        json.dumps(dict(started_utc=started,results=results),indent=2)+"\n")
    for name,result in results.items():
        print(name,{k:v for k,v in result.items() if k in ("warm_ms","age_ms","heartbeat_rtt_ms","error")})


if __name__ == "__main__":
    main()
