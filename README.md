# Polymarket strategy research: nine studies, no repeatable edge yet

Between late November and early December 2026 I tested nine families of trading ideas on Polymarket US and Polymarket International, using public data and simulated ("paper") orders only. None showed a repeatable profit after fees. One family, multi-leg temperature baskets, is still open: its paper result is positive only if every leg reaches the exchange within about a quarter of a second, and it rests on five attempts.

This repository holds the code, the result files, a written report, and an independent review of the work.

- [REPORT.md](REPORT.md): what was tested, in what order, and what was learned, including what I learned about directing an AI coding agent.
- [REVIEW.md](REVIEW.md): an independent model's critique of the methods and of the claims. Read this before relying on any number here.
- [notes/research-log.md](notes/research-log.md): my unedited working notes.

**Nothing here is financial advice. No real orders were placed, and the code contains no order-sending calls.**

## Results at a glance

| Study | Venue | Sample | Result |
|---|---|---|---|
| LaGuardia daily high: does forecast disagreement add information beyond the price? | International | 58 training days, 41 test days (Jul 1 to Aug 10, 2026), 33 scored against the market | No. The fitted blend put zero weight on the weather model. Every variant that traded lost money on paper (2 or 3 fills each, -$1.35 to -$8.95). |
| Afternoon weather favorites: buy Yes or No on the leading temperature range | US | 145 events, 93 with usable quotes | Yes side +$9.31 on 26 fills in the first sample, then -$4.29 on 5 fills in the earlier validation period. Not repeatable. |
| NBA pregame: does an Elo and rest model add to sportsbook odds? | n/a | 2,458 training games, 1,229 test games (2025-26 season) | No. Closing-line log loss 0.571 against 0.609 for Elo. Adding the model to the market changed log loss by +0.0010 (95% interval -0.0008 to +0.0029). |
| NBA display screen: sportsbook consensus against the Polymarket price | US and International | 10 games, 20 team sides, Nov 29, 2026 | Best side after the taker fee and a one-cent buffer: -2.33 cents (US), -2.00 cents (International). |
| NBA cross-venue: one team on Polymarket, the other on Kalshi | International and Kalshi | 25 games, 50 directions | Cheapest pair cost 101 cents before fees. No pair under $1. |
| Monthly CPI: Cleveland Fed nowcast against the market | International | 9 releases listed, 8 paired | Market log loss 0.763 against 1.357 for the model. Paper result -$4.50 on $14.50 spent. |
| Earthquake counts: aftershock model against a base rate | International | 50 holdout windows | No measurable gain. Loss difference 0.006, interval -0.053 to 0.063. |
| Complete baskets: buy every outcome for under $1 | Both | 132 historical and 144 live weather portfolios, 880 nested crypto portfolios | None under $1 in both snapshots. Cheapest complete basket cost $1.0012. |
| Multi-leg temperature baskets (six Yes, six No, three No, two No) | US | 25 station-days for discovery (Nov 8 to 12), 50 for holdout (Oct 30 to Nov 7, and Nov 13) | **Open.** Six-Yes basket, holdout: 4 of 5 paper attempts completed at a 250 ms delay (+$2.46 total), 2 of 5 at 1,000 ms (-$10.18 total). A five-minute live check on Dec 5 found no signals. |

Dollar figures are for 10 contracts per leg unless stated. Each row's files are listed in [REPORT.md](REPORT.md).

## What you can reproduce from this repository alone

The packaged LaGuardia pipeline runs with the Python standard library and its bundled example data:

```sh
cd pipeline
python3 -m unittest -v
python3 pipeline.py backtest \
  --panel example/laguardia-panel.json --source trade \
  --start 2026-07-01 --end 2026-08-10 \
  --output example/recomputed-report.json
```

On Python 3.11 the seven tests pass and the recomputed report is identical to `pipeline/example/laguardia-report.json`.

## What needs data that is not in this repository

Every other script reads cached market data that is too large to publish here (about 2.6 GB). To re-run them:

1. Install the pinned libraries: `python3 -m pip install -r requirements.txt` (Python 3.9 or later).
2. Run scripts from the repository root. They expect the `work/` and `outputs/` folder names used here.
3. Download the inputs with the fetch scripts in each study folder. The temperature depth replay (`work/intraday/download_temperature_replay.py`) needs a PMData API key, which the script reads from the macOS Keychain under the service name `pmdata-temperature-replay`.

These scripts have not been re-run from a clean copy of this repository. The result files in `outputs/` are the ones produced during the original work.

## Layout

```
pipeline/     Self-contained LaGuardia pipeline with tests and example data
work/         Study scripts, grouped by topic, and the protocols written before scoring
  intraday/         Temperature baskets, latency measurements, forward checks
  strategy-study/   Weather favorites, complete baskets, linked payouts
  strategy-audit/   Re-checks of earlier studies
  nba-independent/  NBA model and sportsbook comparison
  nba-linked/       NBA linked markets and in-game replay
  cpi/  quake/  forecasts/  next-strategy/
outputs/      Result files (JSON) and compressed order-book captures behind them
notes/        Unedited research log
```

## Fees used

Fees decide most of these results, and the two venues charge differently. As published on Dec 6, 2026:

| Venue | Formula | Coefficient | Rounding |
|---|---|---|---|
| Polymarket US | coefficient x contracts x p x (1 - p) | 0.11, 0.10, 0.09 or 0.0695 by 30-day app volume; 0.0695 for all API trades | Nearest cent, half to even |
| Polymarket International | rate x shares x p x (1 - p) | By category: weather 0.01, economics 0.01, sports 0.05 | Five decimal places |

Polymarket US also publishes a 70% rebate of taker fees on API trades, running through Dec 31, 2026. The temperature basket code calls the 0.0695 case `standard` and the rebated case `rebate_sensitivity`. Both US terms took effect on Nov 21, 2026, after the dates that were replayed; see [REVIEW.md](REVIEW.md).

Sources: [Polymarket US fee schedule](https://docs.polymarket.us/fees), [Polymarket International fees](https://docs.polymarket.com/trading/fees).

## Data sources

| Source | Used for | Terms |
|---|---|---|
| Polymarket International public APIs (Gamma, CLOB, Data) | Markets, books, trades, settlements | Public endpoints; check the terms of use before redistributing captures |
| Polymarket US gateway and time-and-sales files | US books, settlements, trade tape | Same |
| PMData | Polymarket US depth history for the temperature replay | Paid API; raw data is not included here |
| PMXT v2 archive via Pendulum Flow | Historical International order books | CC BY 4.0 |
| Polymarket Order Book Dataset (Dinesh Gopalakrishnan, 2026) | US top-of-book history | CC BY 4.0 |
| Iowa Environmental Mesonet | GFS and NAM station forecasts | Public archive |
| NOAA MADIS | Station observations | Public |
| Cleveland Fed inflation nowcast, BLS | CPI study | Public |
| USGS earthquake catalog | Earthquake study | Public domain |
| ESPN public endpoints, NBA CDN | Scores and historical moneylines | Unversioned public endpoints |
| johnson-lee-v0/NBA-Games-Outcome, kevbowl/odds-fetcher (GitHub) | NBA game archive and odds loader | Check each repository's license |
| oddsandmarkets.com | Sportsbook and Kalshi price board | Check the terms of use |

## How this was made

The code was written by OpenAI Codex under my direction. Claude assembled this repository, re-checked the numbers against the result files, and wrote the independent review.
