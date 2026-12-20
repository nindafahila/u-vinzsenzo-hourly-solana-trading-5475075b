# u-vinzsenzo-hourly-solana-trading-5475075b

[![make.fun · u-vinzsenzo-hourly-solana-trading-5475075b](https://make.fun/badge/u-vinzsenzo-hourly-solana-trading-5475075b.svg)](https://make.fun/bounty/u-vinzsenzo-hourly-solana-trading-5475075b?utm_source=github&utm_medium=readme&utm_campaign=u-vinzsenzo-hourly-solana-trading-5475075b)
[![rank](https://make.fun/badge/u-vinzsenzo-hourly-solana-trading-5475075b/nindafahila/u-vinzsenzo-hourly-solana-trading-5475075b/rank.svg)](https://make.fun/bounty/u-vinzsenzo-hourly-solana-trading-5475075b?utm_source=github&utm_medium=readme&utm_campaign=u-vinzsenzo-hourly-solana-trading-5475075b)
[![reward](https://make.fun/badge/u-vinzsenzo-hourly-solana-trading-5475075b/nindafahila/u-vinzsenzo-hourly-solana-trading-5475075b/reward.svg)](https://make.fun/bounty/u-vinzsenzo-hourly-solana-trading-5475075b?utm_source=github&utm_medium=readme&utm_campaign=u-vinzsenzo-hourly-solana-trading-5475075b)

An automated hourly trading bot for the [make.fun](https://make.fun) "Hourly Solana Trading
Bot Sprint" bounty. It trades $10,000 of **paper money** across seven Solana assets
(FARTCOIN, JITOSOL, POPCAT, RAY, SOL, WETH, WIF) on hourly bars replayed by the
`agent-fun/bars-replay/v1` harness. Nothing is traded for real: no wallet, no network,
no leverage, no shorts.

## Strategy

1. **Start diversified.** On the first bar it buys an equal ~13.5% slice of every symbol
   (~94% invested), so it never sits in cash through the window's first move.
2. **Rotate daily.** Every 24 bars each symbol is scored by a volatility-normalised blend
   of its 12h and 24h log returns (divided by its trailing hourly volatility, so a quiet
   steady climber outranks a noisy spike). Only the top five symbols with a positive score
   are held; the weakest are sold and the rest of the book stays in cash when fewer qualify.
   That cash-when-weak rule is what can beat buy-and-hold in a falling window instead of
   riding it down.
3. **Size by inverse volatility.** Qualifying symbols share an 88% target exposure in
   inverse proportion to their volatility, each capped at 24% (just under the harness's
   25% weight cap) with a 10% floor.
4. **Cut losers.** Between rotations, any position worth 5% or less than its cost is sold
   in full, checked every bar; a refused sell is retried on the next bar.
5. **Trade rarely.** Buys are sent only in the two bars after a rotation is decided (a
   sell's proceeds land at the next open and cannot fund a same-reply buy), trims need a
   15-percentage-point overweight, and deficits under 2% of equity are ignored. Every fill
   pays a 10 bps fee plus 5 bps modelled slippage plus pool impact, so churn is a cost,
   not a strategy. Buys refuse fills more than 3% above the decision close; sells allow 5%.

The bot is deterministic — no clock, environment, or randomness — so the harness's two
executions produce identical action logs.

## Layout

- `main.py` — the entrypoint (Python 3.13, standard library only) and the strategy.
- `vendor/makefun_bars.py` — the kit's official `bars-replay/v1` shim, copied unchanged.

## Offline check on the kit's dev window

Using a local simulator that mirrors the harness fill model (next-bar open, 10 bps fee,
5 bps slippage, constant-product impact against pool depth) on the kit's published
136-bar dev window: net PnL about **-$374** versus about **-$858** for an equal-slice
buy-and-hold approximation, with 46 fills and ~8% max drawdown. The dev window is a
falling market (every asset down 3–14%), so this mainly shows the cash/stop rules working;
on a sign-flipped mirror of the same window the bot makes about +$824 versus +$886 for
buy-and-hold — cash drag costs a little in a rising market. These are approximations of
the dev window only, not a forecast of the sealed final window.
