from collections import defaultdict
from datetime import datetime
from pathlib import Path
import csv
import json
import math
import random
import re
import statistics as stats

from replay import market_day

SPLIT = "2026-07-01"
MAX_DAY = "2026-08-10"
ROOT = Path("work")

def gamma_close(value):
    value = re.sub(r"([+-]\d{2})$", r"\1:00", value.replace("Z", "+00:00"))
    value = re.sub(r"\.(\d+)(?=[+-])", lambda match: "." + match[1].ljust(6,"0")[:6], value)
    result = datetime.fromisoformat(value)
    if result.utcoffset() is None:
        raise ValueError(f"Missing timezone in market close {value}")
    return result


def normal_bins(bins, mu, sd):
    def cdf(edge):
        return (1 + math.erf((edge-mu)/(sd*math.sqrt(2))))/2
    cumulative = [0] + [cdf(b["high"]) for b in bins[:-1]] + [1]
    return [max(1e-10,b-a) for a,b in zip(cumulative,cumulative[1:])]

def market_trades(day):
    path = ROOT/"trades"/(day["day"]+".json")
    if not path.exists():
        return
    cutoff = int(day["cutoff"].timestamp())
    last = {}
    for stamp, condition, outcome, price, _, _ in json.loads(path.read_text()):
        if not cutoff-6*3600 <= stamp <= cutoff or condition in last:
            continue
        last[condition] = float(price) if outcome=="Yes" else 1-float(price)
    raw = [last.get(b["condition"]) for b in day["bins"]]
    if sum(x is not None for x in raw)<math.ceil(0.8*len(raw)):
        return
    raw = [max(0.001,x) if x is not None else 0.001 for x in raw]
    total=sum(raw)
    if 0.65<=total<=1.35:
        return [x/total for x in raw]

def weather(day, parameters):
    bias, log_sd, slope = parameters
    center=day["mean"]+bias
    sd=math.exp(log_sd+slope*day["gap"])
    return normal_bins(day["bins"],center,sd)

def recalibrate(day, intercept, slope):
    power=math.exp(intercept+slope*day["gap"])
    raw=[p**power for p in day["market"]]
    return [p/sum(raw) for p in raw]

def fit_recalibration(days, variable):
    return min(((intercept/20,slope/20) for intercept in range(-12,13)
                for slope in (range(-12,13) if variable else (0,))),
               key=lambda params:sum(logloss(d,recalibrate(d,*params)) for d in days))

def average(seq):
    return stats.mean(seq)

def logloss(day, probabilities):
    return -math.log(max(1e-10,probabilities[day["winning"]]))

def brier(day, probabilities):
    return sum((x-(i==day["winning"]))**2 for i,x in enumerate(probabilities))

def rps(day, probabilities):
    c=0
    loss=0
    for i,p in enumerate(probabilities[:-1]):
        c+=p
        loss+=(c-(i>=day["winning"]))**2
    return loss

def fit_weather(days, variable):
    def fn(p):
        return sum(logloss(d,weather(d,p)) for d in days)
    fit=(0,math.log(3),0)
    score=fn(fit)
    for scale in (1,.5,.25,.125,.0625):
        moved=True
        while moved:
            moved=False
            for axis,step in enumerate((1,.4,.25) if variable else (1,.4)):
                for direction in (-1,1):
                    p=list(fit)
                    p[axis]+=direction*step*scale
                    if abs(p[0])>10 or not math.log(.6)<=p[1]<=math.log(12) or abs(p[2])>1:
                        continue
                    v=fn(p)
                    if v+1e-8<score:
                        score,fit,moved=v,tuple(p),True
    return fit

def pool(a,b,w):
    return [(1-w)*x+w*y for x,y in zip(a,b)]

def fit_weight(days, model):
    return min((i/20 for i in range(21)),key=lambda w:sum(logloss(d,pool(d["market"],weather(d,model),w)) for d in days))

def block_ci(diff, seed=42, block=5):
    rng=random.Random(seed)
    n=len(diff)
    results=[]
    for i in range(4000):
        indices=[(start+j)%n for start in (rng.randrange(n) for _ in range(math.ceil(n/block))) for j in range(block)]
        results.append(average(diff[j] for j in indices[:n]))
    results.sort()
    return [results[100],results[3900]]

def summary(days, preds):
    return {k:average(metric(d,p) for d,p in zip(days,preds)) for k,metric in (("log_loss", logloss),("brier", brier),("rps",rps))}

def paper_trade(day, predicted, replay, margin=.05, quantity=10, fee_override=None):
    choices=[]
    for b,p in zip(day["bins"],predicted):
        fee=b["fee"] if fee_override is None else fee_override
        for side,prob,won in (("yes",p,b["won"]),("no",1-p,not b["won"])):
            token=b[side]
            bid, _, ask, size=replay["signal"].get(token,[None]*4)
            if ask is None or size<quantity or quantity<b["minimum"] or (bid is not None and bid>ask):
                continue
            edge=prob-ask-fee*ask*(1-ask)
            if edge>=margin:
                choices.append((edge,ask,token,won,fee,side,b["label"],prob))
    if not choices:
        return
    edge,limit,token,won,fee,side,label,prob=max(choices)
    bid, _, ask,size=replay["fill"].get(token,[None]*4)
    if ask is None or size<quantity or ask>limit or (bid is not None and bid>ask):
        return dict(status="unfilled",edge=edge,side=side,label=label,limit=limit,fill_ask=ask)
    cost=quantity*(ask+fee*ask*(1-ask))
    return dict(status="filled",edge=edge,side=side,label=label,limit=limit,fill_ask=ask,quantity=quantity,ask_size=size,won=won,cost=cost,pnl=(quantity if won else 0)-cost,forecast=prob)

def main():
    f=defaultdict(dict)
    with open(ROOT/"forecasts"/"KLGA_2026-05-01_2026-09-30.csv") as file:
        for row in csv.DictReader(file):
            f[row["date"]][row["model"]]=float(row["temp_f"])
    all_days=[]
    for path in sorted((ROOT/"events").glob("*.json")):
        if path.stem>MAX_DAY or len(f[path.stem])!=2 or not (day:=market_day(path)):
            continue
        nums=list(f[path.stem].values())
        day.update(mean=average(nums),raw_gap=abs(nums[0]-nums[1]),forecasts=f[path.stem],winning=next(i for i,b in enumerate(day["bins"]) if b["won"]))
        day["market"]=market_trades(day)
        all_days.append(day)
    test=[d for d in all_days if d["day"]>=SPLIT]
    first_decision=min(d["cutoff"] for d in test)
    train=[]
    for d in all_days:
        if d["day"]>=SPLIT:
            continue
        event=json.loads((ROOT/"events"/(d["day"]+".json")).read_text())
        closes=[item.get("closedTime") for item in [event,*event["markets"]]]
        if all(closes) and max(gamma_close(t) for t in closes)<first_decision:
            train.append(d)
    typical_gap=average(math.log1p(d["raw_gap"]) for d in train)
    for d in all_days:
        d["gap"]=math.log1p(d["raw_gap"])-typical_gap
    models={k:fit_weather(train,v) for k,v in (("constant",False),("disagreement",True))}
    weather_preds={k:[weather(d,m) for d in test] for k,m in models.items()}
    weather_report={k:summary(test,p) for k,p in weather_preds.items()}
    delta=[logloss(d,b)-logloss(d,a) for d,a,b in zip(test,weather_preds["constant"],weather_preds["disagreement"])]
    paired_train=[d for d in train if d["market"] is not None]
    paired_test=[d for d in test if d["market"] is not None]
    weights={k:fit_weight(paired_train,m) for k,m in models.items()}
    market_preds={k:[pool(d["market"],weather(d,m),weights[k]) for d in paired_test] for k,m in models.items()}
    market_preds["market"]=[d["market"] for d in paired_test]
    for k,m in models.items():
        market_preds[k+"_fixed_25pct"]=[pool(d["market"],weather(d,m),.25) for d in paired_test]
    recalibration={k:fit_recalibration(paired_train,v) for k,v in
                   (("recalibrated_market",False),("recalibrated_market_disagreement",True))}
    market_preds.update({k:[recalibrate(d,*params) for d in paired_test] for k,params in recalibration.items()})
    paired_report={k:summary(paired_test,p) for k,p in market_preds.items()}
    market_delta={k:[logloss(d,b)-logloss(d,a) for d,a,b in zip(paired_test,market_preds["market"],p)] for k,p in market_preds.items() if k!="market"}
    book_days=[]
    for d in test:
        p=ROOT/"books"/(d["day"]+".json")
        if not p.exists(): continue
        book=json.loads(p.read_text())
        mid=d["market"]
        if mid is None:
            book_days.append(dict(day=d["day"],markets=len(d["bins"]),signal_tokens=len(book["signal"]),eligible=False))
            continue
        market_scores={k:logloss(d,pool(mid,weather(d,m),weights[k])) for k,m in models.items()}
        market_scores["market"]=logloss(d,mid)
        touches=sum(quote[2] is not None for quote in book["signal"].values())
        if not touches:
            book_days.append(dict(day=d["day"],markets=len(d["bins"]),signal_tokens=len(book["signal"]),eligible=False))
            continue
        orders={"market_baseline":paper_trade(d,mid,book)}
        orders.update({k:paper_trade(d,pool(mid,weather(d,m),weights[k]),book) for k,m in models.items()})
        orders.update({k+"_fixed_25pct":paper_trade(d,pool(mid,weather(d,m),.25),book) for k,m in models.items()})
        orders.update({k:paper_trade(d,recalibrate(d,*params),book) for k,params in recalibration.items()})
        orders["disagreement_fixed_25pct_current_fee"]=paper_trade(d,pool(mid,weather(d,models["disagreement"]),.25),book,fee_override=.01)
        quotes={b["label"]:{side:{"signal":book["signal"].get(b[side]),"after_30s":book["fill"].get(b[side])}
                            for side in ("yes","no")} for b in d["bins"]}
        book_days.append(dict(day=d["day"],archive=book["url"],eligible=True,ask_tokens=touches,max_ask_tokens=2*len(d["bins"]),loss=market_scores,orders=orders,quotes=quotes))
    eligible_books=[d for d in book_days if d["eligible"]]
    trading_summary={}
    for name in ("market_baseline","constant","disagreement","constant_fixed_25pct","disagreement_fixed_25pct","disagreement_fixed_25pct_current_fee",*recalibration):
        signals=[d["orders"][name] for d in eligible_books if d["orders"][name] is not None]
        fills=[t for t in signals if t["status"]=="filled"]
        trading_summary[name]=dict(signals=len(signals),fills=len(fills),wins=sum(t["won"] for t in fills),cost=sum(t["cost"] for t in fills),net_pnl=sum(t["pnl"] for t in fills))
    report=dict(training_days=len(train),test_days=len(test),test_dates=[test[0]["day"],test[-1]["day"]],gap_center=typical_gap,weather_parameters=models,weather_scores=weather_report,weather_log_loss_delta_ci=block_ci(delta),market_training_days=len(paired_train),market_test_days=len(paired_test),market_weights=weights,market_scores=paired_report,market_log_loss_delta_ci={k:block_ci(v) for k,v in market_delta.items()},market_disagreement_vs_constant_ci=block_ci([a-b for a,b in zip(market_delta["disagreement"],market_delta["constant"])]),fixed_25pct_disagreement_vs_constant_ci=block_ci([a-b for a,b in zip(market_delta["disagreement_fixed_25pct"],market_delta["constant_fixed_25pct"])]),recalibration_parameters=recalibration,recalibration_disagreement_delta_ci=block_ci([a-b for a,b in zip(market_delta["recalibrated_market_disagreement"],market_delta["recalibrated_market"])]),book_days=book_days,trading_summary=trading_summary)
    print(json.dumps(report,indent=2))
    for day, fixed, varying in zip(test,weather_preds["constant"],weather_preds["disagreement"]):
        day["holdout_predictions"]={"weather_constant":fixed,"weather_disagreement":varying}
    for i, day in enumerate(paired_test):
        day["holdout_predictions"].update({f"market_{k}":p[i] for k,p in market_preds.items()})
    out=Path("outputs/laguardia-backtest.json")
    out.write_text(json.dumps(dict(
        methodology=dict(
            venue="International Polymarket",station="KLGA",
            forecast="Iowa Environmental Mesonet operational GFS and NAM MOS, daily maximum of three-hourly temperature entries, previous day 12 UTC run.",
            calibration="Normal, fit by interval-censored log likelihood on winning ranges up through June 30. The two fits use a constant width or a log-width linear in the centered log(1+absolute GFS–NAM difference).",
            market_price="Last pre-cutoff trade within six hours, converted to the Yes price. Require 80% bin coverage, set missing values and minimum to 0.001, filter total in [0.65,1.35] and normalize.",
            blend="Arithmetic pool. Weather weights 0 to 1 in 0.05 increments evaluated by training log loss. Fixed 25% blends are sensitivity checks.",
            market_recalibration="Exploratory comparison using normalized market probabilities raised to exp(intercept + slope × centered log(1+gap)), then renormalized. Fitted on training only, with slope zero in the control.",
            order_book_license="PMXT via Pendulum Flow, CC BY 4.0. Events replayed and reduced to best bid and ask with size.",
            quote_format="[bid, bid size, ask, ask size] in dollars per share and shares. Null indicates unavailable data.",
            execution="Every third target date starting July 1. Replayed PMXT order book for executable quotes, using the same trade-derived probability signal as the forecast comparison. Select at most one order at 18:50 America/New_York, after-fee modeled edge >= 0.05, buy 10 shares with at least 10 available at original ask or better 30 seconds later, settle against real winner. Historical taker fee coefficient 0.05, with no rebates. One fee sensitivity applies the November 2026 weather rate coefficient of 0.01 to the fixed 25% disagreement blend.",
            uncertainty="Circular moving-block bootstrap, five consecutive eligible observations per block, 4,000 replicates.",
            sources=["https://gamma-api.polymarket.com/events/slug/", "https://data-api.polymarket.com/v2/trades", "https://mesonet.agron.iastate.edu/mos/", "https://archive.pendulumflow.com/formats/v2", "https://help.polymarket.com/en/articles/13364478-trading-fees", "https://docs.polymarket.com/trading/fees"]),
        summary=report,days=[{k:v for k,v in d.items() if k not in ("url","cutoff","fill_time","bins")}|{"bins":[{k:b[k] for k in ("condition","low","high","label","won","fee")} for b in d["bins"]]} for d in all_days]),indent=2)+"\n")

if __name__=="__main__":
    main()
