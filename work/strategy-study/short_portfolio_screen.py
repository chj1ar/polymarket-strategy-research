"""Read-only screen of short portfolios and their exposure after an incomplete fill."""

from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from itertools import combinations
import json
import re
import time

from complete_baskets import GAMMA, ROOT, fill
from complete_baskets import request, temperature_partition
from linked_payouts import crypto_claim, implies, leg
from payoff_covers import collect


TAGS = ("politics", "sports", "economy", "pop-culture", "finance", "weather",
        "science", "crypto")
SIZES = (5, 10, 25, 50, 100)


def discover():
    def fetch(tag):
        return tag, request(GAMMA+"/events", params=dict(
            closed="false", active="true", tag_slug=tag, order="volume24hr",
            ascending="false", limit=40,
        ))

    events, event_tags = {}, defaultdict(set)
    with ThreadPoolExecutor(6) as pool:
        for tag, rows in pool.map(fetch, TAGS):
            for e in rows:
                events[e["slug"]] = e
                event_tags[e["slug"]].add(tag)
    family = defaultdict(list)
    claims = []
    groups = {}
    for key, e in events.items():
        group = e.get("negRiskMarketID")
        exact_weather = not group and e["slug"].startswith((
            "highest-temperature-in-", "lowest-temperature-in-"
        )) and temperature_partition(e)
        answers = []
        markets = sorted(e["markets"], key=lambda m: (
            -float(m.get("volume24hr") or 0), -float(m.get("volumeNum") or 0), m["slug"]
        ))
        for market in markets:
            item = leg(e, market)
            if item is None:
                continue
            claim = crypto_claim(e, market)
            if claim:
                claims.append((item, claim))
            if not e.get("negRisk") or not market.get("negRisk") or market.get("negRiskOther"):
                continue
            if not ((group and market.get("negRiskMarketID") == group) or exact_weather):
                continue
            title = (market.get("groupItemTitle") or "").strip()
            if not title or re.search(r"^(other|placeholder|unnamed)(\b|$)", title, re.I):
                continue
            answers.append(dict(item, side="no"))
        if len(answers) >= 2:
            groups[key] = dict(tags=sorted(event_tags[key]), eligible_members=len(answers),
                               sampled_members=min(len(answers),16))
            answers = answers[:16]
            for n in (2, 3):
                family["mutually_exclusive_no"].extend((list(combo), n-1)
                                                       for combo in combinations(answers,n))
    for a, x in claims:
        for b, y in claims:
            if a["event"] != b["event"] and implies(x,y):
                family["cross_event_crypto"].append(([dict(a,side="no"), dict(b,side="yes")],1))
    return dict(family), groups


def token(row):
    return row[row["side"]]


def position_key(combo):
    return tuple(token(row) for row in combo)


def scan(families, groups):
    unique = {token(row):row for candidates in families.values() for combo,_ in candidates for row in combo}
    plans = {"sample": (list(unique.values()), None, [])}
    registers = {family:list(candidates) for family,candidates in families.items()}
    stats = {family:{size:Counter() for size in SIZES} for family in families}
    best = {family:{size:None for size in SIZES} for family in families}
    positive = defaultdict(list)
    times = []
    timeline = []
    for index in range(7):
        started = time.monotonic()
        books = collect(plans)
        timeline.append(books)
        times.append(datetime.now(timezone.utc).isoformat())
        prices = {}
        for identifier, row in unique.items():
            book = books.get(identifier)
            if book is None or book["market"] != row["condition"]:
                continue
            for size in SIZES:
                order = fill(book, row, size)
                if order:
                    prices[identifier, size] = (*order, book["received"])
        for family, candidates in registers.items():
            for combo,payout in candidates:
                ids = position_key(combo)
                for size in SIZES:
                    orders = [prices.get((identifier,size)) for identifier in ids]
                    if not all(orders) or max(r[2] for r in orders)-min(r[2] for r in orders)>2:
                        continue
                    counter = stats[family][size]
                    counter["priced"] += 1
                    cost = sum(gross+fee for gross,fee,_ in orders)
                    edge = size*payout-cost
                    cash = all(gross>=1-1e-8 for gross,_,_ in orders)
                    counter["each_leg_at_least_one_dollar"] += cash
                    if cash and (best[family][size] is None or edge>best[family][size]["floor_pnl"]):
                        best[family][size] = dict(floor_pnl=edge, position=[
                            (row["slug"],row["side"]) for row in combo], frame=index)
                    if edge <= 1e-5:
                        continue
                    counter["positive"] += 1
                    counter["positive_cash_gate"] += cash
                    counter["positive_material_cash_gate"] += (
                        cash and edge>=.25 and edge>=.01*cost
                    )
                    worst_one_leg_left = max(gross+fee for gross,fee,_ in orders)
                    one_ticks = [fill(books[i], row, size, stress=float(books[i]["tick_size"]))
                                 for i,row in zip(ids,combo)]
                    positive[family,ids,size].append(dict(
                        frame=index, cost=round(cost,6), floor_pnl=round(edge,6),
                        one_tick_pnl=round(size*payout-sum(sum(x) for x in one_ticks),6),
                        cash_gate=cash, smallest_hold_risk=round(min(g+f for g,f,_ in orders),6),
                        one_filled_leg_max_hold_loss=round(worst_one_leg_left,6),
                    ))
        print("frame",index+1,"books",len(books),"signals",sum(map(len,positive.values())),flush=True)
        if index<6:
            time.sleep(max(0,8-(time.monotonic()-started)))
    out = dict(
        times=times, groups=groups, families={k:len(v) for k,v in families.items()},
        statistics=stats, best_cash_gated=best, positives=[
            dict(family=family, shares=size, sequence=rows, position=[
                (unique[i]["slug"],unique[i]["side"]) for i in ids
            ]) for (family,ids,size),rows in positive.items()
        ],
    )
    for (family, ids, size), rows in positive.items():
        ordered = [unique[i] for i in ids]
        floor = size*(len(ids)-1 if family=="mutually_exclusive_no" else 1)
        for row in rows:
            i = row["frame"]
            books = timeline[i]
            takes = {token(leg):fill(books[token(leg)],leg,size) for leg in ordered}
            sequence = sorted(ordered,key=lambda leg:sum(takes[token(leg)]))
            spent = 0.0
            hold_losses = []
            for k, leg in enumerate(sequence[:-1]):
                spent += sum(takes[token(leg)])
                payout = max(k,0)*size if family=="mutually_exclusive_no" else 0
                hold_losses.append(max(0,spent-payout))
            row["cheapest_first_stop_worst_hold_loss"] = round(max(hold_losses),6)
            if i+1 == len(timeline):
                continue
            following = timeline[i+1]
            if any(token(leg) not in following or following[token(leg)]["market"]!=leg["condition"]
                   for leg in sequence):
                continue
            remaining = [fill(following[token(leg)],leg,size) for leg in sequence[1:]]
            first = sequence[0]
            first_cost = sum(takes[token(first)])
            out_order = fill(following[token(first)],first,size,sell=True)
            row["after_first_leg_hedge_next_frame_pnl"] = (
                round(floor-first_cost-sum(sum(x) for x in remaining),6)
                if all(remaining) else None
            )
            row["after_first_leg_unwind_next_frame_pnl"] = (
                round(out_order[0]-out_order[1]-first_cost,6) if out_order else None
            )
    return out


def main():
    families, groups = discover()
    print("groups",len(groups),"families",{k:len(v) for k,v in families.items()},flush=True)
    BASE = ROOT/"outputs"
    out = scan(families,groups)
    (BASE/"short-portfolio-candidate-screen.json").write_text(json.dumps(out,indent=2)+"\n")


if __name__ == "__main__":
    main()
