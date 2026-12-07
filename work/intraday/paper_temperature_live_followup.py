"""Read-only forward temperature screening on the three retained basket rules."""

from argparse import ArgumentParser
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from itertools import combinations
import gzip
import json
from pathlib import Path
import time

from replay_temperature_depth import API_REBATE, amount, entry_cost
from short_baskets_live import STATIONS, event
from temperature_recurrence import EASTERN, fetch_book, span


MINIMUM = Decimal(".25")
STRATEGIES = ("all_yes", "three_no", "all_no")


def price(row, side, limit=None):
    levels = row["book"]["offers" if side == "yes" else "bids"]
    prices = [Decimal(level["px"]["value"]) for level in levels]
    if side == "yes":
        prices = [1 - value for value in prices]
    return amount(prices, [level["qty"] for level in levels], limit=limit)


def fresh(row):
    value = row["book"]["transactTime"]
    timestamp = datetime.fromisoformat(value[:26].rstrip("Z") + "+00:00").timestamp()
    return -1 <= row["received"] - timestamp <= 60


def screen(rows, size, name, require_fresh=True):
    side, count = ("yes" if name == "all_yes" else "no"), (3 if name == "three_no" else size)
    rebate = Decimal(0) if side == "yes" else API_REBATE
    floor = (1 if side == "yes" else count-1) * 10
    fills = [(r, price(r, side)) for r in rows if not require_fresh or fresh(r)]
    best = None
    for group in combinations(((r, f) for r, f in fills if f), count):
        books, costs = zip(*group)
        if span(books) > .5:
            continue
        margin = floor - sum(entry_cost(fill, rebate) for fill in costs)
        if best is None or margin > best[0]:
            best = margin, [(r["slug"], fill[2]) for r, fill in group]
    return best


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--minutes", type=float, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    started = datetime.now(timezone.utc)
    today = started.astimezone(EASTERN).date()
    days = (today, today + timedelta(days=1))
    keys = [f"temp-{city}-{day}" for day in days for city in STATIONS]
    stats = {key: Counter() for key in keys}
    signals = {}
    best = {}
    with ThreadPoolExecutor(6) as pool, gzip.open(args.output.with_suffix(".jsonl.gz"), "wt") as raw:
        events = dict(pool.map(event, keys))
        raw.write(json.dumps(dict(events=events, started=started.isoformat())) + "\n")
        stop = time.monotonic() + args.minutes * 60
        while time.monotonic() < stop:
            for key, slugs in events.items():
                if time.monotonic() >= stop:
                    break
                if len(slugs) != 6:
                    continue
                rows = list(pool.map(fetch_book, slugs))
                usable = [row for row in rows if "book" in row]
                counts = stats[key]
                counts["polls"] += 1
                counts["complete_book_polls"] += len(usable) == 6
                rate_limited = sum("429" in row.get("error", "") for row in rows)
                counts["rate_limited_books"] += rate_limited
                raw.write(json.dumps(dict(event=key, observations=rows)) + "\n")
                current = {}
                for name in STRATEGIES:
                    quote = screen(usable, len(slugs), name)
                    if quote:
                        counts[f"{name}_priceable"] += 1
                        best[name] = max(best.get(name, float("-inf")), float(quote[0]))
                    else:
                        counts[f"{name}_priceable_without_age_limit"] += (
                            screen(usable, len(slugs), name, require_fresh=False) is not None
                        )
                    if quote and quote[0] >= MINIMUM and f"{key}/{name}" not in signals:
                        current[name] = quote
                if current:
                    anchor = max(r["received"] for r in usable)
                    time.sleep(max(0, 1 - (time.time() - anchor)))
                    repeated = list(pool.map(fetch_book, sorted({slug for _, legs in current.values()
                                                                for slug, _ in legs})))
                    raw.write(json.dumps(dict(event=key, followup=repeated)) + "\n")
                    new = {row["slug"]:row for row in repeated if "book" in row}
                    for name, (margin, legs) in current.items():
                        side = "yes" if name == "all_yes" else "no"
                        checks = [price(new[slug], side, limit) if slug in new else None for slug, limit in legs]
                        delays = {slug: new[slug]["received"] - anchor for slug, _ in legs if slug in new}
                        in_window = len(delays) == len(legs) and max(delays.values()) <= 1.5
                        floor = 10 * (1 if side == "yes" else len(legs)-1)
                        rebate = Decimal(0) if side == "yes" else API_REBATE
                        delayed_margin = floor - sum(entry_cost(fill, rebate) for fill in checks) if all(checks) else None
                        signals[f"{key}/{name}"] = dict(
                            initial_margin=float(margin), legs=[(s, float(p)) for s,p in legs],
                            followup_receipt_delays=delays,
                            complete=(all(checks) and delayed_margin >= MINIMUM) if in_window else None,
                        )
                raw.flush()
                time.sleep(max(0, min(15 if rate_limited else 11, stop-time.monotonic())))
            if not any(len(slugs) == 6 for slugs in events.values()):
                break
    args.output.write_text(json.dumps(dict(started=started.isoformat(),
        ended=datetime.now(timezone.utc).isoformat(), events=events, stats=stats,
        best_floor_margins=best, signals=signals), indent=2) + "\n")
    print(f"Scanned {sum(c['polls'] for c in stats.values())} event polls, {len(signals)} signals.",
        flush=True)


if __name__ == "__main__":
    main()
