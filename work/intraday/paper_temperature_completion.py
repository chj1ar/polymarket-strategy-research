"""Measure first-signal joint displayed depth at fixed paper order-arrival delays."""

from bisect import bisect_right
from argparse import ArgumentParser
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal
from heapq import merge
from itertools import groupby
import json
from download_temperature_replay import HOLDOUT_MANIFEST, HOLDOUT_CACHE

from replay_temperature_depth import (
    API_REBATE, CACHE, MANIFEST, MAX_AGE, NS, OPEN, ROOT, SHARES,
    amount, describe, dollars, entry_cost, file_updates,
)


DELAYS = (25, 50, 100, 250, 1000)
TIERS = (Decimal(".01"), Decimal(".25"))
ZERO = Decimal(0)
REGIMES = {"standard": ZERO, "rebate_sensitivity": API_REBATE}


def mirrored_offers(row):
    return ([1 - Decimal(str(p)) for p in row[6]], row[7])


def refresh(row):
    yes = amount(*mirrored_offers(row)) if row[2] == OPEN else None
    return row, yes


def arrives(legs, history, clocks, at, delay, end, side, floor, rebate):
    later = at + delay * 1_000_000
    if later >= end:
        return dict(status="outside_replay")
    fills = []
    for entry in legs:
        slug = entry[1]
        index = bisect_right(clocks[slug], later) - 1
        row, _ = history[slug][index]
        prices, sizes = mirrored_offers(row) if side == "yes" else (row[4], row[5])
        actual = amount(prices, sizes, limit=entry[3][2]) if row[2] == OPEN else None
        fills.append(actual)
    count = sum(fill is not None for fill in fills)
    return dict(
        status="complete" if count == len(legs) else "incomplete",
        legs_priceable_at_limits=count,
        margin=dollars(floor - sum(entry_cost(f, rebate) for f in fills))
        if count == len(legs) else None,
    )


def replay(event, entries, cache=CACHE):
    day = event[-10:]
    history = {}
    for leg in entries:
        slug = leg["slug"]
        path = cache / day / (slug + ".parquet")
        if not path.is_file():
            return dict(status="missing", slug=slug)
        history[slug] = [refresh(row) for row in file_updates(path, slug)]
        if not history[slug]:
            return dict(status="empty", slug=slug)
    clocks = {slug: [row[0] for row, _ in data] for slug, data in history.items()}
    midnight = int(datetime.combine(date.fromisoformat(day), datetime.min.time(),
                                    timezone.utc).timestamp()) * NS
    start = max(midnight, max(clock[0] for clock in clocks.values()))
    end = min(midnight + 86400 * NS, max(clock[-1] for clock in clocks.values()) + 1)
    size = len(history)
    kinds = {"two_no": ("no", 2, SHARES), "three_no": ("no", 3, 2 * SHARES),
             "all_no": ("no", size, (size - 1) * SHARES), "all_yes": ("yes", size, SHARES)}
    first, best, current = {}, {}, {}
    rows = merge(*history.values(), key=lambda v: v[0][0])
    for at, batch in groupby(rows, key=lambda v: v[0][0]):
        for row, yes in batch:
            current[row[1]] = row, yes
        if at < start or at >= end:
            continue
        yes_rows = [row[:3] + (yes,) + row[4:] for row, yes in current.values() if yes is not None]
        no_rows = [row for row, _ in current.values() if row[3] is not None]
        for regime, rebate in REGIMES.items():
            for age_rule in ("carried", "updated_within_60s"):
                def eligible(rows):
                    return sorted((row for row in rows if age_rule == "carried"
                                   or at - row[0] <= MAX_AGE),
                                  key=lambda row: (entry_cost(row[3], rebate), row[1]))

                sides = {"yes": eligible(yes_rows), "no": eligible(no_rows)}
                for name, (side, num, floor) in kinds.items():
                    legs = sides[side][:num]
                    if len(legs) < num:
                        continue
                    margin = floor - sum(entry_cost(row[3], rebate) for row in legs)
                    base = f"{name}/{regime}/{age_rule}"
                    if age_rule == "carried" and (base not in best or margin > best[base]):
                        best[base] = margin
                    for tier in TIERS:
                        key = f"{base}/{tier}"
                        if margin < tier or key in first:
                            continue
                        signal = describe(at, margin, legs, rebate)
                        signal["arrivals_ms"] = {
                            delay: arrives(legs, history, clocks, at, delay, end, side, floor, rebate)
                            for delay in DELAYS
                        }
                        first[key] = signal
    return dict(status="replayed", first=first, best={k: dollars(v) for k, v in best.items()})


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--holdout", action="store_true")
    args = parser.parse_args()
    manifest = HOLDOUT_MANIFEST if args.holdout else MANIFEST
    cache = HOLDOUT_CACHE if args.holdout else CACHE
    by_event = {}
    rollup = defaultdict(Counter)
    for event, entries in json.loads(manifest.read_text()).items():
        replayed = replay(event, entries, cache)
        by_event[event] = replayed
        print(event, replayed["status"], list(replayed.get("first", {})), flush=True)
        for spec, signal in replayed.get("first", {}).items():
            rollup[spec]["signals"] += 1
            for delay, item in signal["arrivals_ms"].items():
                status = item["status"]
                rollup[spec][f"{delay}ms_{status}"] += 1
                if status == "complete":
                    rollup[spec][f"{delay}ms_met_profit_threshold"] += (
                        item["margin"] >= float(spec.rsplit("/", 1)[1])
                    )
    output_name = ("multi-leg-temperature-holdout-completion.json" if args.holdout else
                   "multi-leg-temperature-paper-completion.json")
    output = ROOT / "outputs" / output_name
    output.write_text(json.dumps(dict(
        delays_ms=DELAYS, shares_per_leg=SHARES, station_day_results=by_event,
        completion_by_rule=dict(rollup),
    ), indent=2) + "\n")


if __name__ == "__main__":
    main()
