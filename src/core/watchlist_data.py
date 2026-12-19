"""Date-bounded public evidence for the mainland watchlist edition only."""
import logging
import math
import re
from http.client import HTTPException
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from statistics import mean
from zoneinfo import ZoneInfo

import requests

from src.core.watchlist_earnings import annual, comparison
from src.core.watchlist_financials import TABLES, filing_link, financial_checks

TZ = ZoneInfo("Asia/Shanghai")
INDEX = "sh000300"
INDICES = {"sh000001": "上证指数", "sz399001": "深证成指", "sz399006": "创业板指", INDEX: "沪深300"}
QUOTES = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
FINANCE = "https://datacenter-web.eastmoney.com/api/data/v1/get"
NOTICES = "https://np-anotice-stock.eastmoney.com/api/security/ann"
logger = logging.getLogger(__name__)


def number(x):
    return x if type(x) in (int, float) and math.isfinite(x) else None


def optional(fn, *args, default=None):
    """Fail only this evidence source. Keep identifiers and response bodies out of logs."""
    try:
        return fn(*args)
    except (requests.RequestException, OSError, HTTPException, ValueError, TypeError, KeyError,
            AttributeError, IndexError, ArithmeticError) as exc:
        logger.warning("Watchlist source %s unavailable (%s)", fn.__name__, type(exc).__name__)
        return default


def get(url, **params):
    response = requests.get(url, params=params, timeout=(5, 14))
    response.raise_for_status()
    return response.json()


def symbol(code):
    if code in INDICES:
        return code
    if not re.fullmatch(r"[036489]\d{5}", code):
        raise ValueError("Unsupported security")
    return ("sh" if code.startswith("6") else "bj" if code[0] in "489" else "sz") + code


def daily(code, day, *, adjusted=False):
    key = symbol(code)
    # Fetch the assessment window through its exact end. Never mix adjustment bases.
    # The benchmark must also cover delayed reviews in the full 180-day history.
    days, size = (185, 145) if key == INDEX else (150, 115) if adjusted else (120, 85)
    start = date.fromisoformat(day) - timedelta(days=days)
    mode = "qfq" if adjusted else ""
    raw = get(QUOTES, param=f"{key},day,{start},{day},{size},{mode}")["data"][key]
    raw = raw["qfqday" if adjusted else "day"]
    out = {}
    for row in raw:
        stamp = date.fromisoformat(row[0]).isoformat()
        op, close, high, low, vol = map(float, row[1:6])
        if (stamp <= day and all(map(math.isfinite, [op, close, high, low, vol]))
                and 0 < low <= min(op, close) <= max(op, close) <= high and vol > 0):
            out[stamp] = (op, close, high, low, vol)
    return dict(sorted(out.items()))


def session_detail(code, day, bars):
    """Use four complete Sina 60-minute bars only after matching the primary daily quote."""
    if day not in bars:
        return {}
    data = get("https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData",
               symbol=symbol(code), scale=60, ma="no", datalen=100)
    days = [d for d in sorted(bars) if d <= day][-21:]
    if len(days) != 21:
        return {}
    rows = {r["day"]: r for r in data if r["day"][:10] in days}
    times = ("10:30:00", "11:30:00", "14:00:00", "15:00:00")
    if len(rows) != 84 or any(f"{d} {t}" not in rows for d in days for t in times):
        return {}
    first, last = rows[day+" 10:30:00"], rows[day+" 15:00:00"]
    op, close = bars[day][:2]
    opening, final, early = float(first["open"]), float(last["close"]), float(first["close"])
    volumes = [float(rows[d+" 10:30:00"]["volume"]) for d in days]
    if any(not math.isfinite(v) or v <= 0 for v in [opening, final, early, *volumes]):
        return {}
    if abs(opening-op) > .006 or abs(final-close) > .006:
        return {"price_conflict": True, "session": "新浪与腾讯开收盘数据不一致，暂停新增判断"}
    relative = volumes[-1] / mean(volumes[:-1])
    return {"session": f"新浪首小时量为过去20日同时段的 {relative:.2f} 倍，"
            f"10:30 至收盘 {100*(close/early-1):+.2f}%"}


def financial(code, day):
    symbol(code)
    data = get(FINANCE, reportName="RPT_LICO_FN_CPD", columns="ALL", filter=f'(SECURITY_CODE="{code}")',
               sortColumns="REPORTDATE", sortTypes="-1", pageSize=8)["result"]["data"]
    fact = dated_fact(code, data, day)
    year = optional(annual, code, data, day)
    if fact and year:
        fact["annual"] = year
    return fact


def trailing_eps(code, rows, day, period):
    """Indicative EPS only. Use the same security and disclosures known by this date."""
    known = {r["REPORTDATE"][:10]: r["BASIC_EPS"] for r in rows
             if r.get("SECURITY_CODE") == code and number(r.get("BASIC_EPS")) is not None
             and r.get("NOTICE_DATE") and r["REPORTDATE"][:10] <= r["NOTICE_DATE"][:10] <= day
             and (r.get("UPDATE_DATE") or "")[:10] <= day}
    if period not in known or period.endswith("12-31"):
        return known.get(period)
    prior = str(int(period[:4]) - 1)
    year, same = prior + "-12-31", prior + period[4:]
    if year in known and same in known:
        return known[period] + known[year] - known[same]
    return None


def dated_fact(code, data, day):
    for r in data:
        if r["SECURITY_CODE"] != code or not r.get("NOTICE_DATE"):
            continue
        period = r["REPORTDATE"][:10]
        if not period <= r["NOTICE_DATE"][:10] <= day or (r.get("UPDATE_DATE") or "")[:10] > day:
            continue
        fields = []
        for k, title, fmt, scale in (("TOTAL_OPERATE_INCOME", "营收", ".2f", 1e8),
                                     ("YSTZ", "同比", "+.1f", 1), ("PARENT_NETPROFIT", "归母净利", ".2f", 1e8),
                                     ("SJLTZ", "同比", "+.1f", 1), ("DEDUCT_BASIC_EPS", "扣非每股收益", ".2f", 1),
                                     ("WEIGHTAVG_ROE", "加权ROE", ".1f", 1),
                                     ("XSMLL", "毛利率", ".1f", 1), ("MGJYXJJE", "每股经营现金流", ".2f", 1)):
            if number(r.get(k)) is not None:
                unit = "亿元" if scale > 1 else "元" if k in ("MGJYXJJE", "DEDUCT_BASIC_EPS") else "%"
                if k == "YSTZ":
                    title = "营收同比"
                if k == "SJLTZ":
                    title = "净利同比"
                fields.append(f"{title}{r[k]/scale:{fmt}}{unit}")
        return {"period": period, "notice": r["NOTICE_DATE"][:10], "revenue_growth": number(r.get("YSTZ")),
                "trailing_eps": trailing_eps(code, data, day, period),
                "profit_growth": number(r.get("SJLTZ")), "name": r.get("SECURITY_NAME_ABBR"),
                "industry": r.get("BOARD_NAME"), "cash": number(r.get("MGJYXJJE")),
                "text": f"{period[:4]}年1–{int(period[5:7])}月累计 " + "，".join(fields) if fields else ""}
    return {}


def announcements(codes, since, until):
    """Use actual disclosure time, including next-day notices released in the evening."""
    wanted = sorted({c for c in codes if re.fullmatch(r"\d{6}", c)})
    if not wanted:
        return {}
    data = get(NOTICES, sr=-1, page_size=100, page_index=1, ann_type="A", stock_list=",".join(wanted),
               begin_time=since.date().isoformat(), end_time=(until.date() + timedelta(days=7)).isoformat())
    if data["success"] != 1:
        raise ValueError("Notice query failed")
    by_code = {}
    if int(data["data"].get("total_hits") or 0) > len(data["data"]["list"]):
        raise ValueError("Incomplete notice results")
    for item in data["data"]["list"]:
        art = item["art_code"]
        if not re.fullmatch(r"AN\d+", art) or not item.get("display_time"):
            continue
        ts = datetime.fromisoformat(item["display_time"][:19]).replace(tzinfo=TZ)
        if not since <= ts <= until:
            continue
        for sec in item["codes"]:
            code = sec["stock_code"]
            if code in wanted and item.get("title"):
                by_code.setdefault(code, []).append({
                    "time": ts.strftime("%m-%d %H:%M"), "date": ts.date().isoformat(), "id": art, "title": item["title"][:90],
                    "url": f"https://data.eastmoney.com/notices/detail/{code}/{art}.html"})
    return by_code


def metrics(bars, day):
    if day not in bars:
        return {}
    rows = [bars[d] for d in sorted(bars) if d <= day]
    close = rows[-1][1]
    out = {"price": close}
    if len(rows) >= 2:
        out["change"] = (close / rows[-2][1] - 1) * 100
    if len(rows) >= 6:
        out.update(ma5=mean(r[1] for r in rows[-5:]), high=max(r[2] for r in rows[-5:]),
                   low=min(r[3] for r in rows[-5:]), ratio=rows[-1][4] / mean(r[4] for r in rows[-6:-1]))
    if len(rows) >= 20:
        out["ma20"] = mean(r[1] for r in rows[-20:])
    return out


def market(bars, day):
    indices = []
    for k, name in INDICES.items():
        m = metrics(bars.get(k, {}), day)
        if "change" in m:
            indices.append(dict(name=name, price=m["price"], change=m["change"]))
    overview = {"indices": indices}
    raw = get("https://push2.eastmoney.com/api/qt/ulist.np/get", secids="1.000001,0.399001,0.399006",
              fields="f2,f3,f6,f12,f14,f104,f105,f124")
    rows = {row["f12"]: row for row in raw["data"]["diff"]}
    parts = [rows["000001"], rows["399001"]]
    for sym, row in zip(("sh000001", "sz399001"), parts):
        stamp = datetime.fromtimestamp(row["f124"], TZ)
        if (stamp.date().isoformat() != day or stamp.hour < 15 or day not in bars.get(sym, {})
                or abs(row["f2"]/100 - bars[sym][day][1]) > .02):
            return overview
    overview.update(up=sum(r["f104"] for r in parts), down=sum(r["f105"] for r in parts),
                    amount=sum(r["f6"] for r in parts)/1e8)
    return overview


def tracked_facts(codes, day):
    """Fetch old candidates in small batches, independently of the live shortlist."""
    symbols = [c for c in codes if re.fullmatch(r"[036489]\d{5}", c)]
    if not symbols:
        return {}
    names = ",".join(f'"{c}"' for c in symbols)
    data = get(FINANCE, reportName="RPT_LICO_FN_CPD", columns="ALL",
               filter=f'(SECURITY_CODE in ({names}))', sortColumns="REPORTDATE",
               sortTypes="-1", pageSize=80)["result"]["data"]
    return {c: dated_fact(c, data, day) for c in symbols}


def report_index(codes, day):
    """One directory lookup per draft. Read-only queries to the public CNINFO disclosure search."""
    wanted = {c for c in codes if re.fullmatch(r"[036489]\d{5}", c)}
    if not wanted:
        return []
    host = "https://www.cninfo.com.cn"
    directory = get(host + "/new/data/szse_stock.json")["stockList"]
    names = [r["code"] + "," + r["orgId"] for r in directory if r.get("code") in wanted
             and re.fullmatch(r"[a-zA-Z0-9]+", r.get("orgId") or "")]
    since = date.fromisoformat(day) - timedelta(days=210)
    rows = []
    for i in range(0, len(names), 6):
        params = dict(pageNum=1, pageSize=60, column="szse", tabName="fulltext",
                      stock=";".join(names[i:i+6]), searchkey="", seDate=f"{since}~{day}", isHLtitle="true",
                      category="category_ndbg_szsh;category_bndbg_szsh;category_yjdbg_szsh;category_sjdbg_szsh")
        res = requests.post(host + "/new/hisAnnouncement/query", data=params, headers={"Referer": host + "/"},
                            timeout=(4, 8))
        res.raise_for_status()
        payload = res.json()
        batch = payload.get("announcements") or []
        if len(batch) == payload.get("totalAnnouncement"):
            rows.extend(batch)
    return rows


def statement(kind, codes):
    names = ",".join(f'"{c}"' for c in codes if re.fullmatch(r"[036489]\d{5}", c))
    if not names or kind not in TABLES:
        return []
    return get(FINANCE, reportName="RPT_DMSK_FN_" + kind, columns="ALL",
               filter=f'(SECURITY_CODE in ({names}))', sortColumns="REPORT_DATE",
               sortTypes="-1", pageSize=45)["result"]["data"]


def earnings_rows(codes, day, guidance):
    names = ",".join(f'"{c}"' for c in codes if re.fullmatch(r"[036489]\d{5}", c))
    if not names:
        return []
    earliest = date.fromisoformat(day).year - 2
    query = f"(SECURITY_CODE in ({names}))(REPORT_DATE>='{earliest}-12-31')"
    if guidance:
        query += '(PREDICT_FINANCE_CODE="004")'
    name = "RPT_PUBLIC_OP_NEWPREDICT" if guidance else "RPT_FCI_PERFORMANCEE"
    payload = get(FINANCE, reportName=name, columns="ALL", filter=query, sortColumns="NOTICE_DATE",
                  sortTypes="-1", pageSize=150)
    if payload.get("code") == 9201:
        return []
    result = payload["result"]
    if result["pages"] == 1 and isinstance(result["data"], list):
        return result["data"]
    return None


def collect(codes, tracked, day, asof, financial_only=()):
    keys = sorted(set(codes) | set(INDICES))
    with ThreadPoolExecutor(max_workers=6) as pool:
        filings = pool.submit(optional, report_index, codes, day, default=[])
        quotes = {c: pool.submit(optional, daily, c, day, default={}) for c in keys}
        facts = {c: pool.submit(optional, financial, c, day, default={}) for c in codes}
        notices = pool.submit(optional, announcements, codes, asof - timedelta(days=7), asof)
        statements = []
        for i in range(0, len(codes), 6):
            batch = codes[i:i+6]
            statements.append((batch, {k: pool.submit(optional, statement, k, batch, default=[]) for k in TABLES},
                               [pool.submit(optional, earnings_rows, batch, day, mode) for mode in (True, False)]))
        old = sorted(set(tracked) - set(codes))
        # Beyond the 20-day ranking window only the new financial statement is needed.
        extra = sorted(set(financial_only) - set(old) - set(codes))
        historical = {c: pool.submit(optional, daily, c, day, default={}) for c in old if c not in quotes}
        batches = [old[i:i+6] for i in range(0, len(old), 6)]
        reports = [pool.submit(optional, tracked_facts, group, day, default={}) for group in batches]
        reports.extend(pool.submit(optional, tracked_facts, extra[i:i+6], day, default={})
                       for i in range(0, len(extra), 6))
        updates = [pool.submit(optional, announcements, group, asof - timedelta(days=7), asof)
                   for group in batches]
        bars = {c: job.result() for c, job in quotes.items()}
        intraday = {c: pool.submit(optional, session_detail, c, day, bars[c], default={}) for c in codes}
        overview = optional(market, bars, day)
        bars.update({c: job.result() for c, job in historical.items()})
        if not overview:
            overview = {"indices": [dict(name=name, **metrics(bars[k], day)) for k, name in INDICES.items()
                                    if "change" in metrics(bars[k], day)]}
        all_facts = {c: job.result() for c, job in facts.items()}
        for batch, sources, forecasts in statements:
            tables = {k: job.result() for k, job in sources.items()}
            for c in batch:
                year = all_facts[c].pop("annual", {})
                if year:
                    all_facts[c]["earnings"] = optional(comparison, c, year, *[f.result() for f in forecasts], default={})
                all_facts[c].update(optional(financial_checks, all_facts[c], c, day, tables, default={}))
        for code, job in intraday.items():
            all_facts[code].update(job.result())
            link = optional(filing_link, all_facts[code], code, day, filings.result())
            if link:
                all_facts[code]["report"] = link
        for job in reports:
            all_facts.update(job.result())
        # A historical query failure must not block new selections, or imply a clean check.
        releases = notices.result()
        if releases is not None:
            for group, job in zip(batches, updates):
                group_news = job.result()
                for code in group:
                    releases[code] = group_news.get(code, []) if group_news is not None else None
        return bars, all_facts, releases, overview
