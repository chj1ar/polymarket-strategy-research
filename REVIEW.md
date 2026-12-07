# Independent review

Written by Claude (Anthropic) on Dec 6, 2026, at the author's request. Claude did not write the research code. The review covers the result files in `outputs/`, the scripts in `work/`, and the author's working notes in `notes/research-log.md`.

## Verdict

The negative results are well supported. The one positive result, the six-Yes temperature basket, is not yet evidence of a profitable strategy. It is five paper attempts whose sign flips with the assumed order delay, replayed under a fee schedule that did not exist on the dates replayed.

## What was checked

- Recomputed the NBA display screen from the raw sportsbook odds. All 20 fair probabilities and all 40 net edges match `nba-moneyline-screen.json` exactly.
- Re-added the per-attempt results in `multi-leg-temperature-repeat-attempts.json`. They sum to +$2.4631 at 250 ms and -$10.1823 at 1,000 ms, as reported.
- Ran the pipeline's seven unit tests and its example backtest. The output is identical to the bundled report.
- Compared the fee constants in the code with the two published fee pages.
- Searched the scripts for credentials and for order-sending calls. There are neither. One script reads a data-vendor API key from the macOS Keychain at run time.

## Findings on the open result

**1. Five attempts cannot establish a completion rate.** Four completions in five attempts is consistent with a true rate anywhere from 28% to 99.5% (exact 95% interval). The basket needs about 68% to break even on these five outcomes, and about 81% if the single largest win is set aside. That one win, $3.29 on Nov 13, is larger than the whole +$2.46 total.

**2. The sign depends on the delay.** At a 250 ms delay the five attempts total +$2.46. At 1,000 ms they total -$10.18, because one missed leg costs far more than a completed basket earns: the Nov 6 attempt loses $7.39 on its own. Across the seven signals in `polymarket-latency-completion-curve.json`, all seven complete at 20 ms or less, six at 25 to 250 ms, four at 500 ms, and two at 750 ms or more.

**3. The delay that matters was not measured.** `temperature-latency-budget-public.json` times unauthenticated requests that the order endpoint rejects with a 401 status. That measures the network round trip. It does not include signing, risk checks, matching, or six orders competing with other traders. Even so, 2 of 15 rounds exceeded 250 ms from book poll to last response (median 105 ms, maximum 317 ms).

**4. The fee schedule is from after the replayed dates.** The replay charges the API taker coefficient of 0.0695, and the `rebate_sensitivity` case adds a 70% fee rebate. The Polymarket US fee page gives Nov 21, 2026 as the start of both. The replayed books run from Oct 30 to Nov 13. Quotes posted under the older, higher fees say little about what will be on offer once every API trader pays less. The only check made after the change, five minutes of polling on Dec 5, found no signals; the best six-Yes margin was -$1.41. The published rebate runs through Dec 31, 2026.

**5. The result applies to API access only.** A trader using the app or website with under $10,000 of 30-day volume pays a coefficient of 0.11, about 58% more than the replay assumes.

**6. The holdout is out of sample but not later in time.** Discovery used Nov 8 to 12. The holdout used Oct 30 to Nov 7, and Nov 13. Nine of its ten dates precede discovery, so it does not show the pattern persisting.

**7. Many variants were examined.** The files hold 32 rule variants (four basket types, two fee cases, two book-freshness rules, two profit thresholds) at five delays each. Reporting the best of them overstates what a rule fixed in advance would earn.

**8. Paper fills assume the displayed size is available.** The replay removes size it has used, which is careful, but it cannot model other takers reaching the same quotes first. The trade tape gives little support: within 60 seconds of the checked signals, traded quantity at compatible prices was between 0 and 11 contracts per leg, and 0.01 contracts for the Nov 9 Chicago basket.

## The one-cent buffer

The notes argue that Codex's buffer of one cent per share is too strict, because a fill is as likely to come in a cent better as a cent worse. That holds for symmetric noise. It does not hold for a taker reacting to a displayed quote. A limit order never pays more than its limit, so the cost of being late shows up as a missed leg, not as a worse price, and attractive quotes are the ones other traders remove first. Finding 2 shows this in the data. Replacing a fixed buffer with measured completion and unwind cost is the right method, and the replay does that. The claim that slippage averages to zero should not appear in the report.

## Where the notes and the files disagree

| Notes say | Files say |
|---|---|
| NBA observation time was fixed at 60 minutes before tipoff. | Both NBA files state the opposite: "not fixed 60 minutes before tip". The snapshot was taken on the morning of Nov 29, more than four hours before the first tipoff. |
| Increasing to 50 team sides did not help. | The 50 are Polymarket and Kalshi price pairs for 25 games, a different test. Its file says they "do not count toward the 50-game fixed-time sportsbook-lag screen". That screen was not run. |
| LaGuardia: buying Yes made a profit that one extra loss would erase. | No LaGuardia variant made money. The description fits the weather-favorites study: +$9.31 on 26 Yes fills with 24 wins at an average price of 88 cents. |
| The six-No and three-No baskets are still to be tested. | Completion counts exist for both. In the holdout with the rebate, three-No completed 13 of 18 at 250 ms and 12 of 18 at 1,000 ms; six-No completed 2 of 4 and 1 of 4. What is missing is the profit replay with unwind costs, which was run only for six-Yes. |
| The International fee rate is 0.05. | It varies by category: 0.05 for sports, 0.01 for weather and economics. International fees round to five decimals, so the one-cent rounding effect applies to Polymarket US only. |
| The NBA screen covered 10 games. | True, and understated. The model comparison behind it used a 1,229-game holdout season. |

## What was done well

- Protocols were written before outcomes were examined, and the repository includes them (`work/intraday/protocol.txt`, `work/strategy-study/protocol.txt`).
- Forecast comparisons use block-bootstrap intervals rather than point estimates.
- Signals use only quotes available at the decision time, and fills are checked against later depth.
- Negative results are reported in full.

## What would settle the open question

1. Fix one rule, one fee case, and one delay in writing before collecting more data.
2. Collect forward data only, from dates after Nov 25, 2026, until there are at least 30 signals.
3. Measure accepted-order latency on the real order path with the smallest permitted order, and replay at the measured figure.
4. Report the completion rate with its interval, and the profit per attempt including unwinds.
