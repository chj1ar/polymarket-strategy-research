"""Replay the two post-USGS earthquake order-book samples."""
from datetime import datetime, timezone
import json
import random
import duckdb

from aftershock_test import OUTPUT, ROOT, END, START, MODELS, Window, catalog, fits, row, windows, between, forecast, pmf, score, distance

MIN_EDGE=.01
SIZE=5
CONFIRM_MS=30_000

def levels(values):
    return {float(v['price']):float(v['size']) for v in (values or []) if float(v['size'])>0}

def archived_quotes(path, markets, decision):
    cutoff=int(decision.timestamp()*1000)
    market_ids=[bytes.fromhex(m['conditionId'][2:]) for m in markets]
    twins={}
    for m in markets:
        y,n=map(int,json.loads(m['clobTokenIds']))
        twins.update({y:n,n:y})
    slots=','.join('?' for _ in markets)
    with duckdb.connect() as conn:
        tape=conn.execute(f"""
            SELECT epoch_ms(timestamp)+recv_lag_ms, hex(asset_id), event_type,
                   bids, asks, side, price::double, size::double,
                   best_bid::double, best_ask::double, mirror_dropped
            FROM read_parquet(?)
            WHERE market IN ({slots}) AND event_type IN ('book','price_change','best_bid_ask')
              AND epoch_ms(timestamp)+recv_lag_ms<=?
            ORDER BY 1, row_ordinal
        """,[str(path),*market_ids,cutoff+CONFIRM_MS]).fetchall()
    books={}
    tops={}
    deltas={}
    def snapshot():
        view={}
        for token, (feed_bid,feed_ask) in tops.items():
            bid=feed_bid if feed_bid and 0<feed_bid<1 else None
            ask=feed_ask if feed_ask and 0<feed_ask<1 else None
            bid_size,ask_size=None,None
            if token in books:
                bids,asks=books[token]
                if feed_bid is None: bid=max(bids,default=None)
                if feed_ask is None: ask=min(asks,default=None)
                bid_size=bids.get(bid) if bid==max(bids,default=None) else None
                ask_size=asks.get(ask) if ask==min(asks,default=None) else None
            elif token in deltas:
                bids,asks=deltas[token]
                bid_size,ask_size=bids.get(bid),asks.get(ask)
            if bid is not None and ask is not None and bid>=ask:
                continue
            view[token]={'bid':bid,'ask':ask,'bid_size':bid_size,'ask_size':ask_size,
                         'source':'book and updates' if token in books else 'top-of-book updates'}
        return view
    initial=None
    for stamp,token,kind,bids,asks,side,price,size,bid,ask,mirror in tape:
        if initial is None and stamp>cutoff:
            initial=snapshot()
        token=int(token,16)
        if token not in twins:
            continue
        twin=twins[token]
        if kind=='book':
            books[token]=(levels(bids),levels(asks))
            if mirror:
                books[twin]=({round(1-p,4):s for p,s in books[token][1].items()},
                             {round(1-p,4):s for p,s in books[token][0].items()})
        if kind=='price_change' and side in ('BUY','SELL'):
            edits=[(token,side=='SELL',price)]
            if mirror:
                edits.append((twin,side=='BUY',round(1-price,4)))
            for target,i,p in edits:
                tracked=deltas.setdefault(target, ({},{}))[i]
                if target in books:
                    ladder=books[target][i]
                    if size: ladder[p]=size
                    else: ladder.pop(p,None)
                if size: tracked[p]=size
                else: tracked.pop(p,None)
        if kind=='book' or bid is not None or ask is not None:
            tops[token]=(bid,ask)
            if mirror:
                tops[twin]=(None if ask is None else round(1-ask,4),
                            None if bid is None else round(1-bid,4))
    last=snapshot()
    return (last if initial is None else initial), last

def known_events(events,start,stop):
    found=[]
    for event in between(events,start,stop):
        detail=json.loads((ROOT/(event.id+'.json')).read_text())['properties']['products']['origin']
        eligible=[x for x in detail if x['source']=='us' and x['updateTime']<=int(stop.timestamp()*1000)
                  and x.get('status')=='UPDATE' and 'magnitude' in x['properties']]
        if eligible:
            latest=max(eligible,key=lambda x:x['updateTime'])
            found.append({'id':event.id,'as_of_magnitude':float(latest['properties']['magnitude']),
                          'product_update_utc':datetime.fromtimestamp(latest['updateTime']/1000,timezone.utc).isoformat()})
    return found

def evaluate_fills(outcomes, total):
    picks={}
    for model in MODELS:
        for rate in (0.,.05):
            offers=[]
            for o in outcomes:
                p=o['probabilities'][model]
                for side,prob in [('yes',p),('no',1-p)]:
                    if not .000001 < prob < .999999:
                        continue  # No theoretical arbitrage from treating an evolving count as certain.
                    quote=o['books'][side]['at_signal']
                    ask=quote.get('ask')
                    if ask is None:
                        continue
                    fee=rate*ask*(1-ask)
                    edge=prob-ask-fee
                    later=o['books'][side]['after_30s']
                    qty=o['size']
                    won=(min(total,6)==o['index'])==(side=='yes')
                    route=dict(bucket=o['label'],side=side,probability=prob,ask=ask,fee=fee,net_edge=edge,
                               displayed_size=quote.get('ask_size'),ask_after_30s=later.get('ask'),
                               size_after_30s=later.get('ask_size'),quantity=qty,wins=won)
                    offers.append(route)
            viable=[o for o in offers if (o['displayed_size'] or 0)>=o['quantity']]
            best=max(viable,key=lambda o:o['net_edge'],default=None)
            best_any=max(offers,key=lambda o:o['net_edge'],default=None)
            status='no trade'
            pnl=None
            if best and best['net_edge']>=MIN_EDGE:
                later=best['ask_after_30s']
                if later is not None and later<=best['ask'] and (best['size_after_30s'] or 0)>=best['quantity']:
                    status='simulated fill'
                    pnl=best['quantity']*(best['wins']-best['ask']-best['fee'])
                else:
                    status='failed 30-second fill check'
            picks[f'{model}_fee_{rate:.2f}']=dict(best_any_quote=best_any,best_sized_quote=best,status=status,pnl=pnl)
    return picks

def bootstrap_parameters(history):
    years={}
    for w in history:
        d,n,l,k=years.get(w.start.year,(0,0,0,0))
        years[w.start.year]=(d+w.days,n+len(w.future),
                             l+sum(distance(w.trigger,e)<=300 for e in w.future),k+w.kernel)
    rng=random.Random(20261129)
    blocks=list(years.values())
    for _ in range(5000):
        days,total,local,kernel=map(sum,zip(*rng.choices(blocks,k=len(blocks))))
        yield {'global_rate':0, 'post_trigger_rate':total/days,'nonlocal_rate':(total-local)/days,
               'aftershock_scale':local/kernel}

def edge_sensitivity(w, route, bootstrap):
    target=int(route['bucket']) if route['bucket'].isdecimal() else 6
    ask=route['ask']
    estimates=[]
    for params in bootstrap:
        probs=pmf(forecast(w,params)['aftershock'],w.known_count)
        prob=probs[target] if route['side']=='yes' else 1-probs[target]
        estimates.append(prob)
    estimates.sort()
    return {'bucket':route['bucket'],'side':route['side'],'ask':ask,
            'probability_95_percent_year_block_range':[estimates[125],estimates[4874]],
            'fraction_of_resamples_clearing_1_cent':{
                f'{rate:.2f}':sum(p>=ask+rate*ask*(1-ask)+MIN_EDGE for p in estimates)/len(estimates)
                for rate in (0,.05)}}

def market_score(outcomes,total):
    mids={}
    for o in outcomes:
        q=o['books']['yes']['at_signal']
        if not q or q.get('bid') is None and q.get('ask') is None:
            return None
        mids[o['index']]=((q.get('bid') or 0)+(q['ask'] if q.get('ask') is not None else 1))/2
    total_mid=sum(mids.values())
    return score([mids[i]/total_mid for i in range(7)],total)

def main():
    history=json.loads(OUTPUT.read_text())
    prior=json.loads((OUTPUT.parent/'polymarket-earthquake-candidate.json').read_text())
    cases=prior['quote_probe']['samples']
    entries=catalog()
    near_threshold=catalog(6.0)
    prior_windows=windows(entries,START,END)
    params=fits(entries,prior_windows,START,END)
    bootstrap=list(bootstrap_parameters(prior_windows))
    out=[]
    for key,case in zip(('panama','tibet'),cases):
        meta=json.loads((ROOT/(key+'.json')).read_text())
        contract=next(w for w in prior['recent_period']['contract_details'] if w['slug']==case['market_slug'])
        lo,hi=map(datetime.fromisoformat,(contract['start_utc'],contract['end_utc']))
        decision=datetime.fromisoformat(case['probe_timestamp_utc'])
        trigger=next(x for x in entries if x.id==case['event_id'])
        known=known_events(near_threshold,lo,decision)
        observed=next(x for x in known if x['id']==trigger.id)
        initial=sum(x['as_of_magnitude']>=6.5 for x in known)
        future=tuple(between(entries,decision,hi))
        w=Window(lo,hi,trigger,decision,observed['as_of_magnitude'],initial,future)
        summary=row(w,params)
        assert summary['total']==contract['settled_count'],(key,summary,contract)
        at,after=archived_quotes(ROOT/(key+'-weather.parquet'),meta['markets'],decision)
        outcomes=[]
        for m in meta['markets']:
            label=m['groupItemTitle']
            i=int(label) if label.isdecimal() else 6
            tokens=map(int,json.loads(m['clobTokenIds']))
            books={s:{'at_signal':at.get(t,{}),'after_30s':after.get(t,{})} for s,t in zip(('yes','no'),tokens)}
            outcomes.append(dict(label=label,index=i,books=books,size=max(SIZE,m['orderMinSize']),
                                 probabilities={k:v[i] for k,v in summary['probabilities'].items()}))
        trades=evaluate_fills(outcomes,summary['total'])
        route=trades['aftershock_fee_0.00']['best_sized_quote']
        summary.update(market=meta['slug'],known_us_products=known,outcomes=outcomes,trades=trades,
                       market_midpoint_scores=market_score(outcomes,summary['total']),
                       aftershock_edge_sensitivity=edge_sensitivity(w,route,bootstrap))
        out.append(summary)
    history['polymarket_replay']={'protocol':{'threshold_net_edge_per_share':MIN_EDGE,'confirmation_seconds':30,
            'size_shares':SIZE,'fee':'Fee coefficient 0 and 0.05 shown as a sensitivity bracket. 0.05 was the historical published weather coefficient. Exact fee treatment for these individual October contracts is not independently verifiable from the current metadata.',
            'information':'Decision 20 minutes after first retained US origin product with M7+. Uses latest retained US origin product by decision for candidate catalog events later recorded at M6.0+. Product creation proxies availability. The finalized catalog may omit events initially reported at M6.5+ and revised under M6.0 or deleted.',
            'forecast_parameters':'Same fixed functional form, refit to preceding 2015–September 2026 catalog weeks before either market sample.',
            'execution':'At most one highest-edge ≥1¢ entry per case and model. Check initial displayed size and an unchanged or improved ask of sufficient size 30 seconds later. Orders and fills are simulated.',
            'quote_source':'https://archive.pendulumflow.com/formats/v3.1'},
                                   'fitted_parameters':params,'cases':out}
    OUTPUT.write_text(json.dumps(history,indent=2,allow_nan=False)+'\n')
    for s in out:
        print(s['event_id'],s['magnitude'],s['market_midpoint_scores'],s['aftershock_edge_sensitivity'])
        print(s['event_id'],s['total'],s['known_count'],s['means_remaining'])
        for k,v in s['trades'].items():
            top=v['best_sized_quote']
            print(k,v['status'],round(top['net_edge'],5) if top else None,
                  (top['side'],top['bucket'],top['ask'],top['displayed_size'],top['ask_after_30s']) if top else None,v['pnl'])

if __name__=='__main__':
    main()
