"""Read-only price screen for mechanically checked cross-event payout implications."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
import gzip
import json
import re
import time
from zoneinfo import ZoneInfo

from complete_baskets import BOOKS, GAMMA, ROOT, decode, fill, request


ET = ZoneInfo("America/New_York")
MONTHS = "january february march april may june july august september october november december".split()
ASSETS = {"bitcoin": "BTC", "ethereum": "ETH", "solana": "SOL", "xrp": "XRP"}
SIZES = (5, 10, 25, 50, 100)
FED = ("fed-decision-in-december-20260729232808632", "another-fed-rate-hike-in-2026",
       "how-many-fed-rate-hikes-in-2026-20260623190717369", "fed-decisions-dec-mar")
EXAMPLES = ("what-price-will-bitcoin-hit-on-december-3-2026",
            "what-price-will-bitcoin-hit-in-december-2026",
            "what-price-will-bitcoin-hit-november-30-december-6-2026")


def local(day, hour=0):
    return datetime(day.year, day.month, day.day, hour, tzinfo=ET)


def interval(slug, description, market):
    def day(month, n, year):
        return date(int(year), MONTHS.index(month)+1, int(n))

    days = "|".join(MONTHS)
    range_match = re.search(rf"({days})-(\d+)-({days})-(\d+)-(\d{{4}})$", slug)
    single_match = re.search(rf"({days})-(\d+)-(\d{{4}})$", slug)
    month_match = re.search(rf"-in-({days})-(\d{{4}})$", slug)
    if range_match and "from 12:00 am et on the first date to 11:59 pm et on the last" in description:
        a, b, c, d, y = range_match.groups()
        start, end = local(day(a, b, y)), local(day(c, d, y) + timedelta(days=1))
        return start, end
    if "-hit-on-" in slug and single_match and "between 12:00 am et and 11:59 pm et" in description:
        day1 = day(*single_match.groups())
        return local(day1), local(day1 + timedelta(days=1))
    if month_match and "on the first day to 11:59 pm et on the last" in description:
        month, year = month_match.groups()
        beginning = day(month, 1, year)
        next_month = (beginning.replace(day=28) + timedelta(days=4)).replace(day=1)
        return local(beginning), local(next_month)
    if (slug.endswith("-before-2027") and "creation of this market" in description
            and "11:59 pm et on the last day of the year" in description
            and market.get("createdAt")):
        created = re.sub(r"\.(\d+)Z$", lambda m: "." + m[1].ljust(6, "0")[:6] + "Z",
                         market["createdAt"])
        return datetime.fromisoformat(created.replace("Z", "+00:00")), local(date(2027, 1, 1))
    if "-above-on-" in slug and single_match and "closing at 12:00 in the et timezone (noon)" in description:
        # The opening timestamp of the candle that closes at noon.
        candle = local(day(*single_match.groups()), 12) - timedelta(minutes=1)
        return candle, candle + timedelta(minutes=1)
    return None


def leg(event, market):
    if market.get("closed") or not market.get("acceptingOrders"):
        return None
    tokens = decode(market.get("clobTokenIds")) or []
    outcomes = decode(market.get("outcomes")) or []
    schedule = market.get("feeSchedule") or {}
    if len(tokens) != 2 or set(outcomes) != {"Yes", "No"}:
        return None
    if market.get("feesEnabled") and "rate" not in schedule:
        return None
    return dict(event=event["slug"], slug=market["slug"], condition=market["conditionId"],
                rate=schedule.get("rate", 0) if market.get("feesEnabled") else 0,
                exponent=schedule.get("exponent", 1), **{
                    side.lower(): token for side, token in zip(outcomes, tokens)
                })


def crypto_claim(event, market):
    slug = event["slug"]
    asset = next((symbol for name, symbol in ASSETS.items()
                  if slug.startswith((f"{name}-above-on-", f"what-price-will-{name}-hit-"))), None)
    if not asset:
        return None
    description = market["description"].lower().replace("–", "-")
    if not re.search(rf"binance.*?{asset.lower()}/usdt", description, flags=re.S):
        return None
    bounds = interval(slug, description, market)
    label = re.fullmatch(r"([↑↓]?)\s*\$?([\d,.]+)", (market.get("groupItemTitle") or "").strip())
    if not bounds or not label:
        return None
    arrow, strike = label.groups()
    if arrow == "↑" and "high" in description and "equal to or greater than" in description:
        kind = "high"
    elif arrow == "↓" and "low" in description and "equal to or lower than" in description:
        kind = "low"
    elif not arrow and "-above-on-" in slug and '"close" price higher than' in description:
        kind = "close"
    else:
        return None
    return (asset, kind, float(strike.replace(",", "")), *bounds)


def implies(a, b):
    asset_a, kind_a, strike_a, start_a, end_a = a
    asset_b, kind_b, strike_b, start_b, end_b = b
    if asset_a != asset_b or not (start_b <= start_a < end_a <= end_b):
        return False
    if kind_b == "high" and kind_a in ("close", "high"):
        return strike_a >= strike_b
    return kind_a == kind_b == "low" and strike_a <= strike_b


def discover():
    with ThreadPoolExecutor(5) as pool:
        queries = [pool.submit(request, GAMMA+"/events", params=dict(
            closed="false", active="true", order="volume24hr", ascending="false",
            tag_slug="crypto", limit=100, offset=offset,
        )) for offset in (0, 100)]
        exact = [pool.submit(request, GAMMA+"/events/slug/"+slug) for slug in (*FED, *EXAMPLES)]
        rows = [e for item in queries for e in item.result()] + [item.result() for item in exact]
    events = {e["slug"]: e for e in rows}
    claims, markets = [], {}
    for event in events.values():
        for market in event["markets"]:
            row = leg(event, market)
            if row is None:
                continue
            if event["slug"] in FED:
                markets[row["slug"]] = (row, market)
            signature = crypto_claim(event, market)
            if signature:
                claims.append((row, signature))
    pairs = [
        dict(family=condition[0], stronger=source, broader=dest, proof="contained price window")
        for source, condition in claims for dest, consequence in claims
        if source["event"] != dest["event"] and implies(condition, consequence)
    ]
    annual = next((row for row, m in markets.values()
                   if row["event"] == FED[2] and m.get("groupItemTitle") == "0 (0 bps)"
                   and "emergency rate hikes" in m["description"].lower()
                   and "1–24 bps" in m["description"]), None)
    any_hike = next((row for row, m in markets.values()
                     if row["event"] == FED[1] and "inclusive of any rate hike announced" in m["description"]
                     and "upper bound" in m["description"]), None)
    for row, m in markets.values():
        title = m.get("groupItemTitle") or ""
        rule = m["description"]
        relevant = (
            row["event"] == FED[0] and title.endswith("increase")
            and "upper bound" in rule and "December 8-9, 2026" in rule
            or row["event"] == FED[3] and title.startswith("Hike-")
            and "December 8 to 9, 2026" in rule
            and "new upper bound of the target federal funds rate is higher" in rule
        )
        if relevant and any_hike:
            pairs.append(dict(family="Fed", stronger=row, broader=any_hike,
                              proof="A qualifying December meeting hike counts in the broader window."))
        if relevant and annual:
            # In this pair the implied leg is No on zero hikes.
            pairs.append(dict(family="Fed", stronger=row, broader=annual, broader_side="no",
                              proof="A qualifying December meeting hike rules out zero hikes in 2026."))
    used = {p[side]["slug"] for p in pairs for side in ("stronger", "broader")}
    rule_text = {m["slug"]: m["description"] for event in events.values()
                 for m in event["markets"] if m["slug"] in used}
    return pairs, rule_text


def weather_bound(market, bound):
    label = (market.get("groupItemTitle") or "").replace("−", "-")
    match = re.fullmatch(r"(-?\d+)(?:[-–](-?\d+))?°([CF])(?: or (below|higher|lower|above))?", label)
    if not match:
        return None
    low, high, unit, tail = match.groups()
    if (bound == "min" and tail in ("below", "lower")
            or bound == "max" and tail in ("higher", "above")):
        return None
    return unit, int((high or low) if bound == "max" else low)


def weather_pairs():
    rows = request(GAMMA+"/events", params=dict(
        closed="false", active="true", order="volume24hr", ascending="false",
        tag_slug="weather", limit=100,
    ))
    by_slug = {row["slug"]: row for row in rows}
    highs = [row for row in rows if row["slug"].startswith("highest-temperature-in-")]
    with ThreadPoolExecutor(6) as pool:
        probes = {
            slug: pool.submit(request, GAMMA+"/events/slug/"+slug)
            for row in highs
            for slug in [row["slug"].replace("highest-", "lowest-", 1)]
            if slug not in by_slug
        }
        for slug, probe in probes.items():
            try:
                by_slug[slug] = probe.result()
            except Exception as exc:
                # An unlisted same-city/date low cannot form a pair.
                if "404" not in str(getattr(exc, "stderr", "")):
                    raise
    output = []
    for hi in highs:
        lo = by_slug.get(hi["slug"].replace("highest-", "lowest-", 1))
        if not lo:
            continue
        for a in hi["markets"]:
            ra = a.get("description", "").lower()
            max_bound = weather_bound(a, "max")
            if not max_bound or not all(term in ra for term in (
                "rounded to the nearest whole degree", "routine observation",
                "this market will resolve to the lowest bracket",
            )):
                continue
            for b in lo["markets"]:
                min_bound = weather_bound(b, "min")
                if not min_bound or min_bound[0] != max_bound[0] or min_bound[1] <= max_bound[1]:
                    continue
                if ra.replace("highest", "lowest") != b.get("description", "").lower():
                    continue
                stronger, other = leg(hi, a), leg(lo, b)
                if stronger and other:
                    output.append(dict(family="Temperature", stronger=stronger, broader=other,
                                       broader_side="no", proof="Shared METAR rules. The highest "
                                       "temperature cannot be below the lowest. With no qualifying "
                                       "data, the low event settles to its lowest bucket, which is "
                                       "excluded as a leg in this screen."))
    slugs = {p[side]["slug"] for p in output for side in ("stronger", "broader")}
    return output, {m["slug"]: m["description"] for e in by_slug.values()
                    for m in e["markets"] if m["slug"] in slugs}


def capture(pairs):
    tokens = sorted({token for pair in pairs for token in
                    (pair["stronger"]["no"], pair["broader"][pair.get("broader_side", "yes")])})

    def batch(ids):
        result = request(BOOKS, body=[{"token_id": token} for token in ids])
        return time.time(), result

    books = {}
    with ThreadPoolExecutor(6) as pool:
        for stamp, items in pool.map(batch, (tokens[i:i+80] for i in range(0, len(tokens), 80))):
            for book in items:
                books[book["asset_id"]] = dict(book, received=stamp)
    return books


def price(pair, books, qty):
    legs = pair["stronger"], pair["broader"]
    sides = "no", pair.get("broader_side", "yes")
    b = [books.get(leg[side]) for leg, side in zip(legs, sides)]
    if any(not book or book["market"] != leg["condition"] for book, leg in zip(b, legs)):
        return None
    if abs(b[0]["received"]-b[1]["received"]) > 2:
        return None
    fills = [fill(book, leg, qty) for book, leg in zip(b, legs)]
    if not all(fills):
        return None
    all_in = [sum(item) for item in fills]
    return dict(pnl=round(qty-sum(all_in), 5), cost=round(sum(all_in), 5),
                leg_costs=all_in, both_orders_at_least_one_dollar=all(gross>=1 for gross,_ in fills),
                worst_one_leg_only_at_settlement=round(-max(all_in), 5))


def summarize(pairs, frames):
    rows = []
    for pair in pairs:
        result = {qty: [price(pair, books, qty) for books in frames] for qty in SIZES}
        rows.append(dict(pair, sizes=result))
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--weather", action="store_true")
    args = parser.parse_args()
    pairs, rules = weather_pairs() if args.weather else discover()
    print("pairs", Counter(p["family"] for p in pairs), flush=True)
    frames, times = [], []
    for index in range(5):
        frames.append(capture(pairs))
        times.append(datetime.now(timezone.utc).isoformat())
        print(index+1, len(frames[-1]), flush=True)
        if index < 4:
            time.sleep(12)
    base = ROOT / "outputs"
    output = dict(frame_times=times, rows=summarize(pairs, frames), rules=rules)
    suffix = "-weather" if args.weather else ""
    (base/f"linked-payout-screen{suffix}.json").write_text(json.dumps(output, indent=2) + "\n")
    with gzip.open(base/f"linked-payout-books{suffix}.json.gz", "wt") as stream:
        json.dump(frames, stream, separators=(",", ":"))


if __name__ == "__main__":
    main()
