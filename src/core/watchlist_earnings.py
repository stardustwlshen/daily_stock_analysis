"""Compare dated annual results with issuer guidance. Keep this experiment separate from live advice."""
import math
from datetime import date, timedelta
from statistics import mean


def _number(x):
    return x if type(x) in (int, float) and math.isfinite(x) else None


def _date(value):
    try:
        return date.fromisoformat(str(value)[:10]).isoformat()
    except ValueError:
        return ""


def annual(code, rows, day):
    """Freeze a complete fiscal year. Do not substitute a rolling or partial result."""
    valid = []
    for row in rows:
        if not isinstance(row, dict) or row.get("SECURITY_CODE") != code:
            continue
        period, notice = _date(row.get("REPORTDATE")), _date(row.get("NOTICE_DATE"))
        if not period.endswith("-12-31") or not period < notice < day:
            continue
        if any(row.get(k) and not period <= _date(row[k]) < day for k in ("UPDATE_DATE", "EITIME")):
            continue
        if date.fromisoformat(day) - date.fromisoformat(notice) > timedelta(days=400):
            continue
        valid.append((period, notice, row))
    if not valid:
        return {}
    period, notice, row = max(valid, key=lambda item: item[:2])
    if sum(t == period for t, _, _ in valid) != 1:
        return {}
    fields = [_number(row.get(k)) for k in ("YSTZ", "SJLTZ", "PARENT_NETPROFIT", "MGJYXJJE")]
    if None in fields:
        return {}
    sales, growth, profit, cash = fields
    return dict(period=period, notice=notice, profit=profit, sales=sales, growth=growth, cash=cash,
                quality=min(fields) > 0)


def _before(row, code, year, limit):
    if not isinstance(row, dict) or row.get("SECURITY_CODE") != code or _date(row.get("REPORT_DATE")) != year:
        return ""
    stamp = _date(row.get("NOTICE_DATE"))
    if not year[:4] + "-01-01" <= stamp < limit:
        return ""
    for key in ("UPDATE_DATE", "EITIME"):
        if row.get(key) and not year[:4] + "-01-01" <= _date(row[key]) < limit:
            return ""
    return stamp


def comparison(code, fy, guidance, flashes):
    if not fy:
        return {}
    result = dict(fy, status="待核", keep=None)
    if guidance is None or flashes is None:
        return result
    period, notice = fy["period"], fy["notice"]
    early = [d for row in flashes if (d := _before(row, code, period, notice))]
    limit = min(early, default=notice)
    if early:
        result["flash"] = limit
    dated = [(stamp, row) for row in guidance if (stamp := _before(row, code, period, limit))
             and row.get("PREDICT_FINANCE_CODE") == "004"]
    if not dated:
        return dict(result, status="无可比预告", keep=fy["quality"])
    stamp = max(d for d, _ in dated)
    bands = {(_number(r.get("PREDICT_AMT_LOWER")), _number(r.get("PREDICT_AMT_UPPER")))
             for d, r in dated if d == stamp}
    if len(bands) != 1:
        return result
    lo, hi = bands.pop()
    if lo is None or hi is None or lo > hi:
        return result
    profit = fy["profit"]
    status = "低于预告" if profit < lo else "高于预告" if profit > hi else "预告内"
    return dict(result, forecast=stamp, low=lo, high=hi, status=status,
                keep=fy["quality"] and profit >= lo)


def explanation(item):
    if not item:
        return ""
    text = (f"{item['period'][:4]}年报 · 营收同比{item['sales']:+.1f}%、归母净利同比{item['growth']:+.1f}%"
            f"，每股经营现金流{item['cash']:.2f}元。归母净利{item['profit']/1e8:.2f}亿元")
    if item.get("forecast"):
        if item["low"] == item["high"]:
            return text + f"，公司{item['forecast'][5:]}预告点值{item['low']/1e8:.2f}亿元，注意取整差异。"
        text += f"，公司{item['forecast'][5:]}预告{item['low']/1e8:.2f}至{item['high']/1e8:.2f}亿元"
    return text + "，" + item["status"] + "。"


def annotate(calls, analyses, facts, busy):
    for c in calls:
        if c["term"] != 5 or c["action"] != "试买" or c.get("overlap_of") or c["code"] in busy:
            continue
        code = c["code"]
        info = facts.get(code, {}).get("earnings") or {}
        if not info:
            continue
        grade = "达标" if info["quality"] else "未达标"
        keep = info["keep"]
        label = "待核" if keep is None else ("保留" if keep else "跳过")
        line = f"{code} 10日模拟对照 · {info['period'][:4]}年经营{grade} · {info['status']} · {label}"
        analyses[code]["plan_lines"].append(line)
        c["ten"] = dict(line=line, keep=keep)


def summary(trials, pending):
    complete = [item for signal, item in trials if signal not in pending and item["keep"] is not None]
    if not complete and not pending:
        return []
    def score(rows):
        if not rows:
            return "无样本"
        results = [v["result"] for v in rows]
        return (f"{sum(x['win'] for x in results)}/{len(rows)}命中，均净{mean(x['net'] for x in results):+.2f}%"
                f"，均超额{mean(x['alpha'] for x in results):+.2f}个百分点")
    return [f"10日模拟 · 同批首笔 {score(complete)} · 经营与预告筛选后 {score([v for v in complete if v['keep']])}"
            f" · 到期待补{len(pending)}批。仅计可核对批次，按笔统计。"]


def forecast_value(text, year):
    """Only accept explicit three-year parent-profit forecasts in CNY 100 million."""
    import re

    year = int(year)
    y0, y1, y2 = [f"(?:20)?{n % 100:02d}" for n in range(year, year + 3)]
    years = rf"(?<!\d){y0}(?:[-~—–至]{y2}|[/、]{y1}[/、]{y2})年"
    amount = r"-?\d+(?:\.\d+)?"
    sequence = rf"({amount})(?:亿元)?[、/,，]{amount}(?:亿元)?[、/,，]{amount}亿元"
    phrase = (rf"(?:{years}(?:公司|将|预计|实现|的|分别|对应|为|可|预测|盈利|我们|调整|后|上调|下调)"
              rf"{{0,6}}归母净利(?:润)?|归母净利(?:润)?(?:预测|预计|为|公司|上调|下调|实现|分别){{0,5}}{years})"
              r"(?:为|约|达|将|分别|预计|至|有望|可|实现|上调|下调|调整|预测|是|在|:|：|维持){0,6}")
    clean = re.sub(r"\s", "", text).replace("／", "/").replace("－", "-")
    values = {float(m[1]) for m in re.finditer(phrase + sequence, clean)}
    if len(values) == 1:
        return _number(values.pop())


def broker_line(fy):
    from statistics import median

    entries = fy.get("estimates", [])
    if len(entries) < 2 or len({v["org"] for v in entries}) != len(entries):
        return ""
    value = median(e["value"] for e in entries)
    if value <= 0:
        return ""
    delta = 100 * (fy["profit"] / 1e8 / value - 1)
    return (f"{fy['period'][:4]}年归母净利较{len(entries)}家机构当年9至12月预测中位数"
            f"{value:.2f}亿元偏差{delta:+.1f}%。仅为研报样本。")
