"""Lower-bound the cost of buying a payout floor with arbitrary leg weights."""

import gzip
import json

import numpy as np
from scipy.optimize import linprog

from complete_baskets import ROOT, fill, levels


def main():
    folder = ROOT/"outputs"
    with gzip.open(folder/"less-obvious-linked-payouts-books.json.gz", "rt") as stream:
        data = json.load(stream)
    result = {}
    follow_up = []
    for label, (legs, states, _) in data["families"].items():
        payout = np.array([[(leg["mask"] >> state) & 1 for leg in legs]
                           for state in range(states)], dtype=float)
        payout = np.unique(payout, axis=0)
        frames = []
        for index, book_map in enumerate(data["frames"]):
            selected, prices, received = [], [], []
            for i, leg in enumerate(legs):
                book = book_map.get(leg[leg["side"]])
                if not book or book["market"] != leg["condition"]:
                    continue
                asks = levels(book, "asks")
                if not asks:
                    continue
                price, _ = asks[0]
                cost = price + leg["rate"]*(price*(1-price))**leg["exponent"]
                selected.append(i)
                prices.append(cost)
                received.append(book["received"])
            if not prices or max(received)-min(received) > 2:
                continue
            solved = linprog(prices, A_ub=-payout[:, selected],
                             b_ub=-np.ones(len(payout)), bounds=(0, None),
                             method="highs")
            if not solved.success:
                frames.append(dict(frame=index, feasible=False, solver_status=solved.message))
                continue
            weights = [
                dict(event=legs[i]["event"], market=legs[i]["slug"],
                     side=legs[i]["side"], shares=round(float(amount), 8))
                for i, amount in zip(selected, solved.x) if amount > 1e-8
            ]
            frames.append(dict(frame=index, feasible=True, best_possible_cost=round(float(solved.fun), 8),
                               events=len({w["event"] for w in weights}), weights=weights))
            if solved.fun < 1-1e-5:
                used = [(i, float(amount)) for i, amount in zip(selected, solved.x) if amount > 1e-8]
                depth_rows = []
                for units in (20, 40, 100, 200, 400, 1000, 2000, 4000, 8000):
                    orders = []
                    for i, amount in used:
                        leg = legs[i]
                        book = book_map[leg[leg["side"]]]
                        execution = fill(book, leg, round(amount*units, 8))
                        if execution is None:
                            break
                        orders.append(execution)
                    if len(orders) != len(used):
                        depth_rows.append(dict(payout_target=units, available_depth=False))
                        continue
                    quantities = np.asarray([round(amount*units, 8) for _, amount in used])
                    payouts = payout[:, [i for i, _ in used]]*quantities
                    floor = float(payouts.sum(axis=1).min())
                    costs = np.asarray([gross+fee for gross, fee in orders])
                    omit = [
                        float((payouts.sum(axis=1)-payouts[:, i]).min() - (costs.sum()-costs[i]))
                        for i in range(len(orders))
                    ]
                    depth_rows.append(dict(
                        payout_target=units, available_depth=True, cost=round(float(costs.sum()), 5),
                        floor_pnl=round(floor-float(costs.sum()), 5),
                        min_order_dollars=round(min(gross for gross, _ in orders), 5),
                        one_leg_missing_worst_pnl=round(min(omit), 5),
                    ))
                follow_up.append(dict(family=label, frame=index, prices=depth_rows))
        result[label] = frames
    method = ("Linear-program lower bound for a $1 minimum payout. Allows arbitrary "
              "fractional shares, unlimited supply at the best ask, no minimum order, "
              "and portfolios in a single event. Continuous fee approximation. "
              "An apparent gain is only a candidate and needs a depth/size check.")
    (folder/"linked-payout-relaxation.json").write_text(
        json.dumps(dict(method=method, result=result, candidate_depth=follow_up), indent=2)+"\n"
    )


if __name__ == "__main__":
    main()
