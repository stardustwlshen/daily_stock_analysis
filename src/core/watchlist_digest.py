"""Build the optional watchlist/discovery edition of the close-of-day report."""

import json
import logging
import math
import re
from datetime import date, timedelta
from http.client import HTTPException
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from uuid import uuid4

from jinja2 import Environment, FileSystemLoader, select_autoescape

from src.core.watchlist_card import build_cards


FEED = "https://raw.githubusercontent.com/ZhuLinsen/alphasift/track-record/site/days"
STRATEGIES = {"quality_value": "稳健价值", "volume_breakout": "放量突破"}
STATE = Path("data/watchlist-digest/history.json")
logger = logging.getLogger(__name__)


def fetch_day(day):
    request = Request(f"{FEED}/{day}.json", headers={"User-Agent": "daily-stock-analysis"})
    with urlopen(request, timeout=15) as response:
        payload = json.load(response)
    if payload.get("date") != day or not isinstance(payload.get("runs"), list):
        raise ValueError("榜单日期或格式不匹配")
    return payload["runs"]


def number(value):
    if isinstance(value, (int, float)) and math.isfinite(value):
        return value
    return None


def select_candidates(runs, day, watch, recent):
    """Use only the same-session, non-degraded rules rankings. Keep overlap tags."""
    picks, hits, notes = [], {}, []
    excluded = set(watch) | set(recent)
    for strategy, label in STRATEGIES.items():
        run = next((r for r in runs if r.get("strategy") == strategy
                    and r.get("market") == "cn" and r.get("track") == "rules"
                    and r.get("date") == day and r.get("llm_ranked") is False
                    and r.get("degradation") == 0), None)
        if not run:
            notes.append(f"{label}当日规则榜缺失或已降级。")
            continue
        candidates = sorted(run["picks"], key=lambda p: p["rank"])
        for p in candidates:
            if p["code"] in watch:
                hits.setdefault(p["code"], []).append(label)
        for p in candidates:
            code = p["code"]
            if code in excluded or not re.fullmatch(r"[0-9]{6}", code):
                continue
            picks.append(dict(code=code, name=p["name"], industry=p.get("industry"),
                              strategy=strategy, rank=p["rank"], pool=run.get("snapshot_count"),
                              eligible=run.get("after_filter_count"), pe=number(p.get("pe_ratio")),
                              pb=number(p.get("pb_ratio")), price=number(p.get("price")),
                              rule_score=number(p.get("final_score")), run_id=run["run_id"]))
            excluded.add(code)
            break
    return picks, hits, notes


def tracking_due(calendar, signal):
    """Only a missing future session may defer tracking. The signal must be valid."""
    from exchange_calendars.errors import RequestedSessionOutOfBounds

    session = calendar.date_to_session(signal)
    try:
        return calendar.session_offset(session, 5).date().isoformat()
    except RequestedSessionOutOfBounds:
        return None


def previous_results(history, day, fetch=fetch_day):
    """Revisit only published picks. Never expose an exit later than the report."""
    rows = []
    for signal, record in sorted(history.items(), reverse=True):
        if signal >= day or not record.get("picks"):
            continue
        due = record["due"]
        unsettled = [p for p in record["picks"] if not p.get("outcome")]
        if due and due <= day and unsettled:
            try:
                runs = {r["run_id"]: r for r in fetch(signal)}
                for p in unsettled:
                    run = runs.get(p["run_id"], {})
                    entry = next((x for x in run.get("picks", []) if x["code"] == p["code"]), {})
                    ev = entry.get("evaluation", {}).get("5", {})
                    if (ev.get("status") == "ok" and signal < (ev.get("entry_date") or "") <= due
                            and ev.get("exit_date") == due
                            and number(ev.get("return_pct")) is not None
                            and number(ev.get("excess_return_pct")) is not None):
                        p["outcome"] = {k: ev[k] for k in
                                        ("entry_date", "exit_date", "return_pct", "excess_return_pct")}
            except (OSError, URLError, ValueError, KeyError, TypeError) as exc:
                logger.warning("历史榜单 %s 暂不可用 (%s)", signal, type(exc).__name__)
        for p in record["picks"]:
            rows.append(dict(p, signal=signal, due=due))
    return rows


def compact(value, limit=130):
    if isinstance(value, list):
        value = next((s for s in value if isinstance(s, str) and s.strip()), "")
    if not isinstance(value, str):
        return ""
    value = " ".join(value.replace("**", "").split())
    return value if len(value) <= limit else value[:limit - 1] + "…"


def business_profile(code):
    """Read the code-matched operating activity, excluding registered business scope."""
    from lxml import html
    from lxml.etree import ParserError

    url = f"https://basic.10jqka.com.cn/{code}/operate.html"
    req = Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urlopen(req, timeout=5) as response:
        raw = response.read(1_500_000)
    try:
        doc = html.fromstring(raw)
    except ParserError:
        return ""
    if not re.search(rf"(?<!\d){re.escape(code)}(?!\d)", doc.xpath("string(//title)")):
        return ""
    text = doc.xpath("string((//li[span[normalize-space(.)='主营业务：' or normalize-space(.)='主营业务:']]/p)[1])")
    return compact(text, 110) if text.strip() not in ("", "--", "暂无", "暂无数据") else ""


def fill_business_profiles(picks, fetch=business_profile):
    for pick in picks:
        if pick.get("business") or not re.fullmatch(r"[0-9]{6}", pick["code"]):
            continue
        try:
            pick["business"] = fetch(pick["code"])
        except (OSError, HTTPException, ValueError, SyntaxError) as exc:
            logger.info("候选 %s 主营资料暂缺 (%s)", pick["code"], type(exc).__name__)


def disclosure_links(code, articles):
    """Keep stock-matched filings from the current analysis request."""
    links = []
    for article in articles:
        if article.code != code or not article.url or not article.title:
            continue
        try:
            url = urlsplit(article.url)
        except ValueError:
            continue
        host = url.hostname or ""
        if url.scheme != "https" or not any(host == d or host.endswith("." + d)
                                            for d in ("sse.com.cn", "szse.cn", "bse.cn", "cninfo.com.cn")):
            continue
        if url.path in ("", "/") or any(c.isspace() for c in article.url):
            continue
        if all(link["url"] != article.url for link in links):
            links.append({"title": compact(article.title, 65), "url": article.url})
        if len(links) == 2:
            break
    return links


def summarize(result):
    dash = result.dashboard or {}
    phase = dash.get("phase_decision") or {}
    intel = dash.get("intelligence") or {}
    details = []
    for label, value in (("基本面", result.fundamental_analysis),
                         ("趋势与均线", result.ma_analysis or result.trend_analysis or result.technical_analysis),
                         ("成交量", result.volume_analysis),
                         ("消息与公告", result.news_summary or intel.get("latest_news"))):
        value = compact(value, 250)
        if value.endswith("…") and "。" in value:
            value = value[:value.rfind("。") + 1]
        if value and value not in [item["text"] for item in details]:
            details.append({"label": label, "text": value})
    return dict(code=result.code, name=result.name, valid=bool(result.success), details=details,
                price=number(result.current_price), change=number(result.change_pct),
                score=number(result.sentiment_score), advice=compact(result.operation_advice),
                thesis=compact(result.get_core_conclusion()), risk=compact(result.get_risk_alerts())
                or compact(result.risk_warning), watch=compact(phase.get("watch_conditions"))
                or compact(result.short_term_outlook), news=compact(intel.get("latest_news")),
                model=compact(result.model_used))


def write_report(day, watch, analyses, history, picks, hits, notes, tracking):
    previous = next((v for k, v in sorted(history.items(), reverse=True) if k < day), {})
    rows = []
    for code in watch:
        row = analyses.get(code, {"code": code, "name": code, "valid": False}).copy()
        row["code"] = code
        old = previous.get("advice", {}).get(code)
        row["changed"] = bool(old and row.get("valid") and old != row.get("advice"))
        row["previous"] = old
        row["hits"] = hits.get(code, [])
        rows.append(row)
    rows.sort(key=lambda r: (not r["changed"], not bool(r["hits"]), -(r.get("score") or 0)))
    cards = [dict(p, analysis=analyses.get(p["code"], {})) for p in picks]
    template_dir = Path(__file__).resolve().parents[2] / "templates"
    env = Environment(loader=FileSystemLoader(template_dir), autoescape=select_autoescape(["html"]))
    context = dict(day=day, watch=rows, picks=cards, notes=notes, tracking=tracking,
                   labels=STRATEGIES, has_prior=bool(previous),
                   models=sorted({r["model"] for r in analyses.values() if r.get("model")}),
                   source=f"https://github.com/ZhuLinsen/alphasift/blob/track-record/site/days/{day}.json")
    output = Path("reports") / f"watchlist-{day}.html"
    output.parent.mkdir(parents=True, exist_ok=True)
    for ext in ("html", "txt"):
        body = env.get_template(f"watchlist_digest.{ext}").render(**context)
        output.with_suffix(f".{ext}").write_text(body.rstrip() + "\n", encoding="utf-8")
    issue = build_cards(day, rows, cards, notes, tracking, STRATEGIES, context["source"])
    output.with_suffix(".cards.json").write_text(json.dumps(issue, ensure_ascii=False), encoding="utf-8")
    return output


def main():
    import exchange_calendars as xcals
    from sqlalchemy.exc import SQLAlchemyError
    from data_provider.base import canonical_stock_code
    from src.config import get_config
    from src.core.pipeline import StockAnalysisPipeline
    from src.core.trading_calendar import get_effective_trading_date
    from src.logging_config import setup_logging

    cfg = get_config()
    setup_logging("watchlist", cfg.log_dir)
    watch = list(dict.fromkeys(canonical_stock_code(c) for c in cfg.stock_list))
    calendar = xcals.get_calendar("XSHG")
    day = get_effective_trading_date("cn").isoformat()
    session = calendar.date_to_session(day)
    recent_since = calendar.session_offset(session, -5).date().isoformat()
    due = tracking_due(calendar, day)
    history = json.loads(STATE.read_text()) if STATE.exists() else {}
    cutoff = (date.fromisoformat(day) - timedelta(days=60)).isoformat()
    history = {k: v for k, v in history.items() if k >= cutoff}
    for signal, record in history.items():
        if record.get("due") is None:
            record["due"] = tracking_due(calendar, signal)
    recent = {p["code"] for k, v in history.items() if recent_since <= k < day for p in v["picks"]}
    notes = []
    try:
        picks, hits, notes = select_candidates(fetch_day(day), day, watch, recent)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        logger.warning("当日选股榜单不可用 (%s)", type(exc).__name__)
        picks, hits = [], {}
        notes.append("当日规则榜未取得，本期仅更新自选股。")
    saved = history.get(day, {})
    if saved.get("picks"):
        picks = [p for p in saved["picks"] if p["code"] not in watch]
        if notes:
            notes.append("已入选名单沿用本交易日首次发布记录。")
    fill_business_profiles(picks)
    codes = watch + [p["code"] for p in picks]
    pipeline = StockAnalysisPipeline(config=cfg, query_id=uuid4().hex, query_source="cli")
    results = pipeline.run(stock_codes=codes, send_notification=False)
    analyses = {canonical_stock_code(r.code): summarize(r) for r in results}
    for result in results:
        if result.query_id:
            try:
                articles = pipeline.db.get_news_intel_by_query_id(result.query_id)
                analyses[canonical_stock_code(result.code)]["filings"] = disclosure_links(result.code, articles)
            except SQLAlchemyError as exc:
                logger.info("本次检索的公告入口暂缺 (%s)", type(exc).__name__)
    tracking = previous_results(history, day)
    path = write_report(day, watch, analyses, history, picks, hits, notes, tracking)
    history[day] = dict(picks=saved.get("picks") or picks, due=due,
                        advice={c: analyses[c]["advice"] for c in watch
                                if c in analyses and analyses[c]["valid"]})
    STATE.parent.mkdir(parents=True, exist_ok=True)
    temp = STATE.with_suffix(".tmp")
    temp.write_text(json.dumps(history, ensure_ascii=False), encoding="utf-8")
    temp.replace(STATE)
    logger.info("双栏日报已生成 %s；自选 %s，只新增 %s", path, len(watch), len(picks))
    if codes and not any(r["valid"] for r in analyses.values()):
        raise RuntimeError("本次个股解读均未完成，请查看行情与模型状态")


if __name__ == "__main__":
    main()
