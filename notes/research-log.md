# Research log

My working notes, unedited. Some statements here were written from memory and differ from the result files; [REPORT.md](../REPORT.md) uses the figures from the files and [REVIEW.md](../REVIEW.md) lists the differences.

---

Asked ChatGPT Plus and Claude Free about which AI(s) I should use, and they answered Codex, Claude Code, etc. they also emphasized critics by an independent model

Asked ChatGPT Plus and Claude Free about which tier I should subscribe and which model I should use, and they answered $20 is good enough and $100 is not worth it and for Codex make GPT-6.2 Sol at Medium my default, and High for forecasts and debugging that matter

Read the GitHub textbook and learned about domain specialization. So, I intentionally ask Codex to keep exploring one market in more depth and switch markets only when both Codex and I don’t think it is worth exploring this market further. To decide which market(s) to explore in depth, I first ask Codex to explore broadly.

Codex GPT-6.2 Sol at Medium

First explore broadly.

Asked about profitable strategies on the Polymarket, considering that my background is mathematics and theoretical population genetics, and they answered daily temperature markets.

Tested if forecast disagreement adds information beyond the market price by running the LaGuardia backtest. Unfortunately, neither buying Yes or No nor arbitrage has been found to be profitable. (For buying Yes, a single additional loss in place of a win would have erased the original profit; for arbitrage, spreads and fees completely wipe out risk-free returns)

Switched to pregame NBA moneylines. Fixed the observation time as 60 minutes before tipoff. Screened 10 NBA games. None of the 20 team sides cleared the taker fee plus a one-cent execution buffer on either Polymarket US or International. The sportsbook consensus beats our independent model. Increasing to 50 team sides doesn’t help.

Switched to monthly U.S. headline CPI, but only for a limited look, because the Cleveland Fed publishes business-day nowcasts and shows historical forecast paths alongside first-release values.

Ran the CPI backtest. The forecast comparison and the simulated returns both argue against spending more time tuning this signal.

Thought about why keep failing to find a profitable strategy. There’s a structural reason this is hard, and it was choosing what to test in the wrong order. It started with markets it could model and backtest, then looked for an edge. That gave clean experiments, but the main inputs were public forecasts or public game results. We had little reason up front to expect those inputs to add information prices were missing. Also spreads and fees matter. Luck matters more in some than others.

But we’ve only tested a few cases, we are not sure yet whether profitable opportunities appear in certain contracts at certain points in time. We therefore explore these markets in more depth.

Then explore in more depth.

Asked about why didn’t test other strategies and found out a general issue that Codex tends to sacrifice systematic investigation for ease. Worse, it’s very stubborn to this “mindset”, specifically, only when I explicitly asked for a systematic investigation does it do that, for the very first step, before very quickly returning to the mode of trying to get to a concrete result quickly. So, I need to be alert and spot every logic flaw.

Explored the daily temperature forecasting market. Codex only picked a few backtests and even didn’t check whether the assumed trades are plausible. I pushed Codex to check all strategies that are possibly profitable, however small the chance seems to be, and to check whether the strategies will actually be executed as expected.

Codex typically filters multi-leg strategies that are profitable if executed perfectly but lose much more if a leg is missed. It simply assumes that completion rates cannot be close to 100% without even estimating them. It requires enough margin in case every share is paid one cent more, but actually a share can be paid one cent more, as is, or one cent less, and the average should be roughly zero, and many potentially profitable strategies are incorrectly filtered this way. It’s right to consider that the fee can change up to one cent, because the fee is rate x q x p(1 - p) rounded to the nearest cent. The rate ranges from 0.0695-0.11 through Polymarket US and is 0.05 through Polymarket International. It’s right to consider that an “all-or-none” multi-leg order cannot be executed through Polymarket International’s standard order book, but it’s wrong to assume that executions are not super fast before measuring the duration of the exchange connection and order processing, which are the rate limiting steps. It’s right to consider that counting every order book update as a fresh attempt could count the same liquidity repeatedly, but it’s wrong not to try to capture all unique signals.

I questioned that conditions on different station-days might be different, and Codex pointed out recurrence. To test recurrence, Codex proposed a replay of full order-book updates across multiple dates. After pushing Codex to include all the aforementioned profit possibilities, the following candidates arose: the six-leg temperature Yes basket (4 of 5 paper attempts completed, the conservative paper total +$2.46), the six-leg temperature No basket (to be tested), the three-leg temperature No basket (to be tested), and the NBA (to be tested)
