"""Compare first-only and repeat entry for six-Yes temperature baskets."""

from decimal import Decimal
from heapq import merge
from itertools import groupby
import json

from download_temperature_replay import HOLDOUT_CACHE, HOLDOUT_MANIFEST, ROOT
from replay_temperature_depth import MAX_AGE, OPEN, SHARES, amount, dollars, file_updates, utc_iso
from score_temperature_holdout import ns


OUT = ROOT / "outputs"
DELAYS = (250, 1000)
THRESHOLDS = (".01", ".25")
UNWIND_NS = 250_000_000
ZERO = Decimal(0)


class Book:
    def __init__(self):
        self.depth = {"asks": {}, "bids": {}}
        self.used = {"asks": {}, "bids": {}}
        self.stamp = 0
        self.open = False

    def update(self, row):
        self.stamp, _, state, _, bids, bid_sizes, asks, ask_sizes = row
        self.open = state == OPEN
        if not self.open:
            return set()
        additions = set()
        for side, prices, sizes in (("bids", bids, bid_sizes), ("asks", asks, ask_sizes)):
            new = {Decimal(str(p)): Decimal(str(s)) for p, s in zip(prices, sizes) if 0 < p < 1 and s > 0}
            previous = self.depth[side]
            if side == "asks":
                additions = {p for p, s in new.items() if s > previous.get(p, ZERO)}
            # A level that visibly disappears ends that level's recorded episode.
            # Repeated snapshots at a still-present level keep its simulated debit.
            self.used[side] = {p: s for p, s in self.used[side].items() if p in new}
            self.depth[side] = new
        return additions

    def quote(self, side, limit=None):
        if not self.open:
            return None
        buying = side == "asks"
        depth = self.depth[side]
        used = self.used[side]
        eligible = [p for p in sorted(depth, reverse=not buying)
                    if depth[p] > used.get(p, ZERO) and (limit is None or p <= limit)]
        quantities = [depth[p] - used.get(p, ZERO) for p in eligible]
        fill = amount([1-p for p in eligible], quantities, buying=buying)
        if fill is None:
            return None
        remaining = Decimal(SHARES)
        selected = {}
        for price, qty in zip(eligible, quantities):
            selected[price] = min(remaining, qty)
            remaining -= selected[price]
            if not remaining:
                break
        return fill[1], fill[2], selected

    def consume(self, side, fill):
        for price, qty in fill[2].items():
            self.used[side][price] = self.used[side].get(price, ZERO) + qty


def replay(history, anchor, threshold, delay, end):
    books = {slug: Book() for slug in history}
    fresh_offers = {slug: set() for slug in history}
    attempts = []
    pending = None
    disabled = False

    def advance(now):
        nonlocal pending, disabled
        if pending is None or now < pending["due"]:
            return
        at = pending["due"]
        if pending["phase"] == "entry":
            fills = {}
            for slug, limit in pending.pop("limits").items():
                fill = books[slug].quote("asks", limit)
                if fill:
                    books[slug].consume("asks", fill)
                    fills[slug] = fill[0]
            pending["filled_legs"] = list(fills)
            if fills and len(fills) != len(books):
                pending.update(phase="exit", due=at+UNWIND_NS, fills=fills)
                return
            pnl = SHARES - sum(fills.values()) if fills else ZERO
            pending.update(pnl=dollars(pnl), completed=bool(fills))
        else:
            paid = pending.pop("fills")
            proceeds = ZERO
            held = []
            for slug in paid:
                fill = books[slug].quote("bids")
                if fill:
                    books[slug].consume("bids", fill)
                    proceeds += fill[0]
                else:
                    held.append(slug)
            pending.update(pnl=dollars(proceeds-sum(paid.values())), completed=False, held=held)
            disabled = bool(held)
        pending.pop("phase")
        pending.pop("due")
        attempts.append(pending)
        pending = None
        for levels in fresh_offers.values():
            levels.clear()

    updates = merge(*history.values(), key=lambda row: row[0])
    for at, group in groupby(updates, key=lambda row: row[0]):
        if at >= end or disabled:
            break
        while pending and pending["due"] < at:
            advance(pending["due"])
        if disabled:
            break
        for row in group:
            fresh_offers[row[1]].update(books[row[1]].update(row))
        advance(at)
        if disabled or pending or at < anchor or at + delay + UNWIND_NS >= end:
            continue
        if any(not b.open or at-b.stamp > MAX_AGE for b in books.values()):
            continue
        if attempts and not any(fresh_offers.values()):
            continue
        plan = {slug: book.quote("asks") for slug, book in books.items()}
        if not all(plan.values()):
            continue
        margin = SHARES - sum(fill[0] for fill in plan.values())
        if margin < threshold:
            continue
        if attempts and not any(fresh_offers[slug].intersection(fill[2]) for slug, fill in plan.items()):
            continue
        pending = dict(phase="entry", due=at+delay, signal=utc_iso(at), margin=dollars(margin),
                       limits={slug: fill[1] for slug,fill in plan.items()})
    while pending and pending["due"] < end:
        advance(pending["due"])
    return attempts


def main():
    archived = json.loads((OUT/"multi-leg-temperature-holdout-completion.json").read_text())
    manifest = json.loads(HOLDOUT_MANIFEST.read_text())
    results = {}
    for event, row in archived["station_day_results"].items():
        signals = {tier: row["first"][key] for tier in THRESHOLDS
                   if (key := f"all_yes/standard/updated_within_60s/0{tier}") in row["first"]}
        if not signals:
            continue
        date = event[-10:]
        history = {entry["slug"]: list(file_updates(
            HOLDOUT_CACHE / date / (entry["slug"]+".parquet"),entry["slug"])) for entry in manifest[event]}
        end = max(rows[-1][0] for rows in history.values()) + 1
        results[event] = {}
        for tier, signal in signals.items():
            anchor = ns(signal["at"])
            for delay in DELAYS:
                archive = signal["arrivals_ms"][str(delay)]
                attempts = replay(history, anchor, Decimal(tier), delay*1_000_000, end)
                assert attempts and attempts[0]["signal"] == signal["at"], (event,tier,delay)
                assert len(attempts[0]["filled_legs"]) == archive["legs_priceable_at_limits"], (event,tier,delay)
                results[event][f"{tier}/{delay}"] = attempts
        print(event, {key:len(value) for key,value in results[event].items()}, flush=True)
    summary = {}
    for tier in THRESHOLDS:
        for delay in DELAYS:
            key = f"{tier}/{delay}"
            instances = [(event, row[key]) for event, row in results.items() if key in row]
            configs = {"first_only":[(e,a[:1]) for e,a in instances], "repeat":instances}
            summary[key] = {}
            for name, samples in configs.items():
                entries = [(e,t) for e, attempts in samples for t in attempts]
                completed = [(e,t) for e,t in entries if t["completed"]]
                summary[key][name] = dict(
                    attempts=len(entries), completed=len(completed),
                    station_days=len({e for e,_ in entries}),
                    completion_dates=sorted({e[-10:] for e,_ in completed}),
                    paper_pnl_floor=round(sum(t["pnl"] for _,t in entries),6),
                )
    output = OUT / "multi-leg-temperature-repeat-attempts.json"
    output.write_text(json.dumps(dict(summary=summary, events=results),indent=2)+"\n")
    print(json.dumps(summary),flush=True)


if __name__ == "__main__":
    main()
