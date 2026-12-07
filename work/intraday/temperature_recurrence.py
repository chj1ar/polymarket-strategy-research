"""Observe recurrence in displayed Polymarket US three-No temperature baskets."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from itertools import combinations
import gzip
import json
from pathlib import Path
import time
from urllib.error import URLError
from urllib.request import urlopen
from zoneinfo import ZoneInfo

from short_baskets_live import API, ROOT, STATIONS, event, walk


SHARES = 10
FLOOR = 2 * SHARES
THRESHOLDS = (25, 50, 75)
MAX_SNAPSHOT_SPAN = 0.5
REPRICE_DELAY = 1
MAX_REPRICE_SPAN = 2
POLL_INTERVAL = 7
RATE_LIMIT_BACKOFF = 15
EASTERN = ZoneInfo("America/New_York")


def fetch_book(slug):
    started = time.time()
    # The default public URL can return an edge-cached book for 30 seconds.
    url = f"{API}/v1/markets/{slug}/book?observation={time.time_ns()}"
    try:
        with urlopen(url, timeout=5) as response:
            book = json.load(response)["marketData"]
            cache = response.headers.get("CF-Cache-Status")
            age = int(response.headers.get("Age") or 0)
            if cache == "HIT" or age:
                return dict(slug=slug, error="cached", cache=cache, age=age)
    except (URLError, ValueError, KeyError, OSError) as exc:
        return dict(slug=slug, error=str(exc))
    if book.get("marketSlug") != slug or book.get("state") != "MARKET_STATE_OPEN":
        return dict(slug=slug, error="wrong slug or book closed")
    return dict(slug=slug, started=started, received=time.time(), cache=cache, book=book)


def snapshot(pool, slugs):
    return list(pool.map(fetch_book, slugs))


def span(rows):
    return max(r["received"] for r in rows) - min(r["started"] for r in rows)


def cents_cost(row):
    cost = walk(row["book"], SHARES)
    return None if cost is None else round(100 * cost)


def unwind_proceeds(row):
    """Immediate taker sale of the filled No shares, using complements of YES asks."""
    levels = {"bids": [
        {"px": {"value": str(1 - Decimal(ask["px"]["value"]))}, "qty": ask["qty"]}
        for ask in row["book"]["offers"]
    ]}
    cost = walk(levels, SHARES)
    return None if cost is None else 100 * SHARES - round(100 * cost)


def reprice(pool, candidates, entry_received):
    slugs = sorted({slug for group, _ in candidates for slug in group})
    time.sleep(REPRICE_DELAY)
    raw = snapshot(pool, slugs)
    rows = {r["slug"]: r for r in raw if "book" in r}
    summary = []
    for group, original_costs in candidates:
        if any(slug not in rows for slug in group):
            summary.append(dict(legs=group, error="missing follow-up book"))
            continue
        follow_up = [rows[slug] for slug in group]
        if span(follow_up) > MAX_SNAPSHOT_SPAN:
            summary.append(dict(legs=group, error="follow-up books out of sync"))
            continue
        delays = [row["received"] - entry_received for row in follow_up]
        if max(delays) > MAX_REPRICE_SPAN:
            summary.append(dict(legs=group, error="late follow-up", delays=delays))
            continue
        costs = [cents_cost(row) for row in follow_up]
        exits = [unwind_proceeds(row) for row in follow_up]
        summary.append(dict(
            legs=group, original_costs_cents=original_costs, costs_cents=costs,
            pnl_cents=None if None in costs else 100 * FLOOR - sum(costs),
            unwind_pnl_cents=[
                None if exits[i] is None else exits[i] - original_costs[i]
                for i in range(3)
            ],
        ))
    return raw, summary


def evaluate(pool, slugs):
    raw = snapshot(pool, slugs)
    opens = [r for r in raw if "book" in r]
    priced = [(r, cents_cost(r)) for r in opens]
    deep = [(r, c) for r, c in priced if c is not None]
    count = Counter(open_books=len(opens), deep_books=len(deep))
    candidates = []
    best = None
    for triple in combinations(deep, 3):
        rows, costs = zip(*triple)
        if span(rows) > MAX_SNAPSHOT_SPAN:
            count["misaligned_triples"] += 1
            continue
        count["priced_triples"] += 1
        pnl = 100 * FLOOR - sum(costs)
        slugs_at_price = tuple(r["slug"] for r in rows)
        if best is None or pnl > best["pnl_cents"]:
            best = dict(pnl_cents=pnl, legs=slugs_at_price, costs_cents=costs)
        for threshold in THRESHOLDS:
            count[f"at_least_{threshold}c"] += pnl >= threshold
        if pnl >= min(THRESHOLDS):
            candidates.append((slugs_at_price, costs))
    result = dict(count=count, best=best, books=raw)
    if candidates:
        raw, followup = reprice(pool, candidates, max(r["received"] for r in opens))
        result.update(followup_books=raw, followup=followup)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--minutes", type=float, default=5)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--event", action="append", help="Limit polling to this event slug.")
    args = parser.parse_args()
    started = datetime.now(timezone.utc)
    obs_day = started.astimezone(EASTERN).date()
    dates = [obs_day + timedelta(days=delta) for delta in (0, 1)]
    keys = args.event or [f"temp-{city}-{day}" for day in dates for city in STATIONS]
    records = defaultdict(list)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    manifest = dict(
        started=started.isoformat(), observation_date_eastern=obs_day.isoformat(),
        planned_minutes=args.minutes, shares=SHARES, threshold_cents=THRESHOLDS,
        snapshot_span_seconds=MAX_SNAPSHOT_SPAN, reprice_after_seconds=REPRICE_DELAY,
        latest_reprice_seconds=MAX_REPRICE_SPAN, pause_between_polls_seconds=POLL_INTERVAL,
        rate_limit_backoff_seconds=RATE_LIMIT_BACKOFF,
    )
    with ThreadPoolExecutor(6) as pool:
        events = {key: slugs for key, slugs in pool.map(event, keys)}
        active = {key: slugs for key, slugs in events.items() if len(slugs) >= 3}
        print(f"{started.isoformat()} rule-verified events: {list(active)}", flush=True)
        end = time.monotonic() + 60 * args.minutes
        with gzip.open(args.output.with_suffix(".jsonl.gz"), "wt") as evidence:
            evidence.write(json.dumps(dict(protocol=manifest, events=events)) + "\n")
            while active and time.monotonic() < end:
                for key, slugs in active.items():
                    if time.monotonic() >= end:
                        break
                    sampled = datetime.now(timezone.utc)
                    result = evaluate(pool, slugs)
                    received = [r["received"] for r in result["books"] if "book" in r]
                    if "followup" in result:
                        result["followup_seconds_after_entry"] = [
                            r["received"] - max(received)
                            for r in result["followup_books"] if "book" in r
                        ]
                    result.update(key=key, sampled=sampled.isoformat())
                    evidence.write(json.dumps(result) + "\n")
                    evidence.flush()
                    records[key].append({
                        k: v for k, v in result.items() if k not in ("books", "followup_books")
                    })
                    rate_limited = any("429" in r.get("error", "") for r in result["books"])
                    delay = RATE_LIMIT_BACKOFF if rate_limited else POLL_INTERVAL
                    time.sleep(max(0, min(delay, end - time.monotonic())))
    summaries = {}
    for key, frames in records.items():
        totals = Counter()
        for frame in frames:
            totals.update(frame["count"])
        priced = [f for f in frames if f["best"] is not None]
        first = {}
        for threshold in THRESHOLDS:
            hits = [f for f in priced if f["best"]["pnl_cents"] >= threshold]
            if hits:
                first[threshold] = hits[0]
        summaries[key] = dict(
            polls=len(frames), full_polls=sum(f["count"]["open_books"] == len(events[key])
                                              for f in frames),
            priced_polls=len(priced), counts=totals,
            best=max((f["best"] for f in priced), default=None, key=lambda b: b["pnl_cents"]),
            first_opportunity=first,
        )
    manifest.update(ended=datetime.now(timezone.utc).isoformat(), events=events, results=summaries)
    args.output.write_text(json.dumps(manifest, indent=2) + "\n")
    for key, summary in summaries.items():
        print(key, summary, flush=True)


if __name__ == "__main__":
    main()
