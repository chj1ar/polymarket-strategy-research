"""Trace price, public trades and incomplete-fill costs for short US baskets."""

from datetime import datetime, timezone
import json

import duckdb

from distinct_strategies import ARCHIVE, ROOT
from test_crossing import fee


def load(path):
    return json.loads(path.read_text())


def inspect(db, event, legs, stamp, n):
    day = datetime.fromtimestamp(stamp,timezone.utc).date().isoformat()
    source = ARCHIVE/f"dt={day}"/"*.parquet"
    tape = ROOT/"tape"/f"{day}.parquet"
    prices = []
    for leg in sorted(legs,key=lambda x:x["limit"]):
        name, cap = leg["slug"],leg["limit"]
        near = db.execute("""
            select epoch(timezone('America/New_York',ts)) as stamp, bid, ask from read_parquet(?)
            where slug=? and epoch(timezone('America/New_York',ts)) between ?-90 and ?+240
            order by stamp
            """,[str(source),name,stamp,stamp]).fetchall()
        prints = db.execute("""
            select ts,price,quantity from read_parquet(?) where symbol=?
            and ts between ? and ?+120 and price >= ?-1e-8 order by ts
            """,[str(tape),name,stamp,stamp,1-cap]).fetchall()
        next_quote = next(((t,b,a) for t,b,a in near if t>=stamp+30 and t<=stamp+150),None)
        prices.append(dict(
            slug=name,no_limit=cap,entry_cost=round(10*cap+fee(cap),2),
            qualifying_prints=[dict(offset_s=t-stamp,yes_print=p,quantity=q) for t,p,q in prints],
            quote_offsets=[dict(offset_s=t-stamp,yes_bid=b,yes_ask=a) for t,b,a in near],
            next_no_sell_price=1-next_quote[2] if next_quote and next_quote[2] else None,
        ))
    spent = 0
    loss = []
    for k,item in enumerate(prices[:-1]):
        spent += item["entry_cost"]
        loss.append(round(max(0,spent-10*k),2))
    first = prices[0]
    bid = first["next_no_sell_price"]
    return dict(
        event=event,stamp=stamp,legs=prices,leg_count=n,
        full_basket_floor_pnl=round(10*(n-1)-sum(x["entry_cost"] for x in prices),2),
        cheapest_first_max_loss_if_stopped_before_completion=max(loss),
        first_leg_next_quote_unwind_pnl=round(10*bid-fee(bid)-first["entry_cost"],2)
        if bid is not None else None,
        first_qualifying_print_span_s=round(max(x["qualifying_prints"][0]["offset_s"] for x in prices)
                                            - min(x["qualifying_prints"][0]["offset_s"] for x in prices),6),
    )


if __name__=="__main__":
    base = ROOT.parents[1]/"outputs"
    replay = load(base/"short-temperature-basket-replay.json")
    with duckdb.connect() as db:
        rows = [inspect(db,r["event"],r["legs"],r["stamp"],int(n))
                for n,events in replay["positives"].items() for r in events if r["tape_supported"]]
    (base/"short-temperature-basket-followup.json").write_text(
        json.dumps(rows,indent=2)+"\n"
    )
