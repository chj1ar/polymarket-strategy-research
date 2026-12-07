from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timezone
from pathlib import Path
from statistics import median
import json
import time
from urllib.request import urlopen, Request
from urllib.error import HTTPError

from backtest import ROOT,OUTPUT,ET,predict,both,score_only,market_only

RAW='https://raw.githubusercontent.com/kevbowl/odds-fetcher/'
PREFERRED=('draftkings','fanduel','betmgm','williamhill_us','fanatics')
SIZE=10
BUFFER=.01
MAX_REFERENCE_AGE=20*60
TEAM_NAMES={'LA Clippers':'Los Angeles Clippers'}

def call(url):
    for attempt in range(3):
        try:
            with urlopen(Request(url,headers={'User-Agent':'Mozilla/5.0'}),timeout=12) as response:
                return json.load(response)
        except HTTPError as error:
            after=error.headers.get('Retry-After','2')
            if error.code!=429 or attempt==2 or not after.isdigit() or int(after)>30:
                raise
            time.sleep(max(2,int(after)))

def stamp(s):
    return datetime.fromisoformat(s.replace('Z','+00:00')).timestamp()

def details(selection):
    game,ratings=selection
    book=next(b for b in game['bookmakers'] if b['key']=='polymarket')
    feed=next(m for m in book['markets'] if m['key']=='h2h')
    via={str(r['sid']):r['name'] for r in feed['outcomes']}
    event=call(f'https://gamma-api.polymarket.com/events/{book["sid"]}')
    matches=[m for m in event['markets']
             if m.get('sportsMarketType')=='moneyline' and m.get('acceptingOrders')
             and set(json.loads(m['clobTokenIds']))==set(via)]
    if len(matches)!=1:
        raise ValueError(f'Unverified contract: {event["slug"]}')
    market=matches[0]
    if 'overtime' not in market['description'].lower():
        raise ValueError(f'Overtime rule unavailable: {event["slug"]}')
    return game,ratings,event['slug'],market,via

def book_snapshot(asset):
    data=call('https://clob.polymarket.com/book?token_id='+asset)
    if str(data['asset_id'])!=asset:
        raise ValueError('Mismatched token')
    asks=sorted((float(l['price']),float(l['size'])) for l in data['asks'] if float(l['size'])>0)
    return asset,dict(at=time.time(),exchange_ms=int(data['timestamp']),asks=asks,min_size=float(data['min_order_size']),
                      condition_id=data['market'])

def point(ask):
    return -ask/(-ask+100) if ask<0 else 100/(ask+100)

def consensus(game, decision):
    market={}
    for bookmaker in game['bookmakers']:
        if bookmaker['key'] not in PREFERRED:
            continue
        candidates=[r for r in bookmaker['markets'] if r['key']=='h2h']
        if len(candidates)!=1:
            continue
        row=candidates[0]
        if not 0<=decision-stamp(row['last_update'])<=MAX_REFERENCE_AGE:
            continue
        by_name={r['name']:r['price'] for r in row['outcomes']}
        home,away=game['home_team'],game['away_team']
        if set(by_name)!={home,away}:
            continue
        a,b=point(by_name[home]),point(by_name[away])
        market[bookmaker['key']]=dict(home_odds=by_name[home],away_odds=by_name[away],
                                     home_probability=a/(a+b),updated=row['last_update'])
    if len(market)<3:
        return None,market
    return median(r['home_probability'] for r in market.values()),market

def read_current():
    head=call('https://api.github.com/repos/kevbowl/odds-fetcher/commits/main')['sha']
    root=RAW+head+'/odds/'
    preview=call(root+'nba.json')
    summary=call(root+'summary.json')
    revision=next(s['lastFetched'] for s in summary['sports'] if s['fileName']=='nba.json')
    return head,preview,revision

def main():
    settings=json.loads((ROOT/'current-features.json').read_text())
    featured=settings['games']
    trained=settings['fitted']['open']
    head,odds,revision=read_current()
    day=datetime.now(ET).date().isoformat()
    known=[]
    skipped=[]
    for g in odds:
        if datetime.fromtimestamp(stamp(g['commence_time']),ET).date().isoformat()!=day:
            continue
        slate=[d for d in featured if d['day']==day and TEAM_NAMES.get(d['home_name'],d['home_name'])==g['home_team'] and TEAM_NAMES.get(d['away_name'],d['away_name'])==g['away_team']]
        if len(slate)!=1:
            skipped.append([g['home_team'],g['away_team'],'Score archive did not match team names'])
            continue
        if abs(stamp(g['commence_time'])-stamp(slate[0]['tipoff']))>1800 or time.time()>=stamp(slate[0]['tipoff']):
            skipped.append([g['home_team'],g['away_team'],'Discrepant start or game started'])
            continue
        known.append((g,slate[0]))
    with ThreadPoolExecutor(4) as pool:
        markets=list(pool.map(details,known))
        assets=sorted({token for _,_,_,_,via in markets for token in via})
        first=dict(pool.map(book_snapshot,assets))
        time.sleep(30)
        second=dict(pool.map(book_snapshot,assets))

    rows=[]
    for g,features,slug,market,via in markets:
        for token,team in via.items():
            a,b=first[token],second[token]
            if a['condition_id']!=market['conditionId'] or b['condition_id']!=market['conditionId']:
                raise ValueError('Mismatched order-book condition')
            fair,books=consensus(g,a['at'])
            if fair is None or not a['asks'] or not b['asks']:
                skipped.append([slug,team,'Fewer than three fresh matching sportsbook prices or missing asks',len(books)])
                continue
            independent=predict(features,trained['score_model'],score_only)
            base=dict(features,market=fair)
            blended=predict(base,trained['market_plus_scores'],both)
            calibrated=predict(base,trained['market_calibrated'],market_only)
            prices=dict(sportsbooks=fair,score_only=independent,opening_benchmark_plus_scores=blended,
                        calibrated_sportsbooks=calibrated)
            if team!=g['home_team']:
                prices={k:1-v for k,v in prices.items()}
            p,size=a['asks'][0]
            p1,size1=b['asks'][0]
            fee=market['feeSchedule']
            c,exp=(fee['rate'],fee['exponent']) if market['feesEnabled'] else (0.,1.)
            modeled_cost=p+c*(p*(1-p))**exp
            if b['at']-a['at']<30:
                raise ValueError('Delay shorter than 30 seconds')
            can_fill=bool(size>=SIZE and a['min_size']<=SIZE and b['min_size']<=SIZE
                          and sum(q for quote,q in b['asks'] if quote<=p)>=SIZE)
            rows.append(dict(slug=slug,team=team,tipoff=features['tipoff'],observation=a['at'],
                             observed_delay_seconds=b['at']-a['at'],sportsbook_moneylines=books,
                             scores=prices,ask=p,ask_size=size,delayed_ask=p1,delayed_ask_size=size1,
                             fee_coefficient=c,depth_persists=can_fill,minutes_before_tipoff=(stamp(features['tipoff'])-a['at'])/60,
                             margins_cents={k:100*(v-modeled_cost-BUFFER) for k,v in prices.items()}))
    counts={k:sum(d['depth_persists'] and d['margins_cents'][k]>0 for d in rows) for k in ('sportsbooks','score_only','opening_benchmark_plus_scores','calibrated_sportsbooks')}
    live=dict(venue='Polymarket International',snapshot=revision,reference_commit=head,
              reference='https://github.com/kevbowl/odds-fetcher',source='https://docs.polymarket.com/market-data/prices-order-books',
              method='Early pregame diagnostic, not fixed 60 minutes before tip. Five named books eligible, at least three within 20 minutes per side. Use exchange best ask, per-market fee and 1 cent per-share buffer. Simulated 10-share depth verified at same or better ask after 30 seconds. Opening-fitted coefficients used for the early-snapshot transfer. No simulated profits recognized.',
              accepted_sides=len(rows),signals=counts,skipped=skipped,rows=rows)
    archived=json.loads(OUTPUT.read_text())
    archived['live_diagnostic']=live
    OUTPUT.write_text(json.dumps(archived,indent=2)+'\n')
    print(json.dumps({k:v for k,v in live.items() if k!='rows'},indent=2))
    for d in rows:
        print(d['team'],d['ask'],d['ask_size'],d['depth_persists'], {k:round(v,2) for k,v in d['margins_cents'].items()})

if __name__=='__main__':
    main()
