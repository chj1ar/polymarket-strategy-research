import json, concurrent.futures,urllib.request
from pathlib import Path
root=Path(__file__).resolve().parent
events=json.loads((root/'scoreboard.json').read_text())['events']
def get(e):
    ident=e['id']
    away,home=(z.lower() for z in e['shortName'].split(' @ '))
    abbrev={'wsh':'was','bkn':'bkn','cha':'cha'}
    slug=f"nba-{abbrev.get(away,away)}-{abbrev.get(home,home)}-2026-11-28"
    for kind,url in [('gamma',f'https://gamma-api.polymarket.com/events/slug/{slug}'),
                     ('espn',f'https://site.api.espn.com/apis/site/v2/sports/basketball/nba/summary?event={ident}')]:
        try:
            with urllib.request.urlopen(url,timeout=10) as resp: data=json.load(resp)
            (root/f'{ident}-{kind}.json').write_text(json.dumps(data))
            if kind=='espn':
                print(ident,[(a.get('wallclock'),a.get('clock'),a.get('text')) for a in data['plays'][-4:]],flush=True)
            else:
                matched=[m for m in data['markets'] if m.get('sportsMarketType') in ('moneyline','spreads')]
                print(ident,slug,len(matched),data.get('startTime'),flush=True)
        except OSError as ex: print(ident,slug,kind,ex,flush=True)
with concurrent.futures.ThreadPoolExecutor(5) as pool: list(pool.map(get,events))
