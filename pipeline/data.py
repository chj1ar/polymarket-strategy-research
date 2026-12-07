"""Public data adapters and on-disk panel format."""
import csv
import io
import json
import math
import os
import re
import tempfile
import time
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

STATIONS = {
    "KLGA": ("nyc", "America/New_York"),
    "KORD": ("chicago", "America/Chicago"),
    "KMIA": ("miami", "America/New_York"),
    "KSEA": ("seattle", "America/Los_Angeles"),
    "KATL": ("atlanta", "America/New_York"),
}
GAMMA = "https://gamma-api.polymarket.com/events/slug/"
BOOKS = "https://clob.polymarket.com/books"
TRADES = "https://data-api.polymarket.com/v2/trades"
MOS = "https://mesonet.agron.iastate.edu/cgi-bin/request/mos.py"
MODELS = ("GFS", "NAM")
MONTHS = ("january february march april may june july august september october november december").split()
UTC = timezone.utc


def stamp(value):
    if isinstance(value, (float, int)):
        return float(value)
    normalized = value.replace("Z", "+00:00")
    if re.search(r"[+-]\d{2}$", normalized) and len(normalized) > 13:
        normalized += ":00"
    normalized = re.sub(r"\.(\d+)(?=[+-])", lambda part: "."+part[1].ljust(6,"0")[:6], normalized)
    parsed = datetime.fromisoformat(normalized)
    if parsed.utcoffset() is None:
        raise ValueError(f"Missing timezone: {value}")
    return parsed.timestamp()


def write_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            json.dump(payload, handle, indent=2, allow_nan=False)
            handle.write("\n")
            handle.flush()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def fetch(url, params=None, body=None):
    if params:
        url += "?" + urlencode(params)
    headers = {"User-Agent": "prediction-market-research/1"}
    encoded = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        encoded = json.dumps(body).encode()
    for attempt in range(3):
        try:
            with urlopen(Request(url, data=encoded, headers=headers), timeout=25) as response:
                return response.read().decode()
        except HTTPError as error:
            if error.code == 404:
                return None
            if error.code not in (429, 500, 502, 503, 504) or attempt == 2:
                raise
            delay = error.headers.get("Retry-After", "")
            if delay.isdigit() and int(delay) > 30:
                raise
            time.sleep(int(delay) if delay.isdigit() else 2 ** attempt)
        except (URLError, TimeoutError):
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)


def days(first, last):
    for offset in range((last-first).days+1):
        yield first + timedelta(days=offset)


def event_slug(station, target):
    return f"highest-temperature-in-{STATIONS[station][0]}-on-{MONTHS[target.month-1]}-{target.day}-{target.year}"


def series(values):
    return json.loads(values) if isinstance(values, str) else values


def cutoff(station, target, clock):
    prior_day = target - timedelta(days=1)
    return datetime.combine(prior_day, clock, ZoneInfo(STATIONS[station][1])).timestamp()


def bounds(label):
    partial = re.fullmatch(r"(-?\d+)\s*[-–]\s*(-?\d+)\s*°?F", label)
    if partial:
        lower, upper = map(int, partial.groups())
        if lower > upper:
            raise ValueError(f"Reversed bucket: {label}")
        return lower-0.5, upper+0.5
    limit = re.fullmatch(r"(-?\d+)\s*°?F(?:\s+or\s+(below|lower|above|higher))?", label)
    if not limit:
        raise ValueError(f"Unknown Fahrenheit bucket: {label}")
    value, side = limit.groups()
    number = int(value)
    return (None if side in ("below", "lower") else number-0.5,
            None if side in ("above", "higher") else number+0.5)


def settlement_source(rules):
    text = rules.lower()
    if "the resolution source for this market will be information from noaa" in text:
        if "show hourly data" in text:
            return "NOAA hourly observations"
        return "NOAA all observations"
    if "hourly temperature remark" in text:
        return "routine METAR hourly remark"
    if "wunderground" in text or "weather underground" in text:
        return "Weather Underground"
    if "aviationweather.gov" in text:
        return "AviationWeather METAR"
    raise ValueError("Unknown settlement source")


def market_event(raw, station, target, clock):
    bins = []
    for market in raw["markets"]:
        rules = market.get("description", "")
        if not re.search(rf"\b{station}\b", rules.upper()):
            raise ValueError("Unexpected resolution station")
        regime = settlement_source(rules)
        outcomes = series(market["outcomes"])
        tokens = dict(zip(outcomes, series(market["clobTokenIds"])))
        if set(tokens) != {"Yes", "No"} or not all(tokens.values()):
            raise ValueError("Expected Yes and No tokens")
        label = market["groupItemTitle"]
        lower, upper = bounds(label)
        final = market.get("umaResolutionStatus") == "resolved" and market.get("closed")
        prices = dict(zip(outcomes, map(float, series(market["outcomePrices"]))))
        schedule = market.get("feeSchedule") or {}
        rate = schedule.get("rate") if market.get("feesEnabled") else 0
        exponent = schedule.get("exponent", 1)
        fee = [float(rate), float(exponent)] if rate is not None else None
        bins.append(dict(
            id=market["conditionId"], label=label, low=lower, high=upper,
            yes=tokens["Yes"], no=tokens["No"], min_size=float(market["orderMinSize"]),
            fee=fee, settlement=prices["Yes"] if final else None,
            closed_at=stamp(market["closedTime"]) if final and market.get("closedTime") else None,
            regime=regime, rules=rules,
        ))
    bins.sort(key=lambda item: -math.inf if item["low"] is None else item["low"])
    if len(bins) < 2 or bins[0]["low"] is not None or bins[-1]["high"] is not None:
        raise ValueError("Event must cover the full temperature range")
    if any(a["high"] != b["low"] for a,b in zip(bins,bins[1:])):
        raise ValueError("Event buckets overlap or have gaps")
    if len({b["id"] for b in bins}) != len(bins) or len({b["regime"] for b in bins}) != 1:
        raise ValueError("Inconsistent event buckets")
    settled = all(b["closed_at"] and b["settlement"] in (0, 1) for b in bins)
    winner = next((i for i,b in enumerate(bins) if b["settlement"] == 1), None)
    if not settled or sum(b["settlement"] == 1 for b in bins) != 1 or not raw.get("closedTime"):
        winner = None
    resolved = max([stamp(raw["closedTime"])] + [b["closed_at"] for b in bins]) if winner is not None else None
    return dict(key=f"{station}/{target}", station=station, target=str(target), slug=raw["slug"],
                series=bins[0]["regime"], decision_at=cutoff(station, target, clock),
                winner=winner, resolved_at=resolved, bins=bins)


def get_event(station, target):
    response = fetch(GAMMA+event_slug(station,target))
    return json.loads(response) if response else None


def read_mos(text, station, model):
    """Keep the complete 12Z run from the day before the local target."""
    zone = ZoneInfo(STATIONS[station][1])
    valid_hours = defaultdict(dict)
    for row in csv.DictReader(io.StringIO(text)):
        run = datetime.fromisoformat(row["runtime"]).replace(tzinfo=UTC)
        if run.hour != 12 or not row.get("tmp"):
            continue
        target = run.astimezone(zone).date() + timedelta(days=1)
        valid = datetime.fromisoformat(row["ftime"]).replace(tzinfo=UTC).astimezone(zone)
        if valid.date() == target:
            temp = float(row["tmp"])
            if -85 <= temp <= 130:
                valid_hours[(target,run)][valid.timestamp()] = temp
    forecasts = {}
    for (target,run), values in valid_hours.items():
        first = datetime.combine(target, datetime.min.time(), zone).timestamp()
        end = datetime.combine(target+timedelta(days=1), datetime.min.time(), zone).timestamp()
        times = sorted(values)
        if (len(times)<7 or times[0]-first>=10800 or end-times[-1]>10800
                or any(b-a>10800 for a,b in zip(times,times[1:]))):
            continue
        forecasts[str(target)] = dict(model=model, value=max(values.values()),
                                      issued_at=run.timestamp(), available_at=run.timestamp()+4*3600)
    return forecasts


def get_forecasts(station, first, last, cache):
    output = defaultdict(dict)
    offset = timedelta(days=1)
    for start in (d for i,d in enumerate(days(first,last)) if i%28==0):
        end = min(last,start+timedelta(days=27))
        for model in MODELS:
            path = cache/f"{station}-{model}-{start}-{end}.json"
            if path.exists():
                result = read_json(path)
            else:
                result = fetch(MOS,dict(station=station,model=model,sts=f"{start-offset}T00:00Z",
                                        ets=f"{end-offset}T23:59Z",format="csv"))
                if not result or not result.startswith("runtime,ftime,"):
                    raise ValueError(f"Invalid MOS response for {station} {model}")
                if end < datetime.now(UTC).date()-timedelta(days=2):
                    write_json(path,result)
            for target, forecast in read_mos(result,station,model).items():
                output[target][model] = forecast
    return output


def historical_probabilities(raw, event, max_pages=30):
    """Trade-derived proxy. Its prices are unsuitable as simulated fills."""
    cutoff_at = event["decision_at"]
    earliest = cutoff_at-6*3600
    conditions = {item["id"] for item in event["bins"]}
    found = {}
    cursor = None
    for _ in range(max_pages):
        params = dict(event_id=raw["id"],limit=1000)
        if cursor:
            params["cursor"] = cursor
        payload = json.loads(fetch(TRADES,params))
        records = payload["data"]
        for trade in records:
            clock = trade["timestamp"]
            condition = trade["condition_id"]
            if condition in conditions and earliest <= clock <= cutoff_at:
                if trade["outcome"] not in ("Yes","No"):
                    continue
                prior = found.get(condition)
                if prior is None or clock > prior[0]:
                    price = float(trade["price"])
                    found[condition] = (clock, price if trade["outcome"] == "Yes" else 1-price)
        following = payload["pagination"]["next_cursor"]
        if not following or not records or min(t["timestamp"] for t in records)<earliest:
            return [found.get(b["id"]) for b in event["bins"]]
        if following == cursor:
            break
        cursor = following
    raise ValueError("Trade pagination did not cover the decision window")


def quote(book):
    bid_levels = [(float(q["price"]),float(q["size"])) for q in book["bids"] if float(q["size"])>0]
    ask_levels = [(float(q["price"]),float(q["size"])) for q in book["asks"] if float(q["size"])>0]
    bid, bid_size = max(bid_levels,default=(None,None))
    ask, ask_size = min(ask_levels,default=(None,None))
    return [bid,bid_size,ask,ask_size]


def capture_frame(events):
    tokens = {item[side] for event in events for item in event["bins"] for side in ("yes","no")}
    if not tokens or len(tokens)>500:
        raise ValueError("Capture requires 1–500 tokens per batch")
    books = json.loads(fetch(BOOKS,body=[{"token_id":t} for t in sorted(tokens)]))
    received = time.time()
    token_events = {item[side]:item["id"] for event in events for item in event["bins"] for side in ("yes","no")}
    by_token = {b["asset_id"]:quote(b) for b in books if b.get("asset_id") in tokens
                and b.get("market")==token_events[b["asset_id"]]}
    return {event["key"]: dict(
        at=received, source="Polymarket CLOB batch books",
        quotes={token:by_token[token] for item in event["bins"] for token in (item["yes"],item["no"]) if token in by_token},
        fees={item["id"]:item["fee"] for item in event["bins"]},
        minimums={item["id"]:item["min_size"] for item in event["bins"]})
        for event in events}


def join_captures(event, root):
    folder = root/"books"/event["station"]/event["target"]
    frames = [read_json(path) for path in sorted(folder.glob("*.json"))]
    if frames:
        event["frames"] = sorted(frames,key=lambda frame:frame["at"])
    return event
