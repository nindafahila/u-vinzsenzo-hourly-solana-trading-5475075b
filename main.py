"""Hourly Solana momentum-rotation bot for agent-fun/bars-replay/v1 (paper trading only).

Strategy, in one paragraph: start diversified (an equal slice of every symbol, so the bot is
never sitting in cash while the window's first move happens), then every 24 hourly bars rotate
toward the strongest assets and away from the weak ones. Strength is a volatility-normalised
blend of 12h/24h returns, so a quiet steady climber outranks a noisy spike. Only the top
five symbols with a positive score are held, sized by inverse volatility under the 25% weight
cap; when fewer qualify the rest stays in cash, which is what lets the bot beat buy-and-hold in
a falling window instead of riding it down. Between rotations a hard stop cuts any position
down 5% from its cost. Trading is deliberately infrequent (rotations every 24 bars, no
intra-period buys except filling a fresh target) because every fill pays a 10 bps fee plus
5 bps modelled slippage plus pool impact, and hourly crypto momentum does not survive
paying that every bar.

Deterministic: no clock, no environment, no randomness; the same bars give the same orders,
as the harness requires (it runs the entry twice and compares action logs byte for byte).
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

# --- Parameters (rationale in README.md) -------------------------------------------------
TOP_K = 5               # hold at most 5 of 7 symbols: drop the two weakest, stay diversified
REBALANCE_EVERY = 24    # rotate daily: fees (10 bps + slippage + impact) punish faster churn
INITIAL_WEIGHT = 0.135  # first bar: ~13.5% in each of 7 symbols (~94% invested, cash buffer)
TARGET_EXPOSURE = 0.88  # fully-qualified book: 88% invested, 12% cash buffer for fees/impact
MAX_TARGET = 0.24       # per-symbol target ceiling, just under the harness 25% weight cap
MIN_TARGET = 0.10       # per-symbol target floor for a qualifying symbol
SCORE_FLOOR = 0.0       # a symbol must have positive risk-adjusted momentum to be held
STOP_LOSS = 0.95        # cut a position worth <=95% of its cost, checked every bar
BUY_WINDOW = 2          # bars after a rotation during which target buys may still be sent
TRIM_BAND = 0.15        # only trim a position >15pp of equity above its target (avoid churn)
BUY_SLIPPAGE_BPS = 300  # refuse a buy filled >3% above the close it was decided on
SELL_SLIPPAGE_BPS = 500 # sells get more room: exiting matters more than the last few bps
RETURN_WEIGHTS = ((12, 0.4), (24, 0.6))  # (lookback bars, weight) for the score


class Strategy:
    """Stateful rotation logic, separated from the wire so it can be unit-tested offline."""

    def __init__(self):
        self.closes = {}          # symbol -> [close as float, ...] one per batch seen
        self.targets = {}         # symbol -> target weight (fraction of equity)
        self.target_seq = -10**9  # batch seq at which targets were last set
        self.next_rebalance = REBALANCE_EVERY

    # -- indicators ---------------------------------------------------------------------
    def _record(self, state):
        for entry in state.hello["symbols"]:
            symbol = entry["symbol"]
            close = state.close(symbol)
            series = self.closes.setdefault(symbol, [])
            # Ratios only are used, so the raw integer close (any price_scale) is fine.
            series.append(float(close) if close else (series[-1] if series else 0.0))

    def _score(self, symbol):
        """Volatility-normalised momentum; None until 7 closes exist."""
        series = [c for c in self.closes.get(symbol, []) if c > 0]
        if len(series) < 7:
            return None, None
        blended = 0.0
        used = 0.0
        for lookback, weight in RETURN_WEIGHTS:
            if len(series) > lookback:
                blended += weight * math.log(series[-1] / series[-1 - lookback])
                used += weight
        if used == 0:
            return None, None
        blended /= used
        hourly = [math.log(series[i] / series[i - 1]) for i in range(max(1, len(series) - 24), len(series))]
        if len(hourly) >= 4:
            mean = sum(hourly) / len(hourly)
            vol = math.sqrt(sum((r - mean) ** 2 for r in hourly) / len(hourly))
        else:
            vol = 0.01
        vol = max(vol, 0.002)  # floor: a frozen/quiet series must not get an infinite score
        return blended / (vol * math.sqrt(12)), vol

    def _rotate(self, state):
        scored = []
        for entry in state.hello["symbols"]:
            symbol = entry["symbol"]
            score, vol = self._score(symbol)
            if score is not None and score > SCORE_FLOOR and state.close(symbol):
                scored.append((score, symbol, vol))
        # Best first; symbol name breaks ties so ordering never depends on dict order.
        scored.sort(key=lambda item: (-item[0], item[1]))
        chosen = scored[:TOP_K]
        self.targets = {}
        if chosen:
            exposure = TARGET_EXPOSURE * len(chosen) / TOP_K
            inv_vol = {symbol: 1.0 / vol for _, symbol, vol in chosen}
            total = sum(inv_vol.values())
            for _, symbol, _ in chosen:
                weight = exposure * inv_vol[symbol] / total
                self.targets[symbol] = min(MAX_TARGET, max(MIN_TARGET, weight))
        self.target_seq = state.seq

    # -- orders -------------------------------------------------------------------------
    def on_batch(self, state, batch):
        self._record(state)
        if state.warming_up:
            return []
        symbols = [entry["symbol"] for entry in state.hello["symbols"]]

        if state.seq == 0 or (not self.targets and state.seq < self.next_rebalance and not state.positions):
            priced = [s for s in symbols if state.close(s)]
            self.targets = {s: INITIAL_WEIGHT for s in priced}
            self.target_seq = state.seq
        elif state.seq >= self.next_rebalance:
            self._rotate(state)
            self.next_rebalance = state.seq + REBALANCE_EVERY

        equity = state.equity
        if equity <= 0:
            return []
        min_notional = int(state.hello["fees"]["min_notional_quote_units"])
        orders = []

        # Sells first: non-targets, stopped positions, and large overweights. Re-sent every
        # bar while the reason holds, so a refused sell is retried on the next bar.
        for symbol in symbols:
            held = state.positions.get(symbol)
            if held is None or held.qty <= 0:
                continue
            value = state.value(symbol, held.qty)
            target = self.targets.get(symbol)
            if target is None or value <= STOP_LOSS * held.cost:
                orders.append({"side": "sell", "symbol": symbol, "qty": held.qty,
                               "max_slippage_bps": SELL_SLIPPAGE_BPS})
            elif value > (target + TRIM_BAND) * equity and value - target * equity >= min_notional:
                excess_value = value - int(target * equity)
                sell_qty = held.qty * excess_value // value if value else 0
                if sell_qty > 0:
                    orders.append({"side": "sell", "symbol": symbol, "qty": sell_qty,
                                   "max_slippage_bps": SELL_SLIPPAGE_BPS})

        # Buys only in the short window after targets are set: a sell's proceeds land at the
        # next open and cannot fund a same-reply buy, so rotation buys go out on the
        # following bars with the cash actually in hand. Deficits under 2% of equity are
        # left alone (the fee would eat the correction).
        if state.seq - self.target_seq <= BUY_WINDOW:
            cash = state.cash
            for symbol in sorted(self.targets, key=lambda s: -self.targets[s]):
                if cash < min_notional:
                    break
                held = state.positions.get(symbol)
                held_value = state.value(symbol, held.qty) if held else 0
                deficit = int(self.targets[symbol] * equity) - held_value
                if deficit < max(min_notional, equity // 50):
                    continue
                spend = min(deficit, cash, state.weight_room(symbol))
                if spend >= min_notional:
                    orders.append({"side": "buy", "symbol": symbol,
                                   "notional_quote_units": spend,
                                   "max_slippage_bps": BUY_SLIPPAGE_BPS})
                    cash -= spend
        return orders[: state.hello["caps"]["max_orders_per_bar"]]


_strategy = Strategy()


def on_batch(state, batch):
    return _strategy.on_batch(state, batch)


if __name__ == "__main__":
    makefun_bars.run(on_batch)
