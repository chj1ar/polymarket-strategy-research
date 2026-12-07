from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.request import urlopen,Request
import json
root=Path('work/nba-independent')
repo='https://api.github.com/repos/johnson-lee-v0/NBA-Games-Outcome'
def get(u):
    with urlopen(Request(u,headers={'User-Agent':'market-research/1'}),timeout=20) as f:
        return f.read()
commit=json.loads(get(repo+'/commits/main'))['sha']
tree=json.loads(get(repo+'/git/trees/'+commit+'?recursive=1'))
paths=[e['path'] for e in tree['tree'] if e['path'].startswith('data/processed/')]
print('Commit:',commit,flush=True)
print(*paths,sep='\n',flush=True)
raw='https://raw.githubusercontent.com/johnson-lee-v0/NBA-Games-Outcome/'+commit+'/'
urls={'moneylines.csv.gz':raw+'data/processed/odds_moneyline.csv.gz',
      'closing-crosswalk.csv.gz':raw+'data/processed/odds_event_crosswalk.csv.gz',
      'nba-live.json':'https://cdn.nba.com/static/json/staticData/scheduleLeagueV2_1.json',
      'sportsbook-snapshot.json':'https://raw.githubusercontent.com/kevbowl/odds-fetcher/main/odds/nba.json',
      'sportsbook-summary.json':'https://raw.githubusercontent.com/kevbowl/odds-fetcher/main/odds/summary.json'}
for path in paths:
    if Path(path).name in ('games.csv.gz','game_schedule.csv.gz','games_schedule.csv.gz','games.csv','league_games.csv.gz','schedule_context.csv.gz'):
        urls[Path(path).name]=raw+path
def save(item):
    name,url=item
    try:
        content=get(url)
        (root/name).write_bytes(content)
        return name,len(content)
    except (OSError,ValueError) as exc: return name,str(exc)
with ThreadPoolExecutor(5) as pool:
    print(*pool.map(save,urls.items()),sep='\n',flush=True)
(root/'data-sources.json').write_text(json.dumps(urls,indent=2))
