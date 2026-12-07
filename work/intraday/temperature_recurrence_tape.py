"""Check whether recent US temperature trade prints support three-leg prices."""

from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time
from decimal import Decimal
from itertools import combinations
import json
from pathlib import Path
import sys
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

RESEARCH = Path(__file__).resolve().parents[1] / "strategy-study"
sys.path.insert(0, str(RESEARCH))
from tape_check import BASE, bracket, fetch_bytes, manifest, rows
from short_baskets_live import STATIONS, walk
from temperature_recurrence import FLOOR, SHARES, THRESHOLDS


DAYS = (date(2026, 12, 1), date(2026, 12, 2), date(2026, 12, 3))
EASTERN = ZoneInfo("America/New_York")
START = time(16, 20)
END = time(16, 40)
WINDOWS = (1, 10, 60)


def tape_window(day):
    filename = f"{day:%Y%m%d}-time-and-sales.csv"
    start, end = (datetime.combine(day, clock, EASTERN).timestamp() for clock in (START, END))
    with urlopen(Request(BASE + filename, method="HEAD"), timeout=15) as response:
        manifest[filename] = int(response.headers["Content-Length"])
    low, _ = bracket(filename, start)
    _, high = bracket(filename, end)
    begin = max(0, low - 512)
    finish = min(manifest[filename], high + 512)
    raw = fetch_bytes(filename, begin, finish)
    result = list(rows(raw, begin))
    if result[0][1] > start or result[-1][1] < end:
        raise ValueError(f"{filename} does not bracket the full test window")
    return [(ts, slug, price, qty) for _, ts, slug, price, qty in result if start <= ts <= end]


def screen_prints(prints, window):
    by_leg = defaultdict(deque)
    priced = 0
    best = None
    first = {}
    for ts, slug, price, qty in prints:
        if not 0 < Decimal(price) < 1:
            continue
        by_leg[slug].append((ts, price, qty))
        costs = {}
        for sym, recent in by_leg.items():
            while recent and recent[0][0] < ts - window:
                recent.popleft()
            mirrored = {"bids": [{"px": {"value": px}, "qty": q} for _, px, q in recent]}
            cost = walk(mirrored, SHARES)
            if cost is not None:
                costs[sym] = cost
        for group in combinations(costs, 3):
            if slug not in group:
                continue
            priced += 1
            margin = round(FLOOR - sum(costs[sym] for sym in group), 4)
            lead = dict(timestamp=datetime.fromtimestamp(ts, EASTERN).isoformat(),
                        legs=group, floor_margin=margin, leg_costs=[costs[s] for s in group])
            if best is None or margin > best["floor_margin"]:
                best = lead
            for threshold in THRESHOLDS:
                if margin >= threshold / 100 and threshold not in first:
                    first[threshold] = lead
    return dict(priced_rolling_baskets=priced, best=best, first=first)


def screen(day):
    keys = [f"temp-{city}-{day}" for city in STATIONS]
    tape = tape_window(day)
    output = dict(day=day.isoformat(), all_exchange_prints=len(tape), results={})
    for key in keys:
        prefix = f"tc-{key}-"
        prints = [(ts, sym, price, qty) for ts, sym, price, qty in tape if sym.startswith(prefix)]
        # These slug groups only support a price/size screen. Verify the rules on a hit.
        output["results"][key] = dict(
            prints=len(prints), windows={w: screen_prints(prints, w) for w in WINDOWS},
        )
    return output


def main():
    with ThreadPoolExecutor(3) as pool:
        results = list(pool.map(screen, DAYS))
    output = Path(sys.argv[1])
    output.write_text(json.dumps(dict(
        source=BASE, start_eastern=str(START), end_eastern=str(END),
        rolling_window_seconds=WINDOWS, shares_per_leg=SHARES, results=results,
    ), indent=2) + "\n")
    for day in results:
        print(day["day"], day["all_exchange_prints"], [
            (key, r["prints"], {w: stats["priced_rolling_baskets"]
                                for w, stats in r["windows"].items()})
            for key, r in day["results"].items()
        ])


if __name__ == "__main__":
    main()
