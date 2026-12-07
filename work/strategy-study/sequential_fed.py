"""Find the minimum worst-case loss over all stop-on-first-miss orderings."""

import gzip
import json

from complete_baskets import ROOT, fill


def optimize(costs, payout_masks, shares):
    """Evaluate every filled subset, then choose a path through subsets."""
    n = len(costs)
    spent = [0.0]*(1 << n)
    risk = [0.0]*(1 << n)
    ceiling = [float("inf")]*(1 << n)
    leader = [None]*(1 << n)
    share_counts = [bin(mask).count("1") for mask in range(1 << n)]
    ceiling[0] = 0.0
    for mask in range(1, 1 << n):
        first_bit = mask & -mask
        spent[mask] = spent[mask ^ first_bit] + costs[first_bit.bit_length()-1]
        payout_floor = shares*min(share_counts[mask & winning] for winning in payout_masks)
        risk[mask] = max(0.0, spent[mask]-payout_floor)
        pending = mask
        while pending:
            bit = pending & -pending
            predecessor = mask ^ bit
            bound = max(ceiling[predecessor], risk[mask])
            if bound < ceiling[mask]:
                ceiling[mask], leader[mask] = bound, bit
            pending ^= bit
    state = (1 << n)-1
    order = []
    while state:
        bit = leader[state]
        order.append((bit.bit_length()-1, round(risk[state], 5)))
        state ^= bit
    return order[::-1], round(ceiling[-1], 5)


def main():
    folder = ROOT/"outputs"
    with gzip.open(folder/"less-obvious-linked-payouts-books.json.gz", "rt") as stream:
        original = json.load(stream)
    with gzip.open(folder/"linked-payout-candidate-fresh-books.json.gz", "rt") as stream:
        fresh = json.load(stream)
    portfolios = json.loads((folder/"linked-payout-candidate-recheck.json").read_text())["sets"]
    universe, states, _ = original["families"]["fed"]
    results = []
    for portfolio in portfolios:
        legs = [next(x for x in universe if x["slug"]==leg["slug"] and x["side"]==leg["side"])
                for leg in portfolio["legs"]]
        assert all(leg["shares_per_payout_dollar"] == .25 for leg in portfolio["legs"])
        masks = {sum(1 << i for i, leg in enumerate(legs) if leg["mask"] & (1 << s))
                 for s in range(states)}
        for at, frame in fresh:
            orders = [fill(frame[leg[leg["side"]]], leg, 1000) for leg in legs]
            if any(order is None for order in orders):
                continue
            costs = [sum(x) for x in orders]
            order, bound = optimize(costs, masks, 1000)
            results.append(dict(at=at, best_stop_on_first_miss_hold_loss=bound,
                                full_fill_floor_pnl=round(4000-sum(costs),5),
                                steps=[dict(leg=legs[i]["slug"], side=legs[i]["side"],
                                            worst_hold_loss_after_fill=loss)
                                       for i,loss in order]))
    (folder/"fed-sequential-execution-risk.json").write_text(
        json.dumps(dict(method="Exact optimum across all sequential orderings at each saved "
                               "initial quote. Stop at first full-order miss and hold the "
                               "remaining partial portfolio. Uses ordinary Fed settlement "
                               "states and fixed starting entry costs, and ignores quote "
                               "changes, unwind and fill probability.",
                        results=results), indent=2)+"\n"
    )


if __name__=="__main__":
    main()
