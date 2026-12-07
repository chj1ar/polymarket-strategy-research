"""One pre-release trade per CPI print, with rolling nowcast error calibration."""
import json
import math
import re
from datetime import date, datetime, timedelta
from statistics import NormalDist, mean, stdev
from extract import ROOT, SLUGS
from probe import JOBS, archive_url

def chart_rows(chart):
    for month in chart:
        y,m=map(int,month['chart']['subcaption'].split('-'))
        datasets={s['seriesname']:s['data'] for s in month['dataset']}
        def points(name):
            result=[]
            for x in datasets[name]:
                if x['value']=='':
                    continue
                mo,dy = map(int,x['tooltext'].split('{br}')[1].split('/'))
                year = y + (m==12 and mo<=2) - (m<=2 and mo==12)
                result.append((date(year,mo,dy),float(x['value'])))
            return result
        a = points('Actual CPI Inflation')
        if len(a) != 1:
            continue
        release,actual=a[0]
        forecast=[(d,v) for d,v in points('CPI Inflation') if d<release]
        if forecast:
            last,value=forecast[-1]
            yield release,actual,last,value,f'{y:04d}-{m:02d}'

def bucket(label):
    center=float(re.search(r'-?\d+\.\d+',label)[0])
    return (-math.inf if '≤' in label else round(center-.05,4),
            math.inf if '≥' in label else round(center+.05,4))

def score(yes_probs, winner):
    return {'log_loss':-math.log(max(1e-12,yes_probs[winner])),
            'brier':sum((p-(i==winner))**2 for i,p in enumerate(yes_probs))}

def fit(history, release, forecast):
    errors=[actual-estimate for day,actual,_,estimate,_ in history if day<release][-60:]
    return NormalDist(forecast+mean(errors),stdev(errors)),len(errors)

def fee_rate(day,m):
    # July venue schedule gives 0.05 for economics, before November reduction.
    # For March's earlier rollout use 0.05 as a conservative assumption.
    return .05 if m.get('feesEnabled') else 0.0

def study():
    history=sorted(chart_rows(json.loads((ROOT/'nowcast_month.json').read_text())))
    official=json.loads((ROOT/'official.json').read_text())
    panel=[]
    for hour,version in JOBS:
        day=hour[:10]
        market=json.loads((ROOT/(SLUGS[day]+'.json')).read_text())
        bins=sorted(market['markets'],key=lambda m:bucket(m['groupItemTitle']))
        bounds=[bucket(m['groupItemTitle']) for m in bins]
        assert bounds[0][0]==-math.inf and bounds[-1][1]==math.inf
        assert all(x[1]==y[0] for x,y in zip(bounds,bounds[1:]))
        winners=[i for i,m in enumerate(bins) if list(map(float,json.loads(m['outcomePrices'])))==[1.,0.]]
        assert len(winners)==1, day
        won=winners[0]
        labels=[m['groupItemTitle'] for m in bins]
        release,actual,vintage,estimate,target = next(x for x in history if str(x[0])==day)
        headline=official[day]['headline']
        should_win=(bounds[won][0] <= headline < bounds[won][1]) if headline is not None else None
        assert should_win is not False,(day,headline,labels[won])
        distribution,n=fit(history,release,estimate)
        probabilities=[distribution.cdf(hi)-distribution.cdf(lo) for lo,hi in bounds]
        row=dict(release=day,target_month=target,slug=market['slug'],nowcast=estimate,vintage=str(vintage),official=official[day],
                 fed_actual=actual,settled=labels[won],model_mean=distribution.mean,model_sd=distribution.stdev,
                 quotes_source=archive_url(hour,version),train_releases=n)
        panel.append(row)
        row['buckets']={}
        quotes_path=ROOT/(day+'.quotes.json')
        quotes=json.loads(quotes_path.read_text()) if quotes_path.exists() else {'signal':{},'fill':{}}
        signal, fill=quotes['signal'],quotes['fill']
        row['recorded_messages']=quotes.get('messages',0)
        row['opening_state']=quotes.get('opening_state',False)
        row['quoted_tokens_at_signal']=len(signal)
        row['tokens_with_size_at_signal']=sum(q['ask'] is not None and (q['ask_size'] or 0)>=5 for q in signal.values())
        midpoints=[]
        candidates=[]
        for i,m in enumerate(bins):
            y,n=json.loads(m['clobTokenIds'])
            p=probabilities[i]
            row['buckets'][labels[i]]={'model_probability':p,'yes':signal.get(y),'no':signal.get(n),
                                       'yes_30s':fill.get(y),'no_30s':fill.get(n)}
            q=signal.get(y)
            midpoint=None
            if q and (q['bid'] is not None or q['ask'] is not None):
                # A known empty side is assigned its probability bound.
                midpoint=((q['bid'] or 0) + (q['ask'] if q['ask'] is not None else 1))/2
            midpoints.append(midpoint)
            for side,token,prob,wins in [('Yes',y,p,i==won),('No',n,1-p,i!=won)]:
                q=signal.get(token)
                qty=max(5,m.get('orderMinSize') or 5)
                if q and q['ask'] is not None and (q['ask_size'] or 0)>=qty:
                    price=q['ask']
                    fee=fee_rate(day,m)*price*(1-price)
                    candidates.append(dict(side=side,bucket=labels[i],token=token,
                                           probability=prob,ask=price,signal_size=q['ask_size'],quantity=qty,
                                           projected_edge=prob-price-fee,fee=fee,wins=wins))
        row['model_score']=score(probabilities,won)
        if all(p is not None for p in midpoints) and sum(midpoints)>0:
            row['market_midpoint_score']=score([p/sum(midpoints) for p in midpoints],won)
        # Complete panel and official release are required for strategy evaluation.
        if not row.get('market_midpoint_score') or not should_win:
            row['simulation_status']='incomplete panel or official outcome'
            continue
        best=max(candidates,key=lambda x:x['projected_edge'],default=None)
        if best is None or best['projected_edge']<.01:
            row['simulation_status']='no signal'
            continue
        q=fill.get(best['token'])
        row['trade']=best
        if not q or q['ask'] is None or q['ask']>best['ask'] or (q['ask_size'] or 0)<best['quantity']:
            row['simulation_status']='quote unavailable at +30s'
            continue
        # Use the original limit as the cost even if the +30s book improves.
        row['simulation_status']='simulated fill'
        row['pnl_usdc']=best['quantity']*(best['wins']-best['ask']-best['fee'])
        row['cost_usdc']=best['quantity']*(best['ask']+best['fee'])
    paired=[r for r in panel if 'market_midpoint_score' in r and r['official']['headline'] is not None]
    filled=[r for r in paired if r['simulation_status']=='simulated fill']
    pnl=sum(r['pnl_usdc'] for r in filled)
    prior_to_fees=pnl+sum(r['trade']['quantity']*r['trade']['fee'] for r in filled)
    anchored_fills=[]
    for row in filled:
        trade=row['trade']
        side=trade['side'].lower()
        quotes=row['buckets'][trade['bucket']]
        if all(quotes[stamp]['source']=='snapshot and deltas' for stamp in (side,side+'_30s')):
            anchored_fills.append(row)

    cost=sum(r['cost_usdc'] for r in filled)
    summary=dict(listed_release_count=len(panel),paired_releases=len(paired),filled_releases=len(filled),
                 average_model_log_loss=mean(r['model_score']['log_loss'] for r in paired) if paired else None,
                 average_market_log_loss=mean(r['market_midpoint_score']['log_loss'] for r in paired) if paired else None,
                 average_model_brier=mean(r['model_score']['brier'] for r in paired) if paired else None,
                 average_market_brier=mean(r['market_midpoint_score']['brier'] for r in paired) if paired else None,
                 pnl_usdc=pnl, cost_usdc=cost, return_on_cost=pnl/cost if cost else None,
                 winning_trades=sum(r['trade']['wins'] for r in filled),
                 pnl_before_fees_same_trades=prior_to_fees,
                 market_better_log_loss=sum(r['market_midpoint_score']['log_loss']<r['model_score']['log_loss'] for r in paired),
                 trades_with_full_book_anchor=len(anchored_fills),
                 pnl_usdc_full_book_anchor_trades=sum(r['pnl_usdc'] for r in anchored_fills))
    return {'summary':summary,'panel':panel,
            'protocol':{'decision_et':'08:20:00 on BLS release day', 'confirmation_et':'08:20:30',
                        'forecast':'latest Cleveland Fed vintage before release; 60 earlier released residuals, normal errors',
                        'execution':'largest edge at least 1 cent after fees, maximum one five-share order per release, require sufficient depth at unchanged or better ask after 30 seconds; original limit booked as simulated cost',
                        'fees':'5% coefficient fee-enabled buckets; March conservative; 0 when market was exempt',
                        'reference':'normalized Yes midpoints, only complete panels; known empty bid/ask uses 0/1, respectively; P&L based on asks',
                        'quote_limit':'historical displayed depth; no claim of actual fill. Without a full starting snapshot, a top-of-book quote is taken from the feed and size is only used if observed at that exact price.',
                        'forecast_source':'https://www.clevelandfed.org/-/media/files/webcharts/inflationnowcasting/nowcast_month.json?sc_lang=en'}}

if __name__=='__main__':
    import argparse
    from pathlib import Path
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,default=ROOT/'report.json')
    args=parser.parse_args()
    out=study()
    args.output.write_text(json.dumps(out,indent=2,allow_nan=False)+'\n')
    print(json.dumps(out['summary'],indent=2))
    for r in out['panel']:
        print(r['release'],r['official']['headline'],r['settled'],r['nowcast'],r['quoted_tokens_at_signal'],
              r['simulation_status'],r.get('pnl_usdc'))
