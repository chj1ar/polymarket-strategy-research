"""Read-only multi-category Polymarket International basket and leg-risk screen."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import gzip
import json
from pathlib import Path
import re
import subprocess
import time
from urllib.parse import urlencode


GAMMA = "https://gamma-api.polymarket.com"
BOOKS = "https://clob.polymarket.com/books"
ROOT = Path(__file__).resolve().parents[2]
CATEGORIES = ("politics", "economy", "crypto", "sports", "esports", "weather",
              "tech", "culture", "finance", "geopolitics")
SIZES = (5, 10, 25, 50, 100)


def request(url, *, params=None, body=None):
    cmd = ["curl", "-fsS", "--compressed", "--max-time", "10", "--retry", "1"]
    if params:
        url += "?" + urlencode(params)
    if body is not None:
        cmd += ["-H", "Content-Type: application/json", "--data-binary", "@-"]
    payload = json.dumps(body) if body is not None else None
    return json.loads(subprocess.run(
        [*cmd, url], input=payload, text=True, capture_output=True, check=True
    ).stdout)


def decode(value):
    return json.loads(value) if isinstance(value, str) else value


def temperature_partition(event):
    if not event["slug"].startswith(("highest-temperature-in-", "lowest-temperature-in-")):
        return False
    markets = event.get("markets", [])
    rules = {m.get("description", "") for m in markets}
    if len(rules) != 1:
        return False
    rule = next(iter(rules)).lower()
    if ("will resolve to the temperature range that contains" not in rule
            or "rounded to the nearest whole degree" not in rule):
        return False
    limits = []
    units = set()
    for market in markets:
        label = market.get("groupItemTitle", "").replace("−", "-")
        match = re.fullmatch(r"(-?\d+)(?:\s*[-–]\s*(-?\d+))?\s*°?([CF])(?: or (below|higher|lower|above))?", label)
        if not match:
            return False
        low, high, unit, tail = match.groups()
        units.add(unit)
        first, last = int(low), int(high or low)
        limits.append((float("-inf") if tail in ("below", "lower") else first,
                       float("inf") if tail in ("higher", "above") else last))
    limits.sort()
    return (len(units) == 1 and len(limits) >= 2 and limits[0][0] == float("-inf")
            and limits[-1][1] == float("inf") and all(a <= b for a, b in limits)
            and all(left[1] + 1 == right[0] for left, right in zip(limits, limits[1:])))


def event_legs(event, allow_temperature=False):
    if not event.get("negRisk") or not event.get("enableNegRisk"):
        return None, "missing_negative_risk"
    if event.get("negRiskAugmented") and not (allow_temperature and temperature_partition(event)):
        return None, "augmented_group"
    markets = event.get("markets", [])
    if not 2 <= len(markets) <= 35:
        return None, "group_size"
    legs = []
    for market in markets:
        if (not market.get("negRisk") or market.get("negRiskOther")
                or not market.get("acceptingOrders") or market.get("closed")):
            return None, "incomplete_or_nontrading_group"
        outcomes = decode(market.get("outcomes")) or []
        tokens = decode(market.get("clobTokenIds")) or []
        if len(tokens) != 2 or set(outcomes) != {"Yes", "No"}:
            return None, "token_mapping"
        schedule = market.get("feeSchedule") or {}
        if market.get("feesEnabled") and "rate" not in schedule:
            return None, "missing_fee"
        leg = {k.lower(): token for k, token in zip(outcomes, tokens)}
        legs.append(dict(leg, condition=market["conditionId"], slug=market["slug"],
                         rate=schedule.get("rate", 0) if market.get("feesEnabled") else 0,
                         exponent=schedule.get("exponent", 1)))
    if len({r[s] for r in legs for s in ("yes", "no")}) != 2 * len(legs):
        return None, "duplicate_token"
    return legs, None


def discover(limit, offset, tags, allow_temperature):
    def category(tag):
        return tag, request(GAMMA + "/events", params=dict(
            closed="false", active="true", order="volume24hr", ascending="false",
            tag_slug=tag, limit=limit, offset=offset,
        ))

    events, stats = {}, {}
    with ThreadPoolExecutor(5) as pool:
        for tag, rows in pool.map(category, tags):
            counts = Counter()
            for event in rows:
                legs, reason = event_legs(event, allow_temperature)
                counts[reason or "eligible"] += 1
                if not legs:
                    continue
                row = events.setdefault(event["slug"], dict(
                    slug=event["slug"], title=event["title"], categories=[], legs=legs,
                    numeric_temperature_partition=bool(event.get("negRiskAugmented")),
                ))
                row["categories"].append(tag)
            stats[tag] = dict(counts)
    return list(events.values()), stats


def capture(events):
    batches = [[]]
    for event in events:
        tokens = [dict(token_id=leg[side]) for leg in event["legs"] for side in ("yes", "no")]
        if len(batches[-1]) + len(tokens) > 100:
            batches.append([])
        batches[-1].extend(tokens)

    def get(payload):
        t0 = time.time()
        books = request(BOOKS, body=payload)
        return t0, time.time(), books

    found = {}
    with ThreadPoolExecutor(6) as pool:
        for t0, t1, books in pool.map(get, batches):
            for book in books:
                found[book["asset_id"]] = dict(book, request_start=t0, request_end=t1)
    return dict(received=time.time(), books=found)


def levels(book, side):
    rows = [(float(i["price"]), float(i["size"])) for i in book[side]]
    return sorted((row for row in rows if 0 < row[0] < 1 and row[1] > 0),
                  reverse=side == "bids")


def fill(book, leg, qty, sell=False, stress=0):
    if qty < float(book["min_order_size"]):
        return None
    remainder, gross, fee = qty, 0.0, 0.0
    for price, size in levels(book, "bids" if sell else "asks"):
        amount = min(remainder, size)
        price = min(price + stress, 1)
        gross += price * amount
        fee += amount * leg["rate"] * (price * (1-price)) ** leg["exponent"]
        remainder -= amount
        if remainder <= 1e-8:
            break
    return (gross, round(fee, 5)) if remainder <= 1e-8 else None


def valid_book(frame, leg, side):
    book = frame["books"].get(leg[side])
    if (book and book.get("market") == leg["condition"] and book.get("neg_risk")
            and float(book["request_end"]) - float(book["request_start"]) <= 4):
        return book
    return None


def evaluate(event, side, qty, frame, follow):
    legs = event["legs"]
    books = [valid_book(frame, leg, side) for leg in legs]
    if any(book is None for book in books):
        return dict(status="missing_book")
    fills = [fill(book, leg, qty) for book, leg in zip(books, legs)]
    if any(item is None for item in fills):
        return dict(status="insufficient_displayed_depth")
    costs = [sum(i) for i in fills]
    payout = qty * (1 if side == "yes" else len(legs) - 1)
    edge = payout - sum(costs)
    row = dict(status="priced", pnl=round(edge, 5))
    if edge <= 1e-5:
        return row
    # If exactly one leg misses and the rest are held to resolution, the
    # worst-case payout falls by one unit per share for either basket side.
    stressed = [fill(book, leg, qty, stress=.01) for book, leg in zip(books, legs)]
    row.update(
        capital=round(sum(costs), 5),
        stressed_pnl=round(payout - sum(sum(i) for i in stressed), 5),
        one_missing_worst_hold_pnl=round(edge - qty + min(costs), 5),
        gross_at_least_one_each=all(gross >= 1 for gross, _ in fills),
    )
    if follow:
        later_books = [valid_book(follow, leg, side) for leg in legs]
        later_fills = [fill(book, leg, qty) if book else None
                       for book, leg in zip(later_books, legs)]
        row["next_quote_lag_seconds"] = round(
            follow["received"] - frame["received"], 2
        )
        row["next_pnl"] = (
            round(payout - sum(sum(i) for i in later_fills), 5)
            if all(i is not None for i in later_fills) else None
        )
        row["worst_buy_missing_leg_next_pnl"] = (
            round(edge - max(sum(new)-old for new, old in zip(later_fills, costs)), 5)
            if all(i is not None for i in later_fills) else None
        )
        first_only = [
            fill(book, leg, qty, sell=True) if book else None
            for book, leg in zip(later_books, legs)
        ]
        row["worst_unwind_only_filled_leg_next_pnl"] = (
            round(min(gross-fee-paid for (gross, fee), paid in zip(first_only, costs)), 5)
            if all(i is not None for i in first_only) else None
        )
    return row


def screen(events, frames, stats):
    summary = {}
    hits = []
    for qty in SIZES:
        by_tag = {tag: Counter() for tag in (*stats, "all_unique")}
        priced_events = set()
        best = None
        for event in events:
            for index, frame in enumerate(frames):
                follow = frames[index + 1] if index + 1 < len(frames) else None
                for side in ("yes", "no"):
                    row = evaluate(event, side, qty, frame, follow)
                    positive = row.get("pnl", 0) > 1e-5
                    if row["status"] == "priced":
                        priced_events.add(event["slug"])
                        if best is None or row["pnl"] > best["pnl"]:
                            best = dict(event=event["slug"], side=side, frame=index, **row)
                    for tag in (*event["categories"], "all_unique"):
                        counts = by_tag[tag]
                        counts[row["status"]] += 1
                        if positive:
                            counts["positive"] += 1
                            counts["positive_next"] += (
                                row.get("next_pnl") is not None and row["next_pnl"] > 1e-5
                            )
                            counts["positive_stressed"] += row["stressed_pnl"] > 1e-5
                            counts["positive_with_one_dollar_each"] += row["gross_at_least_one_each"]
                    if positive:
                        hits.append(dict(event=event["slug"], categories=event["categories"],
                                         side=side, shares=qty, frame=index, **row))
        summary[qty] = dict(by_tag=by_tag, priced_events=len(priced_events), best=best)
    return dict(
        venue="Polymarket International",
        sampled_events=len(events),
        discovery=stats,
        event_universe=[{k: e[k] for k in ("slug", "title", "categories",
                                          "numeric_temperature_partition")} for e in events],
        frame_times_utc=[datetime.fromtimestamp(f["received"], timezone.utc).isoformat() for f in frames],
        summary=summary,
        hits=hits,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frames", type=int, default=5)
    parser.add_argument("--interval", type=float, default=15)
    parser.add_argument("--limit", type=int, default=60)
    parser.add_argument("--offset", type=int, default=0)
    parser.add_argument("--output", default="cross-category-complete-baskets")
    parser.add_argument("--tags", nargs="+", default=CATEGORIES)
    parser.add_argument("--temperature-partitions", action="store_true")
    args = parser.parse_args()
    events, stats = discover(args.limit, args.offset, args.tags, args.temperature_partitions)
    print(f"Eligible unique groups: {len(events)}", flush=True)
    frames = []
    for index in range(args.frames):
        start = time.monotonic()
        frames.append(capture(events))
        print(f"Frame {index + 1}: {len(frames[-1]['books'])} returned books", flush=True)
        if index + 1 < args.frames:
            time.sleep(max(0, args.interval - (time.monotonic() - start)))
    results = screen(events, frames, stats)
    results["discovery_limit_per_tag"] = args.limit
    results["discovery_offset_per_tag"] = args.offset
    evidence = ROOT / "outputs" / f"{args.output}-books.json.gz"
    with gzip.open(evidence, "wt") as stream:
        json.dump(dict(events=events, frames=frames, discovery=stats), stream, separators=(",", ":"))
    path = ROOT / "outputs" / f"{args.output}.json"
    path.write_text(json.dumps(results, indent=2) + "\n")
    print(path, flush=True)


if __name__ == "__main__":
    main()
