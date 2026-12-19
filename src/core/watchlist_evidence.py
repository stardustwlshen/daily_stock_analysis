"""Point-in-time evidence checks. Only compare names already eligible under the base rules."""
from datetime import date
import re
from statistics import mean

from src.core.watchlist_data import number
from src.core.watchlist_sources import UNSAFE
from src.core.watchlist_tracking import calendar_dates

# These patterns describe the subject of an issuer answer, not its sentiment.
OPERATIONS = re.compile("订单|签单|中标|交付|回款|货款|出货|投产|电费|电量|营收|收入|产能利用率|现金流|结算")
PLAN = re.compile("计划|预计|有望|力争|拟投资|将于|尚未|可能|预期|争取|目标|意向|送样|验证阶段|测试阶段")
POLICY = re.compile(r"https://(?:www\.gov\.cn/zhengce/|www\.ndrc\.gov\.cn/xxgk/zcfb/tz/)")
LABELS = {2: "公司与行业材料交叉核对", 1: "有经营材料可复核", 0: "待补证", -1: "经营分歧"}


def assess(day, code, fact):
    """Use dated, attributable documents only. A missing document conveys no direction."""
    group = fact.get("research") or {}
    result = dict(level=0, sources=[], refs=[])
    if group.get("code") != code or fact.get("price_conflict"):
        return result
    today = date.fromisoformat(day)
    flags = {}
    for item in group.get("items", []):
        try:
            age = (today - date.fromisoformat(item["date"])).days
        except (KeyError, ValueError, TypeError):
            continue
        text, url, ident = item.get("text") or "", item.get("url") or "", item.get("id")
        if (not ident or not url or item.get("pending") or not 0 <= age <= 120
                or not text or UNSAFE.search(text)):
            continue
        ref = item.get("reference")
        if ref:
            # A peer's growth never establishes a supply contract or an order for this stock.
            growth = number(item.get("peer_revenue_growth"))
            if ref != code and not item.get("record") and growth is not None:
                if growth > 0:
                    flags["参照企业营收增"] = ident
                elif growth < 0:
                    flags["参照企业营收降"] = ident
            continue
        if age > 45:
            continue
        if item.get("record") == code:
            if OPERATIONS.search(text) and not PLAN.search(text):
                flags["公司交流"] = ident
        elif item.get("kind") == "公司公告":
            if re.search("中标公告|重大合同签订|项目投产", text) and not re.search("拟|候选|终止|变更|取消|风险|更正", text):
                flags["项目公告"] = ident
        elif (POLICY.match(url) and ident == url and item.get("kind") in ("国家发改委文件", "中国政府网")
              and not re.search("征求意见|草案|解读|废止|答问|失效", text)):
            flags["政策文件"] = ident
    result.update(sources=list(flags), refs=list(flags.values()))
    if not flags:
        return result
    try:
        period, notice = date.fromisoformat(fact["period"]), date.fromisoformat(fact["notice"])
    except (KeyError, TypeError, ValueError):
        return result
    sales, profit = number(fact.get("revenue_growth")), number(fact.get("profit_growth"))
    if not period <= notice <= today or (today-period).days > 210 or sales is None or profit is None:
        return result
    direct = bool({"公司交流", "项目公告"} & flags.keys())
    policy = "政策文件" in flags
    up, down = "参照企业营收增" in flags, "参照企业营收降" in flags
    if sales < 0 and down and not up:
        result["level"] = -1
    elif min(sales, profit) > 0 and (direct or (policy and up and not down)):
        result["level"] = 2 if direct and (policy or (up and not down)) else 1
    return result


def evidence_order(pool, assessments):
    """Stable ties retain the original consensus order."""
    return sorted(pool, key=lambda p: -assessments[p["code"]]["level"])


def rank_trial(eligible, assessments, size):
    """Compare the exact same risk-cleared pool. Keep the official roster unchanged."""
    original = [p["code"] for p in eligible[:size]]
    ranked = evidence_order(eligible, assessments)[:size]
    revised = [p["code"] for p in ranked]
    if revised == original:
        return {}
    line = "信源对照名单（仅模拟）　" + "、".join(f"{p['name']} {p['code']}" for p in ranked)
    promoted = [p for i, p in enumerate(ranked) if p["code"] != original[i] and assessments[p["code"]]["level"] > 0]
    if promoted:
        first = promoted[0]
        line += " · " + first["name"] + "增收增利，另有" + "、".join(assessments[first["code"]]["sources"])
    return dict(original=original, revised=revised, text=line)


def rank_results(history, day, calendar, timely):
    """Only comparable, delivered lists with complete, on-time raw ranking outcomes."""
    spreads = {}
    for signal, issue in history.items():
        trial = issue.get("rank_trial")
        if signal >= day or not trial or issue.get("published") is not True:
            continue
        original, revised = trial["original"], trial["revised"]
        if not original or len(original) != len(revised) or original != [p["code"] for p in issue["picks"]]:
            continue
        expected = calendar_dates(calendar, signal)
        codes = set(original + revised)
        for h in (5, 10, 20):
            bucket = {p["code"]: p.get("results", {}).get(str(h), {}) for p in issue["baseline"] if p["code"] in codes}
            if set(bucket) != codes or any(number(x.get("return_pct")) is None for x in bucket.values()):
                continue
            dates = {(x.get("entry_date"), x.get("exit_date")) for x in bucket.values()}
            if len(dates) != 1:
                continue
            start, end = dates.pop()
            if (len(expected) < h or (start, end) != (expected[0], expected[h-1])
                    or end > day or not timely(trial, signal, start)):
                continue
            for label, a, b in (("名单", original, revised), ("首位", original[:1], revised[:1])):
                if set(a) == set(b):
                    continue
                diff = mean(bucket[c]["return_pct"] for c in b) - mean(bucket[c]["return_pct"] for c in a)
                spreads.setdefault((h, label), []).append(diff)
    for (h, label), values in sorted(spreads.items()):
        yield (f"信源排序 · {h}日{label}变动{len(values)}期 · 比正式{label}平均毛收益{mean(values):+.2f}个百分点"
               f" · 领先{sum(v > 1e-9 for v in values)}期" + (" · 样本少" if len(values) < 10 else ""))


def trial_results(records, missing):
    """Compare retained signals against all first trials with a verified decision at entry."""
    for term in (5, 20, 60):
        pairs = [(d, c) for d, c in records if c["term"] == term and c.get("evidence_confirmed")
                 and not c.get("overlap_of") and (d, term) not in missing]
        kept = [c["result"] for _, c in pairs if c["evidence_level"] > 0]
        if not pairs or len(kept) == len(pairs):
            continue

        def stats(rs):
            if not rs:
                return "0笔"
            return (f"命中{sum(r['win'] for r in rs)}/{len(rs)}，平均净{mean(r['net'] for r in rs):+.2f}%"
                    f"，超额{mean(r['alpha'] for r in rs):+.2f}个百分点")

        small = len({d for d, c in pairs if c["evidence_level"] > 0}) < 10
        yield (f"信源对照 · {term}日保留{stats(kept)} · 同期全部试买{stats([c['result'] for _, c in pairs])}"
               + (" · 样本少" if small else ""))
