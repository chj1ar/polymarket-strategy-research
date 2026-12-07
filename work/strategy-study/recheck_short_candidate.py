"""Replicate a named two-leg quote and find the most profitable displayed size."""

import gzip
import json
from datetime import datetime, timezone
from itertools import accumulate
from math import ceil, floor
import time

from complete_baskets import GAMMA, ROOT, fill, levels, request
from linked_payouts import crypto_claim, implies, leg
from payoff_covers import collect


EVENTS = ("what-price-will-ethereum-hit-in-december-2026",
          "what-price-will-ethereum-hit-before-2027")
MARKETS = ("will-ethereum-reach-3000-in-december-2026",
           "will-ethereum-reach-3000-by-december-31-2026-from-june-8")


def candidate():
    rows, metadata, claims = [], [], []
    for e,s,side in zip(EVENTS,MARKETS,("no","yes")):
        group = request(GAMMA+"/events/slug/"+e)
        market = next(m for m in group["markets"] if m["slug"] == s)
        rows.append(dict(leg(group,market),side=side))
        claims.append(crypto_claim(group,market))
        metadata.append(market["description"])
    assert implies(*claims)
    return rows,metadata


def price(rows,books,qty):
    book_pair = [books.get(r[r["side"]]) for r in rows]
    if any(b is None or b["market"]!=r["condition"] for b,r in zip(book_pair,rows)):
        return None
    if abs(book_pair[0]["received"]-book_pair[1]["received"])>2:
        return None
    orders = [fill(b,r,qty) for b,r in zip(book_pair,rows)]
    if not all(orders) or min(o[0] for o in orders)<1-1e-8:
        return None
    stress = [fill(b,r,qty,stress=float(b["tick_size"])) for b,r in zip(book_pair,rows)]
    first = min(range(2),key=lambda i:sum(orders[i]))
    sale = fill(book_pair[first],rows[first],qty,sell=True)
    cost = sum(map(sum,orders))
    return dict(qty=qty,cost=round(cost,6),profit_floor=round(qty-cost,6),
                tick_stress_profit=round(qty-sum(map(sum,stress)),6),
                cheap_leg_held_max_loss=round(sum(orders[first]),6),
                same_snapshot_unwind_pnl=round(sale[0]-sale[1]-sum(orders[first]),6)
                    if sale else None)


def main():
    rows,rules = candidate()
    base = ROOT/"outputs"
    results,frames = [],[]
    for index in range(4):
        books = collect({"pair": (rows,None,[])})
        stamp = datetime.now(timezone.utc).isoformat()
        frames.append(books)
        book_pair = [books.get(r[r["side"]]) for r in rows]
        if all(book_pair):
            points = {100}
            for book in book_pair:
                asks = levels(book,"asks")
                points.add(ceil(float(book["min_order_size"])))
                if asks:
                    points.add(ceil(1/asks[0][0]))
                for cut in accumulate(size for _,size in asks):
                    points.update((floor(cut),ceil(cut)))
            priced = [p for qty in sorted(points) if qty>0 and (p:=price(rows,books,qty))]
            results.append(dict(at=stamp, hundred_shares=price(rows,books,100),
                       best_integer_breakpoint=max(priced,key=lambda p:p["profit_floor"],default=None),
                       displayed_top_asks=[levels(b,"asks")[:3] for b in book_pair]))
        else:
            results.append(dict(at=stamp,missing_book=True))
        if index<3:
            time.sleep(7)
    (base/"short-eth-candidate-recheck.json").write_text(
        json.dumps(dict(results=results,legs=rows,rules=rules), indent=2)+"\n"
    )
    with gzip.open(base/"short-eth-candidate-recheck-books.json.gz","wt") as stream:
        json.dump(frames,stream,separators=(",",":"))


if __name__=="__main__":
    main()
