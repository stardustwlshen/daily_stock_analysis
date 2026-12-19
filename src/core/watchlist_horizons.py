"""Compare holding periods from one delivered entry, independently of formal ratings."""
from statistics import mean

from src.core.watchlist_data import number
from src.core.watchlist_earnings import expectation

TERMS = (10, 20, 40)


def context(fy, quotes, index, day):
    """Static annual PE and previous unadjusted price performance, both as of the close."""
    dates = sorted(d for d in index if d <= day)[-21:]
    lead = pe = quality = estimate = None
    if len(dates) == 21 and dates[-1] == day and all(d in quotes for d in dates):
        a = dates[0]
        lead = 100 * (quotes[day][1] / quotes[a][1] - index[day][1] / index[a][1])
    if fy and fy.get("notice") and fy["notice"] < day:
        quality = fy.get("quality")
        eps = number(fy.get("eps"))
        if day in quotes and eps and eps > 0:
            pe = quotes[day][1] / eps
        estimate = expectation(fy)
    return dict(pe=pe, lead=lead, quality=quality, estimate=estimate)


def annotate(calls, analyses, facts, bars, index, day, ongoing):
    for call in calls:
        code = call["code"]
        if (call["term"] != 5 or call["action"] != "试买" or call.get("overlap_of")
                or (code, 40) in ongoing or not call.get("check")):
            continue
        fy = facts.get(code, {}).get("earnings") or {}
        trial = context(fy, bars.get(code, {}), index, day)
        parts = [f"{code} 同起点模拟 10/20/40日"]
        if trial["quality"] is not None:
            parts.append(f"{fy['period'][:4]}年经营" + ("达标" if trial["quality"] else "未达标"))
        if trial["pe"] is not None:
            parts.append(f"静态市盈率{trial['pe']:.1f}倍")
        if trial["estimate"]:
            item = trial["estimate"]
            age = sum(fy["notice"] < d <= day for d in index)
            stamp = f"年报披露后第{age}个交易日" if index and min(index) <= fy["notice"] and day in index else fy["notice"]+"披露"
            parts.append(f"净利较{item['n']}家预测中位数{item['gap']:+.1f}%（{stamp}）")
        if trial["lead"] is not None:
            parts.append(f"近20日相对沪深300{trial['lead']:+.1f}个百分点")
        trial["line"] = " · ".join(parts)
        analyses[code]["plan_lines"].append(trial["line"])
        call["horizons"] = trial


def settle(call, dates, bars, index, score):
    """Score all three windows on one adjustment basis, or leave the entire comparison pending."""
    if len(dates) != 40:
        return None
    results = {}
    for term in TERMS:
        result = score(dict(call, term=term), bars, index, dates[:term])
        if not result:
            return None
        results[str(term)] = {key: result[key] for key in ("net", "alpha", "win", "start", "end")}
    return results


def summary(due):
    if not due:
        return []
    missing = {signal for signal, call, _, _ in due if not call["horizons"].get("results")}
    trials = [call["horizons"] for signal, call, _, _ in due if signal not in missing]
    lines = []
    if trials:
        parts = []
        for h in TERMS:
            values = [item["results"][str(h)] for item in trials]
            parts.append(f"{h}日均净{mean(v['net'] for v in values):+.2f}%"
                         f"、命中{sum(v['win'] for v in values)}/{len(values)}")
        lines.append("同起点模拟 · " + " · ".join(parts))
        eligible = [v for v in trials if v["quality"] is not None and v["pe"] is not None]
        selected = [v for v in eligible if v["quality"] and v["pe"] <= 25]

        def score(group):
            avg = mean(v["results"]["20"]["net"] for v in group)
            return f"{len(group)}笔均净{avg:+.2f}%"

        if selected and len(selected) < len(eligible):
            lines.append(f"同起点20日 · 年报可比{score(eligible)} · 经营达标且静态市盈率不超过25倍{score(selected)}")
        beats = [v for v in trials if v.get("estimate") and v["estimate"]["gap"] > 0]
        others = [v for v in trials if v.get("estimate") and v["estimate"]["gap"] <= 0]
        if beats and others:
            lines.append(f"同起点20日 · 年报净利高于机构样本中位数{score(beats)} · 其余可比{score(others)}")
    if missing:
        lines.append(f"同起点模拟 · 到期待核{len(missing)}批，暂不计入。")
    return lines


def annual_events(codes, analyses, facts, bars, index, day, previous_session, cost):
    """One observation immediately after a filing. Never backfill a missed issue with later estimates."""
    events = []
    if previous_session not in index or day not in index:
        return events
    for code in codes:
        fy = facts.get(code, {}).get("earnings") or {}
        row = analyses[code]
        if (not row.get("valid") or not previous_session <= fy.get("notice", "") < day
                or fy.get("keep") is None or day not in bars.get(code, {}) or facts[code].get("price_conflict")):
            continue
        window = context(fy, bars[code], index, day)
        item = window["estimate"]
        if not item:
            continue
        earlier = any(fy.get(key) for key in ("forecast", "flash"))
        prior = "已有预告或快报" if earlier else "未见此前预告或快报"
        line = (f"{code} 年报首日观察 · {fy['notice']}披露 · {prior} · 净利较{item['n']}家预测中位数"
                f"{item['gap']:+.1f}% · 10/20/40日复盘，不作买入信号")
        row["plan_lines"].append(line)
        events.append(dict(code=code, name=row["name"], mark=row["plan_mark"], cost=cost,
                           horizons=dict(window, line=line, prior=earlier, period=fy["period"])))
    return events


def annual_summary(due):
    if not due:
        return []
    missing = {s for s, c, _, _ in due if not c["horizons"].get("results")}
    parts = []
    for beat in (True, False):
        values = [c["horizons"]["results"]["20"] for s, c, _, _ in due
                  if s not in missing and (c["horizons"]["estimate"]["gap"] > 0) == beat]
        if values:
            label = "高于预测" if beat else "不高于预测"
            parts.append(f"{label}{len(values)}笔均净{mean(v['net'] for v in values):+.2f}%")
    if missing:
        parts.append(f"待核{len(missing)}批")
    return ["年报首日观察 · 20日 · " + " · ".join(parts)]
