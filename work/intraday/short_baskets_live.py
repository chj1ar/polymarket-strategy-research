"""Check depth for current short No portfolios on Polymarket US."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal
from itertools import combinations
import json
import subprocess
import time
from zoneinfo import ZoneInfo

from us_quotes import OUT as ROOT, STATIONS, bounds


API = "https://gateway.polymarket.us"


def fetch(path,key):
    response = subprocess.run(["curl", "-sS", "--max-time", "6", "-w", "\n%{http_code}",
                               API+path], text=True, capture_output=True)
    if response.returncode:
        return None
    body,status = response.stdout.rsplit("\n",1)
    if status != "200":
        return None
    return json.loads(body)[key]


def event(key):
    row = fetch("/v1/events/slug/"+key,"event")
    if not row or row.get("closed"):
        return key,[]
    city = key.split("-")[1]
    parsed = []
    for m in row["markets"]:
        rules = m["description"]
        if STATIONS[city][0] not in rules or "Climatological Report (Daily)" not in rules:
            return key,[]
        lo,hi = bounds(rules)
        parsed.append((-1000 if lo is None else lo, 1000 if hi is None else hi,m))
    parsed.sort(key=lambda r:r[0])
    if (not parsed or parsed[0][0] != -1000 or parsed[-1][1] != 1000
            or any(a[1]+1 != b[0] for a,b in zip(parsed,parsed[1:]))):
        return key,[]
    return key,[m["slug"] for _,_,m in parsed if m.get("active") and not m.get("closed")]


def walk(book,qty):
    remaining = Decimal(qty)
    gross = fee = Decimal(0)
    for bid in sorted(book["bids"],key=lambda q:Decimal(q["px"]["value"]),reverse=True):
        price = 1-Decimal(bid["px"]["value"])
        taken = min(remaining,Decimal(bid["qty"]))
        remaining -= taken
        gross += price*taken
        fee += Decimal("0.0695")*taken*price*(1-price)
        if not remaining:
            return float(gross+fee.quantize(Decimal(".01")))
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cities", nargs="+", choices=tuple(STATIONS), default=tuple(STATIONS))
    parser.add_argument("--frames", type=int, default=5)
    parser.add_argument("--output", default="short-temperature-live-screen.json")
    args = parser.parse_args()
    today = datetime.now(ZoneInfo("America/New_York")).date()
    keys = [f"temp-{city}-{today}" for city in args.cities]
    with ThreadPoolExecutor(3) as pool:
        events = dict(pool.map(event,keys))
        stats = Counter()
        frames = []
        for index in range(args.frames):
            books = {}
            for slugs in events.values():
                raw = list(pool.map(lambda sym:fetch(f"/v1/markets/{sym}/book","marketData"),slugs))
                books.update({b["marketSlug"]:b for b in raw if b and b["state"]=="MARKET_STATE_OPEN"})
                time.sleep(0.45)
            summary = dict(at=datetime.now(timezone.utc).isoformat(), open_books=len(books))
            for shares in (10,25,50,100):
                for n in (2,3):
                    eligible, positive, best = 0,0,None
                    for key, slugs in events.items():
                        for group in combinations(slugs,n):
                            if not all(s in books for s in group):
                                continue
                            timestamps = [books[s]["transactTime"] for s in group]
                            times = [datetime.fromisoformat(
                                t.rstrip("Z").split(".")[0]+"+00:00"
                            ).timestamp() + (float("0."+t.split(".")[1].rstrip("Z")) if "." in t else 0)
                                     for t in timestamps]
                            if max(times)-min(times)>2:
                                continue
                            costs = [walk(books[s],shares) for s in group]
                            if any(c is None for c in costs):
                                continue
                            eligible += 1
                            pnl = (n-1)*shares-sum(costs)
                            positive += pnl>1e-8
                            if best is None or pnl>best["pnl"]:
                                best = dict(pnl=round(pnl,6),event=key,legs=group)
                    summary[f"{n}_legs_{shares}_shares"] = dict(priced=eligible,positive=positive,best=best)
                    stats["priced"]+=eligible
                    stats["positive"]+=positive
            frames.append(summary)
            print(summary["at"], summary["open_books"],flush=True)
            if index+1<args.frames:
                time.sleep(6)
    (ROOT.parents[1]/"outputs"/args.output).write_text(
        json.dumps(dict(events=events,statistics=stats,frames=frames),indent=2)+"\n"
    )


if __name__=="__main__":
    main()
