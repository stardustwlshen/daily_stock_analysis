"""Optional cross-checks of dated, consolidated financial statements for the watchlist."""
import math
import re
from datetime import date

TABLES = ("CASHFLOW", "INCOME", "BALANCE")
QUARTERS = ("03-31", "06-30", "09-30", "12-31")


def filing_link(fact, code, day, rows):
    """Match a full filing by security, fiscal period, publication date and attachment ID."""
    period = fact.get("period", "")
    stamp = fact.get("notice", "")
    if not period or not stamp or not period <= stamp <= day or period[5:] not in QUARTERS:
        return None
    q = QUARTERS.index(period[5:])
    pattern = (r"第?一季度报告", "半年度报告", r"第?三季度报告", "年度报告")[q]
    links = set()
    for r in rows:
        if not isinstance(r, dict) or r.get("secCode") != code:
            continue
        title = str(r.get("announcementTitle", "")).replace(" ", "")
        path = str(r.get("adjunctUrl", ""))
        match = re.fullmatch(r"finalpage/(\d{4}-\d{2}-\d{2})/(\d+)\.(?:PDF|pdf)", path)
        if (match and match[1] == stamp and match[2] == str(r.get("announcementId"))
                and re.search(period[:4] + "年" + pattern + "$", title)):
            links.add("https://static.cninfo.com.cn/" + path)
    if len(links) == 1:
        label = ("年第一季度报告", "年半年度报告", "年第三季度报告", "年年度报告")[q]
        return {"title": f"{period[:4]}{label} · 巨潮资讯原文",
                "url": links.pop()}


def _periods(rows, code, day):
    known = {}
    for r in rows:
        if not isinstance(r, dict) or r.get("SECURITY_CODE") != code or r.get("REPORT_TYPE_CODE") != "001":
            continue
        try:
            period = date.fromisoformat(r["REPORT_DATE"][:10])
            notice = date.fromisoformat(r["NOTICE_DATE"][:10])
            updated = date.fromisoformat(r["UPDATE_DATE"][:10]) if r.get("UPDATE_DATE") else notice
        except (TypeError, ValueError, KeyError):
            continue
        if period <= notice and max(notice, updated).isoformat() <= day:
            # Avoid choosing arbitrarily between conflicting versions.
            key = period.isoformat()
            known[key] = r if key not in known else {}
    return known


def _amount(rows, stamp, field="NETCASH_OPERATE"):
    value = rows.get(stamp, {}).get(field)
    return value if type(value) in (int, float) and math.isfinite(value) else None


def _growth(rows, period, previous, field):
    now, before = (_amount(rows, d, field) for d in (period, previous))
    if now is not None and before is not None and before > 0:
        return (now / before - 1) * 100


def financial_checks(fact, code, day, tables):
    """Keep the original per-share indicator intact. Derived cash flows are in yuan."""
    period = fact.get("period")
    if not period or period[5:] not in QUARTERS or period > day:
        return {}
    year = str(int(period[:4]) - 1)
    previous = year + period[4:]
    q = QUARTERS.index(period[5:]) + 1
    cash, income, balance = (_periods(tables.get(k) or [], code, day) for k in TABLES)
    checks = {}
    ytd, last = _amount(cash, period), _amount(cash, previous)
    annual = _amount(cash, year + "-12-31")
    prev = 0 if q == 1 else _amount(cash, period[:5] + QUARTERS[q-2])
    per_share = fact.get("cash")
    profit = fact.get("profit_growth")
    if ytd is not None:
        lines = [f"年内累计{ytd/1e8:+.2f}亿元"]
        if last is not None:
            lines.append(f"上年同期{last/1e8:+.2f}亿元")
        single = ytd - prev if prev is not None else None
        if single is not None and q > 1:
            lines.append(f"第{q}季单季{single/1e8:+.2f}亿元")
        trailing = ytd if q == 4 else None
        if q != 4 and annual is not None and last is not None:
            trailing = ytd + annual - last
            lines.append(f"近12个月{trailing/1e8:+.2f}亿元")
        checks["cash_detail"] = "，".join(lines)
        if per_share is not None and (per_share > 0) != (ytd > 0):
            checks["challenge"] = "累计经营现金流和每股指标方向不一致，先核对报表口径。"
        elif trailing is not None and per_share is not None:
            checks["cash_ttm"] = trailing
        if "challenge" not in checks:
            if ytd < 0 and single is not None and single > 0:
                checks["challenge"] = f"第{q}季经营净流入{single/1e8:.2f}亿元，年内仍净流出，关注下季能否延续。"
            elif profit is not None and profit > 0:
                if ytd < 0:
                    checks["challenge"] = f"归母净利增长，年内经营净流出{-ytd/1e8:.2f}亿元，核对回款与备货。"
                elif last is not None and ytd < last:
                    checks["challenge"] = (f"归母净利增长，年内经营净流入从上年同期{last/1e8:.2f}亿降至"
                                           f"{ytd/1e8:.2f}亿元，关注下期能否改善。")

    revenue = _growth(income, period, previous, "TOTAL_OPERATE_INCOME")
    core = _growth(income, period, previous, "DEDUCT_PARENT_NETPROFIT")
    items = []
    if core is not None:
        items.append(f"扣非净利{core:+.1f}%")
    if revenue is not None:
        items.append(f"营收{revenue:+.1f}%")
    for name, field, follow in (("应收账款", "ACCOUNTS_RECE", "账龄和期后回款"),
                                ("存货", "INVENTORY", "周转天数与跌价准备")):
        growth = _growth(balance, period, previous, field)
        if growth is not None:
            items.append(f"期末{name}{growth:+.1f}%")
            if revenue is not None and growth > 0 and growth - revenue >= 20:
                checks.setdefault("challenge", f"{name}增速高出营收{growth-revenue:.1f}个百分点，核对{follow}。")
    if len(items) >= 2:
        checks["balance_detail"] = "，".join(items)
    return checks
