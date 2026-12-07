from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json
from tape_check import audit

j=json.loads(Path('outputs/audit-weather-favorites.json').read_text())
fills=[r for p in j.values() for r in p['rows'] if r['yes']['status']=='paper fill']
with ThreadPoolExecutor(4) as pool:
    records=list(pool.map(audit,fills))
Path('outputs/audit-weather-favorite-tape.json').write_text(json.dumps(records,indent=2))
print(records)
