"""Test sequential entry, hedging and unwinding of archived two-leg signals."""

import json
from bisect import bisect_right
from collections import defaultdict
from itertools import groupby

import duckdb

from audit import BASE, ROOT, SCALE, ms
from pilot import rules


SIZES = (5, 25, 58)
DELAYS = (0, 25, 50, 100, 250, 1000)


def replay_market(game, pair, assets, start, end, root=ROOT, seeded=True, clock="receive"):
    ids = {pair[key] for key in ("moneyline", "spread")}
    ids.update(assets[token][0] for token in list(ids))
    names = {f"{token:064X}": token for token in ids}
    conditions = sorted({bytes.fromhex(assets[i][1]) for i in ids})
    hour = game["stop_utc"][11:13]
    slots = ",".join("?" for _ in conditions)
    feed, top, anchored = defaultdict(dict), {}, set()
    series = {}
    with duckdb.connect() as db:
        opening = db.execute(f"""
            select hex(asset_id), asks, (best_ask*10000)::int
            from read_parquet(?) where market in ({slots}) and book_source='snapshot'
            """, [str(root/f"{hour}-opening_state.parquet"), *conditions]).fetchall() if seeded else []
        for token_hex, asks, reported in opening:
            token = names[token_hex]
            feed[token] = {int(v["price"]*SCALE):float(v["size"]) for v in asks or [] if v["size"] > 0}
            top[token] = reported if reported is not None else min(feed[token], default=SCALE)
            anchored.add(token)
        timestamp = ("epoch_ms(timestamp)+recv_lag_ms+if(twin,twin_recv_delta_ns//1000000,0)"
                     if clock == "receive" else "epoch_ms(timestamp)")
        rows = db.execute(f"""
          with source as (
            select l.*,sequence,p.twin_seq_delta,p.twin_recv_delta_ns
            from read_parquet(?) l join read_parquet(?) p using (row_ordinal)
            where market in ({slots}) and event_type in ('price_change','best_bid_ask','book')
            and is_primary_copy
          )
          select {timestamp} as ts,
             hex(asset_id), twin, event_type, if(twin,bids,asks),
             if(twin,side='BUY',side='SELL'), (10000*if(twin,1-price,price))::int,
             size::double,(10000*if(twin,1-best_bid,best_ask))::int
          from source cross join (values(false),(true)) t(twin)
          where (not twin or mirror_dropped) and ts<=?
          order by ts,sequence::bigint+if(twin,twin_seq_delta,0),row_ordinal
          """, [str(root/f"{hour}.parquet"), str(root/f"{hour}-sports.nba.provenance.parquet"),
                 *conditions, end]).fetchall()
    for stamp, updates in groupby(rows, key=lambda r:r[0]):
        for _, name, twin, kind, levels, sell, price, size, reported in updates:
            token = names[name]
            if twin:
                token = assets[token][0]
            if kind == "book":
                feed[token] = {
                    (SCALE-int(level["price"]*SCALE) if twin else int(level["price"]*SCALE)):
                    float(level["size"]) for level in levels or [] if level["size"] > 0
                }
                anchored.add(token)
                top[token] = reported if reported is not None else min(feed[token], default=SCALE)
            elif kind == "price_change" and sell and price is not None:
                if size:
                    feed[token][price] = size
                else:
                    feed[token].pop(price, None)
            if reported is not None:
                top[token] = reported
        series[stamp] = {
            token: sorted((tick/SCALE, quantity) for tick, quantity in feed[token].items())
            if token in anchored and top.get(token) == min(feed[token], default=SCALE) else []
            for token in ids
        } if stamp >= start-1000 else {}
    return {ts:quotes for ts,quotes in series.items() if quotes}


def walk(levels, shares, rate):
    remain = shares
    gross = fee = 0
    for price, size in levels:
        if not 0 < price < 1:
            continue
        bought = min(remain, size)
        gross += bought * price
        fee += bought * rate * price * (1-price)
        remain -= bought
        if remain <= 1e-8:
            return gross, fee, price
    return None


def check(game, pair, assets, signal, series):
    times = sorted(series)

    def cost(token, at, size):
        index = bisect_right(times, at)-1
        levels = series[times[index]][token] if index >= 0 else []
        return walk(levels, size, assets[token][2])

    def total(order):
        return order[0]+order[1]

    a, b = pair["moneyline"], pair["spread"]
    a_wins = game["scores"][pair["team"]] > next(
        score for team, score in game["scores"].items() if team != pair["team"]
    )
    opponent = next(score for team, score in game["scores"].items() if team != pair["team"])
    b_wins = game["scores"][pair["team"]]-opponent < pair["min_margin"]
    wins = {a:a_wins, b:b_wins}
    out = []
    for qty in SIZES:
        original = {token:cost(token, signal, qty) for token in (a,b)}
        if any(order is None or order[0] < 1 for order in original.values()):
            continue
        edge = qty-sum(total(order) for order in original.values())
        if edge <= 1e-8:
            continue
        for first, second in ((a,b),(b,a)):
            for delay in DELAYS:
                onset, later = signal+delay, signal+2*delay
                order = cost(first, onset, qty)
                row = dict(shares=qty, delay_per_leg_ms=delay,
                           first="moneyline" if first==a else "spread",
                           quoted_floor_pnl=round(edge, 6))
                if not order or order[2] > original[first][2]+1e-8 or order[0]<1:
                    out.append(dict(row, status="entry_misses"))
                    continue
                hedge = cost(second, later, qty)
                first_paid = total(order)
                hold_pnl = qty*wins[first]-first_paid
                exit_book = cost(assets[first][0], later+delay, qty)
                # Selling the held side at the bid is economically equivalent
                # to buying its complement at the ask and merging the pair.
                unwind = qty-total(exit_book)-first_paid if exit_book else None
                row.update(hedge_floor_pnl=round(qty-first_paid-total(hedge),6) if hedge else None,
                           unwind_pnl=round(unwind,6) if unwind is not None else None,
                           hold_pnl_at_settlement=round(hold_pnl,6),
                           hold_worst_pnl=round(-first_paid,6))
                if hedge and hedge[0]>=1 and row["hedge_floor_pnl"] > 0:
                    out.append(dict(row,status="profitable_hedge_displayed"))
                else:
                    out.append(dict(row,status="second_leg_misses_profit_limit"))
    return out


def main():
    games = json.loads((BASE/"polymarket-nba-linked-pilot.json").read_text())["games"]
    audit = json.loads((BASE/"nba-linked-audit-merged.json").read_text())
    result = []
    for game, checked in zip(games, audit):
        assert game["game"]==checked["game"]
        assets,pairs,_ = rules(json.loads((ROOT/(game["espn_event"]+"-gamma.json")).read_text()))
        by_market = {p["market"]:p for p in pairs}
        signals = sorted((run["start"], row["market"], run["end"]-run["start"])
                         for row in checked["pairs"] for run in row["runs"].get("sweep", []))
        if not signals:
            continue
        # One attempt per game, at the first known signal, with both entry orders
        # treated as counterfactual alternatives rather than different trades.
        start, slug, duration = signals[0]
        pair = by_market[slug]
        series = replay_market(game, pair, assets, start, min(start+3200,ms(game["stop_utc"])))
        result.append(dict(game=game["game"], market=slug, start_ms=start, quoted_window_ms=duration,
                           results=check(game,pair,assets,start,series)))
    out = dict(games_scanned=len(games), pairs_screened=sum(len(g["pairs"]) for g in audit),
               signals=result)
    (BASE/"nba-sequential-execution-replay.json").write_text(json.dumps(out,indent=2)+"\n")


if __name__ == "__main__":
    main()
