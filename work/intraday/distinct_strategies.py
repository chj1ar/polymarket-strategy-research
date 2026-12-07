"""Screen synchronized baskets and received-observation trades on Polymarket US."""

from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta
import json
from math import fsum
from pathlib import Path
import re
from zoneinfo import ZoneInfo

import duckdb

from obs_fetch import SIX_HOUR, ZONES, rounded_f
from test_crossing import fee


ROOT = Path(__file__).resolve().parent
ARCHIVE = ROOT.parent / "strategy-study" / "data" / "quotes"
OUTPUT = ROOT.parents[1] / "outputs" / "temperature-distinct-strategies.json"
PRECISE = re.compile(r"(?:^| )T([01])(\d{3})[01]\d{3}(?= |$)")


def load_inputs(db, markets):
    db.execute("create table contracts (event varchar, day date, slug varchar)")
    db.executemany("insert into contracts values (?, ?, ?)", [
        (market["event"], market["day"], bucket["slug"])
        for market in markets for bucket in market["bins"]
    ])
    db.execute("""
        create table quotes as
        select c.slug, epoch(timezone('America/New_York', q.ts)) as stamp, q.bid, q.ask
        from read_parquet(?, hive_partitioning=true) q
        join contracts c on q.slug = c.slug and q.dt = c.day
        where q.bid is null or q.ask is null or q.bid <= q.ask
        """, [str(ARCHIVE / "**" / "*.parquet")])
    db.execute("create index quote_slug on quotes(slug)")
    db.execute("create table trades as select * from read_parquet(?)",
               [str(ROOT / "tape" / "*.parquet")])
    db.execute("create index trade_symbol on trades(symbol)")


def sampled_quotes(db, markets):
    db.execute("create table grid (event varchar, stamp bigint)")
    grid = []
    for market in markets:
        day = date.fromisoformat(market["day"])
        zone = ZoneInfo(ZONES[market["station"]])
        start = int(datetime.combine(day, time(8), zone).timestamp())
        grid.extend((market["event"], start + minute * 60) for minute in range(0, 841, 5))
    db.executemany("insert into grid values (?, ?)", grid)
    rows = db.execute("""
        with legs as (
            select g.event, g.stamp, c.slug,
                arg_max(struct_pack(bid := q.bid, ask := q.ask, stamp := q.stamp), q.stamp) as quote
            from grid g join contracts c using (event)
            left join quotes q on q.slug = c.slug
                and q.stamp between g.stamp - 90 and g.stamp
            group by g.event, g.stamp, c.slug
        )
        select event, stamp, list(slug order by slug), list(quote.ask order by slug),
            list(quote.bid order by slug), list(quote.stamp order by slug)
        from legs group by event, stamp order by event, stamp
        """).fetchall()
    return grid, rows


def baskets(db, markets):
    grid, rows = sampled_quotes(db, markets)
    results = {}
    cache_dates = {p.stem for p in (ROOT / "tape").glob("*.parquet")}
    for side in ("all_yes", "all_no"):
        complete = 0
        best = None
        eligible_events = set()
        candidates = []
        for event, stamp, slugs, asks, bids, timestamps in rows:
            levels = asks if side == "all_yes" else bids
            if any(price is None or not 0 < price < 1 for price in levels):
                continue
            prices = levels if side == "all_yes" else [1 - bid for bid in levels]
            complete += 1
            eligible_events.add(event)
            payout = 1 if side == "all_yes" else len(prices) - 1
            edge = payout - fsum(price + fee(price) / 10 for price in prices)
            if edge > 1e-8:
                candidates.append(validate_basket(
                    db, side, event, stamp, slugs, prices, timestamps, edge, cache_dates
                ))
            if best is None or edge > best["edge_per_basket"]:
                best = dict(event=event, stamp=stamp, edge_per_basket=round(edge, 8))
        results[side] = dict(complete_snapshots=complete, complete_events=len(eligible_events),
                             crossed_snapshots_after_fees=len(candidates),
                             crossed_events=len({r["event"] for r in candidates}),
                             close_timestamps=sum(r["quote_span_seconds"] <= 10 for r in candidates),
                             persist_at_original_limits=sum(r["persists"] for r in candidates),
                             close_timestamps_and_persist=sum(
                                 r["persists"] and r["quote_span_seconds"] <= 10 for r in candidates
                             ),
                             all_legs_have_tape_support=sum(r["tape_supported"] is True for r in candidates),
                             candidates_on_dates_with_tape=sum(
                                 r["tape_supported"] is not None for r in candidates
                             ),
                             best=best, candidates=candidates)
    return dict(grid_snapshots=len(grid), quote_max_age_seconds=90, results=results)


def validate_basket(db, side, event, stamp, slugs, prices, timestamps, edge, cache_dates):
    later = []
    volumes = []
    quotes_side = "ask" if side == "all_yes" else "1 - bid"
    trades_side = "price" if side == "all_yes" else "1 - price"
    observed_day = datetime.fromtimestamp(stamp, tz=ZoneInfo("UTC")).date().isoformat()
    has_tape = observed_day in cache_dates
    for slug, price in zip(slugs, prices):
        quote = db.execute(f"""
            select stamp, {quotes_side} from quotes
            where slug = ? and stamp between ? + 30 and ? + 150
            order by stamp limit 1
            """, [slug, stamp, stamp]).fetchone()
        later.append(quote)
        if has_tape:
            qty = db.execute(f"""
                select coalesce(sum(quantity), 0) from trades
                where symbol = ? and ts between ? and ? + 120 and {trades_side} <= ? + 1e-8
                """, [slug, stamp, stamp, price]).fetchone()[0]
            volumes.append(float(qty))
    persists = (
        all(q and q[1] is not None and 0 < q[1] <= p + 1e-8
            for q, p in zip(later, prices))
        and max(q[0] for q in later) - min(q[0] for q in later) <= 10
    )
    payout = 1 if side == "all_yes" else len(prices) - 1
    stressed = [min(price + .01, 1) for price in prices]
    stressed_edge = payout - fsum(price + fee(price) / 10 for price in stressed)
    return dict(event=event, stamp=stamp, quote_span_seconds=max(timestamps)-min(timestamps),
                edge_per_basket=round(edge, 8), persists=persists,
                edge_with_one_cent_slippage_per_leg=round(stressed_edge, 8),
                tape_supported=min(volumes) >= 10 if has_tape else None,
                legs=[
                    dict(slug=slug, limit=round(price, 8),
                         volume_at_limit_or_better=volumes[i] if has_tape else None)
                    for i, (slug, price) in enumerate(zip(slugs, prices))
                ])


def latest_crossings(markets):
    reports = defaultdict(list)
    for path in sorted((ROOT / "madis").glob("*.json")):
        for station, observed, received, raw in json.loads(path.read_text()):
            if observed <= received <= observed + 1800 and " COR " not in f" {raw} ":
                reports[station].append((received, observed, raw))
    for market in markets:
        zone = ZoneInfo(ZONES[market["station"]])
        day = date.fromisoformat(market["day"])
        # The CLI uses local standard time. The offset difference can be read at noon.
        local_noon = datetime.combine(day, time(12), zone)
        midnight = datetime.combine(day, time(), zone).timestamp() + local_noon.dst().total_seconds()
        stop = datetime.combine(day, time(22), zone).timestamp()
        bins = {b["slug"]: b for b in market["bins"] if b["high"] is not None}
        for received, observed, raw in sorted(set(reports[market["station"]])):
            if not midnight <= observed <= received < stop:
                continue
            remarks = raw.partition(" RMK ")[2]
            matches = [PRECISE.search(remarks)]
            if observed >= midnight + 6.5 * 3600:
                matches.append(SIX_HOUR.search(remarks))
            temperatures = [
                rounded_f(32 + 0.18 * int(hit[2]) * (-1 if hit[1] == "1" else 1))
                for hit in matches if hit
            ]
            if not temperatures:
                continue
            threshold = max(temperatures) - 2
            passed = [slug for slug, bucket in bins.items() if bucket["high"] <= threshold]
            for slug in passed:
                yield market, bins.pop(slug), received, threshold + 2


def observation_strategy(db, markets):
    coverage = Counter()
    details = []
    cache_dates = {p.stem for p in (ROOT / "tape").glob("*.parquet")}
    for market, bucket, received, reported in latest_crossings(markets):
        slug = bucket["slug"]
        coverage["first_detected_bucket_crossings"] += 1
        coverage["settlement_contradictions"] += bucket["yes"]
        quotes = db.execute("""
            select stamp, bid from quotes where slug = ? and stamp between ? + 60 and ? + 240
                order by stamp
            """, [slug, received, received]).fetchall()
        if not quotes:
            continue
        coverage["bucket_crossings_with_a_quote_row"] += 1
        priced = [(stamp, bid) for stamp, bid in quotes if bid is not None and 0 < bid < 1]
        if priced:
            coverage["bucket_crossings_with_a_priced_no_ask"] += 1
        quote = next(((stamp, bid) for stamp, bid in priced if bid >= 0.03 - 1e-8), None)
        if quote is None:
            continue
        coverage["bucket_crossings_with_no_ask_at_most_97c"] += 1
        stamp, bid = quote
        price = round(1 - bid, 8)
        utc_day = datetime.fromtimestamp(stamp, tz=ZoneInfo("UTC")).date().isoformat()
        supported = None
        if utc_day in cache_dates:
            quantity = db.execute("""
                select coalesce(sum(quantity), 0) from trades where symbol = ?
                    and ts between ? and ? + 120 and price >= ? - 1e-8
                """, [slug, stamp, stamp, bid]).fetchone()[0]
            supported = quantity >= 10
        details.append(dict(event=market["event"], station=market["station"],
                            date=market["day"], slug=slug, no_ask=price,
                            receipt=received, report_high=reported, quote=stamp,
                            won=not bucket["yes"], tape_supported=supported,
                            paper_pnl=round(10 * (1 - bucket["yes"] - price) - fee(price), 2)))
    # Pick the earliest qualifying quote for each event, independent of eventual outcome.
    one_per_event = {}
    for row in sorted(details, key=lambda r: (r["quote"], r["no_ask"], r["slug"])):
        one_per_event.setdefault(row["event"], row)
    selected = list(one_per_event.values())
    supported = [r for r in selected if r["tape_supported"]]
    return dict(coverage=dict(coverage), all_quotes=details, selected_events=len(selected),
                selected_dates=len({row["date"] for row in selected}),
                selected_with_tape=sum(row["tape_supported"] is not None for row in selected),
                selected_paper_pnl=round(fsum(row["paper_pnl"] for row in selected), 2),
                tape_supported_events=len(supported),
                tape_supported_paper_pnl=round(fsum(row["paper_pnl"] for row in supported), 2))


def main():
    markets = json.loads((ROOT / "us_quotes.json").read_text())["days"]
    with duckdb.connect(config={"threads": 4}) as db:
        load_inputs(db, markets)
        results = dict(
            venue="Polymarket US",
            station_days=len(markets),
            days=[min(m["day"] for m in markets), max(m["day"] for m in markets)],
            basket_screen=baskets(db, markets),
            observation_screen=observation_strategy(db, markets),
        )
    OUTPUT.write_text(json.dumps(results, indent=2) + "\n")


if __name__ == "__main__":
    main()
