"""Read-only replay of complementary NBA moneyline and spread asks."""
import duckdb
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json,re,math
from collections import defaultdict

ROOT=Path(__file__).resolve().parent
OUTPUT=ROOT.parents[1]/'outputs/polymarket-nba-linked-pilot.json'
QTY=5
HURDLE=.01
WATCH=(0,1000,3000,10000)

def stamp(s):
    return datetime.fromisoformat(s.replace('Z','+00:00'))

def iso(ms):
    return datetime.fromtimestamp(ms/1000,timezone.utc).isoformat()

def no_result(d):
    end=d.split('Otherwise, the following no-result provisions apply. ',1)
    return end[-1].split('\n')[0].strip() if len(end)==2 else None

def rules(meta):
    markets=meta['markets']
    m,=[item for item in markets if item.get('sportsMarketType')=='moneyline']
    teams=json.loads(m['outcomes'])
    if 'including any overtime periods' not in m['description'] or not no_result(m['description']):
        raise ValueError('Unverified moneyline rules')
    assets={}
    pairs=[]
    def add(x):
        ids=[int(v) for v in json.loads(x['clobTokenIds'])]
        for a in ids:
            opposite=ids[1-ids.index(a)]
            assets[a]=(opposite,x['conditionId'][2:],x['feeSchedule']['rate'])
        return ids
    team_tokens=dict(zip(teams,add(m)))
    for x in markets:
        if x.get('sportsMarketType')!='spreads':
            continue
        t=json.loads(x['outcomes'])
        match=re.search(r'This market will resolve to "([^"]+)" if the (.+?) win the game by (\d+) or more points\.',x['description'])
        if set(t)!=set(teams) or not match or match[1]!=match[2] or match[1] not in t:
            continue
        opponent=next(z for z in teams if z!=match[1])
        if no_result(x['description'])!=no_result(m['description']) or f'Otherwise, this market will resolve to "{opponent}".' not in x['description']:
            continue
        ids=add(x)
        shares=max(QTY,m['orderMinSize'],x['orderMinSize'])
        pairs.append(dict(moneyline=team_tokens[match[1]],spread=ids[t.index(opponent)],market=x['slug'],
                          team=match[1],min_margin=int(match[3]),quantity=shares))
    return assets,pairs,m['slug']

def load_tape(file,conditions,stop):
    ids=','.join('?' for _ in conditions)
    with duckdb.connect() as conn:
        rows=conn.execute(f"""
          SELECT epoch_ms(timestamp)+recv_lag_ms, hex(asset_id), event_type,
                 bids, asks, side, price::double, size::double, best_bid::double, best_ask::double, mirror_dropped
          FROM read_parquet(?) WHERE market IN ({ids})
            AND event_type IN ('book','price_change','best_bid_ask')
            AND epoch_ms(timestamp)+recv_lag_ms <= ?
          ORDER BY 1,row_ordinal
        """,[str(file),*conditions,stop]).fetchall()
    return rows

def observe(tape, assets, pairs, start, stop):
    books={}
    known_asks=defaultdict(dict)
    feed={}
    route=defaultdict(set)
    windows=[[] for _ in pairs]
    for i,p in enumerate(pairs):
        route[p['moneyline']].add(i)
        route[p['spread']].add(i)

    def quote(token):
        expected=feed.get(token)
        if token in books:
            asks=books[token][1]
            ask=min(asks,default=None)
            if ask and (expected is None or abs(ask-expected)<=1e-5):
                return (ask,asks[ask],True)
        if expected and 0<expected<1 and expected in known_asks[token]:
            return (expected,known_asks[token][expected],False)
        return None

    def record(i,ts):
        a,b=pairs[i]['moneyline'],pairs[i]['spread']
        first,second=quote(a),quote(b)
        val=None
        if first and second:
            p,sa,aa=first
            q,sb,ab=second
            if min(sa,sb)>=pairs[i]['quantity']:
                fee=assets[a][2]*p*(1-p)+assets[b][2]*q*(1-q)
                val=(p,q,sa,sb,p+q,p+q+fee,aa and ab)
        if not windows[i] or val!=windows[i][-1][1]:
            windows[i].append((ts,val))

    def step(raw):
        _,token,kind,bids,asks,side,price,size,best_bid,best_ask,mirror=raw
        token=int(token,16)
        if token not in assets:
            return set()
        twin=assets[token][0]
        touched={token}
        if kind=='book':
            books[token]=tuple({float(v['price']):float(v['size']) for v in group if v['size']>0}
                               for group in (bids or [],asks or []))
            known_asks[token]=dict(books[token][1])
            if mirror:
                books[twin]=tuple({round(1-p,4):s for p,s in group.items()} for group in reversed(books[token]))
                known_asks[twin]=dict(books[twin][1])
                feed.pop(twin,None)
        if kind=='price_change' and side in ('BUY','SELL'):
            edits=[(token,side=='SELL',price)]
            if mirror:
                edits.append((twin,side=='BUY',round(1-price,4)))
            for a,i,p in edits:
                if i:
                    if size>0: known_asks[a][p]=size
                    else: known_asks[a].pop(p,None)
                if a in books:
                    if size>0: books[a][i][p]=size
                    else: books[a][i].pop(p,None)
        # The archived original quote is used to check the quoted token; a mirrored
        # twin is reconstructed through the price-level event rather than guessed.
        if best_ask is not None or kind=='book':
            feed[token]=best_ask
        if mirror:
            if best_bid is not None or kind=='book':
                feed[twin]=None if best_bid is None else round(1-best_bid,4)
            touched.add(twin)
        return touched

    from itertools import groupby
    initialized=False
    for ts,rows in groupby(tape,key=lambda r:r[0]):
        if not initialized and ts>=start:
            for i in range(len(pairs)): record(i,start)
            initialized=True
        touched=set()
        for raw in rows: touched.update(step(raw))
        if initialized and ts<=stop:
            for i in set().union(*(route[a] for a in touched)):
                record(i,ts)
    return windows

def assess(segments,stop,minimum_shares):
    playable=[(a,b,v) for (a,v), (b,_) in zip(segments,segments[1:]+[(stop,None)]) if b>a and v]
    if not playable:
        return None
    best_gross=min(playable,key=lambda r:r[2][4])
    best_net=min(playable,key=lambda r:r[2][5])
    def runs_for(min_edge, cash_minimum=0):
        runs=[]
        active=None
        for a,b,v in playable:
            edge=1-v[5]
            if edge<=1e-9 or edge<min_edge-1e-9:
                continue
            # Each leg must remain available at the entry limit and at paired size.
            if (active and a==active[1] and active[2][-1]==v[-1]
                    and all(v[i]<=active[2][i]+1e-9 for i in (0,1))
                    and min(v[2],v[3])>=active[3]):
                active[1]=b
                continue
            required=max(minimum_shares,math.ceil(cash_minimum/min(v[0],v[1])-1e-9))
            if min(v[2],v[3])>=required:
                active=[a,b,v,required]
                runs.append(active)
        return runs

    def run_item(r):
        a,b,v,required=r
        entry=item((a,b,v))
        entry['required_shares']=required
        entry['floor_profit_at_required_size']=required*(1-v[5])
        return entry
    def item(r):
        a,b,(p,q,sa,sb,gross,net,anchored)=r
        return dict(at_utc=iso(a),until_utc=iso(b),duration_ms=b-a,ask1=p,ask2=q,
                    size1=sa,size2=sb,gross_cost=gross,all_in_cost=net,both_full_book_anchored=anchored)
    return dict(best_gross=item(best_gross),best_net=item(best_net),
                sub_dollar_gross_states=sum(v[4]<1-1e-9 for _,_,v in playable),
                sub_dollar_fee_inclusive_states=sum(v[5]<1-1e-9 for _,_,v in playable),
                positive_runs=[run_item(r) for r in runs_for(0)],
                positive_runs_one_dollar_per_leg=[run_item(r) for r in runs_for(0,1)],
                qualifying_runs=[run_item(r) for r in runs_for(HURDLE)])

def game(e):
    ident=e['id']
    meta=json.loads((ROOT/f'{ident}-gamma.json').read_text())
    espn=json.loads((ROOT/f'{ident}-espn.json').read_text())
    end=stamp(next(p['wallclock'] for p in reversed(espn['plays']) if p['text']=='End of Game'))
    final_period=espn['plays'][-1]['period']['number']
    first=min(stamp(p['wallclock']) for p in espn['plays'] if p['period']['number']==final_period and p.get('wallclock'))
    start=max(end-timedelta(minutes=10),first)
    stop=end-timedelta(seconds=10)
    if start.hour!=stop.hour:
        raise ValueError('Pilot requires one archive hour per game')
    file=ROOT/f'{stop:%H}.parquet'
    if not file.exists():
        raise FileNotFoundError(file)
    assets,pairs,ml=rules(meta)
    # Match the Gamma winner to the ESPN final score and check each spread settles to the computed side.
    comp=espn['header']['competitions'][0]['competitors']
    actual={q['team']['name']:int(q['score']) for q in comp}
    by_slug={x['slug']:x for x in meta['markets']}
    market=by_slug[ml]
    if set(actual)!=set(json.loads(market['outcomes'])):
        raise ValueError((meta['slug'],actual,market['outcomes']))
    def winner(m):
        return json.loads(m['outcomes'])[next(i for i,p in enumerate(json.loads(m['outcomePrices'])) if float(p)==1)]
    assert winner(market)==max(actual,key=actual.get)
    for p in pairs:
        a=p['team']; b=next(x for x in actual if x!=a)
        assert winner(by_slug[p['market']])==(a if actual[a]-actual[b]>=p['min_margin'] else b)
    lower,upper=(int(t.timestamp()*1000) for t in (start,stop))
    tape=load_tape(file,sorted({bytes.fromhex(c) for _,c,_ in assets.values()}),upper)
    observations=observe(tape,assets,pairs,lower,upper)
    checked=[]
    for p,seq in zip(pairs,observations):
        tested=assess(seq,upper,p['quantity'])
        if tested:
            checked.append({k:v for k,v in p.items() if k not in ('moneyline','spread')}|tested)
    result=dict(game=meta['slug'],espn_event=ident,scores=actual,start_utc=start.isoformat(),stop_utc=stop.isoformat(),
                game_end_utc=end.isoformat(),rules_matched=len(pairs),quote_coverage=len(checked),event_rows=len(tape),
                archive_file=f'https://dl.pendulumflow.com/v3.1/{stop:%Y-%m-%d}/{stop:%H}/{stop:%Y-%m-%dT%H}.sports.nba.parquet',
                pairs=checked)
    return result

def main():
    scoreboard=json.loads((ROOT/'scoreboard.json').read_text())
    games=[]
    for e in scoreboard['events']:
        try:
            g=game(e)
        except FileNotFoundError as exc:
            print(e['shortName'],'Archive pending',exc,flush=True)
            continue
        print(g['game'],g['rules_matched'],g['quote_coverage'],g['event_rows'],flush=True)
        games.append(g)
    pairs=[p for g in games for p in g['pairs']]
    episodes=[r for p in pairs for r in p['qualifying_runs']]
    positive=[r for p in pairs for r in p['positive_runs']]
    cash_gate=[r for p in pairs for r in p['positive_runs_one_dollar_per_leg']]
    strongest_sustained=max((r for r in positive if r['duration_ms']>=3000),
                            key=lambda r:1-r['all_in_cost'],default=None)
    totals=dict(games_checked=len(games),pairs_rule_matched=sum(g['rules_matched'] for g in games),
                pairs_depth_confirmed=len(pairs),pairs_gross_below_one=sum(p['sub_dollar_gross_states']>0 for p in pairs),
                pairs_after_fees_below_one=sum(p['sub_dollar_fee_inclusive_states']>0 for p in pairs),
                pair_runs_positive_by_min_age_ms={m:sum(r['duration_ms']>=m for r in positive) for m in WATCH},
                best_positive_pair_run_at_least_3_seconds=strongest_sustained,
                positive_pair_runs_with_one_dollar_minimum_each_by_min_age_ms={
                    m:sum(r['duration_ms']>=m for r in cash_gate) for m in WATCH},
                best_cash_gate_3s_run=max((r for r in cash_gate if r['duration_ms']>=3000),
                                          key=lambda r:1-r['all_in_cost'],default=None),
                episodes_at_least_one_cent_by_min_age_ms={m:sum(r['duration_ms']>=m for r in episodes) for m in WATCH},
                best_after_fees=min((p['best_net']['all_in_cost'],p['market']) for p in pairs) if pairs else None)
    protocol={'scope':'All completed NBA games on November 28 ET. Last ten elapsed minutes of final period where available, cut ten seconds before ESPN end of game.',
              'floor':'Buy team moneyline and opponent spread in same game. Completed-game payout is at least $1 for paired shares, as verified on the final result. Matching 50/50 cancellation provisions. Outcome treatment after abandonment could differ.',
              'criteria':'At least five shares per leg with displayed depth from a snapshot plus updates, or an observed quantity update at the exact current ask. Actual market fee coefficients. Hold separate ask limits at least 1s, 3s and 10s for timing diagnostics. Separately test $1 minimum notional per marketable buy. Fees use coefficient × p × (1−p). Quotes do not establish fills or independent availability.',
              'quote_limit':'Only hours with parquet files available. Starts at first qualifying depth reconstruction in hour, skips absent depth and last 10s. Uses merged recorder receive times with original token checks, complement updates applied at retained row time. No order submissions, scheduling delay or matching-engine acknowledgements observed.'}
    OUTPUT.write_text(json.dumps(dict(protocol=protocol,summary=totals,games=games),indent=2,allow_nan=False)+'\n')
    print(json.dumps(totals,indent=2))

if __name__=='__main__':
    main()
