"""Reconstruct CPI-market quote ladders before the BLS release."""
from datetime import datetime
import json
from extract import ROOT, SLUGS
from probe import JOBS

def token_key(value, version):
    return str(int(value, 16)) if version == 'v3.1' else value

def levels(values):
    if isinstance(values, str):
        values = json.loads(values)
    pairs = ((x['price'],x['size']) if isinstance(x, dict) else x[:2] for x in (values or []))
    return {float(price):float(size) for price,size in pairs if float(size)>0}

def messages(row, version):
    if version != 'pmxt/v1':
        yield row
        return
    stamp,kind,raw = row
    d = json.loads(raw)
    def price(key):
        value=d.get(key)
        return float(value) if value is not None else None
    token=d['token_id']
    if kind == 'book_snapshot':
        yield stamp, token, 'book', d['bids'], d['asks'], None, None, None, None, price('best_bid'), price('best_ask')
    elif kind == 'price_change':
        yield stamp, token, 'price_change', None, None, d['change_side'], price('change_price'), price('change_size'), None, price('best_bid'), price('best_ask')

def replay(hour, version):
    day = hour[:10]
    signal = int(datetime.fromisoformat(hour+':20:00+00:00').timestamp()*1000)
    source = ROOT/(day+'.tape.json')
    if not source.exists():
        return None
    market = json.loads((ROOT/(SLUGS[day]+'.json')).read_text())
    asset_to_pair = {}
    for b in market['markets']:
        y,n = json.loads(b['clobTokenIds'])
        asset_to_pair[y], asset_to_pair[n] = n,y
    state = {}
    reported = {}
    observed = {}
    opening = ROOT/(day+'.open.json')
    if opening.exists():
        for token, bids, asks, best_bid, best_ask, derived in json.loads(opening.read_text()):
            token = token_key(token,version)
            if bids is not None and asks is not None:
                state[token] = (levels(bids), levels(asks))
            reported[token] = (best_bid, best_ask)
    def quote():
        out={}
        for token in state.keys() | reported.keys():
            bid, ask, bid_size, ask_size = None, None, None, None
            if token in state:
                bids,asks=state[token]
                bid, ask=max(bids,default=None),min(asks,default=None)
                bid_size,ask_size=bids.get(bid),asks.get(ask)
                source='snapshot and deltas'
            else:
                source='reported top of book'
            bid_reported,ask_reported=reported.get(token,(None,None))
            if source=='reported top of book' or any(
               0 < q < 1 and q != p for p,q in zip((bid,ask),(bid_reported,ask_reported)) if q is not None):
                bid=bid_reported if bid_reported and 0<bid_reported<1 else None
                ask=ask_reported if ask_reported and 0<ask_reported<1 else None
                known_bid,known_ask=observed.get(token,({},{}))
                bid_size,ask_size=known_bid.get(bid),known_ask.get(ask)
                source='reported top of book'
            if bid is not None and ask is not None and bid >= ask:
                continue
            if bid is not None or ask is not None:
                out[token]=dict(bid=bid,ask=ask,bid_size=bid_size,ask_size=ask_size,source=source)
        return out
    first = None
    for row in json.loads(source.read_text()):
        if first is None and row[0]>signal:
            first = quote()
        for message in messages(row,version):
            stamp,token,kind,bids,asks,side,price,size,fee,best_bid,best_ask = message[:11]
            mirror = version == 'v3.1' and message[11]
            if not token:
                continue
            token=token_key(token,version)
            if token not in asset_to_pair or kind not in ('book','price_change','best_bid_ask'):
                continue
            twin=asset_to_pair[token]
            # The archive flags omitted exact complement events.
            if kind=='book':
                left,right=levels(bids),levels(asks)
                state[token]=left,right
                if mirror:
                    state[twin]=({round(1-k,4):v for k,v in right.items()},
                                 {round(1-k,4):v for k,v in left.items()})
            elif kind=='price_change' and side in ('BUY','SELL'):
                for target,index,p in [(token,side=='SELL',price)] + (
                    [(twin,side=='BUY',round(1-price,4))] if mirror else []):
                    known_levels=observed.setdefault(target, ({},{}))[index]
                    if size > 0:
                        known_levels[p]=size
                    else:
                        known_levels.pop(p,None)
                    if target in state:
                        ladder=state[target][index]
                        if size > 0:
                            ladder[p]=size
                        else:
                            ladder.pop(p,None)
            if kind=='book' or best_bid is not None or best_ask is not None:
                reported[token]=(best_bid,best_ask)
                if mirror:
                    reported[twin]=tuple(None if q is None else round(1-q,4) for q in (best_ask,best_bid))
    return {'signal': quote() if first is None else first, 'fill': quote(), 'version':version,
            'messages':len(json.loads(source.read_text())), 'opening_state':opening.exists()}

if __name__=='__main__':
    for hour,version in JOBS:
        data=replay(hour,version)
        if data is not None:
            (ROOT/(hour[:10]+'.quotes.json')).write_text(json.dumps(data))
            print(hour,len(data['signal']),len(data['fill']),data['opening_state'],flush=True)
