"""One-session risk estimates, evaluated separately from investment decisions."""
from statistics import mean

from exchange_calendars.errors import RequestedSessionOutOfBounds

from src.core.watchlist_advice import deadlines, timely
from src.core.watchlist_data import number


def estimate(day, calendar, series):
    """Order statistic 49 of 60 prior maximum excursions, in unadjusted prices."""
    end = calendar.date_to_session(day)
    try:
        start = calendar.session_offset(end, -60)
    except RequestedSessionOutOfBounds:
        return None
    sessions = calendar.sessions_in_range(start, end)
    rows = [series.get(s.date().isoformat()) for s in sessions]
    if len(rows) != 61 or not all(rows):
        return None
    moves = [max(high / prev[1] - 1, 1 - low / prev[1])
             for prev, (_, _, high, low, _) in zip(rows, rows[1:])]
    radius = sorted(moves)[48]
    close = rows[-1][1]
    if not 0 < radius < 1:
        return None
    return dict(low=round(close * (1 - radius), 2), high=round(close * (1 + radius), 2),
                close=close, radius=radius)


def forecast(day, calendar, codes, analyses, bars, facts):
    target = deadlines(calendar, day).get(1)
    ranges = []
    for code in codes:
        row = analyses[code]
        if not row.get("valid") or facts.get(code, {}).get("price_conflict"):
            continue
        band = estimate(day, calendar, bars.get(code, {}))
        if not band:
            continue
        mark = f"{code}　次日波动参考 {band['low']:.2f}–{band['high']:.2f} 元"
        row["range_mark"] = mark
        ranges.append(dict(**band, code=code, name=row["name"], mark=mark, due=target))
    return ranges


def evaluate(history, day, calendar, bars):
    """Never roll a suspended stock forward or award an interval a trading win."""
    complete, new = [], []
    pending = 0
    for signal, record in sorted(history.items()):
        if signal >= day or not record.get("ranges") or record.get("published") is not True:
            continue
        due = deadlines(calendar, signal).get(1)
        if not due or due > day:
            continue
        for band in record["ranges"]:
            if band.get("due") not in (None, due) or not timely(band, signal, due):
                continue
            band["due"] = due
            if "covered" not in band:
                bar = bars.get(band["code"], {}).get(due)
                if not bar or not all(number(x) and x > 0 for x in bar):
                    pending += 1
                    continue
                high, low = bar[2:4]
                band.update(covered=high <= band["high"] and low >= band["low"],
                            actual_high=high, actual_low=low)
                if not band["covered"]:
                    new.append(f"{band['name']} {due[5:]} 实际 {low:.2f}–{high:.2f} 元"
                               f"（原区间 {band['low']:.2f}–{band['high']:.2f}）")
            complete.append(band)
    lines = []
    if complete:
        n = len(complete)
        count = sum(b["covered"] for b in complete)
        width = mean(b["radius"] for b in complete)
        lines.append(f"次日全天落在区间内 {count}/{n}（{count/n:.1%}） · 平均半宽 {width:.1%}")
    if pending:
        lines.append(f"次日行情待核 {pending} 笔")
    if new:
        lines.append("越界复查　" + "，".join(new[:4]))
    return lines
