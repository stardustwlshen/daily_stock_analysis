"""Freeze public research calls, then evaluate only what was delivered before the auction."""
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time
from statistics import mean, median

from exchange_calendars.errors import RequestedSessionOutOfBounds

from src.core import watchlist_horizons as horizons
from src.core.watchlist_data import INDEX, TZ, daily, number, optional
from src.core.watchlist_earnings import summary as earnings_summary
from src.core.watchlist_evidence import trial_results
from src.core.watchlist_risk import early_exit, risk_summary, swing_summary
from src.core.watchlist_tracking import RISK, paper

TERMS = {5: "短线", 20: "波段", 60: "中线"}
BUY, WAIT, AVOID, NONE = "试买", "观望", "回避", "待核"
COST = 0.20  # Percentage points per simulated round trip, not an actual brokerage quote.
VERSION = "v1"
MODEL_REJECTION = "复核偏谨慎"
GUIDE = ("试买只做模拟，超额表现仍待验证。次日区间取近60日相对前收的最大日内偏离第49小值，覆盖不等于盈利。"
         "5 / 20 / 60 个交易日，从次日开盘到期末收盘。试买按往返成本 0.20 个百分点估算，"
         "扣费后盈利且跑赢沪深300才算命中。回避看股价是否下跌，观望统计错过的盈利且跑赢机会。"
         "同股同期限试买到期前只跟踪，即使中途改判也不重复计入。")


def model_caution(row):
    return (row.get("decision") == "sell"
            or any(w in (row.get("advice") or "") for w in ("卖出", "减仓", "回避", "清仓"))
            or (number(row.get("score")) is not None and row["score"] < 50))


def views(day, row, quote, fact, news):
    """One actionable conclusion per term. Missing evidence is not a neutral signal."""
    def same(action, reason):
        return {h: (action, reason) for h in TERMS}

    if not row.get("valid") or not row.get("risk") or not row.get("watch"):
        return same(NONE, "个股研判、风险或复核条件缺失")
    if fact.get("price_conflict"):
        return same(NONE, "两处行情不一致，等待核对")
    if news is None or any(not quote.get(k) for k in ("price", "ma5", "ma20", "ratio", "low")):
        return same(NONE, "行情或公告核查不完整")
    if any(RISK.search(a["title"]) for a in news):
        return same(AVOID, "有重大风险披露，先核对原文及影响")
    period = fact.get("period")
    growth, cash = number(fact.get("profit_growth")), number(fact.get("cash"))
    if (not period or not 0 <= (date.fromisoformat(day)-date.fromisoformat(period)).days <= 210
            or growth is None or cash is None):
        return same(NONE, "近期财务证据不足")
    if growth <= -50:
        return same(AVOID, f"归母净利同比{growth:+.1f}%，待盈利修复")
    price, fast, slow = quote["price"], quote["ma5"], quote["ma20"]
    ratio = quote["ratio"]
    negative = model_caution(row)
    if price < min(fast, slow) and ratio > 1 and quote.get("change", 0) < 0:
        short = AVOID, f"放量下跌且低于两条均线，先看能否收复 {fast:.2f} 元"
    elif price > max(fast, slow) and ratio > 1 and quote.get("change", 0) > 0:
        short = BUY, f"放量走强，收盘跌破五日低点 {quote['low']:.2f} 元要复查"
    else:
        short = WAIT, f"等收盘高于 {max(fast, slow):.2f} 元且上涨放量"
    if price < slow and (cash <= 0 or growth < 0):
        weak = "年内累计经营现金流未转正" if cash <= 0 else "归母净利润下降"
        swing = AVOID, f"低于二十日均价 {slow:.2f} 元，{weak}"
    elif price > slow and fast > slow and growth > 0 and cash > 0:
        swing = BUY, f"五日均价高于二十日均价，收盘跌破本期二十日均价 {slow:.2f} 元复查"
    elif cash <= 0 or growth <= 0:
        swing = WAIT, "等年内累计经营现金流转正" if cash <= 0 else "等盈利恢复增长"
    else:
        swing = WAIT, f"等股价和五日均价均高于 {slow:.2f} 元"
    revenue, eps = number(fact.get("revenue_growth")), number(fact.get("trailing_eps"))
    if cash <= 0 and growth < 0:
        medium = AVOID, "净利下降且年内累计经营现金流未转正"
    elif cash <= 0:
        medium = WAIT, "等年内累计经营现金流转正，核对回款"
    elif revenue is None or eps is None:
        medium = NONE, "营收同比或滚动每股收益缺失"
    elif min(revenue, growth, eps) <= 0:
        medium = WAIT, "等收入、利润同步增长且滚动盈利为正"
    elif price / eps > 25:
        medium = WAIT, f"估算市盈率 {price/eps:.1f} 倍，超过本规则的 25 倍上限"
    else:
        medium = BUY, f"增收增利、经营现金流为正，估算市盈率 {price/eps:.1f} 倍，若盈利转降或现金流转负则复查"
    result = {5: short, 20: swing, 60: medium}
    for h, (action, _) in result.items():
        if action == BUY:
            if negative:
                result[h] = WAIT, "模型提示风险，先复核原判断"
            elif any("问询" in a["title"] or "立案" in a["title"] for a in news):
                result[h] = WAIT, "近期涉及问询或立案，先核对披露"
            elif price > slow * 1.10:
                result[h] = WAIT, "高于二十日均价逾 10%，暂不追涨"
    return result


def deadlines(calendar, signal):
    session = calendar.date_to_session(signal)
    dates = {}
    for h in (1, 5, 10, 20, 40, 60):
        try:
            dates[h] = calendar.session_offset(session, h).date().isoformat()
        except RequestedSessionOutOfBounds:
            break
    return dates


def comparisons(day, row, quote, fact, news, decisions):
    """Change one input on the original issue date. Never promote a comparison into a call."""
    tags = {h: {} for h in TERMS}
    neutral = dict(row, decision="", score=None, advice="")
    rules = views(day, neutral, quote, fact, news)
    # Do not store arbitrary endpoint names or provider strings from model metadata.
    model = str(row.get("model") or "").lower().split("/")[-1]
    family = re.match(r"^(gpt|deepseek)(?:-|$)", model)
    label = {"gpt": "GPT", "deepseek": "DeepSeek"}.get(family[1] if family else "", "其他或未知模型")
    for h, (action, _) in decisions.items():
        if action == WAIT and rules[h][0] == BUY:
            tags[h]["veto_model"] = label
    ttm = number(fact.get("cash_ttm"))
    if ttm is not None and decisions[20][0] != NONE:
        # The swing rule uses only the sign of cash flow.
        other = views(day, row, quote, dict(fact, cash=ttm), news)[20][0]
        if (decisions[20][0] == BUY) != (other == BUY):
            tags[20]["cash_test"] = "新增" if other == BUY else "剔除"
    return tags


def screened_out(day, calendar, code, row, quote, fact, news):
    """Freeze only the horizons that would have qualified without the model objection."""
    decisions = views(day, row, quote, fact, news)
    tags = comparisons(day, row, quote, fact, news, decisions)
    due = deadlines(calendar, day)
    return [dict(code=code, name=row["name"], term=h, due=due.get(h), cost=COST, version=VERSION,
                 action=WAIT, screened=True, veto_model=tag["veto_model"])
            for h, tag in tags.items() if tag.get("veto_model")]


def propose(day, calendar, codes, analyses, quotes, facts, notices, previous=None, *, ongoing=None):
    due = deadlines(calendar, day)
    old = {(c["code"], c["term"]): "跟踪" if c.get("overlap_of") else c["action"]
           for c in (previous or {}).get("calls", [])
           if previous.get("published") is True and c.get("version") == VERSION and c.get("confirmed_at")}
    proposals = []
    for c in codes:
        row = analyses[c]
        q = quotes.get(c, {})
        fact = facts.get(c, {})
        news = notices.get(c, []) if notices is not None else None
        decisions = views(day, row, q, fact, news)
        tags = comparisons(day, row, q, fact, news, decisions)
        labels = {h: action for h, (action, _) in decisions.items()}
        for h, action in labels.items():
            prior = (ongoing or {}).get((c, h))
            if action == BUY and prior:
                origin, original = prior
                tags[h]["overlap_of"] = origin
                labels[h] = "跟踪" if original else "观察"
                if original:
                    level = original.get("check", {})
                    reason = f"沿用{origin[5:]}试买，不加仓"
                    if level.get("verified") and level.get("level"):
                        reason += f"，原复查价{level['level']:.2f}元"
                    elif level.get("verified") and level.get("period"):
                        reason += "，等新财报复查盈利和现金流"
                    decisions[h] = BUY, reason
                else:
                    decisions[h] = BUY, "原试买已到期，重叠信号仍在延续，等新信号"
        summary = "　".join(f"{TERMS[h]}{action}" for h, action in labels.items())
        mark = f"{c}　{summary}"
        lines = []
        for h, (action, reason) in decisions.items():
            stamp = due.get(h)
            when = " · " + stamp[5:] if stamp else " · 到期日待核"
            before = old.get((c, h))
            direction = f"{before} → {action}" if before and action != before else action
            if tags[h].get("overlap_of"):
                # Retain the independent rule horizon for the comparison only.
                original = ongoing[c, h][1]
                end = original.get("due") if original else None
                when = " · " + end[5:] if end else (" · 到期日待核" if original else "")
                direction = labels[h]
            lines.append(f"{TERMS[h]} {h}日{when} · {direction}　{reason}")
            if action != NONE:
                if action == BUY and not tags[h].get("overlap_of"):
                    check = {"line": lines[-1]}
                    if h == 60:
                        check["period"] = fact["period"]
                    else:
                        # Compare against the actual price printed in the issue, rounded to a cent.
                        level = q["low"] if h == 5 else q["ma20"]
                        check["level"] = float(f"{level:.2f}")
                    tags[h]["check"] = check
                proposals.append(dict(code=c, name=row["name"], term=h, action=action, why=reason,
                                      price=q.get("price"), risk=row.get("risk"), watch=row.get("watch"),
                                      cost=COST, version=VERSION, mark=mark, due=stamp, **tags[h]))
        row.update(plan=summary, plan_mark=mark, plan_lines=lines)
        row["directions"] = labels
    return proposals


def bind_delivery(record, receipt):
    """Use the receipt, not the draft timestamp. Edited deliveries do not validate a draft call."""
    # Message IDs recovered from history prove the issue was sent but not the exact advice text.
    if record.get("published") is not True or not receipt or receipt.get("edited") or receipt.get("recovered"):
        return

    def strings(item):
        if isinstance(item, dict):
            for value in item.values():
                yield from strings(value)
        elif isinstance(item, list):
            for value in item:
                yield from strings(value)
        elif isinstance(item, str):
            yield item

    cards = set(strings(receipt.get("cards", [])))
    # The last pre-send scan can add linked notices after the draft has been saved.
    if "notice_ids" in record and receipt.get("confirmed_at"):
        links = {m for value in cards for m in re.findall(
            r"https://data\.eastmoney\.com/notices/detail/\d{6}/(AN\d+)\.html", value)}
        record["notice_ids"] = sorted(set(record["notice_ids"]) | links)
    lines = {line for text in cards for line in text.splitlines()}
    for event_call in record.get("annual_events", []):
        if event_call["mark"] in cards and event_call["horizons"]["line"] in lines and receipt.get("confirmed_at"):
            event_call["confirmed_at"] = receipt["confirmed_at"]
    trial = record.get("rank_trial")
    if trial and trial.get("mark") in cards and receipt.get("confirmed_at"):
        trial["confirmed_at"] = receipt["confirmed_at"]
    for item in record.get("observations", []):
        if item.get("mark") in cards and receipt.get("confirmed_at"):
            item["confirmed_at"] = receipt["confirmed_at"]
    for call in record.get("calls", []) + record.get("ranges", []) + record.get("screened", []):
        if call.get("mark") in cards and receipt.get("confirmed_at"):
            call["confirmed_at"] = receipt["confirmed_at"]
            if call.get("check") and call["check"]["line"] in lines:
                call["check"]["verified"] = True
            if call.get("evidence_line") in lines and call.get("action") == BUY:
                call["evidence_confirmed"] = True
            window = call.get("horizons")
            if window and window["line"] in lines and call.get("check", {}).get("verified"):
                window["verified"] = True
            swing = call.get("swing_risk")
            if swing and swing["line"] in lines and call.get("check", {}).get("verified"):
                swing["verified"] = True
            ten = call.get("ten")
            if ten and ten["line"] in lines and call.get("check", {}).get("verified"):
                ten["verified"] = True


def timely(call, signal, start):
    try:
        stamp = datetime.fromisoformat(call["confirmed_at"])
        if stamp.tzinfo is None:
            return False
        local = stamp.astimezone(TZ)
        return (datetime.combine(date.fromisoformat(signal), time(15), TZ) <= local
                < datetime.combine(date.fromisoformat(start), time(9, 15), TZ))
    except (ValueError, TypeError, KeyError):
        return False


def exit_comparison(call, bars, sessions):
    """Fixed trial at the next open after a close breach. Leave the published horizon intact."""
    check = call.get("check") or {}
    first = check.get("first")
    if (call.get("action") != BUY or call.get("term") not in (5, 20)
            or not check.get("verified") or first not in sessions[:-1]):
        return {}
    next_day = sessions[sessions.index(first)+1]
    op, _, high, low = bars[next_day][:4]
    if high == low or not check.get("signal_close") or not check.get("first_close"):
        return {}
    # Tencent cash-dividend adjustments can shift both closes by a constant amount.
    signal_bar = bars.get(check["signal"])
    if not signal_bar:
        return {}
    original_shift = check["signal_close"] - signal_bar[1]
    breach_shift = check["first_close"] - bars[first][1]
    if abs(original_shift - breach_shift) > .001:
        return {}
    spread = 100 * (op - bars[sessions[-1]][1]) / bars[sessions[0]][0]
    return dict(exit_gap=spread, exit_day=next_day)


def settled_result(call, bars, index, sessions):
    """Score a fixed-horizon call even when it is later revised. Returns use percentage points."""
    prices = paper(bars, index, sessions)
    if not prices:
        return None
    gross = prices["return_pct"]
    net = gross - call["cost"]
    excess = net - prices["benchmark"]
    win = net > 1e-9 and excess > 1e-9
    action = call["action"]
    if action == BUY:
        if win:
            verdict = "命中"
        elif abs(net) <= 1e-9:
            verdict = "净收益持平"
        else:
            verdict = "亏损" if net < 0 else "盈利但未跑赢"
    elif action == AVOID:
        verdict = "避开下跌" if gross < 0 else ("错过上涨" if gross > 0 else "持平")
    else:
        verdict = "错过机会" if win else ("避开下跌" if gross < 0 else "未同时盈利并跑赢")
    return dict(gross=gross, net=net, alpha=excess, benchmark=prices["benchmark"], win=win,
                verdict=verdict, drawdown=prices["drawdown"], start=sessions[0], end=sessions[-1],
                open=prices["entry_open"], close=prices["exit_close"], **exit_comparison(call, bars, sessions))


def event(signal, call):
    r = call["result"]
    outcome = (f"净{r['net']:+.2f}%，超额{r['alpha']:+.2f}个百分点" if call["action"] == BUY
               else f"同期股价{r['gross']:+.2f}%")
    if call.get("veto_model") or call.get("cash_test"):
        tag = (call["veto_model"] + "单独拦下" if call.get("veto_model")
               else "按近12个月经营现金流会" + call["cash_test"])
        outcome += f" · {tag}的试买"
        if call["action"] != BUY:
            outcome += f"若执行，净{r['net']:+.2f}%，超额{r['alpha']:+.2f}个百分点"
    check = call.get("check") or {}
    if check.get("first"):
        outcome += f" · {check['first'][5:]} 触发原复查条件"
    if "exit_gap" in r:
        outcome += f" · 假设{r['exit_day'][5:]}开盘退出，相对持有到期{r['exit_gap']:+.2f}个百分点"
    return (f"{signal[5:]}建议 · {call['name']} · {call['term']}日{call['action']} · {r['verdict']} · "
            f"{r['start'][5:]} 至 {r['end'][5:]} "
            f"{outcome} · 最大回撤{r['drawdown']:.2f}%｜原依据 {call['why']}")


def matched_comparison(records, term, incomplete):
    """Same signal dates only. Give each complete date equal weight."""
    groups = {}
    for stamp, call in records:
        if call["term"] == term and (stamp, term) not in incomplete:
            sides = groups.setdefault(stamp, ([], []))
            sides[0 if call["action"] == BUY else 1].append(call["result"]["gross"])
    spreads = [mean(buy)-mean(rest) for buy, rest in groups.values() if buy and rest]
    if spreads:
        gap = mean(spreads)
        relation = "领先" if gap > 0 else "落后" if gap < 0 else "持平"
        return (f"{TERMS[term]}同日对照 · {len(spreads)}期 · 试买组平均{relation}"
                f"{abs(gap):.2f}个百分点 · 优于观望和回避组{sum(x > 0 for x in spreads)}期"
                + (" · 样本少" if len(spreads) < 10 else ""))
    return None


def comparison_scores(records, incomplete):
    """Count the return of the hypothetical buy on each differing, fully priced episode."""
    groups = {}
    for stamp, call in records:
        term = call["term"]
        if (stamp, term) in incomplete:
            continue
        if call.get("veto_model"):
            label = call["veto_model"] + "单独拦下"
        elif call.get("cash_test"):
            label = "近12个月经营现金流会" + call["cash_test"]
        else:
            continue
        groups.setdefault((term, label), []).append((stamp, call))
    for (term, label), pairs in sorted(groups.items()):
        dates = len({s for s, _ in pairs})
        calls = [c for _, c in pairs]
        stocks = {c["code"] for c in calls}
        alpha = mean(c["result"]["alpha"] for c in calls)
        net = mean(c["result"]["net"] for c in calls)
        line = (f"对照 · {label}的{term}日试买 · {dates}期{len(stocks)}股{len(calls)}笔"
                f" · 若买入，净亏{sum(c['result']['net'] < -1e-9 for c in calls)}笔"
                f"、盈利且跑赢{sum(c['result']['win'] for c in calls)}笔"
                f" · 平均净收益{net:+.2f}% · 平均超额{alpha:+.2f}个百分点")
        line += contribution_check(calls)
        yield line + (" · 样本少" if dates < 10 or len(stocks) < 3 else "")


def contribution_check(calls):
    """Recompute the mean after removing every observation of the largest contributor."""
    totals = {}
    for call in calls:
        code = call["code"]
        totals[code] = totals.get(code, 0) + call["result"]["alpha"]
    if len(totals) < 2:
        return ""
    top = max(totals, key=totals.get)
    name = next(c["name"] for c in calls if c["code"] == top)
    rest = mean(c["result"]["alpha"] for c in calls if c["code"] != top)
    return f" · 剔除贡献最高的{name}后{rest:+.2f}个百分点"


def overlap_comparison(records, incomplete):
    """Summarize first trials and keep distinct overlapping signals as a separate benchmark."""
    def score(group):
        alpha = mean(c["result"]["alpha"] for c in group)
        hits = sum(c["result"]["win"] for c in group)
        return f"命中{hits}/{len(group)}，平均超额{alpha:+.2f}个百分点"

    for term in TERMS:
        pairs = [(s, c) for s, c in records if c["term"] == term and c["action"] == BUY
                 and (s, term) not in incomplete and not c.get("screened")]
        first = [c for _, c in pairs if not c.get("overlap_of")]
        if not first:
            continue
        typical = median(c["result"]["alpha"] for c in first)
        line = f"{term}日模拟试买 · 首笔{score(first)}，超额中位数{typical:+.2f}个百分点"
        line += contribution_check(first)
        if len(pairs) > len(first):
            line += f" · 含重叠信号{score([c for _, c in pairs])} · 重叠{len(pairs)-len(first)}笔，仅作对照"
        if len({s for s, c in pairs if not c.get("overlap_of")}) < 10 or len({c["code"] for c in first}) < 3:
            line += " · 样本少"
        yield line


def summarize(records, incomplete=()):
    lines = []
    for term, title in TERMS.items():
        for scope in ("自选", "候选", None):
            group = [(s, c) for s, c in records if c.get("scope") == scope]
            contrast = matched_comparison(group, term, incomplete)
            if contrast:
                lines.append((scope or "未分类") + " · " + contrast)
        for action in (BUY, AVOID, WAIT):
            pairs = [(s, c["result"]) for s, c in records if c["term"] == term and c["action"] == action]
            if not pairs:
                continue
            rs = [r for _, r in pairs]
            n = len(rs)
            dates = len({s for s, _ in pairs})
            tag = f"{title}{term}日 · {action} · {dates}期{n}笔"
            if action == BUY:
                rate = sum(r["win"] for r in rs)
                detail = (f"命中{rate}/{n}（{100*rate/n:.0f}%） · 平均净收益{mean(r['net'] for r in rs):+.2f}%"
                          f" · 平均超额{mean(r['alpha'] for r in rs):+.2f}个百分点"
                          f" · 最差回撤{min(r['drawdown'] for r in rs):.2f}%")
            elif action == AVOID:
                detail = (f"避开下跌{sum(r['gross'] < 0 for r in rs)}/{n}"
                          f" · 错过上涨{sum(r['gross'] > 0 for r in rs)}次")
            else:
                detail = f"错过盈利且跑赢的机会{sum(r['win'] for r in rs)}/{n} · 躲过下跌{sum(r['gross'] < 0 for r in rs)}次"
            lines.append(f"{tag} · {detail}" + (" · 样本少" if dates < 10 else ""))
        gaps = [c["result"]["exit_gap"] for s, c in records if c["term"] == term
                and "exit_gap" in c["result"] and (s, term) not in incomplete]
        if gaps:
            lines.append(f"{title}复查价对照 · 首次收盘跌破后次日开盘退出，优于持有到期{sum(x > 1e-9 for x in gaps)}/{len(gaps)}笔"
                         f" · 平均差{mean(gaps):+.2f}个百分点" + (" · 样本少" if len(gaps) < 10 else ""))
    lines.extend(comparison_scores(records, incomplete))
    return lines


def adjusted(code, end):
    return daily(code, end, adjusted=True)


def review_condition(call, signal, day, calendar, start, bars, fact):
    """Monitor a published condition without changing the call or assuming an early exit."""
    check = call["check"]
    end = min(day, call.get("due") or day)
    tag = f"{call['name']} · {signal[5:]} {TERMS[call['term']]}试买"
    if call["term"] == 60:
        period = fact.get("period")
        if not period or period <= check["period"] or not period <= (fact.get("notice") or "") <= end:
            return None
        growth, cash = number(fact.get("profit_growth")), number(fact.get("cash"))
        alerts = []
        if growth is not None and growth < 0:
            alerts.append(f"归母净利同比{growth:+.1f}%")
        if cash is not None and cash < 0:
            alerts.append(f"每股经营现金流{cash:.2f}元")
        if not alerts or check.get("reviewed_period") == period:
            return None
        check["reviewed_period"] = period
        check.setdefault("first", fact["notice"])
        return f"{tag} · {period} 财报触发复查 · " + "，".join(alerts)

    if fact.get("price_conflict") or not bars or start > end:
        return None
    level = check["level"]
    changes = []
    for stamp in calendar.sessions_in_range(start, end):
        d = stamp.date().isoformat()
        if d <= check.get("through", ""):
            continue
        bar = bars.get(d)
        # Do not call a later crossing the first one across missing observations.
        if not bar or len(bar) < 4 or (number(bar[1]) or 0) <= 0 or (d == start and bar[2] == bar[3]):
            break
        below = bar[1] < level
        if below != check.get("below", False):
            if "first" not in check:
                check.update(first=d, first_close=bar[1], signal=signal, signal_close=call["price"])
            change = "首次跌破" if d == check["first"] else "再次跌破" if below else "收复"
            changes.append(f"{d[5:]} 收盘{bar[1]:.2f}元{change}")
        check.update(through=d, below=below)
    if changes:
        summary = "，".join(changes if len(changes) <= 2 else [changes[0], changes[-1]])
        return f"{tag} · 原复查价{level:.2f}元 · {summary}"
    return None


def review_calls(history, day, calendar, index, fetch=adjusted, *, bars=None, facts=None, ongoing=None,
                 monitored=None):
    """Track direction changes separately from the first open trial per security and term."""
    active, due, records, events = {}, [], [], []
    trials = {}
    busy, ten_due, paired = {}, [], []
    allocations = {}
    windows, window_due, report_due = {}, [], []
    waiting = 0
    screened_waiting = 0
    screened_events = []
    checkpoints = []
    alerts = []
    unchecked = set()
    for signal, record in sorted(history.items()):
        if signal >= day or record.get("published") is not True:
            continue
        observations = record.get("calls", []) + record.get("screened", [])
        if not observations and not record.get("annual_events"):
            continue
        limits = deadlines(calendar, signal)
        if 1 not in limits:
            waiting += sum(bool(c.get("confirmed_at")) for c in record.get("calls", []))
            screened_waiting += sum(bool(c.get("confirmed_at")) for c in record.get("screened", []))
            continue
        if limits.get(40) and limits[40] <= day:
            for report in record.get("annual_events", []):
                if timely(report, signal, limits[1]):
                    report_due.append((signal, report, limits[1], limits[40]))
        for c in observations:
            if c.get("version") != VERSION or not timely(c, signal, limits[1]):
                continue
            key = c["code"], c["term"], bool(c.get("screened"))
            prior = active.get(key)
            if c.get("repeat"):
                continue
            if prior and prior["action"] == c["action"] and (not prior.get("due") or prior["due"] > signal):
                c["repeat"] = True
                continue
            active[key] = c
            if not c.get("due"):
                c["due"] = limits.get(c["term"])
            if not c.get("screened"):
                if c["code"] in record.get("watch", {}):
                    c["scope"] = "自选"
                elif any(p["code"] == c["code"] for p in record.get("picks", [])):
                    c["scope"] = "候选"
                if c["action"] == BUY:
                    origin, first = trials.get(key, (None, None))
                    if first and (not first["due"] or first["due"] > signal):
                        c.setdefault("overlap_of", origin)
                    elif not c.get("overlap_of"):
                        trials[key] = signal, c
                        if monitored is not None and not c.get("result") and (not c["due"] or day <= c["due"]):
                            monitored.append((signal, c))
                        code = c["code"]
                        if (c["term"] == 5 and (c.get("horizons") or {}).get("verified")
                                and windows.get(code, "") <= signal):
                            windows[code] = limits.get(40, "9999-12-31")
                            if windows[code] <= day:
                                window_due.append((signal, c, limits[1], windows[code]))
                        trial = c.get("ten") or {}
                        if (c["term"] == 5 and trial.get("verified")
                                and (trial.get("keep") is not None or trial.get("risk"))
                                and busy.get(c["code"], "") <= signal):
                            end = limits.get(10)
                            busy[c["code"]] = end or "9999-12-31"
                            allocations[c["code"]] = trial
                            if end and end <= day:
                                if trial.get("result"):
                                    paired.append((signal, trial))
                                else:
                                    ten_due.append((signal, c, limits[1], end))
            if (c["action"] == BUY and not c.get("result") and not c.get("screened") and not c.get("overlap_of")
                    and (c.get("check") or {}).get("verified") and (not c["due"] or day <= c["due"])):
                code = c["code"]
                line = review_condition(c, signal, day, calendar, limits[1], (bars or {}).get(code, {}),
                                        (facts or {}).get(code, {}))
                if line:
                    alerts.append(line)
                fact = (facts or {}).get(code, {})
                if c["term"] == 60:
                    if (not fact.get("period") or not fact.get("notice")
                            or any(number(fact.get(k)) is None for k in ("profit_growth", "cash"))):
                        unchecked.add(c["name"] + "财报")
                elif c["check"].get("through") != day:
                    unchecked.add(c["name"] + "收盘价")
            if not c["due"] or c["due"] > day:
                if c.get("overlap_of"):
                    continue
                if c.get("screened"):
                    screened_waiting += 1
                    continue
                waiting += 1
                if c["term"] == 60 and c["action"] == BUY:
                    dates = calendar.sessions_in_range(limits[1], day)
                    if 20 < len(dates) < 60 and len(dates) % 5 == 0:
                        checkpoints.append((signal, c, [d.date().isoformat() for d in dates]))
                continue
            if c.get("result"):
                records.append((signal, c))
                continue
            due.append((signal, c, limits[1]))
    if ongoing is not None:
        for code, limit in windows.items():
            if limit > day:
                ongoing[code, 40] = limit, None
        for code, limit in busy.items():
            if limit > day:
                ongoing[code, 10] = limit, allocations[code]
        for key, last in active.items():
            if key[2]:
                continue
            origin, first = trials.get(key, (None, None))
            if first and (not first["due"] or first["due"] > day):
                ongoing[key[:2]] = origin, first
            elif last.get("overlap_of") and (not last["due"] or last["due"] > day):
                ongoing[key[:2]] = last["overlap_of"], None
    # Give delivered calls priority. A legacy comparison cannot displace a live review.
    requests = [(c["code"], c["due"]) for _, c, _ in reversed(due)
                if not c.get("screened") and not c.get("overlap_of")]
    requests.extend((c["code"], c["due"]) for _, c, _ in reversed(due) if c.get("screened"))
    requests.extend((c["code"], day) for _, c, _ in checkpoints)
    requests.extend((c["code"], c["due"]) for _, c, _ in reversed(due) if c.get("overlap_of"))
    requests.extend((c["code"], end) for _, c, _, end in reversed(ten_due))
    requests.extend((c["code"], end) for _, c, _, end in reversed(window_due + report_due)
                    if not c["horizons"].get("results"))
    jobs = list(dict.fromkeys(requests))[:32]
    progress = []
    with ThreadPoolExecutor(max_workers=5) as pool:
        tasks = {k: pool.submit(optional, fetch, *k, default={}) for k in jobs}
        for signal, c, start in due:
            task = tasks.get((c["code"], c["due"]))
            if not task:
                continue
            sessions = [s.date().isoformat() for s in calendar.sessions_in_range(start, c["due"])]
            if len(sessions) != c["term"]:
                continue
            result = settled_result(c, task.result() or {}, index, sessions)
            if result:
                c["result"] = result
                c["scored_on"] = day
                records.append((signal, c))
                if c.get("screened"):
                    screened_events.append(f"{signal[5:]} {c['name']} · {c['veto_model']}未选 · {c['term']}日"
                                           f" · 若买入净{result['net']:+.2f}% · 超额{result['alpha']:+.2f}个百分点"
                                           f" · 最大回撤{result['drawdown']:.2f}%")
                elif not c.get("overlap_of"):
                    events.append(event(signal, c))
        for signal, c, start, end in ten_due:
            task = tasks.get((c["code"], end))
            dates = [s.date().isoformat() for s in calendar.sessions_in_range(start, end)]
            if task and len(dates) == 10:
                result = settled_result(dict(c, term=10), task.result() or {}, index, dates)
                if result:
                    trial = c["ten"]
                    trial.update(result=result, scored_on=day)
                    paired.append((signal, trial))
                    label = "保留" if trial["keep"] else "跳过" if trial["keep"] is False else "经营待核"
                    if trial.get("risk"):
                        trial["early"] = early_exit(task.result(), index, dates, c["cost"])
                        label += f" · 风控模拟投入{trial['risk']['weight']:.0%}"
                    events.append(f"{signal[5:]} {c['name']} · 10日模拟{label} · 原试买净{result['net']:+.2f}%"
                                  f" · 超额{result['alpha']:+.2f}个百分点")
        for signal, c, start, end in window_due + report_due:
            task = tasks.get((c["code"], end))
            if not task or c["horizons"].get("results"):
                continue
            dates = [s.date().isoformat() for s in calendar.sessions_in_range(start, end)]
            # The filing study has no buy direction. Keep it out of the official scorecard.
            results = horizons.settle(dict(c, action=c.get("action", WAIT)), dates, task.result() or {},
                                      index, settled_result)
            if results:
                c["horizons"].update(results=results, scored_on=day)
                line = " / ".join(f"{v['net']:+.2f}%" for v in results.values())
                label = "年报观察" if "period" in c["horizons"] else "同起点"
                events.append(f"{signal[5:]} {c['name']} · {label}10/20/40日模拟净收益 {line}")
        for signal, c, dates in checkpoints:
            task = tasks.get((c["code"], day))
            prices = paper(task.result() or {}, index, dates) if task else None
            if prices:
                net = prices["return_pct"] - c["cost"]
                progress.append(f"{signal[5:]} {c['name']} · 中线试买第{len(dates)}/60日 · 未结算"
                                f" · 暂估净{net:+.2f}% · 超额{net-prices['benchmark']:+.2f}个百分点"
                                f" · 最大回撤{prices['drawdown']:.2f}%")
    formal = [(s, c) for s, c in records if not c.get("screened") and not c.get("overlap_of")]
    screened = [(s, c) for s, c in records if c.get("screened")]
    missing = [(s, c["term"]) for s, c, _ in due if not c.get("result")
               and not c.get("screened") and not c.get("overlap_of")]
    unpriced = {(s, c["term"]) for s, c, _ in due if not c.get("result") and c["action"] == BUY}
    gaps = [(s, c["term"]) for s, c, _ in due if not c.get("result") and c.get("screened")]
    audit = screened_events + list(comparison_scores(screened, set(gaps)))
    if screened or screened_waiting or gaps:
        audit.insert(0, f"未入选对照 · 已评{len(screened)}笔 · 跟踪{screened_waiting}笔 · 待补{len(gaps)}笔"
                     " · 只看模型单独拦下的机会，不计入正式建议。汇总只含同日同期限已全部结算的记录。")
    pending = {s for s, c, _, _ in ten_due if not c["ten"].get("result")}
    return dict(changes=events, scores=progress + summarize(formal, set(missing)), waiting=waiting,
                missing=len(missing), guide=GUIDE, count=len(formal), screened=audit, alerts=alerts,
                unchecked=sorted(unchecked), comparison=list(overlap_comparison(records, unpriced))
                + list(trial_results(formal, unpriced)) + earnings_summary(paired, pending)
                + risk_summary(paired, pending) + swing_summary(formal, unpriced)
                + horizons.summary(window_due) + horizons.annual_summary(report_due))
