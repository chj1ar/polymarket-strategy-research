"""Audits on the frozen forecast panels, public November 29 signals, and direct inputs."""
import csv
import gzip
import json
import math
from collections import defaultdict,Counter
from datetime import datetime
from pathlib import Path
from statistics import mean,median
import sys

BASE=Path('outputs')
def load(p):return json.loads(Path(p).read_text())
def odds(x):return -x/(100-x) if x<0 else 100/(100+x)
def put(name,values):(BASE/('audit-'+name+'.json')).write_text(json.dumps(values,indent=2,allow_nan=False))

def nba():
    j=load(BASE/'nba-independent-signal.json')
    with gzip.open('work/nba-independent/moneylines.csv.gz','rt') as f:
        quotes={(s['game_id'],s['snapshot'],s['bookmaker']):s for s in csv.DictReader(f) if s['benchmark_eligible']=='True' and s['score_verified']=='True'}
    with gzip.open('work/nba-independent/team-games.csv.gz','rt') as f:
        games={r['game_id']:r for r in csv.DictReader(f) if r['is_home']=='1'}
    hist={}
    for snap,rows in j['rows'].items():
        assert len({r['id'] for r in rows})==len(rows)
        month=defaultdict(list);selected=defaultdict(list)
        for r in rows:
            q=quotes[r['id'],snap,r['book']]
            raw=games[r['id']]
            assert (r['home'],r['away'])==(q['home_abbr'],q['away_abbr'])
            assert int(raw['points'])-int(raw['opponent_points'])==r['margin']
            prices=[odds(float(q[k+'_moneyline'])) for k in ['home','away']]
            prob=prices[0]/sum(prices)
            assert abs(prob-r['market'])<1e-9
            w=int(r['margin']>0);pred=r['predictions']
            def loss(p):return -math.log(p if w else 1-p)
            month[r['day'][:7]].append(loss(pred['market_plus_scores'])-loss(pred['market_calibrated']))
            for name in ['score_model','market_plus_scores']:
                p=pred[name];home=p>=prob
                ref=prob if home else 1-prob
                if (p if home else 1-p)-ref < .01+.05*ref*(1-ref):continue
                cost=prices[0 if home else 1]
                selected[name].append((int(w==home)/cost-1))
        hist[snap]=dict(games=len(rows),added_signal_logloss_delta=mean(x for v in month.values() for x in v),
                        delta_by_month={m:mean(x) for m,x in month.items()},
                        sportsbook_flat_stake_diagnostic={k:dict(n=len(v),return_per_unit_staked=mean(v)) for k,v in selected.items()})
    realized=defaultdict(list)
    live=j['live_diagnostic']['rows']
    for r in live:
        g=load(Path('work/strategy-audit/settlements')/(r['slug']+'.json'))
        teams=json.loads(g['outcomes']);prices=list(map(float,json.loads(g['outcomePrices'])))
        assert g['closed'] and sorted(prices)==[0.,1.]
        i,=[i for i,t in enumerate(teams) if r['team'].endswith(t)]
        for name,p in r['scores'].items():
            a=r['ask'];fee=r['fee_coefficient']*a*(1-a)
            assert abs(100*(p-a-fee-.01)-r['margins_cents'][name])<1e-7
            if p<a+fee+.01 or not r['depth_persists']:continue
            realized[name].append(dict(game=g['slug'],team=teams[i],wins=bool(prices[i]),pnl=10*(prices[i]-a-fee)))
    summary={k:dict(n=len(realized[k]),pnl=sum(t['pnl'] for t in realized[k]),wins=sum(t['wins'] for t in realized[k])) for k in live[0]['scores']}
    screen=load(BASE/'nba-moneyline-screen.json')
    for away,home in zip(screen['rows'][::2],screen['rows'][1::2]):
        assert away['home']==home['home']
        ref=median(odds(a)/(odds(a)+odds(b)) for a,b in zip(away['sportsbook_american_odds'],home['sportsbook_american_odds']))
        assert abs(ref-away['consensus_probability'])<1e-8
    arb=load(BASE/'nba-cross-venue-screen.json')['pairs']
    sums=[r['kalshi_cents']+r['polymarket_indicative_cents'] for r in arb]
    assert all(r['kalshi_team']!=r['polymarket_team'] and v==r['combined_before_fees_cents'] for r,v in zip(arb,sums))
    put('nba-pregame',dict(holdout=hist,settled_paper_trades=dict(realized),settled_summary=summary,slate_games=len(live)//2,
        display_screen_max_net_cents={k:max(r[k+'_gap_after_fee_and_buffer_cents'] for r in screen['rows']) for k in ['us','international']},
        cross_venue_directions=len(sums),lowest_cross_venue_cost_before_fees_cents=min(sums)))

def weather():
    import evaluate as ev
    j=load(BASE/'laguardia-backtest.json')
    panel=load(BASE/'polymarket-research-pipeline/example/laguardia-panel.json')['events']
    bydate={r['target']:r for r in panel}
    output={}
    for full in [False,True]:
        days=[]
        for original in j['days']:
            r=original.copy();e=bydate[r['day']]
            assert e['winner']==r['winning'] and all(q['available_at']<=e['decision_at'] for q in e['forecasts'].values())
            assert r['forecasts']=={k:v['value'] for k,v in e['forecasts'].items()}
            trade=load(Path('work/trades')/(r['day']+'.json'))
            last={}
            for t,c,side,p,*_ in sorted(trade,key=lambda x:x[0],reverse=True):
                if e['decision_at']-21600<=t<=e['decision_at'] and c not in last:last[c]=p if side=='Yes' else 1-p
            probs=[last.get(b['condition']) for b in r['bins']]
            required=len(probs) if full else math.ceil(.8*len(probs))
            probs=[max(.001,v or 0) for v in probs] if sum(v is not None for v in probs)>=required else []
            r['market']=[p/sum(probs) for p in probs] if .65<=sum(probs)<=1.35 else None
            days.append(r)
        test=[r for r in days if r['day']>=ev.SPLIT]
        first=min(bydate[r['day']]['decision_at'] for r in test)
        train=[r for r in days if r['day']<ev.SPLIT and bydate[r['day']]['resolved_at']<first]
        center=mean(math.log1p(r['raw_gap']) for r in train)
        for r in days:r['gap']=math.log1p(r['raw_gap'])-center
        tr=[r for r in train if r['market']];te=[r for r in test if r['market']]
        models={}
        for variable,k in [(False,'constant'),(True,'disagreement')]:
            fit=ev.fit_weather(train,variable);weight=ev.fit_weight(tr,fit)
            for w,label in [(weight,'learned'),(.25,'fixed25')]:
                vals=[ev.pool(r['market'],ev.weather(r,fit),w) for r in te]
                dif=[ev.logloss(r,p)-ev.logloss(r,r['market']) for r,p in zip(te,vals)]
                trades=[]
                for r,p in zip(te,vals):
                    path=Path('work/books')/(r['day']+'.json')
                    if path.exists():
                        day=ev.market_day(Path('work/events')/(r['day']+'.json'))
                        order=ev.paper_trade(day,p,load(path))
                        if order and order['status']=='filled': trades.append(order)
                models[k+'_'+label]=dict(weight=w,delta_log_loss=mean(dif),delta_brier=mean(ev.brier(r,p)-ev.brier(r,r['market']) for r,p in zip(te,vals)),fills=len(trades),pnl=sum(v['pnl'] for v in trades))
        output['complete' if full else 'original_coverage']=dict(train_weather=len(train),train_market=len(tr),test_market=len(te),models=models)
    put('laguardia',output)

def cpi():
    import study
    old=load(BASE/'polymarket-cpi-screen.json')['panel']
    history=sorted(study.chart_rows(load('work/cpi/nowcast_month.json')))
    releases=[]
    for r in old:
        rel,act,vt,estimate,_=next(x for x in history if str(x[0])==r['release'])
        assert vt<rel and str(vt)==r['vintage']
        prior=[a-f for d,a,v,f,_ in history if d<rel and v<d][-60:]
        assert len(prior)==60
        norm,_=study.fit(history,rel,estimate)
        labs=list(r['buckets']);bounds=[study.bucket(l) for l in labs]
        settle=r['settled'];y=labs.index(settle);actual=r['official']['headline'];assert bounds[y][0]<=actual<bounds[y][1]
        p=[norm.cdf(b)-norm.cdf(a) for a,b in bounds]
        assert max(abs(p[i]-r['buckets'][l]['model_probability']) for i,l in enumerate(labs))<1e-8
        # Frozen alternative to the Gaussian assumption. Add one half-count in each bucket.
        emp=[(sum(a<=estimate+err<b for err in prior)+.5)/(len(prior)+len(labs)*.5) for a,b in bounds]
        markets=load(study.ROOT/(r['slug']+'.json'))['markets']
        meta={m['groupItemTitle']:m for m in markets}
        picks={}
        for mode,prob in [('original',p),('one_dollar',p),('no_fees',p),('empirical',emp)]:
            choices=[]
            for i,l in enumerate(labs):
                for side,chance in [('yes',prob[i]),('no',1-prob[i])]:
                    q=r['buckets'][l][side];q2=r['buckets'][l][side+'_30s']
                    if not q or q['ask'] is None or (q['ask_size'] or 0)<5:continue
                    ask=q['ask']
                    if mode=='one_dollar' and 5*ask<1:continue
                    fee=0 if mode=='no_fees' else study.fee_rate(r['release'],meta[l])*ask*(1-ask)
                    choices.append((chance-ask-fee,l,side,ask,fee,q2,(i==y)==(side=='yes')))
            if not choices:continue
            edge,l,side,ask,fee,q2,win=max(choices,key=lambda x:x[0])
            if edge<.01 or not q2 or q2['ask'] is None or q2['ask']>ask or (q2['ask_size'] or 0)<5:continue
            picks[mode]=5*(win-ask-fee)
        releases.append(dict(release=r['release'],paired='market_midpoint_score' in r,
            normal_loss=-math.log(p[y]),empirical_loss=-math.log(emp[y]),market_loss=r.get('market_midpoint_score',{}).get('log_loss'),pnl=picks))
    rr=[r for r in releases if r['paired']]
    orig=sum(r['pnl'].get('original',0) for r in rr);assert abs(orig+4.49915475)<1e-7
    put('cpi',dict(releases=releases,paired_mean_loss={k:mean(r[k] for r in rr) for k in ['normal_loss','empirical_loss','market_loss']},
        paired_pnl={k:sum(r['pnl'].get(k,0) for r in rr) for k in ['original','one_dollar','empirical','no_fees']},
        leave_one_release_out_range=[min(orig-r['pnl']['original'] for r in rr),max(orig-r['pnl']['original'] for r in rr)]))

def screens():
    report=load(BASE/'polymarket-strategy-follow-up.json')
    out={}
    for k,rows in [('weather_historical',report['international_weather']['history']),('weather_live',report['international_weather']['live']),('nested_crypto',report['international_nested']['rows'])]:
        pairs=[x for x in rows if x['first_cost'] is not None and x['second_cost'] is not None]
        assert len({x['name'] for x in rows})==len(rows)
        out[k]=dict(portfolios=len(rows),complete_both=len(pairs),cheapest_first=min(x['first_cost'] for x in pairs),cheapest_second=min(x['second_cost'] for x in pairs),
                    below_one_both=sum(max(x['first_cost'],x['second_cost'])<1-1e-9 for x in pairs),
                    incomplete_with_known_cost_under_one=sum(x['first_cost'] is None and x['lower_bound']<1 for x in rows))
    put('structural-screens',out)
if __name__=='__main__':
    for f in [nba,weather,cpi,screens]:f()
