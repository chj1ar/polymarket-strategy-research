"""Reprice candidates against depth, tick slippage and any number of missed legs."""

import argparse
import gzip
from itertools import accumulate
import json
import time
from datetime import datetime, timezone

from complete_baskets import ROOT, fill
from payoff_covers import collect


def details(legs, states, weights, books, units):
    quantities = [round(weight*units, 8) for weight in weights]
    snapshots = [books.get(leg[leg["side"]]) for leg in legs]
    if any(not book or book["market"] != leg["condition"]
           for book, leg in zip(snapshots, legs)):
        return dict(status="missing_book")
    stamps = [b["received"] for b in snapshots]
    if max(stamps)-min(stamps) > 2:
        return dict(status="quotes_more_than_two_seconds_apart")
    fills = [fill(book, leg, qty) for book, leg, qty in zip(snapshots, legs, quantities)]
    if not all(fills):
        return dict(status="insufficient_depth")
    flows = [[qty if leg["mask"] & (1 << i) else 0 for leg, qty in zip(legs, quantities)]
             for i in range(states)]
    floor = min(map(sum, flows))
    costs = [sum(fill) for fill in fills]
    cost = sum(costs)
    # For each settlement scenario and given number of fills, the worst
    # subset consists of the filled legs with the lowest individual P&Ls.
    worst_by_fills = [float("inf")] * (len(legs) + 1)
    for flow in flows:
        individual = sorted(payout - paid for payout, paid in zip(flow, costs))
        for filled, pnl in enumerate(accumulate(individual, initial=0)):
            worst_by_fills[filled] = min(worst_by_fills[filled], pnl)
    worst_by_misses = [round(pnl, 5) for pnl in reversed(worst_by_fills)]
    tick_stress = [
        fill(book, leg, qty, stress=float(book["tick_size"]))
        for book, leg, qty in zip(snapshots, legs, quantities)
    ]
    return dict(
        status="priced", floor=round(floor, 5), cost=round(cost, 5),
        floor_pnl=round(floor-cost, 5), one_tick_worse_on_each_leg_pnl=round(
            floor-sum(sum(item) for item in tick_stress), 5
        ),
        smallest_order_usd=round(min(gross for gross, fee in fills), 5),
        one_missing_worst_pnl=worst_by_misses[1],
        worst_pnl_by_missed_legs=dict(enumerate(worst_by_misses)),
        distinct_cashflows=len({sum(flow) for flow in flows}),
        best_state_payout=max(map(sum, flows)),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--replay", action="store_true", help="Reuse previously captured books.")
    args = parser.parse_args()
    folder = ROOT/"outputs"
    with gzip.open(folder/"less-obvious-linked-payouts-books.json.gz", "rt") as stream:
        evidence = json.load(stream)
    lp = json.loads((folder/"linked-payout-relaxation.json").read_text())
    all_legs, states, _ = evidence["families"]["fed"]
    solutions = {}
    for row in lp["result"]["fed"]:
        if row.get("best_possible_cost", 1) >= 1:
            continue
        key = tuple((w["market"], w["side"], w["shares"]) for w in row["weights"])
        solutions.setdefault(key, []).append(row["frame"])
    cover_sets = []
    for key, indices in solutions.items():
        legs = [next(leg for leg in all_legs if (leg["slug"], leg["side"]) == (slug, side))
                for slug, side, _ in key]
        weights = [weight for _, _, weight in key]
        cover_sets.append((legs, weights, indices))
    baskets = {str(i): (legs, None, []) for i, (legs, _, _) in enumerate(cover_sets)}
    fresh = []
    fresh_path = folder/"linked-payout-candidate-fresh-books.json.gz"
    if args.replay:
        with gzip.open(fresh_path, "rt") as stream:
            fresh = json.load(stream)
    elif baskets:
        for i in range(3):
            fresh.append((datetime.now(timezone.utc).isoformat(), collect(baskets)))
            if i < 2:
                time.sleep(7)
    results = []
    for legs, weights, indices in cover_sets:
        results.append(dict(
            legs=[dict(slug=leg["slug"], side=leg["side"], shares_per_payout_dollar=weight)
                  for leg, weight in zip(legs, weights)],
            historical=[dict(frame=i, **details(legs, states, weights, evidence["frames"][i], 4000))
                        for i in indices],
            fresh=[dict(at=at, **details(legs, states, weights, frame, 4000))
                   for at, frame in fresh],
        ))
    (folder/"linked-payout-candidate-recheck.json").write_text(
        json.dumps(dict(payout_target=4000, sets=results), indent=2)+"\n"
    )
    if not args.replay:
        with gzip.open(fresh_path, "wt") as stream:
            json.dump(fresh, stream, separators=(",", ":"))


if __name__ == "__main__":
    main()
