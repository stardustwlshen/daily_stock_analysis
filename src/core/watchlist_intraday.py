"""First-hour facts for a single intraday card and independent post-signal fill checks."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, time
from statistics import mean
from math import isfinite

from src.core.watchlist_card import encoded_size, literal, md
from src.core.watchlist_data import INDEX, TZ, announcements, daily, get, optional, symbol
from src.core.watchlist_paper import (
    DAYS, cents, confirmed, in_range, liquid, money, opening, previous, quantity, scoreboard,
)
from src.core.watchlist_tracking import RISK


def hourly(code):
    return get("https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData",
               symbol=symbol(code), scale=60, ma="no", datalen=100)


def bar(rows, stamp):
    row, = [r for r in rows if r["day"] == stamp]
    op, close, high, low = values = tuple(cents(row[k]) for k in ("open", "close", "high", "low"))
    volume = float(row["volume"])
    if not (0 < low <= min(op, close) <= max(op, close) <= high and isfinite(volume) and volume > 0):
        raise ValueError("Invalid hourly quote")
    return (*values, volume)


def first_hour(code, day, prev, series, rows=None):
    if prev not in series:
        return None
    rows = hourly(code) if rows is None else rows
    op, close, high, low, volume = bar(rows, day + " 10:30:00")
    last = cents(series[prev][1])
    if abs(bar(rows, prev + " 15:00:00")[1] - last) > 1:
        return None
    if day in series and abs(cents(series[day][0]) - op) > 1:
        return None
    dates = sorted(k for k in series if k <= prev)[-20:]
    ratio = None
    if len(dates) == 20:
        prior = [optional(bar, rows, d + " 10:30:00") for d in dates]
        if all(prior):
            ratio = volume / mean(r[4] for r in prior)
    return dict(op=op, close=close, high=high, low=low, ratio=ratio, gain=100 * (close / last - 1))


def afternoon(code, day, daily_row):
    # The 14:00 bar covers 13:00–14:00. Only its open is a simulated fill price.
    data = hourly(code)
    rows = [bar(data, f"{day} {t}:00") for t in ("10:30", "11:30", "14:00", "15:00")]
    aggregate = rows[0][0], rows[-1][1], max(r[2] for r in rows), min(r[3] for r in rows)
    if aggregate != daily_row or rows[2][2] == rows[2][3]:
        return None
    return max(rows[0][2], rows[1][2]), rows[2][0]


def decision(order, pos, quote, benchmark, news, day, cash):
    if not quote:
        return None, "首小时行情未核，暂停调整"
    price = quote["close"]
    risk = any(RISK.search(n["title"]) for n in news or [])
    if pos and pos["entry"] == day:
        return None, "开盘已模拟买入，今日不卖、不加仓"
    if pos and pos.get("exit"):
        return None, "原退出计划尚未成交，不改变"
    if pos and quote["high"] > pos["target"]:
        return None, "已越过原止盈价，晚报核对成交"
    if not pos and not order.get("cap"):
        return None, order.get("action", "观察") + " · " + order.get("reason", "没有已核验的新买入计划")
    if risk and not pos:
        return None, "新增风险公告，放弃补买"
    if not benchmark or not quote["ratio"] or quote["high"] == quote["low"]:
        return None, "指数、量比或可交易性待核，不调整"
    edge = quote["gain"] - benchmark["gain"]
    active = quote["ratio"] >= 1
    if pos:
        if active and price < pos["floor"] and edge <= -1:
            return "exit", f"跌破原买区且弱于指数至少1个百分点，B 13:00 模拟卖出 {pos['size']} 股"
        return None, "持有，按原止盈与收盘退出条件复核"
    if news is None:
        return None, "公告未核，不补买"
    if not liquid(quote["op"], order["ref"]):
        return None, "开盘偏离过大，不补买"
    if in_range(order, quote["op"]):
        return None, "开盘已在区间内，不重复下单"
    if not in_range(order, price):
        return None, "高于买区，不追" if price > order["cap"] else "跌破买区，暂缓"
    size = quantity(order["cap"], cash)
    if not size:
        return None, "模拟资金不足，不补买"
    if active and edge >= 0 and price >= quote["op"]:
        return "enter", "回到买区，放量且不弱于指数，B 仅在 13:00 仍处区间时模拟买入"
    return None, "量价或相对强度不足，不补买"


def render(day, state, orders, names, quotes, notices):
    benchmark = quotes.get(INDEX)
    opens = {k: v["op"] for k, v in quotes.items() if v and k != INDEX}
    b = deepcopy(state["B"])
    log = []
    opening(b, log, day, orders, opens)
    sold = {t["code"] for t in log if t["reason"] != "开盘买"}
    done = state["n"] >= DAYS
    changes, notes = {}, []
    stale = state.get("stale")
    complete = bool(benchmark and notices is not None and names)
    for code, name in names.items():
        order, quote, pos = orders.get(code, {}), quotes.get(code), b["holdings"].get(code)
        action, reason = decision(order, pos, quote, benchmark, (notices or {}).get(code, []) if notices is not None
                                  else None, day, b["cash"])
        if code in sold:
            action, reason = None, "原计划开盘退出，今日不再买入"
        if stale:
            action, reason, complete = None, "账户上期结算待核，暂停调整", False
        if done:
            reason = reason.replace("B 仅在", "仅在").replace("B 13:00", "13:00")
        if action and not done:
            changes[code] = action
        if not quote or not quote.get("ratio"):
            complete = False
        info = []
        if quote:
            info.append(f"开 {money(quote['op'])} → {money(quote['close'])} 元 {quote['gain']:+.2f}%")
            if quote.get("ratio"):
                info.append(f"量 {quote['ratio']:.2f} 倍")
            if benchmark:
                info.append(f"相对指数 {quote['gain'] - benchmark['gain']:+.2f} 个百分点")
        bounds = pos or order
        if bounds.get("cap") and code not in sold:
            if not pos:
                info.append(f"买区 {money(bounds['floor'])}–{money(bounds['cap'])}")
            info.append(f"止盈 {money(bounds['target'])} · 收盘破 {money(bounds['stop'])} 次日退出")
        line = f"**{literal(name)} {code}**　{literal(reason)}"
        if info:
            line += "\n" + " · ".join(info)
        notes.append((0 if action else 1 if pos else 2, line))
    if not orders:
        notes.append((2, "前一交易日晚报没有可核验的波段计划，不新增买入。"))
    headline = f"沪深300 {benchmark['gain']:+.2f}%" if benchmark else "指数待核"
    headline += f" · B 组调整 {len(changes)} 项" if changes else " · 不调整"
    if done:
        headline = headline.split(" · ")[0] + " · 60日对照已结束，继续观察"
    elements = [md("**" + headline + "**")]
    elements.extend(md(note) for _, note in sorted(notes, key=lambda r: r[0]))
    if not done:
        elements.append(md(scoreboard(state).split("\n")[0], "notation"))
        elements.append(md("模拟观察 · 量比对照过去20个交易日首小时 · A 沿用晚报，B 只在13:00复核调整。"
                           "单只预算上限1万元，按100股取整。晚报确认成交。", "notation"))
    card = {"schema": "2.0", "header": {"template": "indigo",
            "title": {"tag": "plain_text", "content": "A 股盘中观察 · " + day},
            "subtitle": {"tag": "plain_text", "content": "北京时间 10:35 · 行情截至 10:30"}},
            "body": {"elements": elements}}
    if encoded_size(card) > 26000:
        raise ValueError("Intraday card too large")
    return dict(day=day, version=1, card=card, opens=opens, complete=complete, changes=changes)


def universe(day, calendar, history):
    state = previous(history, day)
    if state["n"] >= DAYS:
        # Continue price checks without opening another experiment or carrying old positions forward.
        from src.core.watchlist_paper import initial
        state = initial()
        state["n"] = DAYS
    prev = calendar.previous_session(day).date().isoformat()
    state["stale"] = bool(state.get("day") and state["day"] != prev)
    record = history.get(prev, {})
    names = {c: row.get("name") or c for c, row in record.get("watch", {}).items()}
    names.update({p["code"]: p["name"] for p in record.get("picks", []) if record.get("published") is True})
    if record.get("published") is True:
        names.update({c: p["name"] for c, p in record.get("orders", {}).items() if c in names})
        for c in record.get("calls", []):
            if c.get("term") == 20 and c.get("name"):
                names[c["code"]] = c["name"]
    for book in ("A", "B"):
        names.update({c: p["name"] for c, p in state[book]["holdings"].items()})
    return prev, record, state, names


def scan(day, calendar, history):
    """Independent I/O in parallel. One quote per provider and symbol for both accounts."""
    prev, record, state, names = universe(day, calendar, history)
    if not names:
        return None
    since = datetime.combine(datetime.fromisoformat(prev).date(), time(15), TZ)
    cutoff = datetime.combine(datetime.fromisoformat(day).date(), time(10, 30), TZ)
    codes = [INDEX, *names]
    with ThreadPoolExecutor(max_workers=6) as primary, ThreadPoolExecutor(max_workers=6) as secondary:
        daily_jobs = {k: primary.submit(optional, daily, k, day, default={}) for k in codes}
        hour_jobs = {k: secondary.submit(optional, hourly, k, default=[]) for k in codes}
        notices = optional(announcements, list(names), since, cutoff)
        series = {k: job.result() for k, job in daily_jobs.items()}
        quotes = {k: optional(first_hour, k, day, prev, series[k], hour_jobs[k].result()) for k in codes}
    orders = confirmed(record, prev, day, series)
    names.update({c: p["name"] for c, p in orders.items()})
    from src.core.watchlist_checkpoints import reference
    packet = render(day, state, orders, names, quotes, notices)
    packet["reference"] = reference(prev, state, orders, names, series, quotes, notices)
    return packet
