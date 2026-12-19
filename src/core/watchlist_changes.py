"""What changed since a confirmed close report, using the same dated evidence as the digest."""
from datetime import date
import re

from src.core.watchlist_data import number
from src.core.watchlist_tracking import MATERIAL, RISK


def filing_question(title):
    """Make the next thing to verify explicit without inferring an outcome from the headline."""
    if RISK.search(title):
        return "先读公告原文，核对影响范围和后续安排"
    for pattern, question in (
        ("延期.*问询|问询.*延期", "跟踪延期后的回复时间和未答复的问题"),
        ("问询|立案|处罚", "核对监管关注的问题及公司回复依据"),
        ("员工持股", "核对实际购买数量、资金来源和锁定期"),
        ("权益变动", "核对变动前后的持股比例和表决权"),
        ("回购", "核对已回购数量、金额和计划完成比例"),
        ("合同|中标|订单", "核实签约、履约时间和收入确认条件"),
        ("收购|重组", "核对交易估值、付款安排和审批进度"),
        ("关联交易", "区分预计额度和实际发生额"),
        ("减持|增持", "区分计划数量和实际成交数量"),
        ("分派|分红", "核对股权登记日和除权除息日"),
        ("业绩|季度报告|年度报告|季报|会计估计", "核对扣非利润、经营现金流和口径变化"),
        ("债券|可转债", "核对实际融资成本和到期偿还安排"),
    ):
        if re.search(pattern, title):
            return question
    return "核对生效条件和时间"


def financial_change(previous, fact):
    old, new = previous.get("period"), fact.get("period")
    if not old or not new or new < old:
        return ""
    moves = []
    for key, title, fmt, unit in (("profit_growth", "归母净利同比", "+.1f", "%"),
                                  ("revenue_growth", "营收同比", "+.1f", "%"),
                                  ("cash", "累计每股经营现金流", "+.2f", "元")):
        a, b = number(previous.get(key)), number(fact.get(key))
        if a is None or b is None or format(a, fmt) == format(b, fmt):
            continue
        if key == "cash" and old != new and (a > 0) == (b > 0):
            continue
        moves.append(f"{title}{a:{fmt}}{unit} → {b:{fmt}}{unit}")
    if old == new and not moves:
        return ""
    label = f"{old} → {new}" if old != new else f"{new} 同期数据有变，核对口径"
    return "，".join([label, *moves])


def pending_alerts(day, history):
    """Recover recent condition changes if an intervening draft was not delivered."""
    missed = []
    for stamp, rec in sorted(history.items(), reverse=True):
        if stamp >= day:
            continue
        if rec.get("published") is not False or (date.fromisoformat(day) - date.fromisoformat(stamp)).days > 7:
            break
        missed.extend(dict(title=f"{stamp[5:]} 复查补记", text=line) for line in rec.get("alerts", []))
    return missed


def changes(day, history, names, facts, notices):
    """Persist IDs separately from the pre-delivery check. Drafts never consume an update."""
    seen, previous, since, gaps = set(), {}, {}, {}
    for stamp, rec in sorted(history.items(), reverse=True):
        if stamp >= day or rec.get("published") is not True:
            continue
        for code, fact in rec.get("financials", {}).items():
            if fact.get("period"):
                previous.setdefault(code, fact)
        if (date.fromisoformat(day) - date.fromisoformat(stamp)).days > 14:
            continue
        seen.update(rec.get("notice_ids", []))
        seen.update(rec.get("refresh", {}).get("seen", []))
        for code in rec.get("notice_gaps", []):
            gaps[code] = stamp
        checked = rec.get("notice_checked", [*rec.get("watch", {}), *(p["code"] for p in rec.get("picks", []))])
        for code in checked:
            since.setdefault(code, stamp)
    rows = []
    ids = set()
    missing = []
    for code, name in names.items():
        fact = facts.get(code, {})
        change = financial_change(previous.get(code, {}), fact)
        if change:
            rows.append(dict(rank=1, title=f"{name} · 财报更新", text=change,
                             url=(fact.get("report") or {}).get("url")))
        news = notices.get(code, []) if notices is not None else None
        if news is None:
            missing.append(name)
            continue
        for a in news:
            if not a.get("date") or a["date"] > day or not a.get("id"):
                continue
            ids.add(a["id"])
            if a["id"] in seen or a["date"] < since.get(code, gaps.get(code, day)):
                continue
            title = a.get("title") or ""
            risk = RISK.search(title)
            if not (risk or MATERIAL.search(title) or re.search("关联交易|会计估计|处罚|增持|回购|重组|员工持股", title)):
                continue
            rows.append(dict(rank=0 if risk else 2, title=f"{name} · {a.get('time') or a['date']}",
                             text=title.removeprefix(name + ":").removeprefix(name + "："),
                             question=filing_question(title), url=a.get("url")))
    if missing:
        who = "、".join(missing[:3]) + (f"等{len(missing)}只" if len(missing) > 3 else "")
        rows.append(dict(rank=1, title="公告待核", text=f"{who}本期公告数据不全，暂无法确认新进展"))
    return sorted(rows, key=lambda item: item["rank"]), sorted(ids)
