from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
from time import sleep, time
from urllib.request import urlopen
from urllib.error import HTTPError

BASE = 'https://gateway.polymarket.us/v1'
DATE = '2026-11-29'
STATIONS = ('nychigh',)

def api(path):
    for attempt in range(2):
        sleep(1.1)
        try:
            with urlopen(BASE + path, timeout=10) as response:
                return json.load(response)
        except HTTPError as error:
            retry = error.headers.get('Retry-After')
            if error.code != 429 or attempt or (retry and not retry.isdigit()):
                raise
            if retry and int(retry) > 45:
                raise
            sleep(max(int(retry or 0),10))

def event(station):
    key = f'temp-{station}-{DATE}'
    found = api('/events/slug/' + key)['event']
    assert found['slug'] == key and not found['closed']
    return key, [m['slug'] for m in found['markets']]

def book(slug):
    data = api('/markets/' + slug + '/book')['marketData']
    assert data['marketSlug'] == slug
    return slug, dict(data, received_at=time())

def bid(data):
    return max((Decimal(l['px']['value']) for l in data['bids'] if Decimal(l['qty']) > 0), default=Decimal(0))

def best_offer(data):
    return min((Decimal(l['px']['value']) for l in data['offers'] if Decimal(l['qty']) > 0), default=None)

def available(data, limit):
    return sum(Decimal(l['qty']) for l in data['offers'] if Decimal(l['px']['value']) <= limit)

with ThreadPoolExecutor(1) as pool:
    events = dict(pool.map(event, STATIONS))
    slugs = [s for symbols in events.values() for s in symbols]
    frames = [dict(pool.map(book, slugs))]
    sleep(30)
    frames.append(dict(pool.map(book, slugs)))

summary = []
for event_key, symbols in events.items():
    favorite = max(symbols, key=lambda s: (bid(frames[0][s]), s))
    previous = frames[0][favorite]
    delayed = frames[1][favorite]
    limit = best_offer(previous)
    size_now = available(previous, limit) if limit is not None else Decimal(0)
    size_later = available(delayed, limit) if limit is not None else Decimal(0)
    price = bid(previous)
    assert delayed['received_at'] - previous['received_at'] >= 30
    summary.append(dict(event=event_key, favorite=favorite, bid=str(price), best_ask=str(limit),
                        shares_before=str(size_now), shares_after=str(size_later),
                        within_signal_band=Decimal('.75') <= price <= Decimal('.95')))
out = dict(label='Off-cutoff feed check for tomorrow’s markets',utc=datetime.now(timezone.utc).isoformat(),
           observed_books=[len(frame) for frame in frames],summary=summary,frames=frames)
Path('work/next-strategy/depth-probe.json').write_text(json.dumps(out, indent=2))
print(json.dumps({k: v for k, v in out.items() if k != 'frames'},indent=2))
