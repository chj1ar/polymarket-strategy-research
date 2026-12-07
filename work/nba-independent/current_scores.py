from concurrent.futures import ThreadPoolExecutor
from datetime import date,timedelta
import json
from pathlib import Path
from urllib.request import urlopen
root=Path('work/nba-independent')
def fetch(day):
    u=f'https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates={day:%Y%m%d}'
    path=root/'espn'/f'{day}.json'
    if path.exists(): return None
    try:
        with urlopen(u,timeout=15) as r: data=json.load(r)
        if not data['events'] or day<date(2026,11,29):
            path.write_text(json.dumps(data))
        else:
            path.write_text(json.dumps(data))
        return None
    except (OSError,ValueError,KeyError) as error:
        return f'{day}: {error}'
first,last=date(2026,10,19),date(2026,11,29)
(root/'espn').mkdir(exist_ok=True)
with ThreadPoolExecutor(6) as ex:
    print([r for r in ex.map(fetch,(first+timedelta(days=i) for i in range((last-first).days+1))) if r],flush=True)
