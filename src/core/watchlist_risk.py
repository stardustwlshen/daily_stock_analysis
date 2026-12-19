"""Risk comparisons for receipt-bound paper calls. Never changes the official advice."""
from math import isfinite
from statistics import correlation, mean, StatisticsError


def regime(index, day):
    if day not in index:
        return None
    dates = sorted(d for d in index if d <= day)[-60:]
    closes = [index[d][1] for d in dates]
    if len(closes) != 60 or not all(isfinite(x) and x > 0 for x in closes):
        return None
    last = closes[-1]
    fast, slow = mean(closes[-20:]), mean(closes)
    weight = 0 if last < min(fast, slow) else 1 if last >= max(fast, slow) else .5
    return dict(weight=weight, label={0: "双线下", .5: "两线间", 1: "双线上"}[weight],
                close=last, ma20=fast, ma60=slow)


def similarity(first, second, sessions):
    """Aligned daily returns only. Never bridge a suspended session or a corporate action outlier."""
    if len(sessions) != 61:
        return None
    x, y = [], []
    for a, b in zip(sessions, sessions[1:]):
        if any(a not in p or b not in p or p[a][1] <= 0 for p in (first, second)):
            continue
        u, v = (p[b][1] / p[a][1] - 1 for p in (first, second))
        if max(abs(u), abs(v)) <= .21:
            x.append(u)
            y.append(v)
    if len(x) >= 45:
        try:
            return correlation(x, y)
        except StatisticsError:
            pass
    return None


def allocation(state, industry, occupied, coefficients):
    if not state or not industry:
        return None
    weight = state["weight"]
    why = "正常" if weight else "暂停新增"
    if weight == .5:
        why = "减半"
    if weight and occupied.count(industry) >= 2:
        weight, why = 0, "同业已满2只"
    if weight and any(r is not None and r >= .75 for r in coefficients):
        weight, why = 0, "与在跟股高度相关"
    if weight and any(r is None for r in coefficients):
        return None
    return dict(weight=weight, why=why, industry=industry, market=state["weight"])


def allocate(calls, analyses, facts, bars, index, day, ongoing):
    state = regime(index, day)
    if not state:
        return ""
    sessions = sorted(d for d in index if d <= day)[-61:]
    active = {}
    for (code, term), (_, trial) in ongoing.items():
        if term == 10 and trial and (trial.get("risk") or {}).get("weight"):
            active[code] = trial["risk"]["industry"]
    for c in sorted(calls, key=lambda x: x["code"]):
        code = c["code"]
        if (c["term"] == 20 and c["action"] == "试买" and c.get("check") and not c.get("overlap_of")):
            line = f"{code} 20日市场对照 · 沪深300{state['label']} · 模拟投入原额的{state['weight']:.0%}"
            c["swing_risk"] = dict(line=line, weight=state["weight"])
            analyses[code]["plan_lines"].append(line)
        if (c["term"] != 5 or c["action"] != "试买" or c.get("overlap_of") or
                (code, 10) in ongoing or not c.get("check")):
            continue
        related = [similarity(bars.get(code, {}), bars.get(k, {}), sessions) for k in active]
        risk = allocation(state, facts.get(code, {}).get("industry"), list(active.values()), related)
        if risk and risk["weight"]:
            active[code] = risk["industry"]
        trial = c.setdefault("ten", dict(keep=None))
        lines = analyses[code]["plan_lines"]
        line = trial.get("line")
        detail = risk["why"] if risk else "资料待核"
        label = f"风控模拟{detail}（沪深300{state['label']}）"
        if line:
            updated = line + " · " + label
            lines[lines.index(line)] = updated
        else:
            updated = f"{code} 10日对照 · {label}"
            lines.append(updated)
        trial.update(line=updated, risk=risk)
    return (f"沪深300 {state['close']:.0f} · 20日线 {state['ma20']:.0f} · 60日线 {state['ma60']:.0f}"
            + " · 市场模拟" + {0: "暂停新增", .5: "新增规模减半", 1: "按原规模观察"}[state["weight"]])


def early_exit(bars, index, dates, cost):
    """After the first weak close, exit at the next open. Same-day round trips are impossible."""
    if not dates or not bars.get(dates[0]):
        return None
    for i, d in enumerate(dates[:-1]):
        state = regime(index, d)
        if not state:
            return None
        if state["weight"]:
            continue
        for nxt in dates[i+1:]:
            if nxt not in bars:
                return None
            op, _, hi, lo = bars[nxt][:4]
            if hi > lo:
                return dict(end=nxt, net=100 * (op / bars[dates[0]][0] - 1) - cost)
        return None
    return {}


def risk_summary(paired, pending):
    rows = [v for d, v in paired if d not in pending and v.get("risk")]
    if not rows:
        return []
    full = mean(v["result"]["net"] for v in rows)
    net = mean(v["risk"]["weight"] * v["result"]["net"] for v in rows)
    scale = mean(v["risk"]["weight"] for v in rows)
    early = [v for v in rows if v.get("early")]
    label = (f"10日风控模拟 · {len(rows)}笔原均净{full:+.2f}% · 按模拟规模{net:+.2f}%"
             f" · 平均投入{scale:.0%} · 同等平均规模基线{scale*full:+.2f}%。跳过计零，按笔统计。")
    if early:
        gap = mean(v["early"]["net"] - v["result"]["net"] for v in early)
        label += f" 独立试验中，双线下次日开盘退出{len(early)}笔，均差{gap:+.2f}个百分点。"
    return [label]


def swing_summary(records, pending):
    rows = [c for d, c in records if c["term"] == 20 and c["action"] == "试买"
            and (d, 20) not in pending and (c.get("swing_risk") or {}).get("verified")]
    if not rows:
        return []
    full = mean(c["result"]["net"] for c in rows)
    scale = mean(c["swing_risk"]["weight"] for c in rows)
    net = mean(c["result"]["net"] * c["swing_risk"]["weight"] for c in rows)
    return [f"20日市场模拟 · {len(rows)}笔原均净{full:+.2f}% · 按模拟规模{net:+.2f}%"
            f" · 平均投入{scale:.0%} · 同等平均规模基线{scale*full:+.2f}%。跳过计零，按笔统计。"]
