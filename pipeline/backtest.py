"""Walk-forward forecasts and conservative best-ask paper execution."""
import bisect
import math
import random
from collections import defaultdict
from statistics import mean

from data import settlement_source

STRATEGIES = ("market", "weather", "blend_constant", "blend_disagreement")
EPSILON = 1e-10


def normalize(values):
    total = sum(values)
    return [p/total for p in values]


def sampled_frames(event, delay, tolerance):
    frames = sorted(event.get("frames", []), key=lambda frame: frame["at"])
    times = [frame["at"] for frame in frames]
    decision = event["decision_at"]
    before = bisect.bisect_right(times, decision)-1
    after = bisect.bisect_left(times, decision+delay)
    signal = frames[before] if before >= 0 and decision-times[before] <= tolerance else None
    fill = frames[after] if after < len(times) and times[after]-decision-delay <= tolerance else None
    return signal, fill


def valid_touch(q):
    return q and all(v is not None for v in q) and 0 < q[0] <= q[2] < 1


def market_probabilities(event, source, signal):
    if source == "book":
        q = (signal or {}).get("quotes", {})
        raw = []
        for b in event["bins"]:
            yes, no = q.get(b["yes"]), q.get(b["no"])
            yes_mid = (yes[0]+yes[2])/2 if valid_touch(yes) else None
            no_mid = 1-(no[0]+no[2])/2 if valid_touch(no) else None
            if yes_mid is not None and no_mid is not None:
                raw.append(None if abs(yes_mid-no_mid)>.02 else (yes_mid+no_mid)/2)
            else:
                raw.append(yes_mid if yes_mid is not None else no_mid)
        if any(p is None for p in raw):
            return
    else:
        # Legacy probabilities come from pre-cutoff trades validated by the seed builder.
        if event.get("legacy_trade_probabilities") is not None:
            return event["legacy_trade_probabilities"]
        decision = event["decision_at"]
        raw = [p[1] if p and decision-21600 <= p[0] <= decision else None
               for p in event.get("trade_prices", [])]
        if len(raw) != len(event["bins"]) or sum(p is not None for p in raw)<math.ceil(.8*len(raw)):
            return
        raw = [max(.001,p) if p is not None else .001 for p in raw]
    if .65 <= sum(raw) <= 1.35:
        return normalize(raw)


def weather_inputs(event):
    values = event.get("forecasts", {})
    if not all(model in values and values[model]["available_at"] <= event["decision_at"]
               for model in ("GFS","NAM")):
        return
    first, second = (values[model]["value"] for model in ("GFS","NAM"))
    return (first+second)/2, math.log1p(abs(first-second))


def distribution(event, weather, parameters, gap_center):
    location, gap = weather
    bias, log_width, slope = parameters
    scale = math.sqrt(2)*math.exp(log_width+slope*(gap-gap_center))
    accum = [0.0]+[(1+math.erf((b["high"]-location-bias)/scale))/2 for b in event["bins"][:-1]]+[1.0]
    return normalize([max(EPSILON,b-a) for a,b in zip(accum,accum[1:])])


def calibrate(training, variable):
    """Interval-censored maximum likelihood on settled temperature ranges."""
    gap_center = mean(features[1] for _,features in training)

    def objective(parameters):
        return -sum(math.log(distribution(event,features,parameters,gap_center)[event["winner"]])
                    for event,features in training)

    parameters = (0.,math.log(3),0.)
    score = objective(parameters)
    steps = (1.,.4,.25) if variable else (1.,.4)
    for scale in (1,.5,.25,.125,.0625):
        for _ in range(100):
            improved = False
            for axis,step in enumerate(steps):
                for direction in (-1,1):
                    candidate = list(parameters)
                    candidate[axis] += direction*step*scale
                    if abs(candidate[0])>12 or not math.log(.6)<=candidate[1]<=math.log(20) or abs(candidate[2])>1:
                        continue
                    loss = objective(candidate)
                    if loss+1e-9 < score:
                        parameters, score, improved = tuple(candidate), loss, True
            if not improved:
                break
    return parameters, gap_center


def blend(market, weather, weight):
    return [(1-weight)*a+weight*b for a,b in zip(market,weather)]


def scores(probabilities, winner):
    return dict(log_loss=-math.log(max(EPSILON,probabilities[winner])),
                brier=sum((p-(i==winner))**2 for i,p in enumerate(probabilities)))


def entry_fee(fee, price, size):
    rate, exponent = fee
    return round(size*rate*(price*(1-price))**exponent,5)


def available_ask(frame, token):
    q = frame["quotes"].get(token)
    if (q and q[2] is not None and q[3] is not None and 0<q[2]<1 and q[3]>0
            and (q[0] is None or q[0]<=q[2])):
        return q[2], q[3]


def paper_trade(event, probabilities, signal, fill, edge, size, stress):
    if signal is None or fill is None or not signal["quotes"] or not fill["quotes"]:
        return {"status":"missing_quotes"}
    candidates = []
    for index, (item,p) in enumerate(zip(event["bins"],probabilities)):
        fee = signal["fees"].get(item["id"])
        minimum = signal.get("minimums", {}).get(item["id"], item["min_size"])
        if fee is None or size < minimum:
            continue
        for side, chance in (("yes",p),("no",1-p)):
            token = item[side]
            ask = available_ask(signal,token)
            if ask and ask[1]>=size:
                margin = chance-ask[0]-entry_fee(fee,ask[0],size)/size
                if margin >= edge:
                    candidates.append((margin,index,side,ask[0],chance))
    if not candidates:
        return {"status":"no_signal"}
    margin,index,side,limit,chance = max(candidates)
    item = event["bins"][index]
    attempt = dict(side=side,label=item["label"],edge=margin,limit=limit,probability=chance)
    future = available_ask(fill,item[side])
    fee = fill["fees"].get(item["id"])
    if future is None or fee is None:
        return dict(attempt,status="missing_fill_quote")
    minimum = fill.get("minimums", {}).get(item["id"],item["min_size"])
    if future[0]>limit or future[1]<size or size<minimum:
        return dict(attempt,status="unfilled")
    won = (event["winner"]==index)==(side=="yes")
    price = future[0]
    cost = size*price+entry_fee(fee,price,size)
    stressed_price = min(1,price+stress)
    stress_cost = size*stressed_price+entry_fee(fee,stressed_price,size)
    payout = size if won else 0
    return dict(attempt,status="filled",size=size,price=price,fee=entry_fee(fee,price,size),
                cost=cost,payout=payout,pnl=payout-cost,stressed_pnl=payout-stress_cost)


def block_ci(rows, samples=2000):
    """Bootstrap adjacent date blocks, retaining cross-station dependence within each date."""
    daily = defaultdict(float)
    for target, value in rows:
        daily[target] += value
    values = [daily[day] for day in sorted(daily)]
    if len(values)<20:
        return None
    length = len(values)
    rng = random.Random(42)
    totals = []
    for _ in range(samples):
        starts = [rng.randrange(length) for _ in range(math.ceil(length/5))]
        indices = [(start+step)%length for start in starts for step in range(5)]
        totals.append(sum(values[i] for i in indices[:length]))
    totals.sort()
    return [totals[int(.025*samples)], totals[int(.975*samples)]]


def run_backtest(events, start, end, *, source, edge, size, delay, tolerance, weight, min_train, stress):
    # Older saved panels can name a fallback source as their series.
    corrected = []
    for event in events:
        sources = {settlement_source(b["rules"]) for b in event["bins"] if b.get("rules")}
        if len(sources) > 1:
            raise ValueError(f"Inconsistent settlement sources in {event['key']}")
        corrected.append(dict(event, series=next(iter(sources), event["series"])))
    events = corrected
    keys = [d["key"] for d in events]
    if len(set(keys)) != len(keys):
        raise ValueError("Duplicate station/date rows. Merge panels by event key before running.")
    known = [d for d in events if d.get("resolved_at") is not None
             and d.get("winner") is not None and d["decision_at"]<d["resolved_at"]]
    features = {d["key"]:weather_inputs(d) for d in events}
    rows = []
    model_cache = {}
    for event in sorted(known,key=lambda d:(d["decision_at"],d["key"])):
        if not start <= event["target"] <= end:
            continue
        signal,fill = sampled_frames(event,delay,tolerance)
        market = market_probabilities(event,source,signal)
        training = [(prior,features[prior["key"]]) for prior in known
                    if prior["station"]==event["station"] and prior["series"]==event["series"]
                    and prior["resolved_at"]<event["decision_at"] and features[prior["key"]] is not None]
        predictions = {"market":market} if market else {}
        weather = features[event["key"]]
        if weather is not None and len(training)>=min_train:
            for variable in (False,True):
                cache_key = (tuple(p["key"] for p,_ in training),variable)
                if cache_key not in model_cache:
                    model_cache[cache_key] = calibrate(training,variable)
                model = distribution(event,weather,*model_cache[cache_key])
                if not variable:
                    predictions["weather"] = model
                if market:
                    name = "blend_disagreement" if variable else "blend_constant"
                    predictions[name] = blend(market,model,weight)
        results = {}
        for name, probabilities in predictions.items():
            results[name] = dict(probabilities=probabilities, scores=scores(probabilities,event["winner"]),
                                 trade=paper_trade(event,probabilities,signal,fill,edge,size,stress))
        rows.append(dict(key=event["key"],target=event["target"],winner=event["winner"],
                         station=event["station"],series=event["series"],training_days=len(training),
                         decision_at=event["decision_at"],signal_at=signal["at"] if signal else None,
                         fill_at=fill["at"] if fill else None,results=results))
    paired = [r for r in rows if all(name in r["results"] for name in STRATEGIES)]
    unavailable = ("missing_quotes","missing_fill_quote")
    common_trades = [r for r in paired if all(r["results"][name]["trade"]["status"] not in unavailable
                                            for name in STRATEGIES)]
    summary = {}
    for name in STRATEGIES:
        results = [(r,r["results"][name]) for r in rows if name in r["results"]]
        evaluated = [(r,a["trade"]) for r,a in results if a["trade"]["status"] not in unavailable]
        filled = [(r,t) for r,t in evaluated if t["status"]=="filled"]
        cost = sum(t["cost"] for _,t in filled)
        pnl = sum(t["pnl"] for _,t in filled)
        scored = [r["results"][name]["scores"] for r in paired]
        daily_pnl = [(r["target"],t.get("pnl",0)) for r,t in evaluated]
        common_fills = [r["results"][name]["trade"] for r in common_trades
                        if r["results"][name]["trade"]["status"]=="filled"]
        summary[name] = dict(
            scores_on_common_days={metric:mean(s[metric] for s in scored) for metric in ("log_loss","brier")} if scored else None,
            forecast_days=len(results), evaluable_trade_days=len(evaluated),
            missing_quote_days=len(results)-len(evaluated),
            signals=sum("limit" in a["trade"] for _,a in results),fills=len(filled),
            cost=cost,pnl=pnl if filled else None,
            roi=pnl/cost if cost else None,stressed_pnl=sum(t["stressed_pnl"] for _,t in filled) if filled else None,
            pnl_block_ci=block_ci(daily_pnl) if filled else None,
            stress_block_ci=block_ci([(r["target"],t.get("stressed_pnl",0)) for r,t in evaluated]) if filled else None,
            common_trade_fills=len(common_fills),
            common_trade_pnl=sum(t["pnl"] for t in common_fills) if common_fills else None,
        )
    return dict(settings=dict(start=start,end=end,source=source,edge=edge,size=size,delay=delay,
                              tolerance=tolerance,weight=weight,min_train=min_train,stress=stress),
                dataset_rows=len(events),settled_test_rows=len(rows),paired_score_days=len(paired),common_trade_days=len(common_trades),
                strategies=summary,days=rows)
