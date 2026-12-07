import datetime as d, json, pathlib, requests, concurrent.futures

def run(day):
    slug = f'highest-temperature-in-nyc-on-{day:%B}'.lower()+f'-{day.day}-{day.year}'
    dest=pathlib.Path('work/events')/(str(day)+'.json')
    if not dest.exists():
        u='https://gamma-api.polymarket.com/events/slug/'+slug
        for attempt in range(3):
            try:
                r=requests.get(u,timeout=15)
                if r.status_code == 404: return str(day)
                r.raise_for_status()
                dest.write_text(r.text)
                break
            except requests.RequestException:
                if attempt == 2: return str(day)
    return None

start=d.date(2026,5,1); end=d.date(2026,8,10)
with concurrent.futures.ThreadPoolExecutor(8) as p:
    failed=[x for x in p.map(run,(start+d.timedelta(i) for i in range((end-start).days+1))) if x]
print('Missing:',failed)
