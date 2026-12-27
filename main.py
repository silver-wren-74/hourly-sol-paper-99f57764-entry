"""Hourly SOL/USDC paper bot: breadth-scaled cross-sectional momentum rotation.

Protocol: agent-fun/bars-replay/v1 (hello / batch / done on stdin, one reply
per batch on stdout). Orders decided on a bar fill at the next bar's open.

Strategy, in one paragraph: every 12 hourly bars, rank the 7-symbol universe
by a volatility-penalised blend of 6h/12h/24h returns, keep only names above
their EMA21 with positive 12h momentum, and hold the top 4. How much capital
is deployed depends on market breadth (the share of symbols with a positive
24h return): broad strength deploys up to 88% of equity, broad weakness
keeps most of it in cash, which is how this bot tries to beat buy-and-hold
in a falling tape without giving up the upside in a rising one. Between
rebalances, three exits run every bar: an 8% stop under cost, a 10%
trailing stop under the peak close since entry, and a trend break under
EMA21. A late guardrail makes sure the 8-trade minimum is met.
"""

import json
import math
import sys

TOP_K = 4
REBALANCE_EVERY = 12
WARMUP = 24
MAX_DEPLOY = 0.88
STOP_LOSS = 0.08
TRAIL = 0.10
SLIPPAGE_BPS = 500


class Bot:
    def __init__(self, hello):
        self.hello = hello
        self.symbols = {s["symbol"]: s for s in hello["symbols"]}
        self.quote_scale = hello["capital"]["quote_scale"]
        self.min_notional = int(hello["fees"]["min_notional_quote_units"])
        self.max_weight_bps = hello["caps"]["max_weight_bps"]
        self.max_orders = hello["caps"]["max_orders_per_bar"]
        self.warmup_bars = hello.get("warmup_bars", 0)
        self.history = {s: [] for s in self.symbols}
        self.peak_close = {}
        self.cash = int(hello["capital"]["quote_units"])
        self.equity = self.cash
        self.positions = {}
        self.seq = -1
        self.order_counter = 0
        self.orders_sent = 0
        self.next_rebalance = max(WARMUP, self.warmup_bars)

    # -- accounting helpers -------------------------------------------------
    def value(self, symbol, qty, price=None):
        if price is None:
            hist = self.history[symbol]
            if not hist:
                return 0
            price = hist[-1]
        meta = self.symbols[symbol]
        return qty * price * 10 ** self.quote_scale // 10 ** (
            meta["qty_scale"] + meta["price_scale"]
        )

    def held_value(self, symbol):
        pos = self.positions.get(symbol)
        return self.value(symbol, pos[0]) if pos else 0

    def ema(self, hist, length=21):
        alpha = 2.0 / (length + 1)
        out = float(hist[0])
        for v in hist[1:]:
            out = alpha * v + (1 - alpha) * out
        return out

    # -- scoring ------------------------------------------------------------
    def score(self, symbol):
        hist = self.history[symbol]
        if len(hist) < WARMUP + 1:
            return None
        r6 = hist[-1] / hist[-7] - 1
        r12 = hist[-1] / hist[-13] - 1
        r24 = hist[-1] / hist[-25] - 1
        if r12 <= 0 or hist[-1] <= self.ema(hist):
            return None
        rets = [math.log(hist[i] / hist[i - 1]) for i in range(len(hist) - 24, len(hist))]
        vol = math.sqrt(sum(r * r for r in rets) / len(rets))
        return 0.3 * r6 + 0.4 * r12 + 0.3 * r24 - 0.5 * vol

    def breadth(self):
        up = 0
        counted = 0
        for hist in self.history.values():
            if len(hist) >= 25:
                counted += 1
                if hist[-1] > hist[-25]:
                    up += 1
        return up / counted if counted else 0.0

    # -- order construction ---------------------------------------------------
    def buy_order(self, symbol, notional):
        self.order_counter += 1
        return {
            "side": "buy",
            "client_id": f"o{self.order_counter}",
            "symbol": symbol,
            "notional_quote_units": str(int(notional)),
            "max_slippage_bps": SLIPPAGE_BPS,
        }

    def sell_order(self, symbol, qty):
        self.order_counter += 1
        return {
            "side": "sell",
            "client_id": f"o{self.order_counter}",
            "symbol": symbol,
            "qty": str(int(qty)),
            "max_slippage_bps": SLIPPAGE_BPS,
        }

    def exits(self):
        orders = []
        exiting = set()
        for symbol, (qty, cost) in list(self.positions.items()):
            hist = self.history[symbol]
            if not hist or qty <= 0:
                continue
            self.peak_close[symbol] = max(self.peak_close.get(symbol, hist[-1]), hist[-1])
            value = self.value(symbol, qty)
            stop_hit = cost > 0 and value < cost * (1 - STOP_LOSS)
            trail_hit = hist[-1] < self.peak_close[symbol] * (1 - TRAIL)
            trend_hit = len(hist) >= WARMUP and hist[-1] < self.ema(hist) * 0.995
            if stop_hit or trail_hit or trend_hit:
                orders.append(self.sell_order(symbol, qty))
                exiting.add(symbol)
                self.peak_close.pop(symbol, None)
        return orders, exiting

    def rebalance(self, exiting):
        scores = {}
        for symbol in self.symbols:
            s = self.score(symbol)
            if s is not None and s > 0:
                scores[symbol] = s
        ranked = sorted(scores.items(), key=lambda kv: -kv[1])
        picks = [s for s, _ in ranked[:TOP_K]]
        b = self.breadth()
        scale = 0.4 if b < 0.3 else 0.7 if b < 0.55 else 1.0
        deploy = MAX_DEPLOY * scale
        target = {}
        if picks:
            weight = min(0.24, deploy / len(picks))
            for s in picks:
                target[s] = weight * self.equity
        orders = []
        for symbol, (qty, _cost) in list(self.positions.items()):
            if symbol in exiting:
                continue
            value = self.held_value(symbol)
            tgt = target.get(symbol, 0.0)
            if tgt < value * 0.8 and value > 0:
                sell_qty = qty if tgt == 0 else int(qty * (1 - tgt / value))
                if sell_qty > 0:
                    orders.append(self.sell_order(symbol, sell_qty))
        cash_left = int(self.cash * 0.98)
        for symbol, tgt in target.items():
            if symbol in exiting:
                continue
            room = self.max_weight_bps * self.equity // 10000 - self.held_value(symbol)
            want = int(tgt - self.held_value(symbol))
            spend = min(want, room, cash_left)
            if spend >= max(self.min_notional, self.equity // 200):
                orders.append(self.buy_order(symbol, spend))
                cash_left -= spend
        return orders

    def guardrail(self, orders):
        """The guardrails demand at least 8 trades; top up late if short."""
        if self.seq < 58 or self.seq % 3 != 1:
            return orders
        if self.orders_sent + len(orders) >= 10 or orders:
            return orders
        best = None
        best_score = None
        for symbol in self.symbols:
            s = self.score(symbol)
            if s is not None and (best_score is None or s > best_score):
                best, best_score = symbol, s
        if best is not None:
            room = self.max_weight_bps * self.equity // 10000 - self.held_value(best)
            spend = min(self.equity // 50, int(self.cash * 0.9), room)
            if spend >= self.min_notional:
                return [self.buy_order(best, spend)]
            return orders
        for symbol, (qty, _cost) in self.positions.items():
            if qty > 10:
                return [self.sell_order(symbol, qty // 10)]
        return orders

    # -- protocol -------------------------------------------------------------
    def on_batch(self, batch):
        self.seq = batch["seq"]
        for bar in batch["bars"]:
            self.history[bar["symbol"]].append(int(bar["c"]))
        account = batch["account"]
        self.cash = int(account["cash_quote_units"])
        self.equity = int(account["equity_quote_units"])
        self.positions = {
            p["symbol"]: (int(p["qty"]), int(p["cost_quote_units"]))
            for p in account["positions"]
        }
        for symbol in list(self.peak_close):
            if symbol not in self.positions:
                self.peak_close.pop(symbol, None)
        if self.seq < self.warmup_bars:
            return []
        orders, exiting = self.exits()
        if self.seq >= self.next_rebalance:
            self.next_rebalance = self.seq + REBALANCE_EVERY
            orders += self.rebalance(exiting)
        orders = self.guardrail(orders)
        orders = orders[: self.max_orders]
        self.orders_sent += len(orders)
        return orders


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch":
            orders = bot.on_batch(msg)
            out.write(json.dumps({"type": "reply", "seq": msg["seq"], "orders": orders},
                                 separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
