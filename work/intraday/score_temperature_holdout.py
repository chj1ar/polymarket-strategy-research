"""Summarize holdout dates, timing, and paper unwind costs for the retained rules."""

from bisect import bisect_right
from collections import Counter
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json

from download_temperature_replay import HOLDOUT_CACHE, HOLDOUT_MANIFEST, ROOT
from replay_temperature_depth import API_REBATE, NS, OPEN, amount, dollars, entry_cost, file_updates


RULES = {
    "all_yes": "all_yes/standard/updated_within_60s/0.25",
    "three_no": "three_no/rebate_sensitivity/updated_within_60s/0.25",
    "all_no": "all_no/rebate_sensitivity/updated_within_60s/0.25",
    "two_no_exploratory": "two_no/standard/updated_within_60s/0.25",
}
ARRIVALS = (250, 1000)
UNWIND_MS = 250
OUT = ROOT / "outputs"


def ns(stamp):
    seconds = int(datetime.fromisoformat(stamp[:19] + "+00:00").timestamp())
    return seconds * NS + int(stamp[20:29])


def snapshot(history, clocks, symbol, time):
    index = bisect_right(clocks[symbol], time) - 1
    return history[symbol][index] if index >= 0 else None


def trade(row, yes, entry, limit=None):
    if row is None or row[2] != OPEN:
        return None
    prices, sizes = (row[6], row[7]) if yes == entry else (row[4], row[5])
    if yes:
        prices = [1 - Decimal(str(price)) for price in prices]
    return amount(prices, sizes, buying=entry, limit=limit)


def inspect(signal, history, clocks, name, delay, day):
    yes = name == "all_yes"
    rebate = Decimal(0) if yes or name == "two_no_exploratory" else API_REBATE
    arrived = ns(signal["at"]) + delay * 1_000_000
    close_at = arrived + UNWIND_MS * 1_000_000
    fills = {}
    crossed_arrival = []
    for leg in signal["legs"]:
        sym = leg["slug"]
        row = snapshot(history, clocks, sym, arrived)
        if row and max(row[4], default=0) > min(row[6], default=1):
            crossed_arrival.append(sym)
        size = trade(row, yes, entry=True, limit=Decimal(str(leg["limit"])))
        if size:
            fills[sym] = entry_cost(size, rebate)
    size = len(signal["legs"])
    result = dict(filled_legs=list(fills), crossed_arrival=crossed_arrival)
    expected = signal["arrivals_ms"][str(delay)]
    if expected["status"] == "outside_replay":
        return dict(result, result="outside_replay", pnl=None)
    assert len(fills) == expected["legs_priceable_at_limits"], (name, signal["at"], delay, result)
    if len(fills) == size:
        floor = 10 if yes else (size-1) * 10
        pnl = dollars(floor - sum(fills.values()))
        assert pnl == expected["margin"], (name, signal["at"], delay, pnl, expected)
        return dict(result, result="complete", pnl=pnl, pnl_floor=pnl)
    if not fills:
        return dict(result, result="no_fills", pnl=0, pnl_floor=0)
    midnight = datetime.fromisoformat(day).replace(tzinfo=timezone.utc) + timedelta(days=1)
    if close_at >= int(midnight.timestamp()) * NS or close_at > max(ts[-1] for ts in clocks.values()):
        return dict(result, result="unwind_beyond_record", pnl=None)
    exits = {sym: trade(snapshot(history,clocks,sym,close_at), yes, entry=False) for sym in fills}
    proceeds = sum(val[1]+rebate*(val[0]-val[1]) for val in exits.values() if val is not None)
    retained = [slug for slug, val in exits.items() if val is None]
    residual_floor = 0 if yes else max(0, len(retained)-1)*10
    pnl_floor = dollars(proceeds + residual_floor - sum(fills.values()))
    if retained:
        return dict(result, result="unwind_unpriced", pnl=None, pnl_floor=pnl_floor,
                    retained_legs=retained, received_on_priced_exits=dollars(proceeds))
    return dict(result, result="partial_unwound", pnl=pnl_floor, pnl_floor=pnl_floor)


def score(report):
    outcomes = {name: [] for name in RULES}
    manifest = json.loads(HOLDOUT_MANIFEST.read_text())
    for event, result in report["station_day_results"].items():
        active = [(name, result["first"][key]) for name, key in RULES.items()
                  if key in result.get("first", {})]
        if not active:
            continue
        day = event[-10:]
        histories = {entry["slug"]: list(file_updates(
            HOLDOUT_CACHE / day / (entry["slug"] + ".parquet"), entry["slug"]))
            for entry in manifest[event]}
        clocks = {slug: [row[0] for row in rows] for slug, rows in histories.items()}
        for name, signal in active:
            checks = {delay: inspect(signal, histories, clocks, name, delay, day) for delay in ARRIVALS}
            outcomes[name].append(dict(event=event, initial_margin=signal["floor_margin"],
                                       signal_utc=signal["at"], arrivals=signal["arrivals_ms"],
                                       unwind_checks=checks))
    summaries = {}
    for name, cases in outcomes.items():
        by_delay = {}
        for delay in report["delays_ms"]:
            priced = [(case, case["arrivals"][str(delay)]) for case in cases]
            passed = [case for case, row in priced if row["status"] == "complete"
                      and row["margin"] >= .25]
            by_delay[delay] = dict(
                priced_attempts=sum(row["status"] != "outside_replay" for _, row in priced),
                passes=len(passed), completion_dates=sorted({c["event"][-10:] for c in passed}),
            )
            if delay in ARRIVALS:
                unwind = [case["unwind_checks"][delay] for case in cases]
                counts = Counter(row["result"] for row in unwind)
                values = [r["pnl"] for r in unwind if r["pnl"] is not None]
                floors = [r["pnl_floor"] for r in unwind if "pnl_floor" in r]
                by_delay[delay].update(
                    paper_results=counts, priced_pnl_sum=round(sum(values),6),
                    exit_or_hold_floor_sum=round(sum(floors),6),
                    exit_or_hold_attempts=len(floors),
                    crossed_arrival_count=sum(bool(r["crossed_arrival"]) for r in unwind)
                )
        summaries[name] = dict(
            signals=len(cases), dates=sorted({c["event"][-10:] for c in cases}),
            by_delay=by_delay, cases=cases,
        )
    return dict(unwind_delay_after_attempt_ms=UNWIND_MS, results=summaries)


if __name__ == "__main__":
    data = json.loads((OUT / "multi-leg-temperature-holdout-completion.json").read_text())
    scored = score(data)
    (OUT / "multi-leg-temperature-holdout-execution.json").write_text(json.dumps(scored, indent=2)+"\n")
    for rule, result in scored["results"].items():
        print(rule, result["signals"], result["by_delay"])
