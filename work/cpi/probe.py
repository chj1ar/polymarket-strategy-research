from concurrent.futures import ThreadPoolExecutor

JOBS = [
    ('2026-03-11T12','pmxt/v1'),('2026-04-10T12','pmxt/v1'),
    ('2026-05-12T12','pmxt/v2'),('2026-06-10T12','pmxt/v2'),('2026-07-14T12','pmxt/v2'),
    ('2026-08-12T12','third-party/ag6'),('2026-09-11T12','v3.1'),
    ('2026-10-14T12','v3.1'),('2026-11-10T13','v3.1'),
]
def archive_url(hour, version):
    root = 'https://dl.pendulumflow.com/'
    if version.startswith('pmxt') or version == 'third-party/ag6':
        return f'{root}{version}/polymarket_orderbook_{hour}.parquet'
    return f'{root}{version}/{hour[:10]}/{hour[-2:]}/{hour}.economy.parquet'

def connect():
    import duckdb

    conn = duckdb.connect(config={'threads':1})
    conn.execute("LOAD './work/duck_ext/httpfs.duckdb_extension'")
    conn.execute("SET http_timeout=12")
    conn.execute("SET http_retries=1")
    return conn

def probe(job):
    hour,version = job
    try:
        with connect() as conn:
            print(hour,conn.execute('DESCRIBE SELECT * FROM read_parquet(?)',[archive_url(hour,version)]).fetchall(),flush=True)
    except Exception as exc:
        print(hour,str(exc)[:500],flush=True)
if __name__=='__main__':
    with ThreadPoolExecutor(9) as pool:
        list(pool.map(probe,JOBS))
