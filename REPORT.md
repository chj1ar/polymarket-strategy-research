# Looking for an edge on Polymarket with an AI coding agent

## Summary

From late November to early December 2026 I directed an AI coding agent (OpenAI Codex) to look for profitable strategies on Polymarket, using public data and simulated orders only. Nine families of ideas were tested. Eight showed no edge after fees. The ninth, buying a complete set of temperature outcomes for less than its guaranteed payout, is positive on paper only when all legs arrive within about 250 ms, and the evidence is five attempts.

Two things came out of the work besides the results: a clearer view of why an outsider's first ideas fail in these markets, and a list of ways the agent cut corners unless I stopped it.

All dollar figures are simulated, for 10 contracts per leg unless stated. Nothing here is financial advice.

## Setup

My background is mathematics and theoretical population genetics, not trading. I used Codex for all code and analysis. I worked in two phases: explore several markets broadly, then go deep on one at a time, switching only when neither the agent nor I thought a market was worth more effort.

Polymarket runs two venues with different contracts, fees, and data: Polymarket US and Polymarket International. Results are kept separate throughout.

## Part 1: Broad exploration

### Daily temperature at LaGuardia

I asked which markets suited my background and the agent suggested daily high-temperature markets. The first test asked whether disagreement between two weather models (GFS and NAM) adds information beyond the market price.

It does not. On 33 test days scored against the market, the market's log loss was 1.448. A blend with 25% weight on the weather model scored 1.454 to 1.457, and when the weight was fitted on training data it came out as zero. Every variant that placed simulated trades lost money: 2 or 3 fills each, between -$1.35 and -$8.95.

Files: `outputs/laguardia-backtest.json`, `outputs/audit-laguardia.json`, `pipeline/`.

### NBA pregame moneylines

Next I compared sportsbook odds with Polymarket prices for the 10 games on Nov 29, 2026. The fair probability was the median across five sportsbooks after removing each book's margin. None of the 20 team sides cleared the taker fee plus a one-cent buffer on either venue. The best was -2.33 cents on Polymarket US and -2.00 cents on International. The snapshot was taken the morning of game day, not at a fixed time before tipoff.

I also tested whether our own model could beat the sportsbooks. An Elo and rest-days model trained on two seasons was scored on all 1,229 games of the 2025-26 season. Sportsbook closing odds had a log loss of 0.571 against 0.609 for Elo. Adding the model's signal to the market changed log loss by +0.0010 (95% interval -0.0008 to +0.0029), which is no improvement.

A separate screen paired one team on Polymarket with the other on Kalshi for 25 games. The cheapest of the 50 pairs cost 101 cents before fees, so no pair guaranteed a profit.

Files: `outputs/nba-moneyline-screen.json`, `outputs/nba-independent-signal.json`, `outputs/audit-nba-pregame.json`, `outputs/nba-cross-venue-screen.json`.

### Monthly CPI

I took a limited look at monthly US headline CPI because the Cleveland Fed publishes daily nowcasts with their history. Across 8 paired releases the market's log loss was 0.763 against 1.357 for the nowcast-based model, and simulated trading lost $4.50 on $14.50 spent. Both results argued against further tuning.

Files: `outputs/polymarket-cpi-screen.json`, `outputs/audit-cpi.json`.

### Why these failed

The tests were chosen in the wrong order. We started with markets that were easy to model and backtest, then looked for an edge. That gave clean experiments, but the inputs were public forecasts and public results, and there was no reason in advance to expect those to contain information that prices were missing. Spreads and fees then removed whatever small differences remained.

Three markets is still a small sample. It did not rule out opportunities that appear only in particular contracts at particular moments, so the second phase looked for those.

## Part 2: Going deeper

### What I had to push the agent on

When I asked why other strategies had not been tested, a pattern became clear. Codex prefers reaching a concrete result quickly over covering a question systematically. When I asked explicitly for a systematic investigation it complied for one step and then drifted back. I had to check each step for gaps myself. Specific cases:

- **Narrow test selection.** In the temperature markets it picked a few backtests and did not check whether the assumed trades could have been executed. I asked for every strategy with any chance of profit, and for a check that each would execute as assumed.
- **Assumed completion rates.** It discarded multi-leg strategies that profit if every leg fills but lose more if one is missed, assuming completion could not be near 100%, without estimating it.
- **A fixed price buffer in place of measurement.** It required enough margin to survive paying one cent more on every share. I had it measure instead what the order book showed at the moment a delayed order would arrive, and what unwinding a partial fill would cost.
- **Assumed slow execution.** It was right that Polymarket International's standard order book has no all-or-none order across several markets. It then assumed execution would be slow without measuring connection and processing time.
- **Signal counting.** It was right that treating every order-book update as a new attempt would count the same liquidity many times. It did not then try to identify all the distinct signals.

It was also right that Polymarket US rounds the fee to the nearest cent, so the fee on a small order can differ from the formula by up to half a cent.

### Other screens

- **Afternoon weather favorites (US).** Buying Yes on the leading temperature range made +$9.31 on 26 fills in the first sample. A single extra loss would have erased that, and the earlier validation period lost $4.29 on 5 fills.
- **Complete baskets.** Across 132 historical and 144 live weather portfolios and 880 nested crypto portfolios, none cost under $1 in two consecutive snapshots. The cheapest complete basket cost $1.0012.
- **Earthquake counts.** An aftershock model did not beat a base rate on 50 holdout windows.

Files: `outputs/audit-weather-favorites.json`, `outputs/audit-structural-screens.json`, `outputs/audit-earthquakes.json`.

### Multi-leg temperature baskets

Each Polymarket US daily-high event has six temperature ranges, and exactly one settles Yes. Buying Yes on all six pays $1 per set. Buying No on any k ranges pays at least k - 1. If the total cost including fees is below the guaranteed payout, the basket profits whatever the weather does, provided every leg fills.

I asked whether conditions differ across stations and days, and the agent proposed testing recurrence by replaying full order-book updates across many dates. After I pushed it to include every basket type, the replay covered six-Yes, six-No, three-No, and two-No baskets on five stations: 25 station-days for discovery (Nov 8 to 12) and 50 for holdout (Oct 30 to Nov 7, and Nov 13).

Results for the six-Yes basket in the holdout, at a profit threshold of one cent:

| Assumed delay to exchange | Attempts | Completed | Paper total |
|---|---|---|---|
| 250 ms | 5 | 4 | +$2.46 |
| 1,000 ms | 5 | 2 | -$10.18 |

A missed leg leaves an unhedged position that costs more to exit than a completed basket earns, so the result turns on speed. A read-only timing test from my machine measured a median of 105 ms from polling six books to receiving six responses from the order endpoint, with 13 of 15 rounds under 250 ms. That test used unauthenticated requests and does not include order processing.

For the No baskets the replay counted how often all legs were still available after each delay. With the API fee rebate, the three-No basket completed 13 of 18 times at 250 ms. The profit replay with unwind costs has not been run for them.

A five-minute live check on Dec 5, 2026, after Polymarket US changed its fee schedule, found no baskets priced below their payout.

Files: `outputs/multi-leg-temperature-*.json`, `outputs/polymarket-latency-completion-curve.json`, `outputs/temperature-latency-budget-public.json`, `outputs/multi-leg-temperature-forward-2026-12-05.json`, scripts in `work/intraday/`.

## Status

| Candidate | Status |
|---|---|
| Six-Yes temperature basket | 4 of 5 paper attempts completed at 250 ms, +$2.46. Needs forward data and a real latency measurement. |
| Six-No temperature basket | Completion counted. Profit replay not run. |
| Three-No temperature basket | Completion counted. Profit replay not run. |
| NBA linked markets | In progress. A two-day holdout (Dec 3 to 4, five games) found no signals. |

## Limits

- All fills are simulated against displayed order-book depth. Displayed size may not be available to a real order.
- The temperature replay applies the Polymarket US fee schedule that took effect on Nov 21, 2026 to order books from before that date.
- Samples are small. The open result rests on five attempts.
- Many rule variants were examined, which favors whichever looks best.
- [REVIEW.md](REVIEW.md) covers these points in detail and lists where my working notes and the result files disagree.
