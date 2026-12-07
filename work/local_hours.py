from datetime import timedelta,date
from pathlib import Path
from subprocess import run
from replay import market_day

root=Path("work/hour")
root.mkdir(exist_ok=True)
for i in range(0,41,3):
    d=date(2026,7,1)+timedelta(days=i)
    src=Path("work/events")/(str(d)+".json")
    day=market_day(src)
    if not day: continue
    dest=root/day["url"].rsplit("/",1)[-1]
    temp=dest.with_suffix(".part")
    if not dest.exists():
        rc=run(["curl","-fLsS","--max-time","70","--retry","2","--retry-max-time","95",day["url"],"-o",str(temp)]).returncode
        if rc:
            print(d,"download failed",rc,flush=True)
            continue
        temp.replace(dest)
    run(["python3","work/replay.py",str(d),str(d),"1"],check=True)
    if (Path("work/books")/(str(d)+".json")).exists():
        dest.unlink()
