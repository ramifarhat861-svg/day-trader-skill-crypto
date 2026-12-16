---
name: trader-crypto
description: >-
  Crypto and Gold Futures Coach for Bitunix USDT perpetuals: Bitcoin and
  altcoins plus gold and silver (XAUUSDT, XAGUSDT, PAXG, XAUT), long, short,
  with leverage. Scans for setups, plans each trade with a stop and 2R target
  before entry, replays it 10,000 times, sizes so a stop costs 1% of the
  account with leverage that keeps liquidation 2x past the stop, and runs a
  risk guard: no stop, revenge trades, losing streaks, stacked positions,
  blocked hours, loss limits, and for gold the weekend close, the Monday gap
  and US data releases. Reviews closed Bitunix positions; alerts; crypto and
  gold news. Prints a ticket for the Bitunix app; never places orders. Use
  for crypto, Bitcoin, gold, XAU, silver, Bitunix, leverage, liquidation,
  "plan my trade", "wie viel Hebel", "warum verliere ich", "trading journal".
argument-hint: "[scan | plan SYMBOL long|short | review | alerts | news]"
---

# trader-crypto

The crypto and gold side of the pack. The stock skills (trader-scanner, trader-entry,
trader-risk, ...) are built for the New York session and Alpaca and block
crypto, leverage and shorts on purpose. This skill is built for Bitunix
perpetual futures, where all three are normal and where most losses come from
leverage without a stop.

Its defaults come from a real review of 290 Bitunix positions: 5 liquidations
of stop-less longs held for days cost 70% of all losses; trades under an hour
lost, trades held 1 hour to 7 days won; 12:00 to 18:00 was the worst window;
entries within 30 minutes of a loss lost; three longs opened within two
minutes were one big bet. Every rule below answers one of those.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).
Run the tools from the user's project folder: everything is read from and
written to `trader/crypto/`.

Not financial advice. Most people who trade leveraged crypto futures lose
money. These tools make each loss small and visible; they do not make a trade
win. Nothing here places an order: the user types the ticket into Bitunix
and presses the button, after saying yes.

## The flow (one trade)

```
scan -> plan -> replay -> size -> guard -> ticket -> (user places it) -> alerts
review: weekly, and whenever the user asks why they lose
```

```bash
S="${CLAUDE_SKILL_DIR}"
python3 "$S/scan.py"                                   # top 30 Bitunix perps by volume + gold/silver
python3 "$S/scan.py" --asset metals                    # gold and silver only
python3 "$S/plan.py" BTCUSDT --side long --write       # swing stop, 2R target -> plan.json
python3 "$S/replay.py" --write                         # 10,000 replays + every past start
python3 "$S/size.py" --write                           # qty, leverage, margin, liquidation -> ticket.json
python3 "$S/guard.py"                                  # PASS / BLOCK with reasons -> guard.json
python3 "$S/ticket.py" show                            # what to type into Bitunix, only after a PASS
python3 "$S/ticket.py" placed                          # the user placed it: log + open.json
python3 "$S/alerts.py" add --from-ticket               # stop, target, liquidation warning
python3 "$S/journal.py"                                # review closed positions, costliest habits first
python3 "$S/news.py" BTC ETH --hours 12                # headlines + macro / hack / delisting tags
python3 "$S/news.py" XAU --hours 24                    # gold: + dollar, yields, Fed (FXStreet)
python3 "$S/bitunix.py" ticker BTCUSDT                 # live price, 24h change and volume
# browser_scan.js: the same scan + size in a Chrome tab, for scheduled notifications
```

## Entry filters: never against the trend

Every setup (scan, watcher, browser scan, backtest) must pass config
`entry_filters`, the user's TradingView indicators rebuilt:

- `trend_tf` "4h": long only when 4h EMA20 > EMA50 and close > EMA50, short only
  in the mirror case. Never against the trend.
- `macd`: the MACD histogram (12/26/9) turns with the trade on the last candle.
- `rsi`: no long at RSI >= 70, no short at RSI <= 30.
- `fvg`: the last candle retests an unfilled fair value gap of the trade's direction.
- `w200`: long above, short below the 200-week average (skipped if a coin has under 200 weeks).

Backtest (Dec 2026, 3000 x 1h, 14 markets): no filter 36% hits, -0.12R a signal;
all five 52%, +0.30R, PF 1.65. Re-check with `backtest.py --compare` (or the
Backtest workflow, "compare" ticked) before changing them.

### Daily open + EMA50 rejection (15m, off by default)

`scan.reject_setup`: on 15m candles the price wicks through the daily open
(00:00 UTC) with the 15m EMA50 nearby and closes back on the other side.
Config `dailyopen` (`on`, `trend_tf`, `macd`, `rsi`, `near_atr`); the watcher
checks it with `--every-15m`. Backtest (Dec 2026, 12000 x 15m, 14 markets):
best variant trend 4h + MACD + RSI, 43% hits, +0.00R, so it stays off.
Re-test: Backtest workflow with "reject" ticked, bars 12000.

## Gold and silver (XAU, XAG)

Bitunix lists `XAUUSDT` and `XAGUSDT` (they follow the real metals market)
and the gold tokens `PAXGUSDT` and `XAUTUSDT` (gold's price, but 24/7).
They get the `metals` profile in the config, laid over the shared rules:

| | crypto | metals |
| --- | --- | --- |
| typical hourly range | BTC about 1.5% | gold about 0.4% |
| min / max stop distance | 0.4% / 8% | 0.15% / 3% |
| max leverage (the liquidation rule still applies) | 10x | 20x |
| min 24h volume | 20M USDT | 1M USDT |
| blocked hours (Zurich) | none (user's choice) | 14:15-15:15, US data at 14:30 |
| market hours | 24/7 | Sun 18:00 to Fri 17:00 New York, daily break 17:00-18:00 |

What changes for XAU/XAG:
- No entries while the real market is closed. Bitunix still prints weekend
  candles, but they are flat and thin; Monday's open can gap past any stop.
- No new entries in the last 3 hours before the Friday close, and a warning
  when the plan's horizon runs into the weekend: close before it.
- The planner and the Time Machine use only open-market candles, so the
  weekend does not make gold look calmer than it is.
- Gold moves with the US dollar, real yields and the Fed. `news.py XAU`
  reads FXStreet as well and keeps dollar and macro headlines.
- Same-direction stacking counts per asset class: a gold long and a BTC long
  are two different bets, two gold longs (XAU and PAXG) are one.
- Crypto has no time block by the user's choice. Gold keeps only the US
  data window; 14:00-18:00 is gold's most liquid time.

## Notifications without the computer: GitHub Actions + ntfy

`watch.py` does the whole hourly check in Python (new setups only, plan,
size, time and market rules) and pushes allowed entries to the phone through
ntfy.sh. `.github/workflows/watch.yml` runs it every hour on GitHub's servers,
so the user's computer can be off. Setup: a long random ntfy topic as the
repository secret `NTFY_TOPIC`, the free ntfy app on the phone subscribed to
that topic, optional repository variables `ACCOUNT_USDT` and `WATCH_SYMBOLS`.
GitHub may start scheduled runs a few minutes late, and pauses schedules in a
repository with no activity for 60 days (one click re-enables them).

```bash
python3 "$S/watch.py"                       # what it would send right now
python3 "$S/watch.py" --notify ntfy --topic <topic> --track
python3 "$S/track.py" status                # signals open / settled, next review
python3 "$S/backtest.py" --bars 2000        # the same rules on ~83 days of 1h candles
```

Testing phase: `RISK_PCT` 0.5 (half the normal risk). With `--track` every
pushed signal is written to `journal/signals.json` and settled on later
candles (target, stop, or closed after 24 candles; fees included, in R).
Every 15 settled signals `journal/review-<n>.md` is written and a summary
is pushed: results by setup and coin and suggestions. Reviews never change
the rules. When the user asks to apply a suggestion, check it first with
`backtest.py` on a different period than the one it came from (`--split`),
then change the config, and say what changed.

## Notifications: a scheduled check through Chrome (alternative)

When the user wants to be told about new entries, set up a scheduled task
(hourly fits 1h candles) that needs the user's computer, because the
sandbox shell may not reach Bitunix. Each run:

1. Opens a new Claude in Chrome tab at
   `https://fapi.bitunix.com/api/v1/futures/market/tickers?symbols=BTCUSDT`.
2. Loads `browser_scan.js` (this folder, or the raw file from the user's
   GitHub repo pinned to a commit) with the javascript tool; it defines
   `window.traderScan`.
3. Runs `JSON.stringify(await window.traderScan({symbols: [...], account: <USDT>}))`.
   It returns only setups that are new on the last closed candle, each with
   entry, stop, 2R target, qty, leverage, liquidation estimate, max loss, and
   `allowed_now` (the time rules: blocked hours, gold market hours, volume,
   stop distance).
4. Notifies only for `allowed_now` hits, one short line each. No hits: no
   notification. It never opens the Bitunix trading page and never orders.

A notification is a candidate, not a trade. The user then asks Claude to run
the full flow (plan, replay, size, guard with their positions, ticket).

## Files in trader/crypto/

| file | written by | what |
| --- | --- | --- |
| `config.json` | the user (copy `config.example.json`) | account size and every limit |
| `plan.json` | plan.py | side, entry, stop, target, R, horizon |
| `replay.json` | replay.py | odds from the simulation and from history |
| `ticket.json` | size.py | qty, leverage, margin, liquidation, max loss |
| `guard.json` | guard.py | verdict + fingerprint of the exact ticket |
| `positions.json` | Claude in Chrome or the user | closed Bitunix positions, for journal and guard |
| `open.json` | ticket.py | positions open now |
| `log.json` | ticket.py | tickets the user placed, by day |
| `alerts.json` | alerts.py | price alerts |

## Step 0: set the rules once

If `trader/crypto/config.json` is missing, copy `config.example.json` there
and ask the user ONE question: the USDT in their futures account. Then show
the rules in plain words and let them change any:

- 1% of the account at risk per trade (`risk_per_trade_pct`), 3% a day, 6% a week
- at most 3 trades a day, stop for the day after 2 losses in a row
- 60 minutes of pause after any loss (`cooldown_after_loss_min`)
- 1 open position at a time, never 2 in the same direction
- leverage at most 10x, isolated margin, liquidation at least 2x the stop distance away
- reward:risk at least 2, stop at least 0.4% away (tighter is noise)
- no time block for crypto (the user's choice; `blocked_hours` can add windows, e.g. 12:00-18:00, their worst in the review)

Never loosen a limit on your own. If the user wants to, say what that limit
cost them before (from the journal) and change it only after they confirm.

## Step 1: scan (optional)

`scan.py` lists setups with the plan command for each. A scan hit is a
candidate, not a signal. Show at most five, and say which ones are
counter-trend ("stretched").

## Step 2: plan

The user names the coin and the direction, or picks a scan hit. Default stop:
under the last 10 candles' low (long) or over their high (short), plus 0.2 ATR.
Other stops: `--stop atr`, `--stop 2%`, `--stop 1.04`. Default target 2R.
Read the warnings out loud. Use `--interval 1h` for trades meant to last hours
to days (this user's profitable range); 15m is the default.

## Step 3: replay

Report target-first, stop-first and still-open, the expected R, and the
verdict, in one short paragraph. A "Nachteil" verdict means: say so plainly
and suggest skipping the trade or rethinking the stop.

## Step 4: size and guard

`size.py` then `guard.py`, always both, always in that order. Show the ticket:
qty, leverage, margin, liquidation, loss at the stop in USDT, gain at the
target. On BLOCK, show every reason and stop there. Do not suggest ways
around a block (a smaller stop, another coin, waiting 5 minutes); the block
is the point.

## Step 5: the ticket and the user's yes

Only after PASS: `ticket.py show` prints the steps for the Bitunix app
(isolated, leverage, limit or market, qty, TP/SL on mark price, the button).
Ask: "Platzierst du diesen Trade so? (ja/nein)". Claude never opens the order
form, never clicks the buy or sell button, never types the quantity into
Bitunix: the user does it. When they confirm they placed it, run
`ticket.py placed` and `alerts.py add --from-ticket`.

## Review: the journal

`journal.py` reads `trader/crypto/positions.json`. To build it, with the
user's permission and Claude in Chrome on bitunix.com while logged in:
the position-history tab calls
`/futures-toc/api/private/v1/position/history/scroll?limit=100&lastMainId=0`;
page with `lastMainId` = the last row's `mainId` until a page is empty, and
save every row (the `data` list) to the file. Read only: no other private
endpoint, nothing that changes the account. A file the user exports or
pastes works too (plain rows: symbol, side, leverage, opened, closed, pnl).

Report: total P/L, win rate, profit factor, average win vs loss, the
liquidations and their share of all losses, the current streak, then the
costliest habits in order with what each cost and the config rule that
fixes it. Then the one change that would have saved the most.

## Rules

- Every number comes from Bitunix data, the user's files or the arithmetic in the tools.
- The liquidation price is an estimate (maintenance margin from the config). Bitunix's own number
  in the order form wins; the ticket tells the user to check it.
- A stop is a plan, not a guarantee: a fast market or a wick can fill it worse.
- Funding and fees: the size includes taker fees on entry and stop; funding is not modelled.
- Answer in the user's language. This user writes German.

## What it never does

It never places, edits or cancels an order, never moves a stop further away,
never raises leverage to make a trade fit, never loosens a limit without the
user's yes, never reads any private Bitunix endpoint except the position
history, and never asks for or stores an API key or password.

## Safety

- Education and tooling, not financial advice. A PASS is a rules check, not a recommendation.
- No trade happens unless the user types it into Bitunix themselves after an explicit yes in the chat.
- After a losing streak or a big loss, suggest a pause and the journal, not the next trade.
- If the user talks about chasing losses, borrowing to trade or trading money they need, stop the
  flow, say so kindly and point to the pause; their wellbeing beats the next setup.
