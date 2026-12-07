"""Test whether LaGuardia contract prices keep moving after a GFS update."""

from collections import defaultdict
import csv
from datetime import datetime, time, timedelta, timezone
import gzip
import json
from pathlib import Path
from statistics import mean, median
from zoneinfo import ZoneInfo


ROOT = Path(__file__).resolve().parents[2]
EASTERN = ZoneInfo("America/New_York")


def runs():
    forecasts = defaultdict(dict)
    for path in sorted(Path(__file__).with_name("mos_cache").glob("KLGA_GFS_*.csv.gz")):
        with gzip.open(path, "rt") as stream:
            for row in csv.DictReader(stream):
                start = datetime.fromisoformat(row["runtime"]).replace(tzinfo=timezone.utc)
                valid = datetime.fromisoformat(row["ftime"]).replace(tzinfo=timezone.utc)
                target = start.date() + timedelta(days=1)
                if start.hour in (12, 18) and valid.astimezone(EASTERN).date() == target and row["tmp"]:
                    value = float(row["tmp"])
                    if -85 <= value <= 130:
                        forecasts[start][valid] = value
    return forecasts


def full_day_peak(values, target):
    local_start = datetime.combine(target, time(), EASTERN).astimezone(timezone.utc)
    valid = sorted(values)
    nominal = [local_start + timedelta(hours=h) for h in range(2, 24, 3)]
    return max(values.values()) if valid == nominal else None


def bracket(event, temperature):
    return next(bucket["id"] for bucket in event["bins"]
                if (bucket["low"] is None or temperature >= bucket["low"])
                and (bucket["high"] is None or temperature < bucket["high"]))


def last_price(trades, start, end):
    prices = [(ts, price) for ts, price in trades if start <= ts < end]
    if not prices:
        return None
    last = max(ts for ts, _ in prices)
    return median(price for ts, price in prices if ts == last)


def main():
    panel = ROOT / "work/polymarket-research/example/laguardia-panel.json"
    forecasts = runs()
    sample = []
    coverage = dict(contract_days=0, two_complete_forecasts=0, signal_days=0,
                    signal_days_with_trade_archive=0, signal_days_with_relevant_book_frames=0)
    for event in json.loads(panel.read_text())["events"]:
        coverage["contract_days"] += 1
        target = datetime.fromisoformat(event["target"]).date()
        issue = datetime.combine(target - timedelta(days=1), time(18), timezone.utc)
        old = full_day_peak(forecasts.get(issue - timedelta(hours=6), {}), target)
        new = full_day_peak(forecasts.get(issue, {}), target)
        if old is None or new is None:
            continue
        coverage["two_complete_forecasts"] += 1
        old_bin, new_bin = bracket(event, old), bracket(event, new)
        if abs(new-old) < 2 or old_bin == new_bin:
            continue
        coverage["signal_days"] += 1
        available = issue.timestamp() + 4 * 3600
        if event.get("frames") and all(f["at"] >= available for f in event["frames"]):
            coverage["signal_days_with_relevant_book_frames"] += 1
        path = ROOT / "work" / "trades" / (event["target"] + ".json")
        if not path.exists():
            continue
        coverage["signal_days_with_trade_archive"] += 1
        tape = defaultdict(list)
        for ts, condition, outcome, price, _, _ in json.loads(path.read_text()):
            tape[condition].append((ts, price if outcome == "Yes" else 1 - price))
        row = dict(date=event["target"], forecast_old=old, forecast_new=new,
                   new_bracket_won=event["winner"] == new_bin)
        for label, lo, hi in (("before", -2, 0), ("early", 0, 1), ("late", 1, 3)):
            for side, contract in (("old", old_bin), ("new", new_bin)):
                row[f"{label}_{side}"] = last_price(
                    tape[contract], available + lo*3600, available + hi*3600
                )
        sample.append(row)
    result = dict(coverage=coverage, rows=sample)
    for first, second in (("before", "early"), ("early", "late")):
        changes = []
        for r in sample:
            a, b, c, d = (r[f"{window}_{side}"]
                          for window in (first, second) for side in ("new", "old"))
            if None not in (a, b, c, d):
                changes.append((c-a, b-d))
        result[f"{first}_to_{second}"] = dict(
            paired_events=len(changes),
            mean_change_new_bracket=mean(x[0] for x in changes) if changes else None,
            mean_change_against_old_bracket=mean(x[1] for x in changes) if changes else None,
            positive_new_minus_old=sum(x+y > 1e-8 for x, y in changes),
        )
    result["method"] = (
        "On LaGuardia International events, select a change of at least 2 F from "
        "previous-day 12Z to 18Z GFS MOS that crosses a listed bracket. Use 22Z as "
        "a proxy for guidance availability. Compare the last print in each old "
        "and new bracket within 20–22Z, 22–23Z and 23–01Z windows. Normalize No "
        "trades to Yes. These prints measure price movement and do not provide returns."
    )
    (ROOT / "outputs" / "temperature-forecast-update-study.json").write_text(
        json.dumps(result, indent=2) + "\n"
    )


if __name__ == "__main__":
    main()
