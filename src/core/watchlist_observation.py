"""Dated observations for the digest. These never alter a recommendation or a score."""
from statistics import mean

from exchange_calendars.errors import RequestedSessionOutOfBounds

from src.core.watchlist_advice import BUY, NONE, TERMS, VERSION, deadlines, timely
from src.core.watchlist_data import metrics, number


def prepare(day, calendar, codes, analyses, bars, quotes, facts):
    """Freeze a price/volume question independently of the simulated holding periods."""
    target = deadlines(calendar, day).get(1)
    try:
        end = calendar.date_to_session(day)
        start = calendar.session_offset(end, -19)
    except RequestedSessionOutOfBounds:
        return []
    dates = [d.date().isoformat() for d in calendar.sessions_in_range(start, end)]
    questions = []
    for code in codes:
        row, q = analyses[code], quotes.get(code, {})
        series = bars.get(code, {})
        if (not row.get("valid") or facts.get(code, {}).get("price_conflict")
                or not all(q.get(k) for k in ("price", "low", "ma5", "ma20"))
                or not all(valid_bar(series.get(d)) for d in dates)):
            row["question"] = "次日量价条件待核，需完整的二十个交易日行情和个股解读"
            continue
        volumes = [series[d][4] for d in dates[-5:]]
        high = float(f"{max(q['price'], q['ma5'], q['ma20']):.2f}")
        low = float(f"{q['low']:.2f}")
        mark = f"{code}　次日收盘看能否放量站上 {high:.2f} 元，跌破 {low:.2f} 元复查"
        row["question"] = mark
        questions.append(dict(code=code, name=row["name"], due=target, mark=mark,
                              high=high, low=low, volume=mean(volumes)))
    return questions


def outcome(item, bar):
    close, volume = bar[1], bar[4]
    if close < item["low"]:
        verdict = "跌破原低点"
    elif close > item["high"]:
        verdict = "放量站上" if volume > item["volume"] else "站上但未放量"
    else:
        verdict = "仍在区间"
    return dict(close=close, ratio=volume / item["volume"], verdict=verdict)


def observation_text(due, item):
    result = item.get("outcome")
    status = "行情待核"
    if result:
        status = f"{result['verdict']} · 收 {result['close']:.2f} 元，量为原五日均量 {result['ratio']:.2f} 倍"
    return f"{due[5:]} {status} · 原区间 {item['low']:.2f}–{item['high']:.2f} 元"


def replay_prices(day, calendar, codes, analyses, bars, facts):
    """Reconstruct price-only examples for a replay, without creating historical calls or receipts."""
    end = calendar.date_to_session(day)
    for offset in range(1, 6):
        try:
            signal = calendar.session_offset(end, -offset).date().isoformat()
        except RequestedSessionOutOfBounds:
            break
        rows = {c: dict(valid=True, name=c) for c in codes}
        prices = {c: metrics(bars.get(c, {}), signal) for c in codes}
        for item in prepare(signal, calendar, codes, rows, bars, prices, facts):
            code, due = item["code"], item["due"]
            bar = bars[code].get(due)
            if valid_bar(bar):
                item["outcome"] = outcome(item, bar)
            analyses[code].setdefault("trail", []).append(observation_text(due, item))


def valid_bar(bar):
    return bar and len(bar) >= 5 and all((number(v) or 0) > 0 for v in bar[:5])


def review(day, calendar, history, codes, analyses, tracking, bars, facts):
    """Use the exact next session. Preserve observations even when a name leaves the list."""
    issued, seen = {}, set()
    for signal, record in sorted(history.items(), reverse=True):
        if (signal >= day or record.get("published") is not True
                or not (record.get("observations") or record.get("calls"))):
            continue
        due = deadlines(calendar, signal).get(1)
        if not due or due > day:
            continue
        for call in record.get("calls", []):
            code, term = call["code"], call["term"]
            key = code, term
            if (code not in codes or term not in TERMS or key in seen or call.get("version") != VERSION
                    or not timely(call, signal, due)):
                continue
            seen.add(key)
            row = analyses[code]
            today = row.get("directions", {}).get(term)
            if today and today != NONE and (BUY if today in ("观察", "跟踪") else today) != call["action"]:
                row.setdefault("shifts", []).append(
                    f"{TERMS[term]} {signal[5:]} {call['action']} → 今日{today}")
        for item in record.get("observations", []):
            if item.get("due") not in (None, due) or not timely(item, signal, due):
                continue
            code = item["code"]
            item["due"] = due
            bar = bars.get(code, {}).get(due)
            if day == due and facts.get(code, {}).get("price_conflict"):
                item["disputed"] = True
            if (not item.get("disputed") and "outcome" not in item and valid_bar(bar)
                    and not facts.get(code, {}).get("price_conflict")):
                item["outcome"] = outcome(item, bar)
            text = observation_text(due, item)
            issued[signal, code] = text
            if code in codes:
                trail = analyses[code].setdefault("trail", [])
                if len(trail) < 5:
                    trail.append(text)
    for t in tracking:
        if not t.get("baseline") and (t["signal"], t["code"]) in issued:
            t["observation"] = issued[t["signal"], t["code"]]


def condition(day, call, fact, bars):
    """Describe only what the original delivered condition can establish."""
    check = call.get("check") or {}
    if not check.get("verified"):
        return 1, "原条件未核实"
    first = check.get("first")
    if call["term"] == 60:
        if first:
            return 0, f"{first[5:]} 财报触发复查，核对净利同比和经营现金流"
        period = fact.get("period")
        if (not period or period < check["period"] or not period <= (fact.get("notice") or "") <= day
                or any(number(fact.get(k)) is None for k in ("profit_growth", "cash"))):
            return 1, "财报待核"
        status = "等新财报" if period == check["period"] else "新财报未触发原条件"
        return 3, (f"{status} · {period} 归母净利同比{fact['profit_growth']:+.1f}%，"
                   f"累计每股经营现金流{fact['cash']:.2f}元")
    level = check["level"]
    bar = bars.get(day)
    if check.get("through") != day or not bar or fact.get("price_conflict"):
        return 1, f"连续收盘价待核，原复查价 {level:.2f} 元"
    price = f"收 {bar[1]:.2f} 元，原复查价 {level:.2f} 元"
    if first:
        state = "尚未收复" if check["below"] else "已收复"
        return (0 if check["below"] else 2), f"{first[5:]} 首次跌破，{state} · {price}"
    return 3, "未跌破 · " + price


def simulations(day, calendar, monitored, calls, codes, bars, facts):
    """Group original trials by issuer, including names no longer on either list."""
    current = {(c["code"], c["term"]): c for c in calls}
    groups = {}
    for signal, c in monitored:
        code, term = c["code"], c["term"]
        priority, state = condition(day, c, facts.get(code, {}), bars.get(code, {}))
        age = len(calendar.sessions_in_range(signal, day)) - 1
        due = c.get("due")
        end = "今日到期" if due == day else due[5:] + " 到期" if due else "到期日待核"
        view = current.get((code, term), {}).get("action", NONE)
        if code in codes and view != BUY:
            state += f" · 今日{view}"
            priority = min(priority, 1)
        line = f"{signal[5:]} {TERMS[term]}试买 · 第 {age}/{term} 日 · {end} · {state}"
        group = groups.setdefault(code, dict(code=code, name=c["name"], scope=c.get("scope", ""),
                                             priority=priority, entries=[]))
        group["priority"] = min(priority, group["priority"])
        reason = c.get("why") if (c.get("check") or {}).get("verified") else ""
        group["entries"].append(dict(line=line, why=reason, priority=priority))
    start = deadlines(calendar, day).get(1)
    when = start[5:] + " 开盘" if start else "下一交易日开盘"
    for c in calls:
        if c["action"] != BUY or c.get("overlap_of"):
            continue
        code, term = c["code"], c["term"]
        check = c["check"]
        rule = ("新财报核对净利同比和经营现金流" if term == 60
                else f"收盘低于 {check['level']:.2f} 元复查")
        line = f"{TERMS[term]} {term} 日 · 待 {when}观察 · {rule}"
        group = groups.setdefault(code, dict(code=code, name=c["name"], scope="新增模拟", priority=4, entries=[]))
        group["entries"].append(dict(line=line, why=c["why"], priority=4))
    for group in groups.values():
        group["entries"].sort(key=lambda entry: entry["priority"])
    return sorted(groups.values(), key=lambda g: (g["priority"], g["code"]))
