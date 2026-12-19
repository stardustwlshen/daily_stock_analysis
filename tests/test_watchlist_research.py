"""Research edition invariants. No model keys, network or live messages."""
import json
from datetime import datetime

import exchange_calendars as xc
import pytest

from scripts import publish_watchlist_cards as sender
from scripts import watchlist_issue as issue
from src.core import watchlist_data as data
from src.core import watchlist_digest as daily
from src.core.watchlist_card import build_cards, encoded_size
from src.core.watchlist_tracking import audit_history, calendar_dates, paper, scorecard

DAY = "2026-12-09"
ASOF = datetime(2026, 12, 9, 19, 1, tzinfo=data.TZ)
CAL = xc.get_calendar("XSHG")
DATES = calendar_dates(CAL, DAY)
CODE = "000001"


def ranking(strategy, code=CODE):
    return dict(strategy=strategy, date=DAY, run_id=strategy, market="cn", track="rules",
                llm_ranked=False, degradation=0, picks=[dict(code=code, name="样本", rank=1, price=10)])


def test_consensus_and_filters():
    primary = ranking("capital_heat")
    other = ranking("momentum_quality")
    third = ranking("balanced_alpha", "000002")
    skipped = [dict(ranking("dual_low", "000003"), degradation=1),
               dict(ranking("oversold_reversal", "000004"), date="2026-12-10")]
    picks, _, _ = daily.select_candidates([third, primary, primary, other, *skipped], DAY, [], set())
    assert [p["code"] for p in picks] == [CODE, "000002"]
    assert len(picks[0]["ranks"]) == 2
    picks, hits, _ = daily.select_candidates([primary, other, third], DAY, [CODE], {"000002"})
    assert not picks and len(hits[CODE]) == 2


def test_no_new_picks_when_evidence_incomplete():
    quote = dict(price=10, ma5=11)
    row = dict(valid=True, risk="撤单", thesis="收入上升", watch="回款")
    fact = dict(text="财报", profit_growth=3)
    assert not daily.reject(quote, row, quote, fact, [])
    for bad in [dict(row, valid=False), dict(row, score=15), dict(row, risk=""), dict(row, decision="sell")]:
        assert daily.reject(quote, bad, quote, fact, [])
    assert daily.reject(quote, row, quote, dict(fact, profit_growth=-51), [])
    assert daily.reject(quote, row, quote, fact, [{"title": "立案调查"}])
    assert daily.reject(quote, row, quote, fact, None)
    assert daily.reject(quote, row, dict(quote, price=15), fact, [])


def test_today_no_future_bars_or_postdated_financials(monkeypatch):
    monkeypatch.setattr(data, "get", lambda *a, **kw: {"result": {"data": [
        dict(SECURITY_CODE=CODE, NOTICE_DATE="2026-12-10", REPORTDATE=DAY, YSTZ=32)]}})
    assert not data.financial(CODE, DAY)
    bars = {DAY: (1, 10, 11, 1, 10), DATES[0]: (10, 20, 21, 9, 100)}
    assert data.metrics(bars, DAY) == {"price": 10}
    assert not data.metrics(bars, DATES[1])
    assert paper(bars, bars, DATES[:2]) is None


def test_tracking_catches_up_and_surfaces_late_results_once(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    prices = {d: (10, 11, 12, 9, 10) for d in DATES}
    bench = {d: (100, 101, 102, 99, 100) for d in DATES}
    bars = {CODE: prices, data.INDEX: bench}
    pick = dict(run_id="id", code=CODE, name="甲", floor=9, ceiling=10, thesis="原始观点")
    history = {DAY: dict(picks=[pick], published=True)}
    ev = {}
    def fetch(_):
        return [{"run_id": "id", "picks": [{"code": CODE, "evaluation": ev}]}]

    first, = audit_history(history, DATES[4], fetch, CAL, bars)
    assert first["new"] == [1, 3] and first["missing"] == [5]
    assert first["results"]["1"]["excess_return_pct"] == pytest.approx(9)
    ev["5"] = dict(status="ok", entry_date=DATES[0], exit_date=DATES[4], return_pct=10,
                   excess_return_pct=9)
    second, = audit_history(history, DATES[5], fetch, CAL, bars)
    assert second["new"] == [5]
    file = daily.write_report(DATES[5], [], {}, history, [], {}, [], [second])
    card = file.with_suffix(".cards.json").read_text()
    assert "补录" in card and "原始观点" in card and "+10.00%" in card
    third, = audit_history(history, DATES[6], fetch, CAL, bars)
    assert not third["new"] and third["age"] == 7 and "突破" in third["check"]
    history[DAY]["published"] = False
    assert not audit_history(history, DATES[6], fetch, CAL, bars)


def test_long_horizon_and_mismatched_entries():
    signal = "2026-10-12"
    dates = calendar_dates(CAL, signal)
    rec = {signal: dict(picks=[dict(run_id="z", code=CODE)])}
    ev = {str(h): dict(status="ok", entry_date=dates[0], exit_date=dates[h-1], return_pct=h,
                       excess_return_pct=h-1) for h in (5, 10, 20)}
    ev["5"]["entry_date"] = dates[1]
    fetched = [{"run_id": "z", "picks": [{"code": CODE, "evaluation": ev}]}]
    row, = audit_history(rec, dates[9], lambda _: fetched, CAL)
    assert set(row["results"]) == {"10"}
    row, = audit_history(rec, dates[-1], lambda _: fetched, CAL)
    assert set(row["results"]) == {"10", "20"}
    assert row["current"]["return_pct"] == 20


def test_weekly_requires_published_complete_cohorts():
    r = dict(published=True, signal=DAY, baseline=False, strategy="dual_low",
             results={"5": dict(return_pct=2, excess_return_pct=3)})
    assert not scorecard([r, dict(r, baseline=True, published=False)])
    assert not scorecard([r, dict(r, baseline=True, results={})])
    stats = scorecard([r, dict(r, baseline=True)])
    assert [s["avg"] for s in stats[:3]] == [2, 2, -1]
    assert stats[-1]["strategy"] == "dual_low"


def test_notice_time_code_and_escaping(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    a = dict(art_code="AN123", display_time="2026-12-09 20:00:00:000", title="公告<at>",
             codes=[dict(stock_code=CODE)])
    monkeypatch.setattr(data, "get", lambda *args, **kwargs: {"success": 1, "data": {"list": [
        a, dict(a, display_time="2026-12-09 22:00:00:000"), dict(a, codes=[dict(stock_code="000002")])]}})
    issue.HISTORY.parent.mkdir(parents=True)
    issue.HISTORY.write_text(json.dumps({DAY: {"refresh": {"codes": [CODE], "seen": [],
                                                           "asof": ASOF.isoformat()}}}))
    cards = build_cards(DAY, [], [], [], [], {}, "https://example.org")
    sender.refresh_notices(cards, DAY, ASOF.replace(hour=21))
    assert "新增披露 1 条" in str(cards) and "<at>" not in str(cards)


def test_size_and_pagination_preserve_pending_rows():
    tracking = [dict(line=f"记录{i}号 " + "待补"*65) for i in range(91)]
    edition = dict(active=tracking, events=["复盘"*120]*20)
    cards = build_cards(DAY, [], [], [], [], {}, "https://example.org", edition=edition)
    assert len(cards) > 1 and all(encoded_size(c) < 27000 for c in cards)
    assert all(str(cards).count(f"记录{i}号 ") == 1 for i in range(91))
    assert cards[-1]["header"]["subtitle"]["content"].endswith(f"{len(cards)}/{len(cards)}")


@pytest.mark.parametrize("confirmed", [True, False])
def test_restore_records_actual_delivery(tmp_path, monkeypatch, confirmed):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(issue, "box", lambda: None)
    vault = {issue.ARCHIVE: {"day": DAY, "history": {DAY: {"picks": [], "published": False}}}}
    if confirmed:
        vault[issue.RECEIPT] = {"day": DAY, "receipts": ["one"]}
    monkeypatch.setattr(issue, "latest", vault.get)
    assert issue.plan(DATES[0], "watchlist-stage", now=ASOF.replace(day=10)) == "generate"
    assert json.loads(issue.HISTORY.read_text())[DAY]["published"] is confirmed


def test_catchup_uses_the_exit_bar_even_after_t20(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    signal = "2026-10-12"
    dates = calendar_dates(CAL, signal)
    day = CAL.session_offset(CAL.date_to_session(signal), 21).date().isoformat()
    pick = dict(code=CODE, name="样本", floor=9, ceiling=11, results={
        "20": dict(entry_date=dates[0], exit_date=dates[-1], return_pct=20, excess_return_pct=18)})
    history = {signal: dict(picks=[pick], published=True)}
    _, _, _, active, _ = daily.inputs(day, [], history, CAL, lambda _: [])
    assert active == {CODE}
    bars = {d: (10, 12, 13, 9, 10) for d in dates}
    bars[dates[0]] = (10, 8, 11, 7, 10)
    index = {d: (100, 99, 102, 98, 10) for d in dates}
    row, = audit_history(history, day, lambda _: [], CAL, {CODE: bars, data.INDEX: index})
    assert "跌破" in row["results"]["1"]["check"] and "突破" in row["check"]
    report = daily.write_report(day, [], {}, history, [], {}, [], [row])
    assert "收盘跌破原区间下沿" in report.read_text()
    assert "T+5、T+10待补" in report.with_suffix(".txt").read_text()


def test_entrypoint_stages_an_issue_without_sending(tmp_path, monkeypatch):
    from datetime import date
    from types import SimpleNamespace
    from src import config, logging_config
    from src.analyzer import AnalysisResult
    from src.core import pipeline, trading_calendar

    monkeypatch.chdir(tmp_path)
    other = "000002"
    monkeypatch.setattr(config, "get_config", lambda: SimpleNamespace(stock_list=[CODE], log_dir=tmp_path))
    monkeypatch.setattr(logging_config, "setup_logging", lambda *a: None)
    monkeypatch.setattr(trading_calendar, "get_effective_trading_date", lambda _: date.fromisoformat(DAY))
    monkeypatch.setattr(daily, "fill_business_profiles", lambda _: None)
    inputs = daily.inputs
    monkeypatch.setattr(daily, "inputs", lambda *a: inputs(*a, fetch=lambda _: [ranking("dual_low", other)]))
    prices = {CAL.session_offset(CAL.date_to_session(DAY), -i).date().isoformat():
              (10, 10, 11, 9, 10) for i in range(10)}
    facts = {c: dict(text="报告期已核对", profit_growth=5) for c in (CODE, other)}
    monkeypatch.setattr(daily, "collect", lambda *a: ({CODE: prices, other: prices}, facts, {}, {}))

    class Stub:
        def __init__(self, research_briefs, **kwargs):
            assert "报告期已核对" in research_briefs[CODE]
            assert "双低第1名" in research_briefs[other]

        def run(self, stock_codes, send_notification):
            assert not send_notification and stock_codes == [CODE, other]
            return [AnalysisResult(c, "样本", 55, "震荡", "观察", analysis_summary="谨慎跟踪",
                                   short_term_outlook="观察回款", risk_warning="回款延期") for c in stock_codes]

    monkeypatch.setattr(pipeline, "StockAnalysisPipeline", Stub)
    daily.main()
    record = json.loads(daily.STATE.read_text())[DAY]
    assert record["published"] is False and record["picks"][0]["code"] == other
    assert record["picks"][0]["watch"] == "观察回款"
    assert record["baseline"][0]["code"] == other
    for path in issue.paths(DAY).values():
        assert "谨慎跟踪" in path.read_text() and "报告期已核对" in path.read_text()
