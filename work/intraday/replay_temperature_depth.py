"""Replay PMData's Polymarket US temperature books without using future quotes."""

from bisect import bisect_right
from collections import Counter
from datetime import date, datetime, timezone
from decimal import Decimal
from heapq import merge
from itertools import combinations, groupby
import json

import pyarrow as pa
import pyarrow.parquet as pq

from download_temperature_replay import CACHE, MANIFEST, ROOT


SHARES = 10
FLOOR = 2 * SHARES
THRESHOLDS = (25, 50, 75)
TAKER = Decimal(".0695")
API_REBATE = Decimal(".70")
NS = 1_000_000_000
MAX_AGE = 60 * NS
OPEN = "MARKET_STATE_OPEN"
COLS = [
    "timestamp", "local_timestamp", "market_slug", "state",
    "bid_prices", "bid_sizes", "offer_prices", "offer_sizes",
]


def amount(prices, sizes, buying=True, limit=None):
    """Return gross, net, and last price for ten displayed contracts."""
    if len(prices) != len(sizes):
        raise ValueError("Order-book prices and sizes differ in length")
    left, gross, fee = Decimal(SHARES), Decimal(0), Decimal(0)
    levels = zip((1 - Decimal(str(p)) for p in prices), sizes)
    for price, quantity in sorted(levels, reverse=not buying):
        if not 0 < price < 1 or (limit is not None and price > limit):
            continue
        available = Decimal(str(quantity))
        if available.is_nan() or available <= 0:
            continue
        filled = min(left, available)
        left -= filled
        gross += filled * price
        fee += TAKER * filled * price * (1 - price)
        if not left:
            fee = fee.quantize(Decimal(".01"))
            return (gross, gross + fee if buying else gross - fee, price)
    return None


def file_updates(path, slug, clock="receive"):
    previous = 0
    for batch in pq.ParquetFile(path).iter_batches(columns=COLS):
        columns = [col.cast(pa.int64()).to_pylist() if i < 2 else col.to_pylist()
                   for i, col in enumerate(batch.columns)]
        for exchange, received, symbol, state, bids, sizes, offers, offer_sizes in zip(*columns):
            if symbol != slug or exchange is None or received is None:
                raise ValueError(f"Unexpected market data in {path.name}")
            # Preserve the provider's sequence and use an update only once it could be known.
            at = max(previous, exchange, received) if clock == "receive" else exchange
            previous = at
            buy = amount(bids or [], sizes or []) if state == OPEN else None
            yield at, slug, state, buy, bids or [], sizes or [], offers or [], offer_sizes or []


def utc_iso(ns):
    return datetime.fromtimestamp(ns // NS, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S") + (
        f".{ns % NS:09d}Z"
    )


def dollars(value):
    return round(float(value), 6)


def entry_cost(fill, rebate):
    gross, with_fee, _ = fill
    return with_fee - rebate * (with_fee - gross)


def describe(at, margin, legs, rebate=0):
    return dict(at=utc_iso(at), floor_margin=dollars(margin), legs=[
        dict(slug=row[1], limit=dollars(row[3][2]), entry_cost=dollars(entry_cost(row[3], rebate)))
        for row in legs
    ], oldest_book_seconds=(at - min(row[0] for row in legs)) / NS)


def followup(history, clocks, at, legs, rebate=0):
    later = at + NS
    current = []
    for entry in legs:
        slug = entry[1]
        index = bisect_right(clocks[slug], later) - 1
        if index < 0:
            return dict(status="missing book", at=utc_iso(later))
        current.append(history[slug][index])
    repriced = [row[3] for row in current]
    at_original_limits = [
        row[2] == OPEN and amount(row[4], row[5], limit=original[3][2]) is not None
        for original, row in zip(legs, current)
    ]
    exits = [amount(row[6], row[7], buying=False) if row[2] == OPEN else None
             for row in current]
    partial = []
    for size in (1, 2):
        for subset in combinations(range(3), size):
            entries = sum(entry_cost(legs[i][3], rebate) for i in subset)
            unwind = (sum(exits[i][1] + rebate * (exits[i][0] - exits[i][1])
                          for i in subset) - entries
                      if all(exits[i] is not None for i in subset) else None)
            hold = (size - 1) * SHARES - entries
            partial.append(dict(filled_legs=[legs[i][1] for i in subset],
                                unwind_pnl=None if unwind is None else dollars(unwind),
                                worst_hold_pnl=dollars(hold)))
    return dict(
        at=utc_iso(later), limit_depth_available=at_original_limits,
        repriced_margin=(dollars(FLOOR - sum(entry_cost(item, rebate) for item in repriced))
                         if all(repriced) else None),
        oldest_book_seconds=(later - min(row[0] for row in current)) / NS,
        incomplete_fill_scenarios=partial,
    )


def replay(key, legs):
    day = key[-10:]
    files = {leg["slug"]: CACHE / day / (leg["slug"] + ".parquet") for leg in legs}
    missing = [slug for slug, path in files.items() if not path.is_file()]
    if missing:
        return dict(status="missing files", missing=missing)
    history = {slug: list(file_updates(path, slug)) for slug, path in files.items()}
    clocks = {slug: [row[0] for row in feed] for slug, feed in history.items()}
    empty = [slug for slug, feed in history.items() if not feed]
    if empty:
        return dict(status="empty files", empty=empty)
    start = int(datetime.combine(date.fromisoformat(day), datetime.min.time(),
                                 timezone.utc).timestamp()) * NS
    end = start + 86400 * NS
    # Wait for all six initial books. A full snapshot remains in force until the next update.
    start = max(start, max(clock[0] for clock in clocks.values()))
    end = min(end, max(clock[-1] for clock in clocks.values()) + 1)
    counts, first, first_fresh, current = Counter(), {}, {}, {}
    best = rebated_best = None
    rebated_first = {}
    best_gross_margin = None
    updates = merge(*history.values(), key=lambda row: row[0])
    for at, batch in groupby(updates, key=lambda row: row[0]):
        for row in batch:
            current[row[1]] = row
        if at < start or at >= end:
            continue
        counts["overlap_updates"] += 1
        available = [row for row in current.values() if row[3] is not None]
        if len(available) < 3:
            continue
        counts["priceable_updates"] += 1
        fresh = [row for row in available if at - row[0] <= MAX_AGE]
        counts["fresh_priceable_updates"] += len(fresh) >= 3
        cheapest = sorted(available, key=lambda row: (row[3][1], row[1]))[:3]
        cheapest_gross = sorted(row[3][0] for row in available)[:3]
        margin = FLOOR - sum(row[3][1] for row in cheapest)
        gross_margin = FLOOR - sum(cheapest_gross)
        if best_gross_margin is None or gross_margin > best_gross_margin:
            best_gross_margin = gross_margin
        if best is None or margin > best[0]:
            best = (margin, at, cheapest)
        counts["positive_after_fee_updates"] += margin > 0
        if gross_margin >= Decimal(".25"):
            rebated_legs = sorted(available, key=lambda row: (entry_cost(row[3], API_REBATE), row[1]))[:3]
            rebated_margin = FLOOR - sum(entry_cost(row[3], API_REBATE) for row in rebated_legs)
            if rebated_best is None or rebated_margin > rebated_best[0]:
                rebated_best = (rebated_margin, at, rebated_legs)
            for threshold in THRESHOLDS:
                if rebated_margin >= Decimal(threshold) / 100 and threshold not in rebated_first:
                    rebated_first[threshold] = describe(at, rebated_margin, rebated_legs, API_REBATE)
                    if at + NS < end:
                        rebated_first[threshold]["after_one_second"] = followup(
                            history, clocks, at, rebated_legs, API_REBATE,
                        )
        if margin < Decimal(".25"):
            continue
        fresh_cheapest = sorted(fresh, key=lambda row: (row[3][1], row[1]))[:3]
        fresh_margin = FLOOR - sum(row[3][1] for row in fresh_cheapest)
        for threshold in THRESHOLDS:
            minimum = Decimal(threshold) / 100
            if margin >= minimum and threshold not in first:
                first[threshold] = describe(at, margin, cheapest)
                if at + NS < end:
                    first[threshold]["after_one_second"] = followup(history, clocks, at, cheapest)
            if len(fresh_cheapest) == 3 and fresh_margin >= minimum and threshold not in first_fresh:
                first_fresh[threshold] = describe(at, fresh_margin, fresh_cheapest)
                if at + NS < end:
                    first_fresh[threshold]["after_one_second"] = followup(
                        history, clocks, at, fresh_cheapest
                    )
    def best_with_followup(candidate, rebate=0):
        if not candidate:
            return None
        margin, at, legs = candidate
        result = describe(at, margin, legs, rebate)
        if at + NS < end:
            result["after_one_second"] = followup(history, clocks, at, legs, rebate)
        return result

    return dict(
        status="replayed" if start < end else "no overlapping data",
        file_rows={slug: len(feed) for slug, feed in history.items()},
        evaluation_window_utc=[utc_iso(start), utc_iso(end)], counts=counts,
        best=best_with_followup(best),
        best_before_fees=None if best_gross_margin is None else dollars(best_gross_margin),
        first=first, first_with_books_updated_within_60_seconds=first_fresh,
        api_rebate_first=rebated_first,
        api_rebate_best_given_gross_margin_at_least_25c=best_with_followup(rebated_best, API_REBATE),
    )


def main():
    manifest = json.loads(MANIFEST.read_text())
    output = ROOT / "outputs" / "temperature-recurrence-november-replay.json"
    results = {}
    for key, legs in manifest.items():
        result = replay(key, legs)
        results[key] = result
        print(key, result["status"], result.get("counts", {}), flush=True)
    output.write_text(json.dumps(dict(
        shares=SHARES, minimum_payout=FLOOR, thresholds_cents=THRESHOLDS,
        taker_fee_coefficient=float(TAKER), rebate_assumed=0,
        api_rebate_sensitivity=float(API_REBATE), results=results,
    ), indent=2) + "\n")


if __name__ == "__main__":
    main()
