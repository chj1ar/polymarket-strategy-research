from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from subprocess import run
from replay import market_day, run as replay
import sys

def extract(d):
    day=market_day(Path("work/events")/(d+".json"))
    if not day:
        return
    dest=Path("work/hour")/day["url"].rsplit("/",1)[-1]
    part=dest.with_suffix(".part")
    if not dest.exists():
        for _ in range(2):
            process=run(["curl","-fLsS","--max-time","110","--continue-at","-","-o",str(part),day["url"]])
            if process.returncode==0:
                part.replace(dest)
                break
        else:
            print(d,"archive unavailable",flush=True)
            return
    replay(day)
    if (Path("work/books")/(d+".json")).exists():
        dest.unlink(missing_ok=True)

with ThreadPoolExecutor(3) as pool:
    list(pool.map(extract,sys.argv[1:]))
