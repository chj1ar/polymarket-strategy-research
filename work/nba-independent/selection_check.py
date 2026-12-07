from collections import defaultdict
import json, random, math
from pathlib import Path
from statistics import mean

path=Path('outputs/nba-independent-signal.json')
archive=json.loads(path.read_text())
rows=archive['rows']['close']
for_model={}
for key in ('score_model','market_plus_scores'):
    selected=[]
    for r in rows:
        predicted=r['predictions'][key]
        reference=r['predictions']['market_raw']
        side='home' if predicted>=reference else 'away'
        p,m=(predicted,reference) if side=='home' else (1-predicted,1-reference)
        hurdle=.05*m*(1-m)+.01
        if p-m<=hurdle:
            continue
        won=(r['margin']>0)==(side=='home')
        selected.append((r['day'],int(won),p,m,hurdle))
    if not selected:
        for_model[key]={'signals':0}
        continue
    grouped=defaultdict(list)
    for d,y,p,m,hurdle in selected:
        grouped[d].append(y-m-hurdle)
    days=[(sum(v),len(v)) for d,v in sorted(grouped.items())]
    n=len(days); rng=random.Random(133)
    monte=[]
    for _ in range(4000):
        indices=[(start+offset)%n for start in (rng.randrange(n) for _ in range(math.ceil(n/7))) for offset in range(7)][:n]
        monte.append(sum(days[i][0] for i in indices)/sum(days[i][1] for i in indices))
    monte.sort()
    for_model[key]=dict(signals=len(selected),predicted_win=mean(r[2] for r in selected),actual_win=mean(r[1] for r in selected),
                        average_market_forecast=mean(r[3] for r in selected),
                        average_break_even_with_hurdle=mean(r[3]+r[4] for r in selected),
                        actual_win_minus_break_even_ci=[monte[100],monte[3900]])
result=dict(method='Exploratory signal-selection diagnostic on the 2025–26 holdout: select the side for which forecast minus closing no-vig probability exceeds International sports taker fee at the reference price plus a one-cent buffer. The fee hurdle defines selection and break-even. Closing no-vig probabilities are reference values rather than recorded Polymarket prices. Confidence intervals use 7 observed dates per circular block.',results=for_model)
Path('work/nba-independent/selection-check.json').write_text(json.dumps(result,indent=2))
print(json.dumps(result,indent=2))
