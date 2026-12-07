"""Check two- and three-leg No portfolios in archived Polymarket US temperature."""

from collections import Counter
from itertools import combinations
import json
from math import fsum

import duckdb

from distinct_strategies import ROOT, load_inputs, sampled_quotes, validate_basket
from test_crossing import fee


def main():
    events = json.loads((ROOT/"us_quotes.json").read_text())["days"]
    tape_days = {p.stem for p in (ROOT/"tape").glob("*.parquet")}
    with duckdb.connect(config={"threads": 4}) as db:
        load_inputs(db,events)
        grid, rows = sampled_quotes(db,events)
        candidates = {2:[], 3:[]}
        stages = {2:Counter(),3:Counter()}
        for event,stamp,slugs,_,bids,times in rows:
            levels = [(slug,1-bid,ts) for slug,bid,ts in zip(slugs,bids,times)
                      if bid is not None and 0<bid<1]
            for n in (2,3):
                for legs in combinations(levels,n):
                    ids,prices,clocks = zip(*legs)
                    if max(clocks)-min(clocks)>10:
                        continue
                    stages[n]["complete_price_snapshots"] += 1
                    edge = n-1-fsum(p+fee(p)/10 for p in prices)
                    if edge <= 1e-8:
                        continue
                    row = validate_basket(db,"all_no",event,stamp,ids,prices,clocks,edge,tape_days)
                    candidates[n].append(row)
                    stages[n]["positive_snapshots"] += 1
                    stages[n]["repeated_near_entry_quotes"] += row["persists"]
                    stages[n]["all_legs_trade_at_limit_or_better"] += row["tape_supported"] is True
                    stages[n]["covered_by_tape"] += row["tape_supported"] is not None
                    stages[n]["one_cent_stress_survivors"] += row["edge_with_one_cent_slippage_per_leg"] > 0
    out = dict(
        station_days=len(events), grid_size=len(grid), shares=10, duration="July–September 2026",
        statistics=stages, positives=candidates,
    )
    (ROOT.parents[1]/"outputs"/"short-temperature-basket-replay.json").write_text(
        json.dumps(out,indent=2)+"\n")


if __name__ == "__main__":
    main()
