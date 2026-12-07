"""Evaluate independent game-result models against pregame moneyline benchmarks."""
from collections import Counter, defaultdict
from datetime import date, datetime
from itertools import groupby
from pathlib import Path
from statistics import mean, median
from zoneinfo import ZoneInfo
import csv
import gzip
import json
import math
import random

import numpy as np

ROOT = Path('work/nba-independent')
OUTPUT = Path('outputs/nba-independent-signal.json')
ET = ZoneInfo('America/New_York')
ALIASES = {'GS':'GSW', 'NO':'NOP', 'NY':'NYK', 'SA':'SAS', 'UTAH':'UTA', 'WSH':'WAS', 'PHO':'PHX'}


def alias(value):
    return ALIASES.get(value,value)


def historical_games():
    with (ROOT/'venues.csv').open() as f:
        neutral = {r['game_id'] for r in csv.DictReader(f) if r['neutral_site']=='True'}
    with gzip.open(ROOT/'team-games.csv.gz','rt') as f:
        games=[dict(id=r['game_id'],day=r['game_date'],season=int(r['season_start']),
                   home=r['team_abbr'],away=r['opponent_abbr'],neutral=r['game_id'] in neutral,
                   margin=int(r['points'])-int(r['opponent_points']))
               for r in csv.DictReader(f) if r['is_home']=='1' and r['season_type']=='Regular Season']
    assert len({g['id'] for g in games})==len(games)
    return games


def scoreboard():
    by_id={}
    for path in sorted((ROOT/'espn').glob('*.json')):
        for e in json.loads(path.read_text())['events']:
            if e['season']['type']!=2 or e['season']['year']!=2027:
                continue
            c=e['competitions'][0]
            teams={j['homeAway']:j for j in c['competitors']}
            home,away=teams['home'],teams['away']
            calendar=datetime.fromisoformat(e['date'].replace('Z','+00:00')).astimezone(ET)
            final=e['status']['type']['completed'] and e['status']['type']['name']=='STATUS_FINAL'
            game=dict(id=e['id'],day=calendar.date().isoformat(),season=2026,tipoff=e['date'],
                      home=alias(home['team']['abbreviation']),away=alias(away['team']['abbreviation']),
                      home_name=home['team']['displayName'],away_name=away['team']['displayName'],
                      neutral=c.get('neutralSite',False),
                      margin=int(home['score'])-int(away['score']) if final else None)
            if final and not game['margin']:
                raise ValueError(f'Unexpected tied game {game["id"]}')
            by_id[game['id']]=game
    return list(by_id.values())


def feat_prob(delta):
    return 1/(1+10**(-delta/400))


def logit(p):
    return math.log(p/(1-p))


def features(games):
    standard=defaultdict(lambda:1500.)
    margins=defaultdict(lambda:1500.)
    last={}
    rows=[]
    previous_season=None
    for (_,season),same_day in groupby(sorted(games,key=lambda g:(g['day'],g['id'])),lambda g:(g['day'],g['season'])):
        if previous_season is not None and previous_season!=season:
            for ratings in (standard,margins):
                for team in ratings:
                    ratings[team]=1500+.75*(ratings[team]-1500)
            last.clear()
        previous_season=season
        changes=[]
        for g in same_day:
            home,away=g['home'],g['away']
            home_bonus=0 if g['neutral'] else 65
            basic=feat_prob(standard[home]-standard[away]+home_bonus)
            mov=feat_prob(margins[home]-margins[away]+home_bonus)
            day=date.fromisoformat(g['day'])
            rest=lambda team: min(4,(day-last[team]).days) if team in last else 4
            rows.append(dict(g,basic=basic,mov=mov,rest=rest(home)-rest(away)))
            if g['margin'] is not None:
                y=int(g['margin']>0)
                changes.append((home,away,day,20*(y-basic),20*min(2, math.sqrt(abs(g['margin'])/8))*(y-mov)))
        for home,away,day,basic,weighted in changes:
            standard[home]+=basic
            standard[away]-=basic
            margins[home]+=weighted
            margins[away]-=weighted
            last[home]=last[away]=day
    return rows


def book_data():
    best={}
    priority={'DraftKings':0,'ESPN BET':1,'MGM':2}
    with gzip.open(ROOT/'moneylines.csv.gz','rt') as f:
        for r in csv.DictReader(f):
            if r['season_type']!='Regular Season' or r['benchmark_eligible']!='True' or r['score_verified']!='True':
                continue
            k=(r['game_id'],r['snapshot'])
            order=priority.get(r['bookmaker'],99)
            if order>=99 or (k in best and order>=best[k][0]):
                continue
            best[k]=(order,float(r['home_no_vig_probability']),r['bookmaker'],r['home_abbr'],r['away_abbr'])
    return best


def fit(rows, encode):
    x=np.asarray([encode(r) for r in rows])
    y=np.asarray([r['margin']>0 for r in rows],dtype=float)
    b=np.zeros(x.shape[1])
    ridge=np.ones(len(b))*.1
    ridge[0]=0
    for _ in range(30):
        dot=x@b
        p=1/(1+np.exp(-dot))
        gradient=x.T@(y-p)-ridge*b
        hessian=(x.T*(p*(1-p)))@x+np.diag(ridge)
        step=np.linalg.solve(hessian,gradient)
        b+=step
        if np.linalg.norm(step)<1e-9:
            return b.tolist()
    raise ValueError('Logistic fit did not converge')


def predict(row, coef, encode):
    return 1/(1+math.exp(-sum(a*b for a,b in zip(coef,encode(row)))))


def summarize(rows,key):
    loss=[]
    brier=[]
    correct=0
    for r in rows:
        p=r['predictions'][key]
        y=int(r['margin']>0)
        loss.append(-math.log(p if y else 1-p))
        brier.append((p-y)**2)
        correct+=(p>=.5)==y
    return dict(log_loss=mean(loss),brier=mean(brier),accuracy=correct/len(rows))


def log_diff(rows,test,baseline):
    day_losses=defaultdict(list)
    for r in rows:
        yes=r['margin']>0
        a,b=(r['predictions'][k] for k in (test,baseline))
        day_losses[r['day']].append(-math.log((a if yes else 1-a)/(b if yes else 1-b)))
    packed=[(sum(values),len(values)) for _,values in sorted(day_losses.items())]
    n=len(packed)
    rng=random.Random(42)
    results=[]
    for _ in range(4000):
        picks=[(start+offset)%n for start in (rng.randrange(n) for _ in range(math.ceil(n/7))) for offset in range(7)][:n]
        results.append(sum(packed[i][0] for i in picks)/sum(packed[i][1] for i in picks))
    results.sort()
    return [results[100],results[3900]]


def score_only(r):return [1,logit(r['mov']),r['rest']]
def market_only(r):return [1,logit(r['market'])]
def both(r):return [1,logit(r['market']),logit(r['mov']),r['rest']]


def main():
    history=historical_games()
    live=scoreboard()
    annotated=features(history+live)
    market=book_data()
    encoders={'score_model':score_only,'market_calibrated':market_only,'market_plus_scores':both}
    res={}
    fitted={}
    details={}
    for snapshot in ('open','close'):
        matched=[]
        for g in annotated:
            info=market.get((g['id'],snapshot)) if g['season'] in (2023,2024,2025) else None
            if info:
                _,prob,book,home,away=info
                if (g['home'],g['away'])!=(home,away):
                    raise ValueError(f'Unmatched home/away ordering: {g["id"]}')
                matched.append(dict(g,market=prob,book=book))
        train=[d for d in matched if d['season']<2025]
        holdout=[d for d in matched if d['season']==2025]
        coefs={k:fit(train,encode) for k,encode in encoders.items()}
        for row in holdout:
            forecast={k:predict(row,b,encoders[k]) for k,b in coefs.items()}
            row['predictions']=dict(elo=row['basic'],market_raw=row['market'],**forecast)
        res[snapshot]=dict(train=len(train),test=len(holdout),test_books=dict(Counter(d['book'] for d in holdout)),
                           scores={k:summarize(holdout,k) for k in holdout[0]['predictions']},
                           added_signal_log_loss_delta_95_ci=log_diff(holdout,'market_plus_scores','market_calibrated'),
                           fitted=coefs)
        fitted[snapshot]=coefs
        details[snapshot]=holdout
    print(json.dumps(res,indent=2),flush=True)
    out=dict(method=dict(
        training_seasons=['2023–24','2024–25'],test='2025–26 regular season',
        archive='https://github.com/johnson-lee-v0/NBA-Games-Outcome/tree/4e6d2ab76302339d1d6880cce217713877eec3d8',
        odds_selection='Margin removed from both sides. Prefer DraftKings, then ESPN BET, then BetMGM. Use author benchmark-eligible, score-verified two-sided lines. Opening and closing timestamps are not observed for exact pregame timing.',
        features='Standard and score-margin Elo, 65 Elo home advantage except on neutral courts, K=20, offseason 75% carryover, no same-day result updates. Score-only model calibrates margin Elo and prior-game rest difference; full model adds these features to the independently calibrated sportsbook baseline. Earlier-season logistic coefficients frozen for testing.',
        uncertainty='Paired circular moving-block bootstrap, seven played dates per block, 4,000 replicates. Delta is added-signal log loss minus calibrated market log loss.'
    ),results=res,rows=details,current_completed_games=sum(g['margin'] is not None for g in live))
    OUTPUT.write_text(json.dumps(out,indent=2)+'\n')
    (ROOT/'current-features.json').write_text(json.dumps(dict(games=[g for g in annotated if g['season']==2026 and g['margin'] is None],
                                                           fitted=fitted),indent=2)+'\n')

if __name__=='__main__':
    main()
