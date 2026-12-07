# Historical betting odds and model comparison

Free historical NBA moneylines are available from ESPN's public endpoints. The implemented loader retrieves original ESPN responses, caches them with retrieval times and checksums, and joins them to the NBA game archive. No subscription, API key or paid data was used.

## Implemented source

- [Monthly ESPN scoreboard example](https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates=202510&limit=1000) supplies ESPN event IDs, teams, scheduled starts and final scores.
- [Historical ESPN moneyline example](https://sports.core.api.espn.com/v2/sports/basketball/leagues/nba/events/401809234/competitions/401809234/odds?limit=100) supplies bookmaker/provider IDs and explicit `open` and `close` prices for both teams.
- [ESPN's odds page](https://www.espn.com/nba/odds) shows its public market presentation.

These are public website endpoints, not a versioned, supported historical API contract. Responses may change. The local cache and `data/odds_source_manifest.json` preserve the exact sources used here; a rerun verifies existing source checksums. API retrieval timestamps are preserved separately from the scheduled game start. **The historical records do not provide quote publication timestamps.** Their open/close labels cannot establish which price was available at a precise prediction cutoff.

The loader covers NBA season start years 2023, 2024 and 2025, meaning 2023–24 through 2025–26. Regular season and playoffs are included; preseason, play-ins and the Cup championship are outside this odds benchmark because they are outside the model's outcome sample. Exact coverage is saved in [the comparison summary](../data/processed/odds_comparison_summary.json).

| Season | Matched games | Celtics games | Eligible opening pairs | Eligible closing pairs |
| --- | ---: | ---: | ---: | ---: |
| 2023–24 | 1,312 / 1,312 | 101 / 101 | 1,310 | 1,312 |
| 2024–25 | 1,314 / 1,314 | 93 / 93 | 1,314 | 1,314 |
| 2025–26 | 1,315 / 1,315 | 89 / 89 | 1,314 | 1,314 |

All 3,941 events passed both score checks, and no HTTP fetch failed. There are 30,641 bookmaker/snapshot pairs before quality exclusions. One implausible pair, Indiana–Denver on December 3, 2025, lists both opening sides at -305, producing a 50.6% overround. It remains in the audit data and is excluded from benchmark metrics. The broad validation rule flags overround outside -2% to +20%; it was chosen as a price sanity check, not to improve a model result. Missing opening/closing pairs stay missing. All 82 Celtics regular-season games in the holdout have both eligible snapshots.

## Initial frozen-model comparison

The following compares the original updated `pregame_schedule` model against the predetermined primary book series on 2025–26 games. Lower Brier is better.

| Evaluation population | Snapshot | Matched games | Model Brier | Market Brier |
| --- | --- | ---: | ---: | ---: |
| Celtics regular season | Open | 82 | 0.1965 | 0.1999 |
| Celtics regular season | Close | 82 | 0.1965 | 0.2015 |
| League regular season, home perspective | Open | 1,229 | 0.2075 | 0.1987 |
| League regular season, home perspective | Close | 1,229 | 0.2076 | 0.1948 |

The model's small Celtics advantage is statistically uncertain: the paired 95% interval for model-minus-market Brier is [-0.0294, +0.0164] for closing prices. Across the league, closing market probabilities perform better: mean improvement 0.0128, paired interval [0.0075, 0.0181]. These intervals resample games independently; they do not capture every source of seasonal dependence. The two league snapshots omit different games, so the open/close rows are not a paired comparison of market movement. For the 89 Celtics games including playoffs, the primary series uses DraftKings on 72 and ESPN BET on 17 games for each snapshot. This result does not establish a profitable Celtics betting strategy.

## Updated context-model comparison

The follow-up context model has also been compared on the same frozen games. Its Celtics regular-season Brier is **0.1878**, versus **0.2015** for closing prices; the paired difference interval still crosses zero. League-wide, its Brier is **0.2036** versus **0.1948** for closing prices on 1,229 matched games. The market remains stronger on that population. See [the context-model report](../reports/context-and-odds.md) for all comparisons and the reused-holdout limitation. These joined files use the `odds_extended_` prefix, and [the Celtics CSV](../artifacts/extended/celtics_model_vs_market.csv) provides one row per game.

## Join and probability rules

An event must match the model archive on Eastern calendar date, home team and away team. Team abbreviations are normalized explicitly. Both final scores must agree before prices are accepted. Scores are **join checks only**, never predictors. No nearest-date or score-based fuzzy matching is used. The code also verifies the odds provider's own home/away team references against the event.

Only explicit paired `open` or `close` moneylines are accepted. Both prices come from the same bookmaker and snapshot. Current/top-level odds are never substituted: they can reflect an in-progress game. Providers labelled Live Odds and the algorithmic prediction providers Accuscore/Betegy are excluded.

For positive American odds `a`, quoted break-even probability is `100 / (a + 100)`. For negative odds it is `abs(a) / (abs(a) + 100)`. The two implied probabilities generally sum to more than one. The loader records that excess as `market_overround`, then removes it proportionally:

`home_no_vig = home_implied / (home_implied + away_implied)`

The away probability is normalized in the same way. This simple adjustment is a transparent market baseline, not proof of the true chance of winning. `model_minus_market_probability` measures disagreement with the normalized pair; `model_minus_quoted_break_even` also retains the bookmaker margin. Neither number demonstrates an executable betting advantage.

The primary benchmark order was fixed before measuring results: DraftKings provider 100, historical DraftKings provider 40, then ESPN BET provider 58 if neither DraftKings record is available. No other bookmaker fills this primary series. The selected provider is flagged in each joined row. Its mix can change over the season. Every bookmaker is also evaluated separately; an equal-weight mean of available-book probabilities is a secondary comparison, not an executable price. Open and close are always evaluated separately, with the model scored on exactly the same games as that market comparison. A game contributes once per benchmark, rather than once per bookmaker.

Historical comparisons use the already-frozen pregame predictions. Market data did not select the model or its hyperparameters. The code rejects Q3 model names: **pregame closing odds are not Q3 live odds**. No profit simulation, ROI claim or betting execution is included. Historical Q3 comparisons would need both a market timestamp and confirmation of the game state at that timestamp.

## Outputs and reproduction

```sh
.venv/bin/python -m nba_outcome.odds
.venv/bin/python -m nba_outcome.odds --offline
```

To compare another frozen pregame model without fetching the data again:

```sh
.venv/bin/python -m nba_outcome.odds --offline \
  --predictions artifacts/extended/holdout_all_predictions.csv.gz \
  --model pregame_all_context --output-prefix odds_extended
```

- `data/processed/odds_moneyline.csv.gz`: all accepted source quotes with bookmaker, open/close labels, probabilities, margin, source URL and time limitations.
- `data/processed/odds_event_crosswalk.csv.gz`: NBA/ESPN identity and final-score audit.
- `data/processed/odds_missing_games.csv` and `odds_fetch_failures.csv`: missing or rejected matches, with reasons.
- `data/processed/odds_joined_predictions.csv.gz`: both team perspectives, their frozen model probabilities, selected-book flag and market differences.
- `data/processed/odds_comparison_metrics.csv`: same-game Brier score, log loss, accuracy and AUC, by bookmaker, snapshot and evaluation population.
- `data/processed/odds_comparison_summary.json`: coverage, prediction-file checksum, primary provider policy and paired uncertainty intervals. Positive Brier improvement in this file means the **market** beat the model.

## Other sources researched

The [Odds API historical service](https://the-odds-api.com/historical-odds-data/) has timestamped snapshots, but its historical endpoints require a paid plan; it was not used. It would address the missing as-of timestamps more directly than an open/close archive.

Public community archives can be useful fallbacks. The [MGM Grand NBA dataset](https://www.kaggle.com/datasets/caseydurfee/mgm-grand-nba-betting-data) describes recent NBA betting data, and the [basketball data index](https://github.com/nickth3man/basketball-data-index) describes TeamRankings/Pinnacle files. They were not needed for this implementation. Their actual downloadable coverage, provider conventions, quote timestamps and redistribution terms need separate validation before combining them with these records.
