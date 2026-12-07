"""Command-line entry point for Polymarket International weather research."""
import argparse
import json
import sys
import time
from datetime import date, datetime, time as clock_time
from pathlib import Path

from backtest import run_backtest
from data import (STATIONS, capture_frame, days, get_event, get_forecasts, historical_probabilities,
                  join_captures, market_event, read_json, write_json)


def collect(args):
    existing = read_json(args.output)["events"] if args.output.exists() else []
    output = {e["key"]:e for e in existing}
    skipped = {}
    gaps = {}
    for station in args.stations:
        try:
            forecasts = get_forecasts(station,args.start,args.end,args.cache/"mos")
        except (OSError,ValueError) as error:
            gaps[f"{station}/forecasts"] = str(error)
            forecasts = {}
        for target in days(args.start,args.end):
            key = f"{station}/{target}"
            path = args.cache/"events"/station/(str(target)+".json")
            try:
                raw = read_json(path) if path.exists() else get_event(station,target)
            except (OSError,ValueError) as error:
                skipped[key] = str(error)
                continue
            if not raw:
                skipped[key] = "event not listed"
                continue
            try:
                event = market_event(raw,station,target,args.decision)
            except ValueError as error:
                skipped[key] = str(error)
                continue
            if event["winner"] is not None and not path.exists():
                write_json(path,raw)
            previous = output.get(key,{})
            if previous and previous["slug"]!=event["slug"]:
                raise ValueError(f"Conflicting event identity: {key}")
            # Retain previously recorded immutable inputs when refreshing final outcomes.
            event["forecasts"] = forecasts.get(str(target)) or previous.get("forecasts",{})
            if previous:
                if previous["decision_at"] != event["decision_at"]:
                    raise ValueError(f"Decision time changed for {key}. Use a new panel.")
                if [b["id"] for b in previous["bins"]] != [b["id"] for b in event["bins"]]:
                    raise ValueError(f"Contract IDs changed for {key}. Inspect the source event.")
                for field in ("frames","trade_prices","legacy_trade_probabilities"):
                    if field in previous:
                        event[field] = previous[field]
            if args.trades and event["winner"] is not None and "trade_prices" not in event:
                try:
                    event["trade_prices"] = historical_probabilities(raw,event)
                except (OSError,ValueError) as error:
                    gaps[f"{key}/trades"] = str(error)
            event = join_captures(event,args.cache)
            output[key] = event
    write_json(args.output,dict(schema_version=1,events=sorted(output.values(),key=lambda e:e["key"]),skipped=skipped,data_gaps=gaps))
    print(f"{len(output)} events saved, {len(skipped)} omitted, {len(gaps)} source errors (details in panel)")
    if not output:
        raise ValueError("No usable events were collected")


def capture(args):
    events = []
    for station in args.stations:
        raw = get_event(station,args.target)
        if raw is None:
            raise ValueError(f"Market has not been listed: {station} {args.target}")
        event = market_event(raw,station,args.target,args.decision)
        if event["resolved_at"] is not None or raw.get("closed"):
            raise ValueError(f"Market is closed: {event['key']}")
        events.append(event)
    decision_times = {e["decision_at"] for e in events}
    if args.around_cutoff:
        if len(decision_times)!=1:
            raise ValueError("Use one local-time group per timed capture.")
        decision = next(iter(decision_times))
        start = decision-20
        stop = decision+args.delay+15
        if time.time()>decision:
            raise ValueError("Start timed capture before the decision cutoff.")
        while time.time()<start:
            time.sleep(min(30,max(0,start-time.time())))
    else:
        stop = time.time()+args.seconds
    count = 0
    while True:
        for key, frame in capture_frame(events).items():
            if not frame["quotes"]:
                print(f"{key}: empty response",file=sys.stderr)
            station,target = key.split("/")
            path = args.cache/"books"/station/target/f"{time.time_ns()}.json"
            write_json(path,frame)
            count += len(frame["quotes"])
        if time.time()>=stop:
            break
        time.sleep(min(args.interval,max(0,stop-time.time())))
    print(f"Saved {count} outcome snapshots in {args.cache/'books'}")
    if not count:
        raise ValueError("No order books received")


def archive_frames(args):
    from data import UTC
    try:
        import duckdb
    except ImportError as error:
        raise ValueError("Install the optional duckdb package to import PMXT Parquet.") from error

    panel = read_json(args.panel)
    by_hour = {}
    for event in panel["events"]:
        if not str(args.start)<=event["target"]<=str(args.end):
            continue
        decision = event["decision_at"]
        hour = datetime.fromtimestamp(decision,UTC).strftime("%Y-%m-%dT%H")
        later = datetime.fromtimestamp(decision+args.delay,UTC).strftime("%Y-%m-%dT%H")
        if hour != later:
            raise ValueError("Archive replay requires both samples in the same UTC hour.")
        by_hour.setdefault(hour,[]).append(event)
    count = 0
    for hour, events in sorted(by_hour.items()):
        file = args.archive/f"polymarket_orderbook_{hour}.parquet"
        if not file.is_file():
            continue
        conditions = sorted({item["id"].encode() for e in events for item in e["bins"]})
        placeholders = ",".join("?" for _ in conditions)
        last = max(e["decision_at"]+args.delay for e in events)
        with duckdb.connect() as db:
            quotes = db.execute(f"""
                SELECT epoch_ms(timestamp_received),asset_id,event_type,bids,asks,side,price::double,size::double
                FROM read_parquet(?)
                WHERE market IN ({placeholders}) AND timestamp_received<=to_timestamp(?)
                    AND event_type IN ('book','price_change')
                ORDER BY timestamp_received
            """,[str(file),*conditions,last]).fetchall()
        lookup = {token:e["key"] for e in events for b in e["bins"] for token in (b["yes"],b["no"])}
        rows = {e["key"]:[] for e in events}
        for row in quotes:
            if row[1] in lookup:
                rows[lookup[row[1]]].append(row)
        for event in events:
            times = [event["decision_at"],event["decision_at"]+args.delay]
            fees = {b["id"]:[args.taker_rate,1] for b in event["bins"]}
            frames = replay(rows[event["key"]],times,fees,file.name)
            prior = [f for f in event.get("frames",[]) if f["at"] not in times or not f["source"].startswith("PMXT")]
            event["frames"] = sorted(prior+frames,key=lambda f:f["at"])
            count += sum(bool(f["quotes"]) for f in frames)==2
    write_json(args.output,panel)
    print(f"Replayed both archive snapshots for {count} events")


def replay(rows, times, fees, archive_name):
    def levels(encoded):
        result = {}
        for level in json.loads(encoded or "[]"):
            price,size = (level["price"],level["size"]) if isinstance(level,dict) else level[:2]
            if float(size)>0:
                result[float(price)] = float(size)
        return result

    def frame(at, state):
        quotes = {}
        for token,(bids,asks) in state.items():
            bid,ask = max(bids,default=None),min(asks,default=None)
            quotes[token] = [bid,bids.get(bid),ask,asks.get(ask)]
        return dict(at=at,quotes=quotes,fees=fees,source="PMXT via Pendulum Flow (CC BY 4.0), "+archive_name)

    index = 0
    state = {}
    frames = []
    for at in times:
        while index<len(rows) and rows[index][0]<=at*1000:
            _,token,kind,bids,asks,side,price,size = rows[index]
            if kind=="book":
                state[token] = (levels(bids),levels(asks))
            elif token in state and side in ("BUY","SELL") and price is not None and size is not None:
                ladder = state[token][side=="SELL"]
                if size>0:
                    ladder[price] = size
                else:
                    ladder.pop(price,None)
            index += 1
        frames.append(frame(at,state))
    return frames


def backtest(args):
    panel = read_json(args.panel)
    report = run_backtest(panel["events"],str(args.start),str(args.end),source=args.source,
                          edge=args.edge,size=args.size,delay=args.delay,tolerance=args.quote_tolerance,
                          weight=args.weather_weight,min_train=args.min_train,stress=args.stress)
    write_json(args.output,report)
    print(json.dumps({key:report[key] for key in ("settled_test_rows","paired_score_days","strategies")},indent=2))


def date_range(parser):
    parser.add_argument("--start",type=date.fromisoformat,required=True)
    parser.add_argument("--end",type=date.fromisoformat,required=True)


def collect_options(parser):
    parser.add_argument("--stations",nargs="+",choices=STATIONS,default=["KLGA"])
    parser.add_argument("--decision",type=clock_time.fromisoformat,default=clock_time(18,50))
    parser.add_argument("--cache",type=Path,default=Path("cache"))


def parser():
    root = argparse.ArgumentParser(description=__doc__)
    commands = root.add_subparsers(dest="command",required=True)
    collect_parser = commands.add_parser("collect",help="Fetch market rules, outcomes and archived weather forecasts")
    date_range(collect_parser)
    collect_options(collect_parser)
    collect_parser.add_argument("--trades",action="store_true",help="Include the slower historical quote proxy")
    collect_parser.add_argument("--output",type=Path,required=True)
    collect_parser.set_defaults(call=collect)

    record = commands.add_parser("capture",help="Save public books for listed contracts")
    collect_options(record)
    record.add_argument("--target",type=date.fromisoformat,required=True)
    record.add_argument("--seconds",type=float,default=0)
    record.add_argument("--interval",type=float,default=3)
    record.add_argument("--around-cutoff",action="store_true")
    record.add_argument("--delay",type=float,default=30)
    record.set_defaults(call=capture)

    archive = commands.add_parser("import-pmxt",help="Replay local PMXT v2 hourly Parquet captures")
    date_range(archive)
    archive.add_argument("--panel",type=Path,required=True)
    archive.add_argument("--archive",type=Path,required=True)
    archive.add_argument("--output",type=Path,required=True)
    archive.add_argument("--taker-rate",type=float,required=True)
    archive.add_argument("--delay",type=float,default=30)
    archive.set_defaults(call=archive_frames)

    test = commands.add_parser("backtest",help="Score forecasts and simulate delayed fills on settled dates")
    date_range(test)
    test.add_argument("--panel",type=Path,required=True)
    test.add_argument("--output",type=Path,required=True)
    test.add_argument("--source",choices=("book","trade"),default="book")
    test.add_argument("--edge",type=float,default=.05)
    test.add_argument("--size",type=float,default=10)
    test.add_argument("--delay",type=float,default=30)
    test.add_argument("--quote-tolerance",type=float,default=10)
    test.add_argument("--weather-weight",type=float,default=.25)
    test.add_argument("--min-train",type=int,default=30)
    test.add_argument("--stress",type=float,default=.01)
    test.set_defaults(call=backtest)
    return root


def main():
    root = parser()
    args = root.parse_args()
    if hasattr(args,"start") and args.start>args.end:
        root.error("--end must be on or after --start")
    for name in ("delay","size","interval","min_train"):
        if hasattr(args,name) and getattr(args,name)<=0:
            root.error(f"--{name.replace('_','-')} must be positive")
    for name in ("edge","weather_weight","taker_rate","stress"):
        if hasattr(args,name) and not 0<=getattr(args,name)<=1:
            root.error(f"--{name.replace('_','-')} must be in [0, 1]")
    if getattr(args,"quote_tolerance",0)<0 or getattr(args,"seconds",0)<0:
        root.error("Quote tolerance and capture duration must be non-negative")
    if getattr(getattr(args,"decision",None),"tzinfo",None):
        root.error("--decision is a local wall time without a timezone suffix")
    try:
        args.call(args)
    except (ValueError,OSError) as error:
        print(f"Error: {error}",file=sys.stderr)
        return 1
    return 0


if __name__=="__main__":
    sys.exit(main())
