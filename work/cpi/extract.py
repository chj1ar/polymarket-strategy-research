from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json
from probe import JOBS, archive_url, connect

ROOT = Path(__file__).resolve().parent
SLUGS = {
 '2026-03-11':'february-inflation-us-monthly-231',
 '2026-04-10':'march-inflation-us-monthly',
 '2026-05-12':'april-inflation-us-monthly',
 '2026-06-10':'may-inflation-us-monthly',
 '2026-07-14':'june-inflation-us-monthly-20260610151033433',
 '2026-08-12':'july-inflation-us-monthly-20260714151042665',
 '2026-09-11':'august-inflation-us-monthly-1786474662954',
 '2026-10-14':'september-inflation-us-monthly',
 '2026-11-10':'october-inflation-us-monthly',
}

def read(job, source_override=None):
    hour, version = job
    day = hour[:10]
    market = json.loads((ROOT / (SLUGS[day]+'.json')).read_text())
    ids = [m['conditionId'] for m in market['markets']]
    slots = ','.join('?' for _ in ids)
    url = archive_url(hour, version)
    local = ROOT / (hour + '.parquet')
    if local.exists():
        url = str(local)
    if source_override:
        url = source_override
    end = hour + ':20:30+00:00'
    if version == 'pmxt/v1':
        sql = f"""SELECT epoch_ms(timestamp_received), update_type, data
                  FROM read_parquet(?) WHERE market_id IN ({slots})
                  AND timestamp_received <= ?::timestamptz ORDER BY timestamp_received"""
    elif version in ('pmxt/v2','third-party/ag6'):
        ids = [x.encode() for x in ids]
        sql = f"""SELECT epoch_ms(timestamp_received), asset_id, event_type, bids, asks,
                         side, price::double, size::double, fee_rate_bps, best_bid::double, best_ask::double
                  FROM read_parquet(?) WHERE market IN ({slots})
                  AND timestamp_received <= ?::timestamptz ORDER BY timestamp_received"""
    else:
        ids = [bytes.fromhex(x[2:]) for x in ids]
        sql = f"""SELECT epoch_ms(timestamp) + recv_lag_ms, hex(asset_id), event_type, bids, asks,
                         side, price::double, size::double, fee_rate_bps, best_bid::double, best_ask::double, mirror_dropped
                  FROM read_parquet(?) WHERE market IN ({slots})
                  AND timestamp + recv_lag_ms * INTERVAL '1 millisecond' <= ?::timestamptz
                  ORDER BY 1, row_ordinal"""
    try:
        with connect() as conn:
            rows = conn.execute(sql,[url,*ids,end]).fetchall()
        (ROOT/(day+'.tape.json')).write_text(json.dumps(rows,default=str))
        print(day,len(rows),str(rows[:1])[:2200],flush=True)
    except Exception as exc:
        print(day,str(exc)[:500],flush=True)

if __name__=='__main__':
    with ThreadPoolExecutor(9) as pool:
        list(pool.map(read,JOBS))
