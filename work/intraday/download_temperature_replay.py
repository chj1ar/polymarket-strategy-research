"""Download the November Polymarket US depth panel into the local workspace."""

from concurrent.futures import ThreadPoolExecutor
from argparse import ArgumentParser
from getpass import getpass
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / "outputs" / "temperature-recurrence-november-manifest.json"
CACHE = ROOT / "work" / "intraday" / "pmdata-november-depth"
HOLDOUT_MANIFEST = ROOT / "outputs" / "temperature-recurrence-holdout-manifest.json"
HOLDOUT_CACHE = ROOT / "work" / "intraday" / "pmdata-temperature-holdout"
BASE = "https://api.pmdata.dev/v1/polymarket_us/l2"


def api_key():
    saved = subprocess.run(
        ["/usr/bin/security", "find-generic-password", "-s", "pmdata-temperature-replay",
         "-a", "pmdata", "-w"], capture_output=True, text=True, check=False,
    )
    if saved.returncode == 0 and saved.stdout.strip():
        return saved.stdout.strip()
    if not sys.stdin.isatty():
        raise SystemExit("PMData Keychain item could not be read from this process.")
    key = getpass("PMData API key (input hidden): ").strip()
    if not key:
        raise SystemExit("No API key supplied.")
    return key


def is_parquet(file):
    if not file.is_file() or file.stat().st_size < 8:
        return False
    with file.open("rb") as handle:
        start = handle.read(4)
        handle.seek(-4, 2)
        return start == handle.read(4) == b"PAR1"


def retrieve(item, key, cache=None):
    day, slug = item
    dest = (cache or CACHE) / day / f"{slug}.parquet"
    if is_parquet(dest):
        return slug, "cached"
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(".part")
    older = "?include_incomplete=true" if day < "2026-11-08" else ""
    request = Request(f"{BASE}/{day.replace('-', '/')}/{slug}.parquet{older}")
    request.add_unredirected_header("api_key", key)
    try:
        for attempt in range(3):
            try:
                with urlopen(request, timeout=45) as response, part.open("wb") as out:
                    shutil.copyfileobj(response, out)
                if not is_parquet(part):
                    return slug, "response was not Parquet"
                part.replace(dest)
                return slug, "downloaded"
            except HTTPError as error:
                if error.code not in (429, 500, 502, 503, 504) or attempt == 2:
                    return slug, f"HTTP {error.code}"
                wait = error.headers.get("Retry-After", "")
                time.sleep(min(int(wait), 120) if wait.isdecimal() else 2 ** (attempt + 2))
            except URLError:
                if attempt == 2:
                    return slug, "network error"
                time.sleep(2 ** (attempt + 1))
    finally:
        part.unlink(missing_ok=True)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--holdout", action="store_true", help="Download the separate holdout date panel.")
    args = parser.parse_args()
    cache = HOLDOUT_CACHE if args.holdout else CACHE
    manifest = json.loads((HOLDOUT_MANIFEST if args.holdout else MANIFEST).read_text())
    items = [(event[-10:], leg["slug"]) for event, legs in manifest.items() for leg in legs]
    if all(is_parquet(cache / day / f"{slug}.parquet") for day, slug in items):
        print(f"All {len(items)} files are already present.")
        return
    key = api_key()
    missing = [item for item in items if not is_parquet(cache / item[0] / f"{item[1]}.parquet")]
    slug, status = retrieve(missing[0], key, cache)
    print(f"Test file {slug}: {status}", flush=True)
    if status != "downloaded":
        raise SystemExit("Stopped after the test-file request.")
    failed = []
    with ThreadPoolExecutor(3) as pool:
        for index, (slug, status) in enumerate(pool.map(lambda item: retrieve(item, key, cache), missing[1:]), 2):
            if status not in ("cached", "downloaded"):
                failed.append((slug, status))
                print(f"{slug}: {status}", flush=True)
            if index % 15 == 0 or index == len(missing):
                print(f"Processed {index}/{len(missing)} missing files", flush=True)
    print(f"{len(items) - len(failed)} / {len(items)} files ready in {cache}")
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
