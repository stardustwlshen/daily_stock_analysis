"""Ensure a later digest can audit the exact conditions delivered on an earlier day."""
from datetime import datetime
import json

import exchange_calendars as xc
import pytest

from src.core import watchlist_advice as advice
from src.core import watchlist_data as data
from src.core.watchlist_changes import changes, pending_alerts
from src.core.watchlist_digest import followup_codes, write_report
from src.core.watchlist_tracking import path_review

CAL = xc.get_calendar("XSHG")
DAY, CODE = "2026-06-08", "000001"
DATES = [d.date().isoformat() for d in CAL.sessions_in_range("2026-06-09", "2026-09-30")]
QUOTE = dict(price=10, low=9.3, ma5=9.8, ma20=9.604, ratio=1.3, change=2)
FACT = dict(period="2026-03-31", profit_growth=12, cash=.3, revenue_growth=9, trailing_eps=.6)
BARS = {d: (10, c, 11, 9, 100) for d, c in zip([DAY]+DATES, [10, 9.6, 9.29, 9.2, 9.6, 10.4])}


def issue(*, sent=True, edited=False, exact=True, stamp=DAY+"T21:00:00+08:00"):
    row = dict(code=CODE, name="样本", valid=True, risk="需求", watch="订单", thesis="样本")
    calls = advice.propose(DAY, CAL, [CODE], {CODE: row}, {CODE: QUOTE}, {CODE: FACT}, {})
    assert [c["action"] for c in calls] == [advice.BUY] * 3
    record = dict(published=sent, calls=calls, picks=[])
    cards = [row["plan_mark"], "\n".join(row["plan_lines"]) if exact else "改动"]
    advice.bind_delivery(record, dict(cards=cards, confirmed_at=stamp, edited=edited))
    return {DAY: record}, calls


@pytest.mark.parametrize("opts", [dict(sent=False), dict(edited=True), dict(exact=False),
                                  dict(stamp=DATES[0]+"T09:15:00+08:00")])
def test_no_review_without_the_actual_early_message(opts):
    history, calls = issue(**opts)
    assert followup_codes(history, DATES[1], CAL) == (set(), set())
    assert not advice.review_calls(history, DATES[1], CAL, {}, bars={CODE: BARS})["alerts"]
    assert not any("first" in call["check"] for call in calls)


def test_frozen_close_not_intraday_or_rolling_average():
    history, calls = issue()
    assert calls[1]["check"]["level"] == 9.60
    assert followup_codes(history, DATES[19], CAL) == ({CODE}, {CODE})
    assert followup_codes(history, DATES[20], CAL) == (set(), {CODE})
    assert followup_codes(history, DATES[60], CAL) == (set(), set())

    def review(i):
        return advice.review_calls(history, DATES[i], CAL, BARS, lambda *args: BARS, bars={CODE: BARS})

    assert not review(0)["alerts"]
    assert sum("首次跌破" in t for t in review(1)["alerts"]) == 2
    assert not review(1)["alerts"] and not review(2)["alerts"]
    assert sum("收复" in t for t in review(3)["alerts"]) == 2
    assert not any("result" in c for c in calls)
    final = review(4)
    assert final["count"] == 1 and "触发原复查条件" in final["changes"][0]
    assert any("复查价对照" in s for s in final["scores"])
    result = calls[0]["result"]
    assert result["net"] == pytest.approx(3.8) and result["exit_gap"] == pytest.approx(-4)
    assert result["exit_day"] == DATES[2] and calls[0]["check"]["first"] == DATES[1]
    assert review(4)["changes"] == [] and result == calls[0]["result"]


def test_last_session_never_assumes_weekdays_are_future_trading_days():
    signal = CAL.last_session.date().isoformat()
    row = dict(code=CODE, name="样本", valid=True, risk="需求", watch="订单")
    advice.propose(signal, CAL, [CODE], {CODE: row}, {CODE: QUOTE}, {CODE: FACT}, {})
    assert all("到期日待核" in line for line in row["plan_lines"])


def test_late_links_are_deduplicated_only_from_confirmed_cards():
    record = dict(published=True, notice_ids=["AN1"])
    receipt = dict(confirmed_at=DAY+"T21:00:00+08:00",
                   cards=["[晚间更新](https://data.eastmoney.com/notices/detail/000001/AN2.html)"])
    advice.bind_delivery(record, dict(receipt, edited=True))
    assert record["notice_ids"] == ["AN1"]
    advice.bind_delivery(record, receipt)
    assert record["notice_ids"] == ["AN1", "AN2"]


def test_no_gap_inference_or_untradeable_exit():
    _, calls = issue()
    c = calls[0]

    def check(bars, fact=None):
        return advice.review_condition(c, DAY, DATES[2], CAL, DATES[0], bars, fact or {})

    assert not check(BARS, {"price_conflict": True})
    assert not check({**BARS, DATES[0]: (10, 10, 10, 10, 5)})
    assert not check({d: v for d, v in BARS.items() if d != DATES[1]})
    assert "首次跌破" in check(BARS)
    for d, quote in [(DATES[2], (10, 10, 10, 10, 5)), (DAY, (10, 9.6, 11, 9, 5))]:
        trial = advice.settled_result(c, {**BARS, d: quote}, BARS, DATES[:5])
        assert trial["net"] == pytest.approx(3.8) and "exit_gap" not in trial
    c["check"]["first"] = DATES[4]
    assert not advice.exit_comparison(c, BARS, DATES[:5])


def test_disclosed_interim_check_only_once():
    history, calls = issue()
    fact = dict(period="2026-06-30", notice=DATES[27], cash=-.1, profit_growth=-1)
    c = calls[2]
    history[DAY]["calls"] = [c]

    def review(i):
        return advice.review_calls(history, DATES[i], CAL, {}, lambda *args: {}, facts={CODE: fact})["alerts"]

    assert not review(26)
    assert "经营现金流" in review(27)[0]
    assert not review(28) and "result" not in c and c["check"]["first"] == DATES[27]


def test_crossing_is_new_for_only_one_session():
    series = [dict(day=d, gain=g, bench=0) for d, g in zip(DATES, [1, -1, 2, -3, -4])]
    assert path_review(series[:3]) == ("06-10 一度亏损1.00%，06-11 转盈", True)
    assert path_review(series[:4]) == ("06-11 一度盈利2.00%，06-12 转亏", True)
    assert not path_review(series)[1]


def test_new_evidence_is_dated_ranked_and_resumes_after_an_outage():
    history = {DAY: dict(published=True, watch={CODE: {}}, financials={CODE: FACT}, notice_ids=["old"]),
               DATES[0]: dict(published=False, notice_ids=["new"]),
               DATES[1]: dict(published=True, notice_gaps=[CODE], notice_checked=[])}
    names = {CODE: "样本"}
    news = [dict(id=i, title=t, date=d) for i, t, d in [
        ("old", "问询", DAY), ("new", "问询延期", DATES[0]), ("risk", "业绩预减", DATES[2]),
        ("future", "立案调查", DATES[3])]]
    rows, seen = changes(DATES[2], history, names, {CODE: dict(FACT, cash=-.4)}, {CODE: news})
    assert seen == ["new", "old", "risk"]
    assert rows[0]["text"] == "业绩预减"
    assert "同期数据" in rows[1]["text"] and "延期" in rows[2]["question"]
    assert changes(DATES[2], history, names, {}, None)[0][0]["title"] == "公告待核"
    assert not changes(DATES[2], history, names, {CODE: FACT}, {})[0]


def test_do_not_lose_a_condition_with_an_unsent_draft():
    history, _ = issue()
    result = advice.review_calls(history, DATES[1], CAL, {}, bars={CODE: BARS})
    assert result["unchecked"] == ["样本财报"]
    history[DATES[1]] = dict(published=False, alerts=result["alerts"])
    assert len(pending_alerts(DATES[2], history)) == 2
    assert not pending_alerts(DATES[8], history)
    history[DATES[2]] = dict(published=True)
    assert not pending_alerts(DATES[3], history)


def test_fetch_old_financials_without_extra_market_queries(monkeypatch):
    monkeypatch.setattr(data, "report_index", lambda *args: [])
    monkeypatch.setattr(data, "market", lambda *args: {})
    monkeypatch.setattr(data, "daily", lambda *args: {})
    monkeypatch.setattr(data, "announcements", lambda codes, *args: {c: [] for c in codes})
    monkeypatch.setattr(data, "tracked_facts", lambda codes, day: {c: FACT for c in codes})
    bars, facts, news, _ = data.collect([], set(), DAY, datetime.fromisoformat(DAY), {CODE})
    assert facts[CODE] == FACT and CODE not in bars and CODE not in news


def test_render_verified_conditions_and_updates(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    history, calls = issue()
    row = dict(name="样本", code=CODE, valid=True, risk="需求", watch="订单")
    history[DAY]["calls"] = advice.propose(DAY, CAL, [CODE], {CODE: row}, {CODE: QUOTE}, {CODE: FACT}, {})
    updates = [dict(title="原条件复查", text=f"收盘跌破 {i}", question="核对公告原文") for i in range(3)]
    path = write_report(DAY, [CODE], {CODE: row}, {}, [], {}, [], [], edition={"updates": updates})
    for file in (path, path.with_suffix(".txt"), path.with_suffix(".cards.json")):
        body = file.read_text()
        assert "本期变化" in body and "收盘跌破 2" in body and "核对公告原文" in body
    cards = json.loads(path.with_suffix(".cards.json").read_text())
    advice.bind_delivery(history[DAY], dict(cards=cards, confirmed_at=DAY+"T21:00:00+08:00"))
    assert all(c["check"]["verified"] for c in history[DAY]["calls"])
