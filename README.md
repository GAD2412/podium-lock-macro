# podium-lock-macro

A paper-trading bot for the second half of one 24-hour race on predicted.gg (make.fun, `predicted-crypto-race-01`).
It buys STRK once with 98% of the account, in small slices that respect the venue's volume cap, and holds.
It sells only when its own race score is half a point above the third best rival's live score.
It trades paper money only and can reach no other trading venue.

## Why

The bot joined about 19 hours into the race, so its first 12-hour split is zero. With the rivals as they stood at
07:14 UTC on 23 December, it needs about +2.2% for 25th place, +6.4% for third and +9.2% for first in what is left.
Only a very volatile coin can move that far in four and a half hours. STRK was the most volatile coin on the venue.

This is a bet on volatility, not a forecast. Simulated on past windows of the same length, rescaled to
today's volatility, against the real rivals' returns and positions:

| rival behaviour | top 25 | top 10 | top 3 | first | finished above zero |
|---|---|---|---|---|---|
| 497 windows, 1 Oct to 22 Dec 2026: rivals keep their positions | 21% | 9.5% | 1.4% | 0.4% | 43% |
| same windows: some rivals re-enter or lock gains, 25 new entrants | 10% | 2.0% | 0.6% | 0% | 42% |
| same windows: 60 new entrants in volatile coins | 11% | 3.0% | 1.4% | 0.2% | 42% |

These are frequencies in a model, not odds of winning. More than half of the windows ended below zero.
Holding ZEC instead scored slightly lower in most scenarios, within the noise.

## Run it

```sh
python3 main.py                                        # writes PREDICTED.json for the grader
CT_API_KEY=... MAKEFUN_ACCOUNT_ID=... python3 bind.py  # once: places the bind order
CT_API_KEY=... RACE_COMMIT8=$(git rev-parse HEAD | cut -c1-8) python3 live.py run
CT_API_KEY=... python3 live.py status                  # equity, score and gate counts
python3 -m unittest test_entry
```

Python 3.11 or later, standard library only. `touch STOP` stops trading and keeps the position. To recover, run the
same command again: `state.json` is written before every order, and an order whose fate is unknown is sent again under
the same `client_order_id`, so it cannot execute twice.

| file | purpose |
|---|---|
| `strategy.py` | the decision rule |
| `rivals.py` | reads every rival's public score; refuses to act on a partial reading |
| `live.py` | the bot: account, slicing, restart safety, kill switch |
| `scorer.py` | the race score and gates |
| `bind.py`, `main.py`, `PREDICTED.json` | tie the agent to one make.fun account and hand the receipt to the grader |

The order engine, scorer and bind helper come from the same author's race 02 entry,
[late-lock-macro](https://github.com/GAD2412/late-lock-macro).
