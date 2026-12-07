"""Hold entry signals fixed and inspect depth on receipt and exchange clocks."""

from bisect import bisect_right
from collections import Counter
from decimal import Decimal
import json
import sys
import time

from download_temperature_replay import CACHE, HOLDOUT_CACHE, ROOT
from measure_polymarket_latency import stats
from replay_temperature_depth import NS, SHARES, dollars, file_updates
from score_temperature_holdout import ns, trade


OUT = ROOT / "outputs"
DELAYS = (0, 5, 10, 20, 25, 35, 50, 75, 100, 150, 250, 500, 750, 1000)
RULE = "all_yes/standard/updated_within_60s/0.25"


def top(rows, stamps, at):
    index = bisect_right(stamps, at)-1
    return rows[index] if index >= 0 else None


def recorded_signals():
    samples = (("discovery", "multi-leg-temperature-paper-completion.json", CACHE),
               ("holdout", "multi-leg-temperature-holdout-completion.json", HOLDOUT_CACHE))
    result = []
    times = []
    for sample, source, cache in samples:
        report = json.loads((OUT/source).read_text())
        for event, row in report["station_day_results"].items():
            signal = row.get("first",{}).get(RULE)
            if signal is None:
                continue
            at = ns(signal["at"])
            day = event[-10:]
            legs = {leg["slug"]:Decimal(str(leg["limit"])) for leg in signal["legs"]}
            retained = {}
            for clock in ("receive","exchange"):
                rows = {slug:list(file_updates(cache/day/(slug+".parquet"),slug,clock=clock)) for slug in legs}
                stamps = {slug:[r[0] for r in value] for slug,value in rows.items()}
                output = {}
                for delay in DELAYS:
                    future = at + delay*1_000_000
                    fills = [trade(top(rows[slug],stamps[slug],future),True,True,limit)
                             for slug,limit in legs.items()]
                    output[delay] = dict(legs=sum(f is not None for f in fills),
                        floor_margin=dollars(SHARES-sum(f[1] for f in fills)) if all(fills) else None)
                    if clock == "receive" and str(delay) in signal["arrivals_ms"]:
                        expected = signal["arrivals_ms"][str(delay)]
                        if expected["status"] != "outside_replay":
                            assert output[delay]["legs"] == expected["legs_priceable_at_limits"]
                            assert output[delay]["floor_margin"] == expected["margin"]
                retained[clock] = output
                if clock == "receive":
                    books = [top(rows[slug],stamps[slug],at) for slug in legs]
                    # Time the real decision arithmetic on priceable six-book snapshots.
                    for _ in range(500):
                        start = time.perf_counter_ns()
                        fills = [trade(book,True,True) for book in books]
                        qualifies = all(fills) and SHARES-sum(f[1] for f in fills) >= Decimal(".25")
                        times.append((time.perf_counter_ns()-start)/1e6)
                        assert qualifies
            print(sample,event,flush=True)
            result.append(dict(sample=sample,event=event,signal=signal["at"],by_clock=retained))
    return result,stats(times)


def nba_curve():
    sys.path.insert(0,str(ROOT/"work"/"nba-linked"))
    from sequential_replay import replay_market, rules, walk
    from audit import ROOT as NBA
    pilot = json.loads((OUT/"polymarket-nba-linked-pilot.json").read_text())["games"]
    old = json.loads((OUT/"nba-sequential-execution-replay.json").read_text())["signals"][0]
    game = next(g for g in pilot if g["game"] == old["game"])
    meta = json.loads((NBA/f"{game['espn_event']}-gamma.json").read_text())
    assets,pairs,_ = rules(meta)
    pair = next(p for p in pairs if p["market"] == old["market"])
    tokens = pair["moneyline"],pair["spread"]
    at = old["start_ms"]
    snapshots = {clock:replay_market(game,pair,assets,at,at+1100,clock=clock)
                 for clock in ("receive","exchange")}
    times = {clock:sorted(rows) for clock,rows in snapshots.items()}

    def cost(clock, token, stamp):
        idx = bisect_right(times[clock],stamp)-1
        if idx >= 0:
            return walk(snapshots[clock][times[clock][idx]][token],58,assets[token][2])

    limits = [cost("receive",token,at)[2] for token in tokens]
    result = {}
    for clock in snapshots:
        result[clock] = {}
        for delay in DELAYS:
            fills = [cost(clock,token,at+delay) for token in tokens]
            covered = [bool(f and f[0]>=1 and f[2]<=limit+1e-8) for f,limit in zip(fills,limits)]
            margin = 58-sum(f[0]+f[1] for f in fills) if all(covered) else None
            result[clock][delay] = dict(legs=sum(covered),margin=margin)
    return dict(game=old["game"],shares=58,by_clock=result)


def main():
    temperature,cpu_ms = recorded_signals()
    coverage = {}
    for sample in ("discovery","holdout","combined"):
        selected = [s for s in temperature if sample in (s["sample"],"combined")]
        coverage[sample] = {}
        for clock in ("receive","exchange"):
            counts = Counter()
            for row in selected:
                for delay, state in row["by_clock"][clock].items():
                    counts[delay] += state["floor_margin"] is not None and state["floor_margin"] >= .25
            coverage[sample][clock] = {"signals":len(selected),"passes":dict(counts)}
    nba = nba_curve()
    result = dict(delays_ms=DELAYS,temperature_cases=temperature,temperature_counts=coverage,
                  temperature_local_decision_ms=cpu_ms,nba=nba)
    (OUT/"polymarket-latency-completion-curve.json").write_text(json.dumps(result,indent=2)+"\n")
    print(json.dumps(dict(counts=coverage,cpu_ms=cpu_ms,nba=nba)),flush=True)


if __name__ == "__main__":
    main()
