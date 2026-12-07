"""Enumerate settlement states and price cross-event covers of up to four legs."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import gzip
from itertools import combinations, product
import json
import re
import time
from datetime import datetime, timezone

from complete_baskets import BOOKS, GAMMA, ROOT, decode, fill, request
from linked_payouts import leg


ASSETS = {"bitcoin": "BTC", "ethereum": "ETH", "solana": "SOL", "xrp": "XRP"}
MONTHLY = ("fed-decision-in-december-20260729232808632",
           "fed-decision-in-january-20260729233815502", "fed-decision-in-march-2027")
PATHS = ("fed-decisions-sepdec", "fed-decisions-oct-jan", "fed-decisions-dec-mar")
ACT = ("clarity-act-signed-into-law-in-2026",
       "crypto-market-structure-legislation-becomes-law-in-2026-20260727223933088")
SIZES = (5, 10, 25, 50, 100)
DIRECTIONS = ("Cut", "Pause", "Hike")
MONTH_DATES = (("December 8-9, 2026", "December 8 to 9, 2026"),
               ("January 26-27, 2027", "January 26 to 27, 2027"),
               ("March 16-17, 2027", "March 16 to 17, 2027"))
BRACKETS = ("50+ bps decrease", "25 bps decrease", "No change",
            "25 bps increase", "50+ bps increase")
CRYPTO = [(asset, day, kind, f"{asset}-{kind}-on-december-{day}-2026")
          for asset, day, kind in product(ASSETS, (4, 5, 6), ("above", "price"))]


def event(slug):
    try:
        return request(GAMMA+"/events/slug/"+slug)
    except Exception as exc:
        if "404" in str(getattr(exc, "stderr", "")):
            return None
        raise


def market_rules(events):
    return {m["slug"]: m["description"] for e in events for m in e["markets"]}


def active_options(events):
    return [(e, m, item) for e in events for m in e["markets"] if (item := leg(e, m))]


def price_test(label):
    label = label.replace(",", "").replace("–", "-").strip()
    m = re.fullmatch(r"([<>])?([\d.]+)(?:-([\d.]+))?", label)
    if not m:
        raise ValueError(label)
    edge, lo, hi = m.groups()
    return edge, Decimal(lo), Decimal(hi) if hi else None


def crypto_family(above, brackets, ticker):
    events = [above, brackets]
    options = active_options(events)
    signatures = []
    for e, m, item in options:
        rule = m["description"].lower()
        assert f"{ticker.lower()}/usdt" in rule and 'final "close"' in rule
        assert "closing at 12:00 in the et timezone (noon)" in rule and "binance" in rule
        bound, a, b = price_test(m["groupItemTitle"])
        if e == above:
            assert not bound and b is None and "higher than the price specified" in rule
        else:
            assert "resolve to the higher range bracket" in rule and (bound or b is not None)
        signatures.append((e == above, bound, a, b))
    boundaries = sorted({x for _, _, a, b in signatures for x in (a, b) if x is not None})
    points = [boundaries[0]-1, *boundaries, boundaries[-1]+1,
              *((a+b)/2 for a, b in zip(boundaries, boundaries[1:]))]
    # At the open-ended upper bucket's boundary, admit both possible readings.
    scenarios = [(p, inclusive) for p in points for inclusive in (False, True)]
    truth = []
    for is_above, bound, a, b in signatures:
        mask = []
        for p, inclusive in scenarios:
            if is_above:
                yes = p > a
            elif bound == "<":
                yes = p < a
            elif bound == ">":
                yes = p > a or (p == a and inclusive)
            else:
                yes = a <= p < b
            mask.append(yes)
        truth.append([*mask, False])  # source absent, both product types settle No
    return options, truth


def fed_family(monthly, paths):
    options = active_options([*monthly, *paths])
    scenarios = list(product(DIRECTIONS, DIRECTIONS, range(5), range(5), range(5)))
    titles = {}
    for e in paths:
        labels = [m["groupItemTitle"].replace("–", "-") for m in e["markets"]]
        assert len(set(m["description"] for m in e["markets"])) == 1
        rule = e["markets"][0]["description"]
        assert "upper bound of the target federal funds rate" in rule
        assert "regularly scheduled meetings" in rule and "Other" in rule
        assert "December 8" in rule
        titles[e["slug"]] = set(labels)-{"Other"}
    truth = []
    for e, m, item in options:
        label = m["groupItemTitle"].replace("–", "-")
        if e in monthly:
            index = monthly.index(e)
            rule = m["description"]
            assert any(day in rule for day in MONTH_DATES[index]), e["slug"]
            assert "upper bound of the target federal funds rate" in rule
            truth.append([s[index+2] == BRACKETS.index(label) for s in scenarios])
        else:
            month_indices = ((0, 1, 2), (1, 2, 3), (2, 3, 4))[paths.index(e)]
            group = titles[e["slug"]]
            assert label == "Other" or len(label.split("-")) == 3
            values = []
            for sep, octo, *dec_jan_mar in scenarios:
                choices = (sep, octo, *(DIRECTIONS[(0, 0, 1, 2, 2)[i]] for i in dec_jan_mar))
                path = "-".join(choices[i] for i in month_indices)
                values.append((path if path in group else "Other") == label)
            truth.append(values)
    return options, truth


def act_family(events):
    options = active_options(events)
    if len(options) != 2:
        return [], []
    narrow, broad = (m["description"] for _, m, _ in options)
    assert "H.R.3633" in narrow and "H.R.3633" in broad
    assert "December 31, 2026, 11:59 PM ET" in narrow and "December 31, 2026, 11:59 PM ET" in broad
    assert "Examples of qualifying legislation include" in broad
    return options, [[False, False, True], [False, True, True]]


def signed(options, truth):
    if not options:
        return [], 0
    universe = (1 << len(truth[0]))-1
    rows = []
    for (_, _, item), flags in zip(options, truth):
        yes = sum(1 << i for i, flag in enumerate(flags) if flag)
        rows.extend([dict(item, side="yes", mask=yes), dict(item, side="no", mask=universe ^ yes)])
    return rows, universe


def covers(legs, universe):
    result = []
    masks = [leg["mask"] for leg in legs]
    for n in range(2, 5):
        for idx in combinations(range(len(masks)), n):
            union = 0
            for i in idx:
                union |= masks[i]
            if union != universe or len({legs[i]["event"] for i in idx}) < 2:
                continue
            if any(mask == universe for mask in (masks[i] for i in idx)):
                continue
            if any(cover(subset, masks) == universe for subset in combinations(idx, n-1)):
                continue
            result.append(idx)
    return result


def nba_families():
    events = request(GAMMA+"/events", params=dict(
        tag_slug="nba", closed="false", active="true", limit=20,
        order="volume24hr", ascending="false",
    ))
    families, texts = {}, {}
    for e in events:
        game = re.fullmatch(r"nba-([a-z]+)-([a-z]+)-2026-12-0[3456]", e["slug"])
        if not game:
            continue
        teams = game.groups()
        by_team = {team: [] for team in teams}
        totals = []
        legs = []
        for m in e["markets"]:
            kind = m.get("sportsMarketType")
            if kind not in ("team_totals", "totals") or m.get("closed") or not m.get("acceptingOrders"):
                continue
            prefix, sep, fallback = m["description"].partition(
                "If this market's outcome was definitively determined"
            )
            if not sep or "this market will resolve 50-50" not in fallback:
                continue
            threshold = re.search(r'(?:score|combine to score) (\d+) or more points in this game', prefix)
            if not threshold:
                continue
            line = int(threshold[1])
            tokens = decode(m.get("clobTokenIds")) or []
            outcomes = decode(m.get("outcomes")) or []
            schedule = m.get("feeSchedule") or {}
            if (len(tokens) != 2 or set(outcomes) != {"Over","Under"}
                    or m.get("feesEnabled") and "rate" not in schedule):
                continue
            contract = dict(slug=m["slug"], condition=m["conditionId"], event=e["slug"],
                            rate=schedule.get("rate", 0) if m.get("feesEnabled") else 0,
                            exponent=schedule.get("exponent", 1),
                            **{s.lower(): tok for s, tok in zip(outcomes, tokens)})
            if kind == "team_totals":
                match = re.search(r"-team-total-([a-z]+)-", m["slug"])
                if not match or match[1] not in teams or "including all overtime periods" not in prefix:
                    continue
                by_team[match[1]].append((line, fallback, len(legs)))
            elif "combined total" in prefix:
                totals.append((line, fallback, len(legs)))
            else:
                continue
            legs.extend([dict(contract, side="over"), dict(contract, side="under")])
            texts[m["slug"]] = m["description"]
        indices = []
        for (a, fa, ia), (b, fb, ib), (t, ft, it) in product(
            by_team[teams[0]], by_team[teams[1]], totals
        ):
            if fa != fb or fa != ft:
                continue
            if t <= a+b:
                indices.append((ia+1, ib+1, it))
            if t >= a+b-1:
                indices.append((ia, ib, it+1))
        if indices:
            families[e["slug"]] = (legs, None, indices)
    return families, texts


def cover(indices, masks):
    total = 0
    for i in indices:
        total |= masks[i]
    return total


def collect(families):
    ids = sorted({leg[leg["side"]] for legs, _, _ in families.values() for leg in legs})

    def batch(chunk):
        data = request(BOOKS, body=[dict(token_id=token) for token in chunk])
        return time.time(), data

    books = {}
    with ThreadPoolExecutor(6) as pool:
        for received, data in pool.map(batch, (ids[i:i+75] for i in range(0, len(ids), 75))):
            for book in data:
                books[book["asset_id"]] = dict(book, received=received)
    return books


def evaluate(families, frames):
    result = {}
    for family, (legs, states, indices) in families.items():
        prices = {}
        for qty in SIZES:
            by_len = {n: dict(priced=0, positive=0, cheapest=None) for n in (2, 3, 4)}
            for index, frame in enumerate(frames):
                quotes = []
                for row in legs:
                    book = frame.get(row[row["side"]])
                    order = fill(book, row, qty) if book and book["market"] == row["condition"] else None
                    quotes.append((sum(order), book["received"]) if order else None)
                for ids in indices:
                    orders = [quotes[i] for i in ids]
                    if not all(orders):
                        continue
                    stamps = [received for _, received in orders]
                    if max(stamps) - min(stamps) > 2:
                        continue
                    cost = sum(paid for paid, _ in orders)
                    stats = by_len[len(ids)]
                    stats["priced"] += 1
                    stats["positive"] += cost < qty-1e-5
                    if not stats["cheapest"] or cost < stats["cheapest"]["cost"]:
                        stats["cheapest"] = dict(cost=round(cost, 6), frame=index,
                                                 legs=[(legs[i]["slug"], legs[i]["side"]) for i in ids])
            prices[qty] = by_len
        result[family] = dict(states=states, minimal_covers_by_leg_count=Counter(map(len, indices)),
                              size_checks=prices)
    return result


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--nba", action="store_true")
    args = parser.parse_args()
    if args.nba:
        families, texts = nba_families()
        run(families, texts, "team-points-linked-payouts")
        return
    slugs = [row[-1] for row in CRYPTO]+[*MONTHLY, *PATHS, *ACT]
    with ThreadPoolExecutor(7) as pool:
        metadata = dict(zip(slugs, pool.map(event, slugs)))
    original = {}
    for asset, day in product(ASSETS, (4, 5, 6)):
        events = [metadata[f"{asset}-{kind}-on-december-{day}-2026"] for kind in ("above", "price")]
        if all(events):
            original[f"{asset}-{day}"] = crypto_family(*events, ASSETS[asset])
    if all(metadata[s] for s in (*MONTHLY, *PATHS)):
        original["fed"] = fed_family([metadata[s] for s in MONTHLY], [metadata[s] for s in PATHS])
    if all(metadata[s] for s in ACT):
        original["clarity"] = act_family([metadata[s] for s in ACT])
    families = {}
    for name, (options, truth) in original.items():
        legs, universe = signed(options, truth)
        if legs:
            families[name] = (legs, len(truth[0]), covers(legs, universe))
    run(families, market_rules([e for e in metadata.values() if e]), "less-obvious-linked-payouts")


def run(families, texts, output):
    print("distinct covers", {k: len(v[2]) for k, v in families.items()}, flush=True)
    frames = []
    times = []
    for index in range(5):
        frames.append(collect(families))
        times.append(datetime.now(timezone.utc).isoformat())
        print(index+1, len(frames[-1]), flush=True)
        if index < 4:
            time.sleep(9)
    path = ROOT/"outputs"
    results = dict(
        frame_times=times, families=evaluate(families, frames),
        assumptions={
            "fed": "Conditional on ordinary publication of all scheduled meeting decisions. "
                   "Sept and Oct remain unconstrained as a conservative choice.",
            "crypto": "Common Binance noon close, exact boundaries, conservative upper-tail equality "
                      "case and missing-source No/No case.",
            "clarity": "Broad rules explicitly list H.R.3633. Conditional on enactment qualifying "
                       "under its operative provisions as written. Named example interpreted as qualifying.",
            "nba": "Team and combined score thresholds use the same game and no-result language. "
                   "Three-leg families use integer score addition.",
        },
        rule_text=texts,
    )
    (path/f"{output}.json").write_text(json.dumps(results, indent=2)+"\n")
    with gzip.open(path/f"{output}-books.json.gz", "wt") as stream:
        json.dump(dict(frames=frames, times=times, families=families), stream, separators=(",", ":"))


if __name__ == "__main__":
    main()
