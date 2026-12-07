import json
from concurrent.futures import ThreadPoolExecutor
from extract import ROOT, SLUGS
from probe import JOBS, archive_url, connect

def get(job):
    hour, version = job
    day = hour[:10]
    event = json.loads((ROOT/(SLUGS[day]+'.json')).read_text())
    ids = [bytes.fromhex(m['conditionId'][2:]) for m in event['markets']]
    slots = ','.join('?' for _ in ids)
    url = archive_url(hour,version).replace('.economy.parquet','.opening_state.parquet')
    sql = f"""SELECT hex(asset_id), bids, asks, best_bid::double, best_ask::double, derived
          FROM read_parquet(?) WHERE market IN ({slots})"""
    try:
        with connect() as conn:
            rows = conn.execute(sql,[url,*ids]).fetchall()
        (ROOT/(day+'.open.json')).write_text(json.dumps(rows,default=str))
        print(day, len(rows), [(r[0][:6],len(r[1] or []),len(r[2] or []),r[-1]) for r in rows],flush=True)
    except Exception as exc:
        print(day, str(exc)[:500],flush=True)

if __name__=='__main__':
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(get,JOBS[-3:]))
