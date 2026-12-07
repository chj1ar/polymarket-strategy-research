"""Fetch station-specific operational NWS temperature guidance from the IEM archive.

Usage: python3 mos.py --start 2026-03-01 --end 2026-06-30 \
  --station KLGA --zone America/New_York --out work/forecasts
Start and end are target dates. Times require Python 3.9 or newer with zoneinfo.
"""
import argparse
import csv
import datetime as dt
import gzip
import io
import json
from collections import defaultdict
from pathlib import Path
import time
from urllib import parse, request
from zoneinfo import ZoneInfo

UTC = dt.timezone.utc
SOURCE = 'https://mesonet.agron.iastate.edu/cgi-bin/request/mos.py'
MODELS = ('GFS', 'NBS', 'NAM')


def chunks(start, end):
    while start <= end:
        last = min(end, start + dt.timedelta(days=30))
        yield start, last
        start = last + dt.timedelta(days=1)


def download(model, station, start, end, out):
    file = out / f'{station}_{model}_{start}_{end}.csv.gz'
    params = dict(station=station, model=model, sts=f'{start}T00:00Z',
                  ets=f'{end}T23:59Z', format='csv')
    url = SOURCE + '?' + parse.urlencode(params)
    if not file.exists():
        req = request.Request(url, headers={'User-Agent':'temperature-market-research/1'})
        for attempt in range(3):
            try:
                with request.urlopen(req, timeout=90) as response:
                    data = response.read()
                if not data.startswith(b'runtime,ftime,'):
                    raise ValueError(f'Unexpected MOS response: {data[:100]!r}')
                break
            except Exception:
                if attempt == 2:
                    raise
                time.sleep(2**attempt)
        temp = file.with_suffix('.part')
        temp.write_bytes(gzip.compress(data))
        temp.replace(file)
    return file, url


def extract(files, start, end, model, station, zone):
    # Use the fixed 12 or 13Z cycle on the day preceding the local target date.
    # 13Z NBS was replaced by 12Z May 2026. Both are far in advance of 18 local.
    by_date = defaultdict(dict)
    cycles = {}
    for file in files:
        with gzip.open(file, 'rt') as stream:
            for row in csv.DictReader(stream):
                run = dt.datetime.fromisoformat(row['runtime']).replace(tzinfo=UTC)
                if run.hour not in ((12, 13) if model == 'NBS' else (12,)):
                    continue
                valid = dt.datetime.fromisoformat(row['ftime']).replace(tzinfo=UTC)
                target = run.astimezone(zone).date() + dt.timedelta(days=1)
                if not start <= target <= end or valid.astimezone(zone).date() != target:
                    continue
                if not row.get('tmp', '').strip():
                    continue
                try:
                    val = float(row['tmp'])
                except ValueError:
                    continue
                if not -85 <= val <= 130:
                    continue
                if target in cycles and cycles[target] != run:
                    raise ValueError(f'Conflicting cycles, station {station}, day {target}')
                cycles[target] = run
                by_date[target][valid] = val

    for target, values in sorted(by_date.items()):
        # Archive grid is normally three-hourly. Refuse partial target days.
        local_begin = dt.datetime.combine(target, dt.time.min, zone).astimezone(UTC)
        local_end = dt.datetime.combine(target + dt.timedelta(days=1),
                                        dt.time.min, zone).astimezone(UTC)
        first, last = min(values), max(values)
        ordered = sorted(values)
        hours3 = dt.timedelta(hours=3)
        if first-local_begin >= hours3 or local_end-last > hours3:
            continue
        if any(b-a > hours3 for a,b in zip(ordered, ordered[1:])):
            continue
        if len(values) < 7:
            continue
        yield {'station':station, 'date':target.isoformat(), 'model':model,
               'init_utc':cycles[target].isoformat(), 'temp_f':max(values.values()),
               'n_valid_samples':len(values), 'first_valid_utc':first.isoformat(),
               'last_valid_utc':last.isoformat()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--start', type=dt.date.fromisoformat, required=True)
    parser.add_argument('--end', type=dt.date.fromisoformat, required=True)
    parser.add_argument('--station', required=True)
    parser.add_argument('--zone', required=True)
    parser.add_argument('--models', default=','.join(MODELS))
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    cache = args.out / 'mos_cache'
    cache.mkdir(exist_ok=True)
    urls = []
    all_rows = []
    for model in args.models.split(','):
        files = []
        for a,b in chunks(args.start - dt.timedelta(days=1), args.end - dt.timedelta(days=1)):
            file, url = download(model, args.station, a, b, cache)
            files.append(file)
            urls.append(url)
        rows = list(extract(files, args.start, args.end, model, args.station, ZoneInfo(args.zone)))
        print(args.station, model, len(rows), flush=True)
        all_rows.extend(rows)
    if not all_rows:
        raise ValueError('No complete station-days returned')
    prefix = f'{args.station}_{args.start}_{args.end}'
    with (args.out / f'{prefix}.csv').open('w') as stream:
        w = csv.DictWriter(stream, fieldnames=list(all_rows[0]))
        w.writeheader()
        w.writerows(all_rows)
    (args.out / f'{prefix}_sources.json').write_text(json.dumps(urls, indent=2))


if __name__ == '__main__':
    main()
