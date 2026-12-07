"""Check archival CPI baskets and leg risk on the US Miami near-miss."""

import json
from pathlib import Path

import duckdb

from complete_baskets import ROOT, evaluate


def load(name):
    return json.loads((ROOT / "outputs" / name).read_text())


def cpi_baskets():
    panel = load("polymarket-cpi-screen.json")["panel"]
    rows = []
    for release in panel:
        market = json.loads((ROOT / "work" / "cpi" / (release["slug"] + ".json")).read_text())
        legs = []
        frames = [dict(received=0, books={}), dict(received=30, books={})]
        for item in market["markets"]:
            yes, no = json.loads(item["clobTokenIds"])
            label = item["groupItemTitle"]
            cond = item["conditionId"]
            legs.append(dict(yes=yes, no=no, condition=cond,
                             exponent=1, rate=.05 if item.get("feesEnabled") else 0))
            for side, token in (("yes", yes), ("no", no)):
                for frame, suffix in zip(frames, ("", "_30s")):
                    quote = release["buckets"][label].get(side + suffix)
                    if quote:
                        frame["books"][token] = dict(
                            market=cond, neg_risk=True, min_order_size=item.get("orderMinSize") or 5,
                            request_start=frame["received"], request_end=frame["received"],
                            asks=[dict(price=quote["ask"], size=quote["ask_size"])]
                            if quote["ask"] and quote["ask_size"] else [],
                            bids=[dict(price=quote["bid"], size=quote["bid_size"])]
                            if quote["bid"] and quote["bid_size"] else [],
                        )
        for qty in (5, 10, 25, 50, 100):
            for side in ("yes", "no"):
                row = evaluate(dict(legs=legs), side, qty, *frames)
                rows.append(dict(release=release["release"], side=side, shares=qty, **row))
    return rows


def us_near_miss():
    screen = load("temperature-distinct-strategies.json")["basket_screen"]["results"]
    case, = [item for item in screen["all_no"]["candidates"] if item["tape_supported"]]
    day = "2026-07-14"
    shares = 10
    quote_path = ROOT / "work/strategy-study/data/quotes" / f"dt={day}" / "*.parquet"
    from sys import path
    path.insert(0, str(ROOT / "work/intraday"))
    from test_crossing import fee

    def cost(price):
        return round(shares*price + fee(price), 2)

    fills = [cost(leg["limit"]) for leg in case["legs"]]
    later = []
    with duckdb.connect() as db:
        for leg in case["legs"]:
            row = db.execute("""
                select epoch(timezone('America/New_York', ts)) as stamp, bid, ask
                from read_parquet(?) where slug = ? and stamp between ? + 30 and ? + 150
                    and (bid is null or ask is null or bid <= ask)
                order by stamp limit 1
                """, [str(quote_path), leg["slug"], case["stamp"], case["stamp"]]).fetchone()
            later.append(dict(slug=leg["slug"], no_ask=1-row[1] if row and row[1] else None,
                              quote_time=row[0] if row else None))
    full_pnl = case["edge_per_basket"]*shares
    return dict(
        event=case["event"], shares=shares, full_pnl=full_pnl,
        entry_capital=round(sum(fills), 2), later_ask_by_leg=later,
        worst_one_missing_held_pnl=round(full_pnl-shares+min(fills), 2),
        full_pnl_at_later_asks=round((len(fills)-1)*shares -
                                   sum(cost(r["no_ask"]) for r in later), 2)
        if all(r["no_ask"] is not None for r in later) else None,
    )


if __name__ == "__main__":
    result = dict(
        method="CPI uses top-of-book size at paired archived decision times and the "
               "historical fee assumption from the CPI study. The US partial-fill "
               "calculation assumes one leg misses and the remaining legs settle.",
        international_cpi=cpi_baskets(),
        us_near_miss=us_near_miss(),
    )
    (ROOT / "outputs" / "cross-category-basket-history.json").write_text(
        json.dumps(result, indent=2) + "\n"
    )
