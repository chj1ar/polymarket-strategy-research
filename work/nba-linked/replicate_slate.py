"""Out-of-sample NBA moneyline/spread paper replay from public v3.1 archives."""

import argparse
from bisect import bisect_right
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import hashlib
import json
from pathlib import Path
import subprocess
from urllib.error import HTTPError
from urllib.request import urlopen

from audit import BASE, ROOT, ms, run
from pilot import rules, stamp
from sequential_replay import replay_market, walk


ESPN = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
GAMMA = "https://gamma-api.polymarket.com/events/slug"
ARCHIVE = "https://dl.pendulumflow.com/v3.1"
DELAYS = (25, 50, 100, 250, 1000)
QTY = 58


def read(url):
    with urlopen(url, timeout=15) as response:
        return json.load(response)


def game(raw, date, work):
    ident = raw["id"]
    abbrev = {"wsh":"was", "utah":"uta", "no":"nop", "ny":"nyk", "gs":"gsw", "sa":"sas",
              "phx":"phx", "bkn":"bkn", "njn":"bkn"}
    espn = read(f"{ESPN}/summary?event={ident}")
    a, b = [part.lower() for part in raw["shortName"].split(" @ ")]
    names = [(abbrev.get(a,a), abbrev.get(b,b)), (a,b)]
    meta = None
    for away, home in dict.fromkeys(names):
        try:
            meta = read(f"{GAMMA}/nba-{away}-{home}-{date}")
            break
        except HTTPError as exc:
            if exc.code != 404:
                raise
    if meta is None:
        return dict(espn_event=ident, status="market metadata unavailable", name=raw["shortName"])
    (work / f"{ident}-gamma.json").write_text(json.dumps(meta))
    try:
        end = stamp(next(p["wallclock"] for p in reversed(espn["plays"]) if p["text"] == "End of Game"))
        final_period = espn["plays"][-1]["period"]["number"]
        first = min(stamp(p["wallclock"]) for p in espn["plays"]
                    if p["period"]["number"] == final_period and p.get("wallclock"))
        _, pairs, moneyline = rules(meta)
        if not pairs:
            raise ValueError("No rule-matched pairs")
        comp = espn["header"]["competitions"][0]["competitors"]
        scores = {q["team"]["name"]:int(q["score"]) for q in comp}
        markets = {x["slug"]:x for x in meta["markets"]}

        def winner(slug):
            row = markets[slug]
            outcomes = json.loads(row["outcomes"])
            winners = [name for name, px in zip(outcomes, json.loads(row["outcomePrices"])) if float(px) == 1]
            if len(winners) != 1:
                raise ValueError(f"Market not settled in metadata: {slug}")
            return winners[0]

        if winner(moneyline) != max(scores, key=scores.get):
            raise ValueError("Moneyline settlement disagreement")
        for pair in pairs:
            team = pair["team"]
            other = next(name for name in scores if name != team)
            if winner(pair["market"]) != (team if scores[team]-scores[other]>=pair["min_margin"] else other):
                raise ValueError("Spread settlement disagreement")
    except (ValueError, KeyError, StopIteration) as exc:
        return dict(espn_event=ident, game=meta["slug"], status=str(exc))
    start, stop = max(first, end - timedelta(minutes=10)), end - timedelta(seconds=10)
    boundary = start.replace(minute=0,second=0,microsecond=0) + timedelta(hours=1)
    periods = [(start, stop)] if boundary >= stop else [(start, boundary), (boundary, stop)]
    return dict(game=meta["slug"], scores=scores, espn_event=ident, status="ready",
                periods=[[p.isoformat(), q.isoformat()] for p,q in periods])


def download_hour(day, hour, work):
    prefix = f"{day}T{hour}"
    url = f"{ARCHIVE}/{day}/{hour}/{prefix}"
    manifest = read(url + ".manifest.json")
    required = {f"{prefix}.sports.nba.parquet":f"{hour}.parquet",
                f"{prefix}.sports.nba.provenance.parquet":f"{hour}-sports.nba.provenance.parquet",
                f"{prefix}.opening_state.parquet":f"{hour}-opening_state.parquet"}
    folder = work / day
    folder.mkdir(exist_ok=True)
    for record in manifest["files"]:
        name = record["file"]
        if name not in required:
            continue
        dest = folder / required.pop(name)
        if not dest.is_file() or dest.stat().st_size != record["size"]:
            part = dest.with_suffix(".part")
            subprocess.run(["curl","-fsS","--max-time","120","--retry","2",f"{ARCHIVE}/{day}/{hour}/{name}",
                            "-o",str(part)], check=True)
            part.replace(dest)
        with dest.open("rb") as handle:
            digest = hashlib.sha256()
            for block in iter(lambda:handle.read(1024*1024),b""):
                digest.update(block)
        if digest.hexdigest() != record["sha256"]:
            raise ValueError(f"Archive checksum mismatch: {name}")
    if required:
        raise ValueError(f"Archive files missing for {prefix}")
    print("Downloaded and checked", prefix, flush=True)


def paper(series, tokens, assets, signal, end, delays):
    clocks = sorted(series)

    def fill(token, time):
        idx = bisect_right(clocks, time)-1
        return walk(series[clocks[idx]][token], QTY, assets[token][2]) if idx >= 0 else None

    first = [fill(tok,signal) for tok in tokens]
    if any(not row or row[0]<1 for row in first):
        return None
    edge = QTY - sum(row[0]+row[1] for row in first)
    if edge <= 0:
        return None
    outcomes = {}
    for name, steps in (("parallel",(1,1)), ("moneyline_first",(1,2)), ("spread_first",(2,1))):
        outcomes[name] = {}
        for delay in delays:
            if signal + max(steps)*delay > end:
                outcomes[name][delay] = None
                continue
            got = [fill(tok,signal+step*delay) for tok,step in zip(tokens,steps)]
            outcomes[name][delay] = bool(
                all(row and row[0]>=1 and row[2]<=old[2]+1e-8 for row, old in zip(got,first))
                and QTY-sum(row[0]+row[1] for row in got)>0
            )
    return dict(signal_ms=signal, floor_margin=round(edge,6), completions=outcomes)


def replay(game, work, unavailable):
    if game["status"] != "ready":
        return game
    metadata = work / f"{game['espn_event']}-gamma.json"
    assets,pairs,_ = rules(json.loads(metadata.read_text()))
    found, covered, omissions, unseeded = [], set(), [], []
    for s,e in game["periods"]:
        start, stop = stamp(s), stamp(e)
        # Give a period ending at the hour boundary the preceding hour's file.
        last = stop-timedelta(milliseconds=1)
        same_hour = start.strftime("%Y-%m-%dT%H") == last.strftime("%Y-%m-%dT%H")
        if not same_hour:
            raise ValueError("Expected one hour per segment")
        day,hour = start.strftime("%Y-%m-%d"),start.strftime("%H")
        if (day,hour) in unavailable:
            omissions.append([s,e,unavailable[day,hour]])
            continue
        folder = work / day
        required = [folder / f"{hour}{suffix}" for suffix in (".parquet", "-sports.nba.provenance.parquet")]
        if not all(path.is_file() for path in required):
            omissions.append([s,e,"missing order-book updates or provenance"])
            continue
        seeded = (folder/f"{hour}-opening_state.parquet").is_file()
        if not seeded:
            unseeded.append([s,e])
        local = folder / metadata.name
        local.write_bytes(metadata.read_bytes())
        segment = dict(game,start_utc=s,stop_utc=last.isoformat())
        checked = run(segment,"seeded" if seeded else "primary",folder,fixed_shares=QTY)
        covered.update(p["market"] for p in checked["pairs"] if "covered" in p["time_ms"])
        for pair in checked["pairs"]:
            for signal in pair["runs"].get("fixed_size",[]):
                found.append((signal["start"],pair["market"],segment,folder,signal["end"]-signal["start"],seeded))
    result = dict(game, pairs_verified=len(pairs), pairs_with_covered_quote=len(covered),
                  positive_fixed_size_segments=len(found), omissions=omissions, unseeded=unseeded, first_signal=None)
    for at,slug,segment,folder,duration,seeded in sorted(found,key=lambda r:(r[0],r[1])):
        pair = next(p for p in pairs if p["market"]==slug)
        end = min(at+2200, ms(segment["stop_utc"]))
        series = replay_market(segment,pair,assets,at,end,root=folder,seeded=seeded)
        attempt = paper(series,[pair["moneyline"],pair["spread"]],assets,at,end,DELAYS)
        if attempt is not None:
            result["first_signal"] = dict(attempt,spread=slug,quoted_window_ms=duration)
            break
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dates", nargs="*")
    parser.add_argument("--offline-from", type=Path)
    parser.add_argument("--output",type=Path,required=True)
    args = parser.parse_args()
    work = ROOT/"replication"
    work.mkdir(exist_ok=True)
    if args.offline_from:
        previous = json.loads(args.offline_from.read_text())
        results = [replay(g,work,{}) for g in previous["games"]]
        args.output.write_text(json.dumps(dict(dates=previous["dates"],qty=QTY,delays=DELAYS,games=results),
                                          indent=2)+"\n")
        return
    if not args.dates:
        parser.error("supply dates or --offline-from")
    selected = []
    with ThreadPoolExecutor(4) as pool:
        for day in args.dates:
            score = read(f"{ESPN}/scoreboard?dates={day.replace('-','')}")
            selected.extend(pool.map(lambda x:game(x,day,work),
                                      [x for x in score["events"] if x["status"]["type"]["completed"]]))
    jobs = sorted({(s[:10],s[11:13]) for g in selected for s,_ in g.get("periods",[])})

    def download(job):
        try:
            download_hour(*job,work)
        except (OSError, ValueError, subprocess.CalledProcessError) as exc:
            return job,str(exc)
        return job,None

    with ThreadPoolExecutor(4) as pool:
        unavailable = {job:error for job,error in pool.map(download,jobs) if error}
    results = [replay(g,work,unavailable) for g in selected]
    args.output.write_text(json.dumps(dict(dates=args.dates,qty=QTY,delays=DELAYS,games=results),
                                      indent=2)+"\n")
    print(f"Scanned {len(results)} scheduled games, {sum(bool(g.get('first_signal')) for g in results)} signals.")


if __name__=="__main__":
    main()
