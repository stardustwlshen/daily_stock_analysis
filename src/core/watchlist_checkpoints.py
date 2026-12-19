"""Low-cost follow-up observations. This module has no account or execution path."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time

from src.core.watchlist_data import INDEX, TZ, announcements, get, optional, symbol
from src.core.watchlist_intraday import bar
from src.core.watchlist_paper import cents, money
from src.core.watchlist_tracking import RISK

FOLLOW = "watchlist-checkpoints-v1"
HOURS = (11, 13, 14)


def reference(prev, state, orders, names, prices, quotes, notices):
    """Reuse exactly the levels and cross-checked quotes of the first observation."""
    watch = {}
    for code in [INDEX, *names]:
        quote = quotes.get(code)
        if not quote or prev not in prices.get(code, {}):
            continue
        levels = state["B"]["holdings"].get(code) or state["A"]["holdings"].get(code) or orders.get(code, {})
        watch[code] = dict(name=names.get(code, "沪深300"), last=cents(prices[code][prev][1]),
                           op=quote["op"], first=quote["close"],
                           levels={k: levels[k] for k in ("floor", "cap", "target", "stop") if k in levels})
    seen = [a["id"] for group in (notices or {}).values() for a in group if RISK.search(a["title"])]
    return dict(prev=prev, watch=watch, notices=seen, expected=len(names))


def read_price(code, day, prev, base, hour):
    rows = get("https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData",
               symbol=symbol(code), scale=30, ma="no", datalen=24)
    if (abs(bar(rows, prev + " 15:00:00")[1] - base["last"]) > 1
            or abs(bar(rows, day + " 10:00:00")[0] - base["op"]) > 1
            or abs(bar(rows, day + " 10:30:00")[1] - base["first"]) > 1):
        return None
    return bar(rows, f"{day} {hour}:30:00")[1]


def condition(price, levels, gain, index):
    if levels.get("cap"):
        if price < levels["stop"]:
            return "stop", f"低于复查价 {money(levels['stop'])}，等收盘确认是否退出"
        if price > levels["target"]:
            return "target", f"越过止盈价 {money(levels['target'])}，晚报核对是否成交"
        if price < levels["floor"]:
            return "below", f"跌破买区下沿 {money(levels['floor'])}，暂缓新增"
    if index is not None and gain <= -2 and gain - index <= -2:
        return "weak", f"落后沪深300 {index - gain:.2f} 个百分点，暂停追价"
    if levels.get("cap") and price <= levels["cap"]:
        return "inside", f"进入 {money(levels['floor'])}–{money(levels['cap'])} 元观察区，勿重复挂单"
    return "normal", ""


def observe(day, hour, base, old):
    """Compare only completed 30-minute bars. No interpolation or repeated alerts."""
    if hour not in HOURS:
        raise ValueError("Invalid checkpoint")
    if not old or old.get("day") != day:
        old = {}
    watch = base["watch"]
    names = [c for c in watch if c != INDEX]
    since = datetime.combine(datetime.fromisoformat(day).date(), time(10, 30), TZ)
    until = since.replace(hour=hour)
    with ThreadPoolExecutor(max_workers=6) as pool:
        jobs = {c: pool.submit(optional, read_price, c, day, base["prev"], row, hour)
                for c, row in watch.items()}
        news = optional(announcements, names, since, until)
        prices = {c: job.result() for c, job in jobs.items()}
        # Retry only missing public data once, never repeat a good quote or any delivery.
        pending = {c: pool.submit(optional, read_price, c, day, base["prev"], watch[c], hour)
                   for c, value in prices.items() if value is None}
        if news is None:
            news = optional(announcements, names, since, until)
        prices.update({c: job.result() for c, job in pending.items()})
    prior = dict(old.get("states", {}))
    seen = set(base["notices"]) | set(old.get("notices", []))
    events = []
    current = prices.get(INDEX)
    benchmark = 100 * (current / watch[INDEX]["last"] - 1) if current else None
    first = 100 * (watch[INDEX]["first"] / watch[INDEX]["last"] - 1) if INDEX in watch else None
    for code in names:
        row, price = watch[code], prices.get(code)
        label = code if row["name"] == code else row["name"] + " " + code
        risk = [n for n in (news or {}).get(code, []) if n["id"] not in seen and RISK.search(n["title"])]
        seen.update(n["id"] for n in risk)
        if risk:
            events.append(f"{label} · 新增风险披露，暂停新增并核对原文。{risk[0]['title'][:42]}")
        if not price:
            continue
        gain = 100 * (price / row["last"] - 1)
        before = prior.get(code) or condition(row["first"], row["levels"],
                                              100 * (row["first"] / row["last"] - 1), first)[0]
        status, reason = condition(price, row["levels"], gain, benchmark)
        if benchmark is None and before == "weak" and status in ("inside", "normal"):
            # An unavailable index cannot prove relative strength recovered.
            continue
        if status == "normal" and before in ("stop", "below", "weak"):
            reason = "此前的弱势条件已解除，等收盘复核"
        if status == "normal" and before == "inside":
            reason = "已离开观察区，不追涨"
        if status == "inside" and (news is None or any(RISK.search(n["title"]) for n in news.get(code, []))):
            reason = "价格在观察区内，公告风险待核，暂停新增"
        message = f"{label}　{money(price)} 元 {gain:+.2f}% · {reason or '沿用原计划'}"
        if status != before and reason and not risk:
            events.append(message)
        prior[code] = status
    checks = list(old.get("checks", []))
    checks.append(dict(hour=hour, valid=sum(bool(prices.get(c)) for c in names), total=base["expected"],
                       index=benchmark, news=news is not None, events=events))
    return dict(day=day, hour=hour, checks=checks, states=prior, notices=sorted(seen),
                prices=prices, events=events)


def close_note(snapshot):
    if not snapshot or not snapshot.get("checks"):
        return ""
    checks = snapshot["checks"]
    valid = sum(c["total"] > 0 and c["valid"] == c["total"] and c["index"] is not None and c["news"]
                for c in checks)
    changes = [f"{c['hour']}:30 {s}" for c in checks for s in c["events"]]
    label = f"补充观察 {valid}/{len(HOURS)} 次数据齐全"
    if valid < len(HOURS):
        labels = []
        for h in HOURS:
            row = next((c for c in checks if c["hour"] == h), None)
            if not row:
                labels.append(f"{h}:30 未核")
            else:
                gaps = []
                if row["valid"] < row["total"] or not row["total"]:
                    gaps.append("个股")
                if row["index"] is None:
                    gaps.append("指数")
                if not row["news"]:
                    gaps.append("公告")
                if gaps:
                    labels.append(f"{h}:30 {'、'.join(gaps)}待核")
        label += " · " + "，".join(labels)
    if changes:
        label += f" · 记录 {len(changes)} 项变化\n" + "\n".join(changes[-3:])
    return label
