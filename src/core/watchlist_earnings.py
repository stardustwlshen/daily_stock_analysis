"""Compare dated annual results with issuer guidance. Keep this experiment separate from live advice."""
import math
import re
from datetime import date, timedelta
from statistics import mean, median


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
    # Historical rows can be restated. Use the prior figure only to validate the table unit.
    prior = str(int(period[:4])-1) + "-12-31"
    checks = [_number(r.get("PARENT_NETPROFIT")) for r in rows
              if isinstance(r, dict) and r.get("SECURITY_CODE") == code and _date(r.get("REPORTDATE")) == prior
              and prior < _date(r.get("NOTICE_DATE")) < day
              and all(not r.get(k) or prior <= _date(r[k]) < day for k in ("UPDATE_DATE", "EITIME"))]
    return dict(period=period, notice=notice, profit=profit, sales=sales, growth=growth, cash=cash,
                prior_profit=checks[0] if len(checks) == 1 else None,
                quality=min(fields) > 0, eps=_number(row.get("BASIC_EPS")))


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
    result["first_guidance"] = min(d for d, _ in dated)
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


def _table_values(text, year):
    """Match a consecutive year header and one explicitly labelled, full-width profit row."""
    text = re.sub(r"\s+", " ", text.replace("（", "(").replace("）", ")"))
    heads = list(re.finditer(r"(?<!\w)(?:20\d\d[AaEe]?\s+){3,5}20\d\d[Ee]\b", text))
    amount = r"-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
    for i, head in enumerate(heads):
        cols = head[0].upper().split()
        offset = len(cols) - 3
        if offset not in (1, 2) or cols[offset:] != [f"{year+n}E" for n in range(3)]:
            continue
        if any(v not in (str(y), f"{y}A") for v, y in zip(cols[:offset], range(year-offset, year))):
            continue
        end = heads[i+1].start() if i+1 < len(heads) else len(text)
        part = text[head.end():min(end, head.end()+330)]
        row = (r"(?:^|\s)归母净利润\s*\(\s*(百万元|亿元)\s*\)\s*"
               + rf"({amount}(?:\s+{amount}){{{len(cols)-1}}})(?=\s|$)(?!\s+[-+(\d])")
        for match in re.finditer(row, part):
            divisor = 100 if match[1] == "百万元" else 1
            numbers = [float(v.replace(",", "")) / divisor for v in match[2].split()]
            yield numbers[offset-1], numbers[offset], .501 / divisor


def forecast_value(text, year, prior_profit=None):
    """Only accept explicit three-year parent-profit forecasts in CNY 100 million."""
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
    tables = set()
    if _number(prior_profit) is not None:
        prior = prior_profit / 1e8
        for history, prediction, tolerance in _table_values(text, year):
            if not math.isclose(history, prior, rel_tol=.005, abs_tol=tolerance):
                return None
            tables.add(prediction)
    if len(values) > 1 or len(tables) > 1:
        return None
    if values and tables and abs(next(iter(values)) - next(iter(tables))) > .051:
        return None
    if tables or values:
        return _number((tables or values).pop())


def expectation(fy):
    entries = fy.get("estimates", [])
    if (len(entries) < 2 or len({v["org"] for v in entries}) != len(entries)
            or any(_number(v.get("value")) is None for v in entries)):
        return None
    value = median(e["value"] for e in entries)
    if value > 0:
        return dict(n=len(entries), value=value, gap=100 * (fy["profit"] / 1e8 / value - 1))


def broker_line(fy):
    item = expectation(fy)
    if not item:
        return ""
    earlier = min(fy.get(k) or fy["notice"] for k in ("first_guidance", "forecast", "flash"))
    known = f"此前{earlier}已有预告或快报。" if earlier < fy["notice"] else ""
    return (f"{fy['period'][:4]}年归母净利较{item['n']}家机构当年9至12月预测中位数"
            f"{item['value']:.2f}亿元偏差{item['gap']:+.1f}%。{known}仅为研报样本。")
