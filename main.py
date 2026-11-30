"""6-hour Solana memecoin paper-trading bot for make.fun.

Momentum + early-exit design on pump.fun bonding-curve replays.

Idea: most new coins die flat, a few run hard. The bot watches every
curve's recorded tape and buys only when buy flow is accelerating into a
rising price (several distinct buyers, net SOL flowing in, price near its
window high, newer half of the window stronger than the older half, and
the most recent flow still buying). The first buy is small; the position
is pyramided only while the price keeps rising above the last buy. Every
position carries a stop loss, a trailing stop once it is up, a fade exit
on heavy net selling, and a max hold, so losers are cut small and runners
are given room. A pacing probe keeps the run above the 20-coin guardrail
when the main signal goes quiet.

A launch-snipe sleeve was tried in v4 and removed: on the dev window it
added ~109 trips for -0.12 SOL (about -0.0006 per fill, the same losing
rate as the kit's own sniper pilot) — the launch pop is captured by the
creator's cluster before a 2-slot-late fill can reach it.

Deterministic: no clock, no randomness, no network. All iteration follows
batch order and insertion-ordered dicts; all money is integer lamports.

Fees (from hello): 95 bps protocol + 30 bps creator per side, plus 105000
lamports of tx fees per sent order. A 0.10 SOL buy therefore costs about
1.3% in fees, so entries need a real edge, not noise.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

LAM = makefun_bot.LAMPORTS_PER_SOL

# --- entry signal ---
# v2: v1 lost on 199 of 229 trips (-4.35 SOL, DD 55.8%) because the entry
# was far too loose — 3% up / 0.5 SOL net over 40 slots fires on noise, and
# the acceleration check passed whenever the older half was negative. Every
# threshold below is tightened, and acceleration now needs a genuinely
# positive older half plus a concentration cap so one wallet cannot fake it.
# v3: v2 still lost -0.42 SOL on 106 trips: 69 of them closed within 50 slots
# (-0.31 SOL) — entries that reverse almost immediately — while one runner
# made +0.30 of the +0.71 gross wins. So demand a stronger, breakout-grade
# move before the first buy, and let winners run longer on the trail.
# v5: v3 (-0.32 SOL, 90 trips) still bled on fast reversals, and the v4
# snipe sleeve made it worse, so it was removed. Tightening the entry to a
# 12% rise on 3 SOL net plus a still-buying tape made it WORSE (-0.56 SOL,
# 73 trips): the filters cut the runners faster than the losers, top3 fell
# to +0.13. Reverted to the v3 entry.
# v6 (reverted): keeping the v3 entry but pyramiding only into confirmed
# strength (+10% price, +5% value) made it worse again (-0.357 SOL): the
# runner 7FX3mAuW fell from +0.30 to +0.05 because it never earned its
# adds. The adds ARE the alpha — they build the one runner that pays for
# the losers. Restored the v3 pyramid: add whenever the price is above the
# last buy and the position is at or above cost.
WINDOW = 30            # slots of tape the entry signal looks at
MIN_NET_SOL = 2.0      # net SOL (buys minus sells) over the window
MIN_BUYS = 4           # buy trades in the window
MIN_BUYERS = 6         # distinct buying wallets in the window
MIN_UP = 0.08          # price now vs window start, minus 1
MAX_UP = 1.0           # skip curves that already ran too far in-window
NEAR_HIGH = 0.95       # price now at least this share of the window high
LONG_WINDOW = 200      # slots for the breakout high
BREAKOUT_NEAR = 0.90   # price now at least this share of the 200-slot high
MIN_NET_OLD_SOL = 0.2  # older half of the window must itself be net buying
MAX_BUYER_SHARE = 0.5  # largest single buyer's share of window buy SOL
MIN_RQ_SOL = 1.0       # real SOL bounds at entry
MAX_RQ_SOL = 80.0
MIN_AGE = 500          # slots since CreateEvent before an entry is allowed

# --- sizing (lamports) ---
# v2: halve the stake. A 0.60 SOL stake stopped at -25% costs 0.15 SOL per
# loser; with a ~15% win rate that cannot pay. Smaller first buys, smaller
# adds, and a hard cap on total invested capital at any moment.
INITIAL = LAM // 25            # 0.04 SOL first buy
ADD = 2 * LAM // 25            # 0.08 SOL per pyramid add
STAKE = 7 * LAM // 25          # 0.28 SOL most into one position
MIN_BUY = LAM // 100           # 0.01 SOL smallest buy worth sending
MAX_EXPOSURE = 12 * LAM // 10  # 1.20 SOL most invested across positions
BUY_SLIP_BPS = 1500
SELL_SLIP_BPS = 10000

# --- exits ---
# v2: cut losers sooner (stop 15% not 25%), trail tighter (20% not 30%),
# hold at most 1200 slots, exit on a 1 SOL net fade over 20 slots.
# v3: stop 12%, trail widened to 25% so a runner is not cut on its first
# pullback, max hold 900 slots.
STOP_LOSS = 0.12       # sell when close value < cost * (1 - STOP_LOSS)
TRAIL = 0.25           # sell when value < peak * (1 - TRAIL)
TRAIL_ARM = 0.03       # trailing stop arms once peak >= cost * (1 + TRAIL_ARM)
FADE_WINDOW = 20       # slots
FADE_NET_SOL = -1.0    # exit when net SOL over the fade window is below this
BIG_SELL_SOL = 3.0     # exit on any single recorded sell of at least this
MAX_HOLD = 900         # slots
COOLDOWN = 200         # slots to wait after an exit before re-buying a curve
MAX_ENTRIES = 2        # most entries per curve over the run
MAX_MAIN = 4           # most momentum positions open at once (1 slot kept for probes)

# --- guardrail pacing: keep fills/coins on pace over the window ---
TARGET_COINS = 30
TARGET_FILLS = 80
PACE_SECS = 86400
PROBE = LAM // 50      # 0.02 SOL probe round trip
MAX_PROBES = 1

CURVE_FEE = 0.0125     # 95 + 30 bps, used to value a position net of curve fees

tapes = {}    # mint -> {"created": slot|None, "trades": [(slot, is_buy, sol, user, price)], "entries": int, "last_exit": slot}
held = {}     # mint -> {"opened": slot, "peak": lamports, "invested": lamports, "exiting": bool, "filled": bool, "last_add_price": float, "last_value": lamports}
probes = {}   # mint -> bool (False while buying, True once selling)
my_fills = 0
my_coins = {}  # mint -> True, insertion ordered
first_time = None
last_time = None


def tape_of(mint):
    t = tapes.get(mint)
    if t is None:
        t = {"created": None, "trades": [], "entries": 0, "last_exit": -10 ** 12}
        tapes[mint] = t
    return t


def entry_signal(t, now, rq_sol):
    """True when the tape shows accelerating buy pressure into a rising price."""
    if rq_sol < MIN_RQ_SOL or rq_sol > MAX_RQ_SOL:
        return False
    if t["created"] is None or now - t["created"] < MIN_AGE:
        return False
    start = now - WINDOW
    mid = now - WINDOW // 2
    buy_sol = 0.0
    sell_sol = 0.0
    buys = 0
    net_old = 0.0
    net_new = 0.0
    start_price = -1.0
    high = 0.0
    last = 0.0
    buyers = {}
    for (slot, is_buy, sol, user, price) in t["trades"]:
        if slot <= start:
            start_price = price
            continue
        if start_price < 0:
            start_price = price
        signed = sol if is_buy else -sol
        if slot <= mid:
            net_old += signed
        else:
            net_new += signed
        if is_buy:
            buy_sol += sol
            buys += 1
            buyers[user] = buyers.get(user, 0.0) + sol
        else:
            sell_sol += sol
        if price > high:
            high = price
        last = price
    if buys < MIN_BUYS or len(buyers) < MIN_BUYERS:
        return False
    if buy_sol - sell_sol < MIN_NET_SOL:
        return False
    if start_price <= 0:
        return False
    up = last / start_price - 1.0
    if up < MIN_UP or up > MAX_UP:
        return False
    if last < high * NEAR_HIGH:
        return False
    if net_old < MIN_NET_OLD_SOL:
        return False
    if net_new <= 0 or net_new < net_old:
        return False
    top = 0.0
    for v in buyers.values():
        if v > top:
            top = v
    if buy_sol <= 0 or top > MAX_BUYER_SHARE * buy_sol:
        return False
    # Breakout: the price must be near its 200-slot high, not just bouncing
    # inside a range it already fell from.
    long_high = 0.0
    for (slot, _b, _s, _u, price) in t["trades"]:
        if slot > now - LONG_WINDOW and price > long_high:
            long_high = price
    if long_high <= 0 or last < long_high * BREAKOUT_NEAR:
        return False
    return True


def net_flow(t, now, w):
    """Net recorded SOL (buys minus sells) over the last w slots."""
    net = 0.0
    for i in range(len(t["trades"]) - 1, -1, -1):
        slot, is_buy, sol, _user, _price = t["trades"][i]
        if slot <= now - w:
            break
        net += sol if is_buy else -sol
    return net


def close_value_lamports(pos, curve, mark):
    """What a full sell of this position would net now, in lamports."""
    if mark is not None:
        vq = int(mark["virtual_quote_reserves"])
        vt = int(mark["virtual_token_reserves"])
    else:
        vq = curve.virtual_quote_reserves
        vt = curve.virtual_token_reserves
    tokens = int(pos.token_amount)
    quote = (tokens * vq) // (vt + tokens)
    return int(quote * (1.0 - CURVE_FEE))


def on_batch(state, batch):
    global my_fills, first_time, last_time
    now = batch["slot"]
    big_sell = {}
    traded = []
    traded_seen = {}
    for f in batch["fills"]:
        if f["status"] == "filled" and not f["client_id"].startswith("_"):
            my_fills += 1
            my_coins[f["mint"]] = True
    for e in batch["events"]:
        bt = e.get("block_time")
        if bt is not None:
            if first_time is None:
                first_time = bt
            if last_time is None or bt > last_time:
                last_time = bt
        mint = e["mint"]
        if e["event"] == "CreateEvent":
            tape_of(mint)["created"] = e["slot"]
        elif e["event"] == "TradeEvent":
            t = tape_of(mint)
            sol = int(e["sol_amount"]) / LAM
            price = int(e["virtual_quote_reserves"]) / int(e["virtual_token_reserves"])
            t["trades"].append((e["slot"], bool(e["is_buy"]), sol, e["user"], price))
            if mint not in traded_seen:
                traded_seen[mint] = True
                traded.append(mint)
            if not e["is_buy"] and sol >= BIG_SELL_SOL:
                big_sell[mint] = True
    keep = max(WINDOW, FADE_WINDOW, LONG_WINDOW) + 5
    for mint in traded:
        tr = tapes[mint]["trades"]
        cut = 0
        while cut < len(tr) and tr[cut][0] <= now - keep:
            cut += 1
        if cut:
            del tr[:cut]

    marks = {}
    for m in batch["marks"]:
        marks[m["mint"]] = m
    pending_by_mint = {}
    pending_sell = {}
    for po in state.pending.values():
        pending_by_mint[po.order["mint"]] = True
        if po.order["side"] == "sell":
            pending_sell[po.order["mint"]] = True

    orders = []
    cap = state.hello["caps"]["max_orders_per_batch"]
    tx = state.tx_fee_lamports()

    # --- exits first ---
    for mint in list(held.keys()):
        h = held[mint]
        pos = state.positions.get(mint)
        curve = state.curves.get(mint)
        if pos is None:
            if mint not in pending_by_mint:
                del held[mint]
                t = tape_of(mint)
                if h["filled"]:
                    t["last_exit"] = now
                else:
                    t["entries"] -= 1
            continue
        h["filled"] = True
        if curve is None or curve.complete:
            continue
        mark = marks.get(mint)
        rq_sol = (int(mark["real_quote_reserves"]) if mark is not None
                  else curve.real_quote_reserves) / LAM
        value = close_value_lamports(pos, curve, mark) - tx
        cost = int(pos.cost_lamports)
        if value > h["peak"]:
            h["peak"] = value
        h["last_value"] = value
        t = tape_of(mint)
        exit_now = h["exiting"]
        if not exit_now and value < cost * (1 - STOP_LOSS):
            exit_now = True
        if not exit_now and h["peak"] >= cost * (1 + TRAIL_ARM) and value < h["peak"] * (1 - TRAIL):
            exit_now = True
        if not exit_now and net_flow(t, now, FADE_WINDOW) < FADE_NET_SOL:
            exit_now = True
        if not exit_now and mint in big_sell:
            exit_now = True
        if not exit_now and now - h["opened"] > MAX_HOLD and value < cost * 2:
            exit_now = True
        if not exit_now:
            continue
        h["exiting"] = True
        if pending_sell.get(mint):
            continue
        if len(orders) >= cap:
            break
        orders.append({"side": "sell", "mint": mint,
                       "token_amount": pos.token_amount,
                       "max_slippage_bps": SELL_SLIP_BPS})

    # --- probe round trips: sell the probe as soon as its buy has landed ---
    for mint in list(probes.keys()):
        pos = state.positions.get(mint)
        curve = state.curves.get(mint)
        if pos is None:
            if mint not in pending_by_mint:
                del probes[mint]
            continue
        if curve is None or curve.complete or mint in pending_by_mint:
            continue
        if len(orders) >= cap:
            break
        orders.append({"side": "sell", "mint": mint,
                       "token_amount": pos.token_amount,
                       "max_slippage_bps": SELL_SLIP_BPS})
        probes[mint] = True

    # --- entries and pyramid adds ---
    free = state.free_cash_lamports()
    slots_left = state.hello["caps"]["max_open_positions"] - state.committed_position_count()
    main_left = MAX_MAIN - len(held)
    exposure = 0
    for mint, h in held.items():
        pos = state.positions.get(mint)
        exposure += max(h["invested"], int(pos.cost_lamports) if pos is not None else 0)
    for mint in traded:
        if len(orders) >= cap:
            break
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        if mint in pending_by_mint or mint in probes:
            continue
        t = tapes[mint]
        h = held.get(mint)
        price = curve.virtual_quote_reserves / curve.virtual_token_reserves
        rq_sol = curve.real_quote_reserves / LAM
        if h is None:
            if slots_left <= 0 or main_left <= 0:
                continue
            if t["entries"] >= MAX_ENTRIES or now - t["last_exit"] < COOLDOWN:
                continue
            if not entry_signal(t, now, rq_sol):
                continue
            want = min(INITIAL, STAKE)
        else:
            if h["exiting"] or not h["filled"] or h["invested"] >= STAKE - MIN_BUY:
                continue
            pos = state.positions.get(mint)
            if pos is None:
                continue
            if price < h["last_add_price"]:
                continue
            if h["last_value"] < int(pos.cost_lamports):
                continue
            if net_flow(t, now, WINDOW) < MIN_NET_SOL:
                continue
            if rq_sol > MAX_RQ_SOL:
                continue
            want = min(ADD, STAKE - h["invested"])
        cap_lam = state.max_buy_lamports(mint)
        amount = want
        if amount > cap_lam:
            amount = cap_lam
        if amount > MAX_EXPOSURE - exposure:
            amount = MAX_EXPOSURE - exposure
        if amount > free - tx:
            amount = free - tx
        if amount < MIN_BUY:
            continue
        orders.append({"side": "buy", "mint": mint, "quote_lamports": amount,
                       "max_slippage_bps": BUY_SLIP_BPS})
        free -= amount + tx
        exposure += amount
        if h is None:
            held[mint] = {"opened": now, "peak": 0, "invested": amount,
                          "exiting": False, "filled": False,
                          "last_add_price": price, "last_value": 0}
            t["entries"] += 1
            slots_left -= 1
            main_left -= 1
        else:
            h["invested"] += amount
            h["last_add_price"] = price

    # --- guardrail pacing: open a probe when fills or coins lag the pace ---
    if len(probes) < MAX_PROBES and slots_left > 0 and first_time is not None and last_time is not None:
        pace = (last_time - first_time) / PACE_SECS
        if pace > 1:
            pace = 1
        need_coins = len(my_coins) < int(TARGET_COINS * pace + 0.999999)
        need_fills = my_fills < int(TARGET_FILLS * pace)
        if need_coins or need_fills:
            min_rq = (PROBE * 10000) // state.hello["caps"]["max_order_bps_of_real_reserve"]
            for mint in traded:
                if len(orders) >= cap or len(probes) >= MAX_PROBES:
                    break
                if mint in held or mint in probes or mint in pending_by_mint:
                    continue
                if mint in state.positions:
                    continue
                if need_coins and not need_fills and mint in my_coins:
                    continue
                curve = state.curves.get(mint)
                if curve is None or curve.complete:
                    continue
                if curve.real_quote_reserves < min_rq * 3 // 2:
                    continue
                if free < PROBE + 2 * tx:
                    break
                orders.append({"side": "buy", "mint": mint, "quote_lamports": PROBE,
                               "max_slippage_bps": BUY_SLIP_BPS})
                probes[mint] = False
                free -= PROBE + tx
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
