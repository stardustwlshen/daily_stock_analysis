"""Freeze paper observations by trading session and surface delayed results on arrival."""
from concurrent.futures import ThreadPoolExecutor
from statistics import mean, median

from src.core.watchlist_data import INDEX, number, optional

HORIZONS = (1, 3, 5, 10, 20)


def calendar_dates(calendar, signal):
    from exchange_calendars.errors import RequestedSessionOutOfBounds
    session = calendar.date_to_session(signal)
    days = []
    for i in range(1, 21):
        try:
            days.append(calendar.session_offset(session, i).date().isoformat())
        except RequestedSessionOutOfBounds:
            break
    return days


def paper(bars, index, dates):
    """Unadjusted open to close. Never substitute the next available date for a missing session."""
    if not dates or any(d not in bars or d not in index for d in dates):
        return None
    start, end = dates[0], dates[-1]
    entry = bars[start][0]
    if bars[start][2] == bars[start][3] or bars[end][2] == bars[end][3]:
        return None
    gain = 100 * (bars[end][1] / entry - 1)
    base = 100 * (index[end][1] / index[start][0] - 1)
    peak, drawdown = entry, 0
    for d in dates:
        peak = max(peak, bars[d][1])
        drawdown = min(drawdown, 100 * (bars[d][1] / peak - 1))
    return dict(entry_date=start, exit_date=end, entry_open=entry, exit_close=bars[end][1],
                return_pct=gain, excess_return_pct=gain-base,
                benchmark=base, drawdown=drawdown, source="日线")


def upstream(ev, signal, due, day, entry=None):
    if not isinstance(ev, dict) or ev.get("status") != "ok":
        return None
    start, end = ev.get("entry_date"), ev.get("exit_date")
    if (not isinstance(start, str) or not isinstance(end, str) or not signal < start <= due <= end <= day
            or (entry and start != entry) or number(ev.get("return_pct")) is None
            or number(ev.get("excess_return_pct")) is None):
        return None
    return dict(entry_date=start, exit_date=end, entry_open=number(ev.get("entry_open")),
                return_pct=ev["return_pct"],
                excess_return_pct=ev["excess_return_pct"], source="规则榜",
                benchmark=ev["return_pct"] - ev["excess_return_pct"])


def audit_history(history, day, fetch, calendar=None, bars=None):
    """Migrate the original five-day ledger in place. Only dated outcomes enter scorecards."""
    bars = bars or {}
    index = bars.get(INDEX, {})
    rows, pending, sessions = [], set(), {}
    for signal, rec in sorted(history.items(), reverse=True):
        if signal >= day or rec.get("published") is False:
            continue
        picks = rec.get("picks", []) + rec.get("baseline", [])
        if not picks:
            continue
        dates = calendar_dates(calendar, signal) if calendar is not None else []
        sessions[signal] = [d for d in dates if d <= day]
        due = {h: dates[h-1] for h in HORIZONS if len(dates) >= h}
        if rec.get("due"):
            due[5] = rec["due"]
        for i, p in enumerate(picks):
            settled = p.setdefault("results", {})
            if p.get("outcome") and p["outcome"].get("exit_date", "") <= day:
                settled.setdefault("5", p["outcome"])
            if any(h >= 5 and d <= day and str(h) not in settled for h, d in due.items()):
                pending.add(signal)
            rows.append((signal, p, due, i >= len(rec.get("picks", [])), rec.get("published")))
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = {s: pool.submit(optional, fetch, s, default=[]) for s in sorted(pending, reverse=True)}
        lookup = {}
        for signal, job in jobs.items():
            for run in job.result() or []:
                if not isinstance(run, dict) or run.get("date", signal) != signal:
                    continue
                if not isinstance(run.get("run_id"), str) or not isinstance(run.get("picks"), list):
                    continue
                for item in run["picks"]:
                    if isinstance(item, dict) and isinstance(item.get("code"), str):
                        lookup[signal, run.get("run_id"), item.get("code")] = item.get("evaluation") or {}
    output = []
    for signal, p, due, base, published in rows:
        dates = sessions[signal]
        prices = bars.get(p["code"], {})
        evaluations = lookup.get((signal, p.get("run_id"), p["code"]), {})
        if not isinstance(evaluations, dict):
            evaluations = {}
        settled = p["results"]
        new, missing = [], []
        for h, stamp in sorted(due.items()):
            k = str(h)
            if stamp > day or k in settled:
                continue
            local = paper(prices, index, dates[:h]) if len(dates) >= h else None
            ev = evaluations.get(k)
            if h < 5:
                outcome = local
            else:
                outcome = upstream(ev, signal, stamp, day, dates[0] if dates else None)
                if (outcome and local and outcome["exit_date"] == stamp
                        and abs(outcome["return_pct"] - local["return_pct"]) < .01):
                    outcome["drawdown"] = local["drawdown"]
                    outcome["exit_close"] = local["exit_close"]
            if outcome:
                if p.get("floor") and p.get("ceiling") and outcome["exit_date"] in prices:
                    close = prices[outcome["exit_date"]][1]
                    outcome["check"] = range_check(close, p)
                outcome["reported"] = day
                settled[k] = outcome
                if h == 5:
                    p["outcome"] = outcome
                new.append(h)
            else:
                missing.append(h)
        visible = {k: v for k, v in settled.items() if v.get("exit_date", "9999") <= day}
        current = paper(prices, index, dates) if dates and dates[-1] == day else None
        if str(len(dates)) in visible:
            current = visible[str(len(dates))]
        if "20" in visible:
            current = visible["20"]
        if dates and dates[-1] != day and "20" not in visible and len(dates) == 20:
            current = None
        check = ""
        if dates and dates[-1] in prices and p.get("floor") and p.get("ceiling"):
            check = range_check(prices[dates[-1]][1], p)
        output.append(dict(p, signal=signal, due=due.get(5), dates=due, age=len(dates), results=visible,
                           outcome=visible.get("5"), new=new, missing=missing, current=current,
                           baseline=base, published=published, check=check))
        if "5" not in visible:
            output[-1].pop("outcome", None)
    return output


def range_check(close, pick):
    return ("收盘跌破原区间下沿" if close < pick["floor"] else
            "收盘突破原区间上沿" if close > pick["ceiling"] else "收盘仍在原区间内")


def scorecard(rows):
    """Use the same complete cohorts. Never count pending outcomes, simulations or unconfirmed issues."""
    stats = []
    for k in ("5", "10", "20"):
        complete = {}
        for r in rows:
            if r["published"] is True:
                complete.setdefault(r["signal"], []).append(r)
        cohorts = [g for g in complete.values() if all(k in r["results"] for r in g)
                   and {r["baseline"] for r in g} == {True, False}]
        if not cohorts:
            continue
        for label in ("原始初筛", "复核入选", "沪深300"):
            group = [r["results"][k] for g in cohorts for r in g if r["baseline"] == (label == "原始初筛")]
            values = [v["return_pct"] if label != "沪深300" else
                      v["return_pct"] - v["excess_return_pct"] for v in group]
            wins = [v for v in values if v > 0]
            losses = [v for v in values if v < 0]
            dd = [v["drawdown"] for v in group if "drawdown" in v] if label != "沪深300" else []
            stats.append(dict(h=k, label=label, n=len(values), days=len(cohorts), avg=mean(values),
                              median=median(values), win=100*len(wins)/len(values),
                              alpha=mean(v["excess_return_pct"] for v in group) if label != "沪深300" else 0,
                              payoff=mean(wins)/-mean(losses) if wins and losses else None,
                              drawdown=min(dd) if len(dd) == len(group) else None))
        by_strategy = {}
        for cohort in cohorts:
            for r in cohort:
                if not r["baseline"]:
                    by_strategy.setdefault(r.get("strategy"), []).append(r["results"][k])
        for strategy, group in by_strategy.items():
            if strategy:
                stats.append(dict(h=k, strategy=strategy, n=len(group),
                                  win=mean(100 * (v["return_pct"] > 0) for v in group),
                                  alpha=mean(v["excess_return_pct"] for v in group)))
    return stats


def track_line(r, replay=False):
    result = r.get("current")
    value = (f"{result['return_pct']:+.2f}% · 超额{result['excess_return_pct']:+.2f}个百分点"
             if result else "待核价")
    waiting = "、".join(f"T+{h}" for h in r.get("missing", []))
    flags = [r.get("check"), f"{waiting}待补" if waiting else "", "待日历更新" if not r.get("due") else "",
             "旧档回执未关联" if r.get("published") is None and not replay else ""]
    return " · ".join(filter(None, [f"{r['signal'][5:]} {r['name']} T+{r.get('age', 0)}", value, *flags]))


def event_lines(r):
    for h in r.get("new", []):
        ev = r["results"][str(h)]
        late = "补录" if ev["reported"] > r["dates"][h] else "到期"
        text = (f"{r['name']} · {r['signal'][5:]} {r.get('reason') or '入选'} · T+{h} {late} "
                f"{ev['return_pct']:+.2f}%，超额{ev['excess_return_pct']:+.2f}个百分点。")
        if ev.get("entry_open") and ev.get("exit_close"):
            text += (f" {ev['entry_date'][5:]} 开盘 {ev['entry_open']:.2f} 元，"
                     f"{ev['exit_date'][5:]} 收盘 {ev['exit_close']:.2f} 元。")
        elif ev["exit_date"] != r["dates"][h]:
            text += f" 实际结算日 {ev['exit_date']}。"
        benchmark = ev["return_pct"] - ev["excess_return_pct"]
        if ev["return_pct"] > 0 and ev["excess_return_pct"] < 0:
            text += " 股价上涨但落后指数。"
        elif ev["return_pct"] < 0 and ev["excess_return_pct"] > 0:
            text += " 录得亏损，跌幅小于指数。"
        elif ev["return_pct"] * benchmark < 0:
            text += " 与指数方向相反。"
        if r.get("thesis"):
            text += " 原判断 " + r["thesis"][:60]
        if ev.get("check"):
            text += " " + ev["check"] + "。"
        if r.get("watch") and h in (5, 10, 20):
            text += " 回看原条件 " + r["watch"][:55]
        if r.get("risk") and h in (5, 10, 20) and ev["excess_return_pct"] < 0:
            text += " 复查当时风险 " + r["risk"][:55]
        yield text


def stat_line(s):
    line = (f"T+{s['h']} {s['label']} · {s['days']}期/{s['n']}笔 · 胜率{s['win']:.0f}% · "
            f"均值{s['avg']:+.2f}% · 中位{s['median']:+.2f}% · 超额{s['alpha']:+.2f}个百分点")
    if s["payoff"] is not None:
        line += f" · 盈亏比{s['payoff']:.2f}"
    if s["drawdown"] is not None:
        line += f" · 最差单笔回撤{s['drawdown']:.2f}%"
    return line
