"""Read-only timing of live six-book snapshots and the US API request path."""

from argparse import ArgumentParser
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from http.client import HTTPSConnection
import json
from pathlib import Path
from threading import Barrier
import time

from measure_polymarket_latency import stats
from paper_temperature_live_followup import fresh, screen
from short_baskets_live import event
from temperature_recurrence import EASTERN


ROOT = Path(__file__).resolve().parents[2]
US_GATEWAY = "gateway.polymarket.us"
US_API = "api.polymarket.us"


def request(conn, path):
    start = time.perf_counter_ns()
    warm = conn.sock is not None
    try:
        conn.request("GET", path, headers={"User-Agent": "read-only-temperature-timing/1"})
        response = conn.getresponse()
        payload = response.read()
        received = time.time()
        timing = dict(ms=(time.perf_counter_ns()-start)/1e6, status=response.status,
                      cache=response.getheader("CF-Cache-Status"), warm=warm)
        return timing, payload, received
    except OSError as exc:
        conn.close()
        return dict(error=type(exc).__name__, warm=warm), b"", time.time()


def snapshot(conn, slug, gate):
    gate.wait()
    started = time.time()
    stat, data, received = request(conn, f"/v1/markets/{slug}/book?timing={time.time_ns()}")
    stat.update(slug=slug, started=started, received=received)
    if stat.get("status") == 200 and stat.get("cache") != "HIT":
        book = json.loads(data).get("marketData")
        if book and book.get("marketSlug") == slug and book["state"] == "MARKET_STATE_OPEN":
            stat["book"] = book
    return stat


def api_check(conn, gate):
    gate.wait()
    return request(conn, "/v1/orders")[0]


def collect(slugs, rounds):
    market = [HTTPSConnection(US_GATEWAY,timeout=4) for _ in slugs]
    api = [HTTPSConnection(US_API,timeout=4) for _ in slugs]
    results = []
    try:
        with ThreadPoolExecutor(len(slugs)) as pool:
            for i in range(rounds):
                gate = Barrier(len(slugs))
                wall = time.perf_counter_ns()
                reads = list(pool.map(lambda p: snapshot(*p,gate), zip(market,slugs)))
                ready = [r for r in reads if "book" in r]
                read_ms = (time.perf_counter_ns()-wall)/1e6
                fresh_count = sum(fresh(row) for row in ready)
                phase = time.perf_counter_ns()
                quote = screen(ready,len(slugs),"all_yes")
                cpu_ms = (time.perf_counter_ns()-phase)/1e6
                gate = Barrier(len(slugs))
                wall = time.perf_counter_ns()
                probes = list(pool.map(lambda conn: api_check(conn,gate),api))
                proxy_ms = (time.perf_counter_ns()-wall)/1e6
                item = dict(round=i+1, books_received=len(ready), books_updated_within_60s=fresh_count,
                    reads_ms=read_ms, decision_ms=cpu_ms, six_request_proxy_ms=proxy_ms,
                    floor_margin=float(quote[0]) if quote else None, reads=reads, probes=probes)
                results.append(item)
                print(f"Round {i+1}: books {len(ready)}/6, {read_ms:.1f} ms; "
                      f"parallel API probes {proxy_ms:.1f} ms", flush=True)
                if i+1<rounds:
                    rate_limited = any(r.get("status")==429 for r in reads+probes)
                    time.sleep(14 if rate_limited else 11)
    finally:
        for conn in market+api:
            conn.close()
    return results


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--rounds",type=int,default=12)
    args = parser.parse_args()
    started = datetime.now(timezone.utc)
    today = started.astimezone(EASTERN).date()
    day = today + timedelta(days=1)
    slug, legs = event(f"temp-laxhigh-{day}")
    if len(legs)!=6:
        slug, legs = event(f"temp-laxhigh-{today}")
    if len(legs)!=6:
        raise SystemExit("Could not verify six active buckets for this test.")
    rounds = collect(legs,args.rounds)
    full = [r for r in rounds if r["books_received"]==6]
    proxies = [r for r in rounds if all(p.get("status")==401 for p in r["probes"])]
    joined = [r for r in full if r in proxies]
    budgets = dict(rounds=len(rounds), full_book_rounds=len(full),
        market_response_codes=dict(Counter(r.get("status",r.get("error")) for f in rounds for r in f["reads"])),
        order_api_response_codes=dict(Counter(r.get("status",r.get("error")) for f in rounds for r in f["probes"])),
        six_book_ms=stats([r["reads_ms"] for r in full]),
        six_request_401_proxy_ms=stats([r["six_request_proxy_ms"] for r in proxies]),
        public_poll_to_proxy_done_ms=stats([r["reads_ms"]+r["decision_ms"]+r["six_request_proxy_ms"] for r in joined]),
        proxy_under_250_ms=sum(r["six_request_proxy_ms"]<=250 for r in proxies),
        all_book_and_proxy_under_250_ms=sum(r["reads_ms"]+r["decision_ms"]+r["six_request_proxy_ms"]<=250
                                           for r in joined))
    output = ROOT/"outputs"/"temperature-latency-budget-public.json"
    output.write_text(json.dumps(dict(event=slug,started=started.isoformat(),
        ended=datetime.now(timezone.utc).isoformat(),summary=budgets,rounds=rounds),indent=2)+"\n")
    print(budgets,flush=True)


if __name__=="__main__":
    main()
