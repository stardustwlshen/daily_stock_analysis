"""Forward-only paper accounts. All money is integer fen and no broker is connected."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, time
from decimal import Decimal, ROUND_HALF_UP

from src.core.watchlist_advice import BUY, timely
from src.core.watchlist_data import TZ, daily, optional

INITIAL = 10_000_000
LIMIT = 1_000_000
DAYS = 60
FIRST_SESSION = "2026-12-21"
START, END = time(10, 35), time(10, 45)
SIGNALS = "watchlist-intraday-v1"


def cents(price):
    return int((Decimal(str(price)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def money(price):
    return f"{price / 100:,.2f}"


def levels(series, day, stop):
    dates = sorted(d for d in series if d <= day)[-20:]
    if len(dates) < 20 or dates[-1] != day:
        return {}
    floor = min(cents(series[d][3]) for d in dates[-5:])
    target = max(cents(series[d][2]) for d in dates)
    close = cents(series[day][1])
    # Freeze the same rounded MA20 shown in the original call. Allow 0.20% round trip.
    cap = min(close, (2 * target + 3 * stop) * 1000 // 5010)
    if not 0 < stop < floor <= cap < target or not quantity(cap, LIMIT):
        return {}
    return dict(floor=floor, cap=cap, target=target, stop=stop, ref=close)


def fee(gross):
    return (gross + 500) // 1000


def quantity(price, cash):
    budget = min(LIMIT, cash)
    size = budget // (price * 100) * 100
    while size and size * price + fee(size * price) > budget:
        size -= 100
    return size


def freeze(day, calls, bars):
    plans = {}
    for c in calls:
        if c.get("term") != 20 or c.get("version") != "v1":
            continue
        code, check = c["code"], c.get("check") or {}
        row = dict(name=c["name"], action=c["action"], reason=c.get("why", ""))
        if c.get("overlap_of"):
            row["action"] = "跟踪"
        elif c["action"] == BUY and check.get("level"):
            row.update(levels(bars.get(code, {}), day, cents(check["level"])))
            if not row.get("cap"):
                row.update(action="等待", reason="有效买区或盈亏比不足")
        plans[code] = row
    return plans


def confirmed(record, signal, day, bars):
    """A bootstrap can reconstruct pre-upgrade levels, never pre-upgrade trades."""
    if record.get("published") is not True:
        return {}
    calls = [c for c in record.get("calls", []) if timely(c, signal, day) and c.get("term") == 20
             and (c["action"] != BUY or c.get("overlap_of") or c.get("check", {}).get("verified"))]
    frozen = record.get("orders")
    if frozen is None:
        frozen = freeze(signal, calls, bars)
    return {c["code"]: frozen[c["code"]] for c in calls if c["code"] in frozen}


def account():
    return dict(cash=INITIAL, holdings={}, nav=INITIAL, peak=INITIAL, drawdown=0, fees=0, trades=0,
                closed=0, wins=0, adjusted=0)


def initial():
    return dict(n=0, A=account(), B=account(), coverage=0, missing=0, proposals=0, plans=0, complete=0)


def previous(history, before):
    return deepcopy(next((r["duel"] for d, r in sorted(history.items(), reverse=True)
                          if d < before and r.get("duel")), initial()))


def frame(day, calendar, history, state, bars=None):
    prev = calendar.previous_session(day).date().isoformat()
    record = history.get(prev, {})
    series = dict(bars or {})
    held = set(state["A"]["holdings"]) | set(state["B"]["holdings"])
    needed = held | set(record.get("watch", {})) | {p["code"] for p in record.get("picks", [])}
    needed.update(c["code"] for c in record.get("calls", []) if c.get("term") == 20)
    needed.update(record.get("orders", {}))
    missing = sorted(needed - set(series))
    with ThreadPoolExecutor(max_workers=6) as pool:
        series.update(zip(missing, pool.map(lambda k: optional(daily, k, day, default={}), missing)))
    return prev, confirmed(record, prev, day, series), {k: series.get(k, {}) for k in needed}


def in_range(order, price):
    return bool(order.get("cap") and order["floor"] <= price <= order["cap"])


def liquid(price, reference):
    # Reject extreme gaps rather than assuming fills at locked limits.
    return reference > 0 and abs(price - reference) * 1000 < 95 * reference


def trade(book, log, code, day, price, reason, order=None, adjusted=False):
    if order:
        size = quantity(price, book["cash"])
        if not size or code in book["holdings"]:
            return False
        gross = size * price
        cost = gross + fee(gross)
        book["cash"] -= cost
        book["holdings"][code] = dict(order, size=size, cost=cost, entry=day, age=0, last=price)
    else:
        holding = book["holdings"].pop(code)
        size = holding["size"]
        gross = size * price
        book["cash"] += gross - fee(gross)
        book["closed"] += 1
        book["wins"] += int(gross - fee(gross) > holding["cost"])
    book["trades"] += 1
    book["fees"] += fee(gross)
    book["adjusted"] += int(adjusted)
    log.append(dict(day=day, code=code, reason=reason, price=price, size=size, fee=fee(gross)))
    return True


def opening(book, log, day, orders, opens):
    """Opening orders use only prices known at the open. No same-day recycling of a name."""
    held = set(book["holdings"])
    for code in sorted(held):
        pos = book["holdings"][code]
        price = opens.get(code)
        if not price or not liquid(price, pos["last"]):
            continue
        if pos.get("exit") or price > pos["target"]:
            trade(book, log, code, day, price, pos.get("exit") or "跳空止盈")
    for code, order in orders.items():
        price = opens.get(code)
        if (code not in held and price and in_range(order, price) and liquid(price, order["ref"])):
            trade(book, log, code, day, price, "开盘买", order)


def valid_signal(signal, day):
    if not signal or signal.get("day") != day or not signal.get("receipt"):
        return False
    try:
        stamp = datetime.fromisoformat(signal["confirmed_at"])
        local = stamp.astimezone(TZ)
        return (stamp.tzinfo is not None and local.date().isoformat() == day and START <= local.time() < END
                and signal.get("version") == 1)
    except (KeyError, TypeError, ValueError):
        return False


def settle(book, log, day, orders, rows, changes, split):
    """Opening trades, morning limits, 13:00 orders, then the close, in that order."""
    held = set(book["holdings"])
    opening(book, log, day, orders, {k: v[0] for k, v in rows.items()})
    for code in sorted(held & set(book["holdings"]) & set(rows)):
        pos = book["holdings"][code]
        if pos.get("exit"):
            continue
        target = pos["target"]
        if changes.get(code) == "exit" and code in split:
            high, price = split[code]
            if high > target:
                trade(book, log, code, day, target, "上午止盈")
            elif liquid(price, pos["last"]):
                trade(book, log, code, day, price, "盘中卖", adjusted=True)
    for code, action in changes.items():
        if action != "enter" or code not in orders or code in held or code not in split:
            continue
        price = split[code][1]
        order = orders[code]
        if in_range(order, price) and liquid(price, order["ref"]) and not in_range(order, rows[code][0]):
            trade(book, log, code, day, price, "盘中买", order, adjusted=True)
    for code, pos in list(book["holdings"].items()):
        pos["age"] += 1
        if code not in rows:
            if pos["age"] >= 20:
                pos.setdefault("exit", "到期顺延卖")
            continue
        op, close, high, low = rows[code]
        sellable = pos["entry"] < day and high > low and not pos.get("exit")
        if sellable and high > pos["target"]:
            trade(book, log, code, day, pos["target"], "止盈")
        elif sellable and pos["age"] >= 20 and liquid(close, pos["last"]):
            trade(book, log, code, day, close, "到期卖")
        else:
            pos["last"] = close
            if close < pos["stop"]:
                pos.setdefault("exit", "破位卖")
            elif pos["age"] >= 20:
                pos.setdefault("exit", "到期顺延卖")
    book["nav"] = book["cash"] + sum(p["size"] * p["last"] for p in book["holdings"].values())
    book["peak"] = max(book["peak"], book["nav"])
    book["drawdown"] = max(book["drawdown"], 1 - book["nav"] / book["peak"])


def advance(state, day, orders, series, signal, split_fetch):
    if state["n"] >= DAYS or day <= state.get("day", ""):
        return state
    state = deepcopy(state)
    state.setdefault("start", day)
    state.update(day=day, n=state["n"] + 1, log={"A": [], "B": []})
    rows = {k: tuple(map(cents, s[day][:4])) for k, s in series.items() if day in s}
    codes = set(state["A"]["holdings"]) | set(state["B"]["holdings"])
    codes.update(k for k, v in orders.items() if v.get("cap"))
    gaps = codes - set(rows)
    changes, split = {}, {}
    if valid_signal(signal, day):
        state["coverage"] += 1
        if signal.get("complete"):
            state["complete"] += 1
        changes = signal["changes"]
        state["proposals"] += len(changes)
        for k, action in changes.items():
            if k in rows and signal["opens"].get(k) == rows[k][0]:
                values = optional(split_fetch, k, day, rows[k])
                if values:
                    split[k] = values
            if k not in split:
                gaps.add(k)
    for key in ("A", "B"):
        settle(state[key], state["log"][key], day, orders, rows, changes if key == "B" else {}, split)
    state["gaps"] = sorted(gaps)
    state["missing"] += int(bool(gaps))
    state["plans"] += int(bool(orders))
    state["today"] = changes
    state["orders_today"] = sum(1 for v in orders.values() if v.get("cap"))
    state["received"] = valid_signal(signal, day)
    return state


def scoreboard(state):
    if not state["n"]:
        return "A 晚报、B 盘中各 100,000 元，今日开始模拟。"
    a, b = state["A"], state["B"]
    delta = (b["nav"] - a["nav"]) * 100 / INITIAL
    title = "期末" if state["n"] == DAYS else "收盘"
    lines = [f"{state['day'][5:]} {title}模拟 {state['n']}/60 · B 比 A {delta:+.2f} 个百分点"]
    for label, book in (("A 晚报", a), ("B 盘中", b)):
        gain = book["nav"] / INITIAL - 1
        lines.append(f"{label} {money(book['nav'])} 元（{gain:+.2%}）· 最大回撤 {book['drawdown']:.2%}"
                     f" · 平仓盈利 {book['wins']}/{book['closed']} · 费用 {money(book['fees'])}")
    lines.append(f"盘中回执 {state['coverage']} 天，数据齐 {state['complete']} 天 · "
                 f"调整成交 {b['adjusted']}/{state['proposals']} 笔 · 缺行情 {state['missing']} 天")
    if state["n"] == DAYS:
        verdict = "没有执行调整，无法检验增益" if not b["adjusted"] else (
            "盘中组净值领先" if delta > 0 else "晚报组净值领先" if delta < 0 else "两组持平")
        lines.append(f"本期{verdict}。未平仓按市值计，未计分红送转，单期结果不能证明长期有效。")
    return "\n".join(lines)


def evening(state, orders):
    lines = [scoreboard(state)]
    if state.get("catchup"):
        lines.append(f"补记 {len(state['catchup'])} 个交易日，缺报日不开新计划。")
    if state["n"] and not state.get("received"):
        lines.append("今日无有效盘中回执，两组沿用原计划。")
    if state.get("received") and state.get("today") and not any(
            t["reason"] in ("盘中买", "盘中卖") for t in state["log"]["B"]):
        lines.append("B 盘中调整未成交，区间、退出顺序或数据未满足要求。")
    if state.get("gaps"):
        lines.append("行情未核 " + "、".join(state["gaps"]) + "，缺价不成交，缺收盘价沿用前值。")
    for key, log in state.get("log", {}).items():
        if log:
            lines.append(key + "　" + "、".join(f"{t['code']} {t['reason']}{t['size']}股@{money(t['price'])}" for t in log))
        for code, pos in state[key]["holdings"].items():
            if pos.get("exit"):
                lines.append(f"{key} {code} {pos['exit']}，下个可交易开盘复核。")
    if state["n"] < DAYS:
        for code, order in orders.items():
            if order.get("cap"):
                lines.append(f"{order['name']} {code} · 次日开盘 {money(order['floor'])}–{money(order['cap'])}"
                             f" · 止盈 {money(order['target'])} · 收盘破 {money(order['stop'])} 次日退出")
    return "\n".join(lines)


def sessions(calendar, state, day):
    if not state["n"]:
        if day < FIRST_SESSION:
            return []
        return [d.date().isoformat() for d in calendar.sessions_in_range(FIRST_SESSION, day)[:DAYS]]
    remaining = DAYS - state["n"]
    return [stamp.date().isoformat() for stamp in
            calendar.sessions_in_range(state["day"], day)[1:1 + remaining]]


def close_books(history, day, calendar, bars, receipts):
    from src.core.watchlist_intraday import afternoon
    state = previous(history, day)
    if state["n"] >= DAYS:
        return state
    # Replay only genuine sessions missed by evening generation. No report means no new picks.
    catchup = []
    for stamp in sessions(calendar, state, day):
        _, orders, series = frame(stamp, calendar, history, state, bars)
        state = advance(state, stamp, orders, series, receipts.get(stamp), afternoon)
        if stamp != day:
            catchup.append(dict(day=stamp, log=state["log"], received=state["received"],
                                nav=[state[k]["nav"] for k in ("A", "B")]))
    state["catchup"] = catchup
    return state
