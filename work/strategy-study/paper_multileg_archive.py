"""Audit joint depth and quote persistence of prior multi-leg candidates."""

from bisect import bisect_right
from collections import Counter
from datetime import datetime
import gzip
import json
import sys

from complete_baskets import ROOT, fill, levels, valid_book


OUT = ROOT / "outputs"
DELAYS = (25, 50, 100, 250, 1000)


def read(name):
    path = OUT / name
    if name.endswith(".gz"):
        with gzip.open(path, "rt") as stream:
            return json.load(stream)
    return json.loads(path.read_text())


def worst_ask(book, qty):
    remaining = qty
    for price, size in levels(book, "asks"):
        remaining -= size
        if remaining <= 1e-8:
            return price
    return None


def next_depth(legs, quantities, original, future, floor):
    if any(book is None for book in original + future):
        return dict(status="missing")
    limits = [worst_ask(book, qty) for book, qty in zip(original, quantities)]
    costs = [fill(book, leg, qty) for leg, book, qty in zip(legs, future, quantities)]
    passed = [
        cost is not None and limit is not None
        and sum(size for price, size in levels(book, "asks") if price <= limit + 1e-9) >= qty - 1e-8
        for book, qty, limit, cost in zip(future, quantities, limits, costs)
    ]
    return dict(
        status="complete" if all(passed) else "incomplete",
        leg_limits=limits, legs_covered=sum(passed), leg_count=len(legs),
        repriced_floor_margin=round(floor - sum(map(sum, costs)), 6) if all(costs) else None,
    )


def coarse_international():
    out = {}
    fed = read("linked-payout-candidate-recheck.json")["sets"][0]
    fed_legs = read("less-obvious-linked-payouts-books.json.gz")["families"]["fed"][0]
    keys = [(leg["slug"], leg["side"]) for leg in fed["legs"]]
    legs = [next(leg for leg in fed_legs if (leg["slug"], leg["side"]) == key) for key in keys]
    fed_frames = read("linked-payout-candidate-fresh-books.json.gz")
    eth = read("short-eth-candidate-recheck.json")
    eth_frames = list(zip((x["at"] for x in eth["results"]), read("short-eth-candidate-recheck-books.json.gz")))
    for name, specs, basket, frames, floor in (
        ("fed", [l["shares_per_payout_dollar"] * 4000 for l in fed["legs"]], legs, fed_frames, 4000),
        ("eth", [100, 100], eth["legs"], eth_frames, 100),
    ):
        anchor = datetime.fromisoformat(frames[0][0])
        orig = [frames[0][1].get(leg[leg["side"]]) for leg in basket]
        out[name] = [dict(
            delay_seconds=(datetime.fromisoformat(stamp) - anchor).total_seconds(),
            **next_depth(basket, specs, orig, [books.get(leg[leg["side"]]) for leg in basket], floor),
        ) for stamp, books in frames[1:]]
    out["complete_outcome_baskets"] = {}
    for result, evidence in (
        ("cross-category-complete-baskets-retest", "cross-category-complete-baskets-retest-books"),
        ("cross-category-complete-baskets-next-volume", "cross-category-complete-baskets-next-volume-books"),
    ):
        data = read(evidence + ".json.gz")
        by_event = {event["slug"]: event["legs"] for event in data["events"]}
        report = read(result + ".json")
        assert all(abs(datetime.fromisoformat(stamp).timestamp() - frame["received"]) < .001
                   for stamp, frame in zip(report["frame_times_utc"], data["frames"]))
        hits = report["hits"]
        for signal in sorted(hits, key=lambda r: r["frame"]):
            k = signal["event"], signal["side"], signal["shares"]
            key = f"{k[0]}/{k[1]}/{k[2]}"
            if key in out["complete_outcome_baskets"]:
                continue
            event, side, qty = k
            i = signal["frame"]
            a, b = data["frames"][i:i+2]
            legs = by_event[event]
            books = [valid_book(a, leg, side) for leg in legs]
            later = [valid_book(b, leg, side) for leg in legs]
            out["complete_outcome_baskets"][key] = dict(
                passes_saved_minimum_order_filter=signal["gross_at_least_one_each"],
                delay_seconds=b["received"] - a["received"],
                **next_depth(legs, [qty] * len(legs), books, later,
                             qty if side == "yes" else qty * (len(legs) - 1)),
            )
    return out


def historical_weather():
    variants = dict(read("temperature-distinct-strategies.json")["basket_screen"]["results"])
    subsets = read("short-temperature-basket-replay.json")["positives"]
    candidates = {k: v["candidates"] for k, v in variants.items()}
    candidates.update(two_no=subsets["2"], three_no=subsets["3"])
    sys.path.insert(0, str(ROOT / "work" / "intraday"))
    import duckdb
    from distinct_strategies import ROOT as WEATHER, load_inputs

    events = json.loads((WEATHER / "us_quotes.json").read_text())["days"]
    out = {}
    with duckdb.connect(config={"threads": 4}) as db:
        load_inputs(db, events)
        for variant, records in candidates.items():
            out[variant] = {}
            for minimum in (.01, .25):
                first = {}
                for row in sorted(records, key=lambda r: r["stamp"]):
                    if row["edge_per_basket"] * 10 >= minimum and row["quote_span_seconds"] <= 10:
                        first.setdefault(row["event"], row)
                counts = Counter()
                for row in first.values():
                    counts["signals"] += 1
                    start = row["stamp"]
                    column = "ask" if variant == "all_yes" else "1-bid"
                    quotes = [db.execute(f"""
                        select stamp, {column} from quotes
                        where slug=? and stamp between ?+30 and ?+150
                        order by stamp limit 1
                    """, [leg["slug"], start, start]).fetchone() for leg in row["legs"]]
                    usable = (all(q and q[1] is not None and 0 < q[1] < 1 for q in quotes)
                              and max(q[0] for q in quotes)-min(q[0] for q in quotes) <= 10)
                    counts["usable_later_prices"] += usable
                    counts["all_prices_at_original_limits"] += usable and row["persists"]
                    counts["tape_covered"] += row["tape_supported"] is not None
                    counts["tape_supports_all"] += row["tape_supported"] is True
                out[variant][str(minimum)] = dict(counts)
    return out


def nba():
    sys.path.insert(0, str(ROOT / "work" / "nba-linked"))
    from sequential_replay import replay_market, rules, walk, ms, ROOT as NBA

    audits = read("nba-linked-audit-merged.json")
    games = read("polymarket-nba-linked-pilot.json")["games"]
    result = {}
    for game, audit in zip(games, audits):
        assets, pairs, _ = rules(json.loads((NBA / f"{game['espn_event']}-gamma.json").read_text()))
        signals = sorted((r["start"], leg["market"]) for leg in audit["pairs"]
                         for r in leg["runs"].get("sweep", []))
        if not signals:
            continue
        start, market = signals[0]
        pair = next(p for p in pairs if p["market"] == market)
        end = min(start + 3200, ms(game["stop_utc"]))
        series = replay_market(game, pair, assets, start, end)
        clocks = sorted(series)
        tokens = (pair["moneyline"], pair["spread"])
        game_results = {}
        for qty in (5, 58):
            def at(t, token):
                index = bisect_right(clocks, t) - 1
                return walk(series[clocks[index]][token], qty, assets[token][2]) if index >= 0 else None

            origin = [at(start, token) for token in tokens]
            if not all(fill and fill[0] >= 1 for fill in origin):
                continue
            edge = qty - sum(f[0]+f[1] for f in origin)
            if edge <= 0:
                continue
            paper = {}
            for order, steps in (("parallel", (1, 1)), ("moneyline_first", (1, 2)), ("spread_first", (2, 1))):
                paper[order] = {}
                for delay in DELAYS:
                    if start + max(steps) * delay > end:
                        paper[order][delay] = "outside_replay"
                        continue
                    later = [at(start + lead * delay, token) for lead, token in zip(steps, tokens)]
                    paper[order][delay] = ("complete" if all(
                        fill and fill[0] >= 1 and fill[2] <= base[2] + 1e-8
                        for fill, base in zip(later, origin)
                    ) and qty - sum(f[0]+f[1] for f in later) > 0 else "incomplete")
            game_results[qty] = dict(initial_floor_margin=round(edge, 6), fixed_limit_results=paper)
        result[game["game"]] = game_results
    return dict(games_screened=len(games), signals=result)


def main():
    data = dict(nba=nba(), coarse_international=coarse_international(),
                historical_temperature_price_only=historical_weather())
    (OUT / "multi-leg-archived-completion-checks.json").write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
