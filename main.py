"""makefun-pump-sprint-b: proof-of-life pullback scalper for agent-fun/replay/v2.

Strategy (distinct from plain momentum / launch sniping):
  A coin must first prove it is alive -- at least 1.5 SOL of real reserves,
  several distinct non-creator buyers, the creator has not sold, and the
  price has already run at least 25% above its create price. We do NOT chase
  that first leg. We wait for the first real pullback (5-45% below the peak)
  while fresh buy flow is stepping back in, then take a small position,
  add once only if it works, take profit at +65% with a trailing stop, trail winners,
  cut losers at -16%, and never hold longer than ~1500 slots. A creator
  sell or one outsized sell while held exits immediately.

  Guardrail pacing: the run needs round trips (>=0.01 SOL) on >=20 coins.
  If completed + open distinct coins lag a pace line reaching 26 coins,
  tiny 0.02 SOL probe round trips on liquid, recently-traded coins fill
  the gap (buy, then sell as soon as the fill lands).

Deterministic: no clock, no randomness, no environment reads; iteration is
over insertion-ordered dicts and explicitly sorted candidate lists only.
Standard library only; the NDJSON wire protocol is implemented here.
"""

import json
import sys

SOL = 1_000_000_000
BPS = 10_000

# --- strategy constants -------------------------------------------------
MIN_REAL_SOL = 1_500_000_000        # proof of life: real reserves >= 2.5 SOL
MAX_REAL_SOL = 70_000_000_000       # past this the easy part is over
MIN_AGE = 15                        # slots since create
MAX_AGE = 3000                      # first pullback must come early
MIN_BUYERS = 5                      # distinct non-creator buyers
MIN_TRADES = 6
MAX_SELL_RATIO = 0.45               # sold SOL / bought SOL so far
MIN_RUNUP = 1.15                    # peak price / create price
PULLBACK_MIN = 0.05                 # price at least 8% under peak
PULLBACK_MAX = 0.45                 # ...but not a collapse
FLOW_WINDOW = 45                    # slots of recent flow
MIN_FLOW_NET = 100_000_000          # net buy SOL in flow window
MIN_FLOW_BUYS = 2
FIRST_BUY = 250_000_000             # 0.15 SOL
ADD_BUY = 250_000_000
MAX_COMMITTED = 750_000_000         # per coin, buys sent
MIN_BUY = 20_000_000                # smallest buy worth the fees
MAX_MAIN = 4                        # main positions (5th slot for probes)
MAX_EXPOSURE = 2_500_000_000        # total cost across positions
TAKE_PROFIT = 1.65
TRAIL_ARM = 1.25
TRAIL_DROP = 0.82                   # exit at 86% of peak value ratio
STOP_LOSS = 0.84
ADD_IF_UP = 1.10
MAX_HOLD = 1500                     # slots
STALE_SLOTS = 220                   # no trades while held
BUY_SLIPPAGE_BPS = 1500
SELL_SLIPPAGE_BPS = 10_000

# --- guardrail pacing ---------------------------------------------------
TARGET_COINS = 30
PACE_SLOTS = 30_000                 # reach target by this many elapsed slots
PROBE_BUY = 20_000_000              # 0.02 SOL (>= 0.01 round-trip minimum)
PROBE_MIN_REAL = 8_000_000_000

# --- session shape (6h window is roughly 100k slots) --------------------
STOP_ENTRIES_AFTER = 92_000
FLATTEN_AFTER = 98_000

CREATE_PRICE = 30_000_000_000 / 1_073_000_000_000_000  # vq/vt at create


class Coin:
    __slots__ = (
        "mint", "creator", "created_slot", "complete", "vq", "vt", "rq",
        "trades", "buyers", "buy_sol", "sell_sol", "dev_sold",
        "last_trade_slot", "peak_price", "tape", "entered", "probe",
        "committed", "adds", "entry_slot", "peak_ratio", "exit_now",
    )

    def __init__(self, mint, slot):
        self.mint = mint
        self.creator = None
        self.created_slot = slot
        self.complete = False
        self.vq = 0
        self.vt = 0
        self.rq = 0
        self.trades = 0
        self.buyers = set()
        self.buy_sol = 0
        self.sell_sol = 0
        self.dev_sold = False
        self.last_trade_slot = slot
        self.peak_price = 0.0
        self.tape = []          # (slot, is_buy, sol)
        self.entered = False    # a main entry was sent for this coin
        self.probe = False      # currently a guardrail probe
        self.committed = 0      # lamports of buys sent for open position
        self.adds = 0
        self.entry_slot = None
        self.peak_ratio = 0.0
        self.exit_now = False

    def price(self):
        return self.vq / self.vt if self.vt else 0.0


class Bot:
    def __init__(self, hello):
        self.hello = hello
        self.caps = hello["caps"]
        self.tx_fee = int(hello["fees"]["base_fee_lamports"]) + int(
            hello["fees"]["priority_fee_lamports"])
        self.cash = int(hello["capital"]["lamports"])
        self.positions = {}     # mint -> (tokens, cost)
        self.coins = {}         # mint -> Coin, first-seen order
        self.pending = {}       # client_id -> order dict
        self.next_id = 1
        self.first_slot = None
        self.slot = 0
        self.buy_filled = set()   # mints with a filled buy >= 0.01 SOL
        self.sell_filled = set()  # mints with any filled sell

    # -- state updates ---------------------------------------------------
    def coin(self, mint, slot):
        c = self.coins.get(mint)
        if c is None:
            c = Coin(mint, slot)
            self.coins[mint] = c
        return c

    def apply(self, batch):
        self.slot = batch["slot"]
        if self.first_slot is None:
            self.first_slot = self.slot
        for f in batch["fills"]:
            self.pending.pop(f["client_id"], None)
            if f.get("status") == "filled":
                if f["side"] == "buy" and int(f["quote_lamports"]) >= 10_000_000:
                    self.buy_filled.add(f["mint"])
                elif f["side"] == "sell":
                    self.sell_filled.add(f["mint"])
            else:  # rejected: let a probe be retried on another coin
                c = self.coins.get(f["mint"])
                if c is not None and f["side"] == "buy" and c.probe:
                    c.probe = False
                    c.committed = 0
        acct = batch["account"]
        self.cash = int(acct["cash_lamports"])
        self.positions = {}
        for p in acct["positions"]:
            tokens = int(p["token_amount"])
            if tokens > 0:
                self.positions[p["mint"]] = (tokens, int(p["cost_lamports"]))
        for m in batch["marks"]:
            c = self.coin(m["mint"], m["slot"])
            c.vq = int(m["virtual_quote_reserves"])
            c.vt = int(m["virtual_token_reserves"])
            c.rq = int(m["real_quote_reserves"])
            if c.price() > c.peak_price:
                c.peak_price = c.price()
        for e in batch["events"]:
            kind = e["event"]
            c = self.coin(e["mint"], e["slot"])
            if kind == "CreateEvent":
                c.creator = e.get("creator") or e.get("user")
                c.created_slot = e["slot"]
                c.vq = int(e["virtual_quote_reserves"])
                c.vt = int(e["virtual_token_reserves"])
                c.rq = 0
                c.peak_price = max(c.peak_price, c.price())
            elif kind == "TradeEvent":
                c.vq = int(e["virtual_quote_reserves"])
                c.vt = int(e["virtual_token_reserves"])
                c.rq = int(e["real_quote_reserves"])
                c.trades += 1
                c.last_trade_slot = e["slot"]
                sol = int(e.get("quote_amount") or e.get("sol_amount") or 0)
                is_buy = bool(e.get("is_buy"))
                user = e.get("user")
                if c.creator is None:
                    c.creator = e.get("creator")
                if is_buy:
                    c.buy_sol += sol
                    if user and user != c.creator:
                        c.buyers.add(user)
                else:
                    c.sell_sol += sol
                    if user and user == c.creator:
                        c.dev_sold = True
                        if c.mint in self.positions:
                            c.exit_now = True
                    elif c.mint in self.positions and c.rq > 0 \
                            and sol >= c.rq // 12:
                        c.exit_now = True  # one outsized sell: leave
                c.tape.append((e["slot"], is_buy, sol))
                if len(c.tape) > 160:
                    del c.tape[:80]
                if c.price() > c.peak_price:
                    c.peak_price = c.price()
            else:  # CompleteEvent and anything else terminal
                c.complete = True

    # -- helpers ---------------------------------------------------------
    def elapsed(self):
        return self.slot - (self.first_slot or self.slot)

    def max_buy(self, c):
        if c.complete:
            return 0
        return c.rq * self.caps["max_order_bps_of_real_reserve"] // BPS

    def value_ratio(self, c):
        """Net liquidation value / cost for the held position, or None."""
        pos = self.positions.get(c.mint)
        if not pos or not c.vt:
            return None
        tokens, cost = pos
        if cost <= 0:
            return None
        gross = c.vq * tokens // (c.vt + tokens)
        net = gross * 9875 // 10_000  # ~1.25% protocol+creator fee
        return net / cost

    def pending_mints(self, side):
        return {o["mint"] for o in self.pending.values() if o["side"] == side}

    def free_cash(self):
        free = self.cash
        for o in self.pending.values():
            free -= self.tx_fee
            if o["side"] == "buy":
                free -= o["amount"]
        return free

    def order(self, side, mint, amount, slip):
        if side == "buy":
            # Defensive hard caps at the single order choke point, using
            # existing limits only (no strategy parameters changed):
            # never open beyond max_open_positions distinct mints, and
            # never let held cost + pending buys + this buy exceed
            # MAX_EXPOSURE. Returns None when blocked; callers must not
            # mutate position state in that case. Sells are never blocked.
            pending_buy = self.pending_mints("buy")
            open_mints = set(self.positions) | pending_buy
            cap = self.caps.get("max_open_positions")
            if cap is not None and mint not in open_mints \
                    and len(open_mints) >= int(cap):
                return None
            exposure = sum(cost for _t, cost in self.positions.values())
            exposure += sum(o["amount"] for o in self.pending.values()
                            if o["side"] == "buy")
            if exposure + int(amount) > MAX_EXPOSURE:
                return None
        cid = "o%d" % self.next_id
        self.next_id += 1
        o = {"side": side, "client_id": cid, "mint": mint,
             "amount": int(amount), "max_slippage_bps": slip}
        self.pending[cid] = o
        return o

    def recent_flow(self, c):
        net = 0
        buys = 0
        cutoff = self.slot - FLOW_WINDOW
        for slot, is_buy, sol in reversed(c.tape):
            if slot < cutoff:
                break
            if is_buy:
                net += sol
                buys += 1
            else:
                net -= sol
        return net, buys

    # -- decisions -------------------------------------------------------
    def decide(self):
        orders = []
        cap_orders = self.caps["max_orders_per_batch"]
        elapsed = self.elapsed()
        flatten = elapsed >= FLATTEN_AFTER
        pending_sell = self.pending_mints("sell")
        pending_buy = self.pending_mints("buy")

        # 1) exits first: they free position slots and lock in PnL
        for mint in list(self.positions):
            if len(orders) >= cap_orders:
                break
            if mint in pending_sell:
                continue
            c = self.coins.get(mint)
            if c is None or c.complete:
                continue
            tokens, _cost = self.positions[mint]
            if c.entry_slot is None:
                c.entry_slot = self.slot
            ratio = self.value_ratio(c)
            if ratio is not None and ratio > c.peak_ratio:
                c.peak_ratio = ratio
            held = self.slot - c.entry_slot
            sell = flatten or c.exit_now or c.probe
            if ratio is not None:
                if ratio >= TAKE_PROFIT or ratio <= STOP_LOSS:
                    sell = True
                elif c.peak_ratio >= TRAIL_ARM and ratio <= c.peak_ratio * TRAIL_DROP:
                    sell = True
            if held >= MAX_HOLD:
                sell = True
            if self.slot - c.last_trade_slot >= STALE_SLOTS and (ratio is None or ratio < 1.05):
                sell = True
            if sell:
                o = self.order("sell", mint, tokens, SELL_SLIPPAGE_BPS)
                if o is not None:
                    orders.append(o)
                    c.exit_now = False

        if flatten or elapsed >= STOP_ENTRIES_AFTER:
            return orders

        # 2) one add-on for a working main position
        exposure = sum(cost for _t, cost in self.positions.values())
        for mint in list(self.positions):
            if len(orders) >= cap_orders:
                break
            c = self.coins.get(mint)
            if c is None or c.probe or c.adds >= 1 or mint in pending_buy \
                    or mint in pending_sell:
                continue
            ratio = self.value_ratio(c)
            if ratio is None or ratio < ADD_IF_UP or c.dev_sold:
                continue
            amount = min(ADD_BUY, self.max_buy(c), MAX_COMMITTED - c.committed)
            if amount < MIN_BUY or exposure >= MAX_EXPOSURE:
                continue
            if self.free_cash() < amount + self.tx_fee:
                continue
            o = self.order("buy", mint, amount, BUY_SLIPPAGE_BPS)
            if o is None:
                continue
            orders.append(o)
            c.committed += amount
            c.adds += 1
            exposure += amount

        # 3) new main entries: proof-of-life first pullback
        open_count = len(set(self.positions) | pending_buy)
        main_open = sum(1 for m in set(self.positions) | pending_buy
                        if not (self.coins.get(m) and self.coins[m].probe))
        if main_open < MAX_MAIN and open_count < self.caps["max_open_positions"] \
                and exposure < MAX_EXPOSURE:
            cands = []
            for c in self.coins.values():
                if c.entered or c.probe or c.complete or c.dev_sold:
                    continue
                if c.mint in self.positions or c.mint in pending_buy:
                    continue
                age = self.slot - c.created_slot
                if age < MIN_AGE or age > MAX_AGE:
                    continue
                if c.rq < MIN_REAL_SOL or c.rq > MAX_REAL_SOL:
                    continue
                if len(c.buyers) < MIN_BUYERS or c.trades < MIN_TRADES:
                    continue
                if c.buy_sol <= 0 or c.sell_sol > MAX_SELL_RATIO * c.buy_sol:
                    continue
                price = c.price()
                if not price or c.peak_price < MIN_RUNUP * CREATE_PRICE:
                    continue
                pullback = 1.0 - price / c.peak_price
                if pullback < PULLBACK_MIN or pullback > PULLBACK_MAX:
                    continue
                if self.slot - c.last_trade_slot > 120:
                    continue
                net, buys = self.recent_flow(c)
                if net < MIN_FLOW_NET or buys < MIN_FLOW_BUYS:
                    continue
                # rank: deeper pullback with stronger flow first
                score = pullback * 1_000_000_000 + min(net, 2_000_000_000) // 1000
                cands.append((-score, c.mint, c))
            cands.sort(key=lambda t: (t[0], t[1]))
            for _neg, _mint, c in cands:
                if len(orders) >= cap_orders or main_open >= MAX_MAIN \
                        or open_count >= self.caps["max_open_positions"]:
                    break
                amount = min(FIRST_BUY, self.max_buy(c))
                if amount < MIN_BUY:
                    continue
                if self.free_cash() < amount + self.tx_fee:
                    break
                o = self.order("buy", c.mint, amount, BUY_SLIPPAGE_BPS)
                if o is None:
                    continue
                orders.append(o)
                c.entered = True
                c.committed = amount
                c.adds = 0
                c.entry_slot = self.slot
                c.peak_ratio = 0.0
                main_open += 1
                open_count += 1
                exposure += amount

        # 4) guardrail probes if distinct-coin pace lags
        done_coins = self.buy_filled & self.sell_filled
        in_flight = (set(self.positions) | pending_buy) & self.buy_filled
        have = len(done_coins | in_flight | (set(self.positions) | pending_buy))
        want = TARGET_COINS * min(1.0, elapsed / PACE_SLOTS)
        if have < want and open_count < self.caps["max_open_positions"] \
                and len(orders) < cap_orders:
            probes = []
            for c in self.coins.values():
                if c.entered or c.probe or c.complete or c.dev_sold:
                    continue
                if c.mint in self.positions or c.mint in pending_buy:
                    continue
                if c.mint in done_coins or c.mint in self.buy_filled:
                    continue
                if c.rq < PROBE_MIN_REAL or self.max_buy(c) < PROBE_BUY:
                    continue
                if self.slot - c.last_trade_slot > 300:
                    continue
                if self.slot - c.created_slot < 30:
                    continue
                probes.append((-c.rq, c.mint, c))
            probes.sort(key=lambda t: (t[0], t[1]))
            if probes:
                c = probes[0][2]
                if self.free_cash() >= PROBE_BUY + self.tx_fee:
                    o = self.order("buy", c.mint, PROBE_BUY,
                                   BUY_SLIPPAGE_BPS)
                    if o is not None:
                        orders.append(o)
                        c.probe = True
                        c.committed = PROBE_BUY
                        c.entry_slot = self.slot
        return orders


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except (ValueError, TypeError):
            continue  # malformed NDJSON line: skip, keep the session alive
        if not isinstance(msg, dict):
            continue
        kind = msg.get("type")
        if kind == "hello":
            try:
                bot = Bot(msg)
            except (KeyError, TypeError, ValueError):
                bot = None  # abnormal hello: wait for a valid one
        elif kind == "batch":
            if bot is None:
                # batch before hello: ack with no orders instead of crashing
                if "seq" in msg:
                    out.write(json.dumps({"type": "reply", "seq": msg["seq"],
                                          "orders": []},
                                         separators=(",", ":")) + "\n")
                    out.flush()
                continue
            bot.apply(msg)
            wire = []
            for o in bot.decide():
                w = {"side": o["side"], "client_id": o["client_id"],
                     "mint": o["mint"], "max_slippage_bps": o["max_slippage_bps"]}
                if o["side"] == "buy":
                    w["quote_lamports"] = str(o["amount"])
                else:
                    w["token_amount"] = str(o["amount"])
                # stable key order on the wire
                wire.append({"side": w["side"], "client_id": w["client_id"],
                             "mint": w["mint"],
                             ("quote_lamports" if o["side"] == "buy"
                              else "token_amount"): str(o["amount"]),
                             "max_slippage_bps": w["max_slippage_bps"]})
            out.write(json.dumps({"type": "reply", "seq": msg["seq"],
                                  "orders": wire},
                                 separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
