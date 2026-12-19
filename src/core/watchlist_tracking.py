"""Freeze paper observations by trading session and surface delayed results on arrival."""
import re
from concurrent.futures import ThreadPoolExecutor
from statistics import mean, median

from src.core.watchlist_data import INDEX, metrics, number, optional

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


def audit_history(history, day, fetch, calendar=None, bars=None, facts=None, notices=None):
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
        if not base and dates and dates[-1] == day:
            update_view(output[-1], p, prices, index, dates, (facts or {}).get(p["code"], {}),
                        notices.get(p["code"], []) if notices is not None else None)
        elif not base and p.get("reviews"):
            logged = {d: v for d, v in p["reviews"].items() if d <= day}
            if logged:
                output[-1].update(reviews=logged, why=logged[max(logged)]["reason"])
        if "5" not in visible:
            output[-1].pop("outcome", None)
    return output


RISK = re.compile(r"立案调查|终止上市|退市风险|重大违法|无法表示意见|业绩预亏|业绩预减")
MATERIAL = re.compile(r"业绩|季[度报]|报告全文|年度报告|权益变动|股权激励|股东减持|重大合同|中标|"
                      r"重大资产|分派实施|收购|问询|停牌|复牌|回购进展|警示|可续期公司债券|违约|诉讼")


def original_view(pick):
    advice = pick.get("advice") or ""
    score = number(pick.get("score"))
    if score is not None and 0 <= score <= 100:
        advice = f"{advice} {score:.0f}分".strip()
    if pick.get("followup"):
        advice += " → " + pick["followup"]
    return advice or "原评未记录"


def priority(row, quote, fact, news):
    """Relative performance is a tracking indicator, never a retroactive model recommendation."""
    if any(RISK.search(a["title"]) for a in news or []):
        return "风险待核", "有重要风险公告，先核对原文"
    growth = number(fact.get("profit_growth"))
    cash = number(fact.get("cash"))
    if growth is not None and growth <= -50:
        return "谨慎", f"归母净利同比{growth:+.1f}%"
    if fact.get("price_conflict"):
        return "待核", "两处行情不一致"
    cur = row.get("current")
    if not cur or not quote.get("ma5"):
        return "待核", "尚缺完整行情或基准"
    if row.get("floor") and quote["price"] < row["floor"]:
        return "谨慎", f"跌破入选时五日低点 {row['floor']:.2f} 元"
    below = quote["price"] < quote["ma5"]
    if below and cur["excess_return_pct"] <= -3:
        return "谨慎", f"跑输指数，低于五日均价 {quote['ma5']:.2f} 元"
    if news is None or growth is None or cash is None:
        return "待核", "公告核对未完成" if news is None else "财报关键数据未齐"
    if growth < 0:
        period = fact.get("period") or ""
        prefix = f"{period[:4]}年1–{int(period[5:7])}月" if re.fullmatch(r"\d{4}-\d{2}-\d{2}", period) else ""
        return "观察", f"{prefix}归母净利同比{growth:+.1f}%"
    if cash <= 0:
        return "观察", "经营现金流未转正，关注回款"
    if below:
        return "观察", f"尚未收复五日均价 {quote['ma5']:.2f} 元"
    if row["age"] >= 3 and cur["return_pct"] > 0 and cur["excess_return_pct"] > 0 and growth > 0:
        return "重点", "盈利增长、经营现金流为正，股价上涨且跑赢指数"
    return "观察", "跟踪不足三个交易日" if row["age"] < 3 else "盈利或相对走势尚未同时确认"


def next_check(row, quote, fact, news, level):
    """Give one check that can be falsified. Do not replace the original model's watch text."""
    if level == "风险待核":
        return "核对公告原文及对经营的影响"
    if fact.get("price_conflict"):
        return "先核对当日开收盘价"
    if not row.get("current") or not quote.get("ma5"):
        return "补齐个股和沪深300同期行情"
    floor = row.get("floor")
    if floor and quote["price"] < floor:
        return f"看收盘能否回到原五日低点 {floor:.2f} 元以上"
    if news is None:
        return "补查最近公告"
    growth, cash = number(fact.get("profit_growth")), number(fact.get("cash"))
    if growth is None or cash is None:
        return "补核归母净利同比和经营现金流"
    if growth < 0:
        return "下期财报看归母净利同比降幅能否收窄"
    if cash <= 0:
        return "下期财报看累计经营现金流能否转正"
    if quote["price"] < quote["ma5"]:
        return f"看收盘能否收复本期五日均价 {quote['ma5']:.2f} 元"
    if row["current"]["excess_return_pct"] <= 0:
        return "看自跟踪以来的累计收益能否跑赢沪深300"
    if row["current"]["return_pct"] <= 0:
        return "看收盘能否回到起算开盘价以上"
    if row["age"] < 3:
        return "第3个交易日再核对盈利和超额表现"
    return f"留意收盘是否跌破原五日低点 {floor:.2f} 元" if floor else "留意累计超额是否转负"


def path_review(series):
    """Show the most recent crossing of the entry price, or a change in relative leadership."""
    now = series[-1]
    peak = max(series, key=lambda p: p["gain"])
    low = min(series, key=lambda p: p["gain"])
    if peak["gain"] > 0 and now["gain"] < 0:
        last = max(i for i, p in enumerate(series) if p["gain"] >= 0)
        stamp = series[last+1]["day"]
        return f"{peak['day'][5:]} 一度盈利{peak['gain']:.2f}%，{stamp[5:]} 转亏", stamp == now["day"]
    if low["gain"] < 0 and now["gain"] > 0:
        last = max(i for i, p in enumerate(series) if p["gain"] <= 0)
        stamp = series[last+1]["day"]
        return f"{low['day'][5:]} 一度亏损{-low['gain']:.2f}%，{stamp[5:]} 转盈", stamp == now["day"]
    if len(series) > 1:
        old = series[-2]
        prev = old["gain"] - old["bench"]
        latest = now["gain"] - now["bench"]
        if prev * latest < 0:
            change = "由领先转为落后" if latest < 0 else "由落后转为领先"
            return f"相对沪深300{change}，超额从{prev:+.2f}变为{latest:+.2f}个百分点", True
    return "", False


def update_view(row, pick, bars, index, dates, fact, news):
    """Keep one dated assessment per session and a paired price/benchmark series."""
    day = dates[-1]
    quote = metrics(bars, day)
    relevant = [a for a in news or [] if row["signal"] <= a.get("date", day) <= day]
    headline = next((a for a in relevant if RISK.search(a["title"])), None)
    headline = headline or next((a for a in relevant if MATERIAL.search(a["title"])), None)
    level, why = priority(row, quote, fact, relevant if news is not None else None)
    row["next_check"] = next_check(row, quote, fact, news, level)
    log = pick.setdefault("reviews", {})
    before = next((log[d] for d in sorted(log, reverse=True)
                   if d < day and log[d]["level"] != "待核"), None)
    changed = bool(before and before["level"] != level and level != "待核")
    log[day] = dict(level=level, reason=why)
    if headline:
        log[day]["article"] = headline["id"]
    fresh = bool(headline and not any(v.get("article") == headline["id"] for d, v in log.items() if d < day))
    series = []
    if all(d in bars and d in index for d in dates) and bars[dates[0]][2] != bars[dates[0]][3]:
        entry, base = bars[dates[0]][0], index[dates[0]][0]
        for d in dates:
            series.append(dict(day=d, close=bars[d][1], gain=100*(bars[d][1]/entry-1),
                               bench=100*(index[d][1]/base-1)))
        row["entry"] = entry
    row.update(level=level, why=why, previous=before["level"] if before else None, revised=changed,
               headline=headline, fresh=fresh, series=series, close=quote.get("price"),
               fact=fact.get("text"), ma5=quote.get("ma5"), reviews=log)
    if series:
        if (row.get("current") and not fact.get("price_conflict")
                and abs(row["current"]["return_pct"] - series[-1]["gain"]) < .01):
            row["turn"], row["new_turn"] = path_review(series)
        peak, worst = 0, 0
        for v in series:
            peak = max(peak, v["gain"])
            worst = min(worst, 100 * ((100+v["gain"])/(100+peak)-1))
        row["max_dd"] = worst
        row["peak"] = peak


def range_check(close, pick):
    return ("收盘跌破原区间下沿" if close < pick["floor"] else
            "收盘突破原区间上沿" if close > pick["ceiling"] else "收盘仍在原区间内")


def selection_gap(cohort, horizon):
    """Compare equal-weight lists only when the actual review changed a comparable universe."""
    pools = {True: {}, False: {}}
    windows = set()
    for row in cohort:
        code = row.get("code")
        pool = pools[row["baseline"]]
        ev = row["results"][horizon]
        if not code or code in pool or not ev.get("entry_date") or not ev.get("exit_date"):
            return None
        windows.add((ev["entry_date"], ev["exit_date"]))
        pool[code] = ev["return_pct"]
    raw, kept = pools[True], pools[False]
    if len(windows) != 1 or not kept or not kept.keys() < raw.keys():
        return None
    if any(abs(raw[c] - kept[c]) > .01 for c in kept):
        return None
    return mean(kept.values()) - mean(raw.values())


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
        gaps = [gap for g in cohorts if (gap := selection_gap(g, k)) is not None]
        if gaps:
            stats.append(dict(h=k, label="复核相对初筛", days=len(gaps), gap=mean(gaps),
                              ahead=sum(x > 1e-9 for x in gaps), median=median(gaps)))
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
    strength = r.get("level", "")
    if r.get("revised"):
        strength = f"{r['previous']}→{strength}"
    flags = [strength, r.get("why") or r.get("check"), f"{waiting}待补" if waiting else "", "待日历更新" if not r.get("due") else "",
             "旧档回执未关联" if r.get("published") is None and not replay else ""]
    return " · ".join(filter(None, [f"{r['signal'][5:]} {r['name']} T+{r.get('age', 0)}",
                                    original_view(r), value, *flags, r.get("turn"), r.get("next_check")]))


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
    if "gap" in s:
        return (f"T+{s['h']} {s['label']} · 名单有变化的{s['days']}期中领先{s['ahead']}期"
                f" · 按期等权平均差{s['gap']:+.2f}个百分点 · 中位差{s['median']:+.2f}个百分点"
                + (" · 样本少" if s["days"] < 10 else ""))
    line = (f"T+{s['h']} {s['label']} · {s['days']}期/{s['n']}笔 · 胜率{s['win']:.0f}% · "
            f"均值{s['avg']:+.2f}% · 中位{s['median']:+.2f}% · 超额{s['alpha']:+.2f}个百分点")
    if s["payoff"] is not None:
        line += f" · 盈亏比{s['payoff']:.2f}"
    if s["drawdown"] is not None:
        line += f" · 最差单笔回撤{s['drawdown']:.2f}%"
    return line
