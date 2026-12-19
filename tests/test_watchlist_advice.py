"""Forward-only advice and receipt checks. No models, external requests or live delivery."""
import json
from datetime import datetime

import exchange_calendars as xc
import pytest

from scripts import watchlist_issue as issue
from src.core import watchlist_advice as ad
from src.core import watchlist_data as data
from src.core.watchlist_digest import compose

CAL = xc.get_calendar("XSHG")
DAY = "2026-06-08"
CODE = "000001"
STAMP = DAY + "T21:20:00+08:00"
SESSIONS = [d.date().isoformat() for d in CAL.sessions_in_range(DAY, "2026-10-30")][1:]
Q = dict(price=10, low=9.3, ma5=9.8, ma20=9.6, change=2, ratio=1.3)
FACT = dict(period="2026-03-31", revenue_growth=9, profit_growth=12, cash=.3, trailing_eps=.6)
ROW = dict(code=CODE, name="样本", risk="库存上升", watch="复查回款", valid=True, thesis="订单增长")


def proposal():
    return ad.propose(DAY, CAL, [CODE], {CODE: ROW.copy()}, {CODE: Q}, {CODE: FACT}, {})


def prices(dates, last=11):
    bars = {s: (10, 10.3, 11, 9, 10) for s in dates}
    bars[dates[-1]] = (10, last, 12, 8, 11)
    return bars


def entry():
    calls = proposal()
    record = {"published": True, "calls": calls}
    ad.bind_delivery(record, {"confirmed_at": STAMP, "cards": [{"content": calls[0]["mark"]}]})
    return record


def test_horizons_and_guards():
    def actions(quote=Q, fact=FACT, row=ROW, news=()):
        return [v[0] for v in ad.views(DAY, row, quote, fact, news).values()]
    assert actions() == [ad.BUY]*3
    assert actions(dict(Q, price=9.9, ma5=10, ratio=.8)) == [ad.WAIT, ad.BUY, ad.BUY]
    assert actions(dict(Q, price=9.3, change=-3), dict(FACT, cash=-.4)) == [ad.AVOID, ad.AVOID, ad.WAIT]
    assert actions(fact=dict(FACT, trailing_eps=.1))[-1] == ad.WAIT
    assert actions(row=dict(ROW, decision="sell")) == [ad.WAIT]*3
    assert actions(news=[{"title": "收到立案调查通知"}]) == [ad.AVOID]*3
    assert actions(news=None) == [ad.NONE]*3
    assert actions(fact=dict(FACT, period="2026-09-30")) == [ad.NONE]*3
    assert actions(fact=dict(FACT, period="2024-09-30")) == [ad.NONE]*3
    assert actions(fact=dict(FACT, trailing_eps=None))[-1] == ad.NONE


def test_one_frozen_decision_per_term_and_late_fill():
    hist = {DAY: entry()}
    index = prices(SESSIONS)
    calls = hist[DAY]["calls"]
    assert [c["due"] for c in calls] == [SESSIONS[n-1] for n in ad.TERMS]
    def load(code, end):
        assert code == CODE
        return prices([d for d in SESSIONS if d <= end])
    def absent(*args):
        return {}
    assert ad.review_calls(hist, SESSIONS[3], CAL, index, absent)["waiting"] == 3
    assert ad.review_calls(hist, SESSIONS[4], CAL, index, absent)["missing"] == 1
    partial = ad.review_calls(hist, SESSIONS[5], CAL, index, load)
    assert len(partial["changes"]) == 1 and partial["count"] == 1 and partial["waiting"] == 2
    assert calls[0]["result"]["net"] == pytest.approx(9.8)
    assert calls[0]["result"]["alpha"] == pytest.approx(6.8)
    assert calls[0]["result"]["end"] == SESSIONS[4]
    final = ad.review_calls(hist, SESSIONS[59], CAL, index, load)
    assert len(final["changes"]) == 2 and len(final["scores"]) == 3
    assert ad.review_calls(hist, SESSIONS[60], CAL, index, absent)["changes"] == []
    assert calls[0]["result"]["net"] == pytest.approx(9.8)
    assert all("样本少" in line for line in final["scores"])


@pytest.mark.parametrize("action,close,bench,expect", [
    (ad.BUY, 10.01, 9, "亏损"),
    (ad.BUY, 10.02, 9.5, "净收益持平"),
    (ad.BUY, 11, 10.5, "命中"),
    (ad.BUY, 11, 11.5, "盈利但未跑赢"),
    (ad.WAIT, 11, 10.5, "错过机会"),
    (ad.WAIT, 11, 11.5, "未同时盈利并跑赢"),
    (ad.AVOID, 9, 10, "避开下跌"),
    (ad.AVOID, 11, 10, "错过上涨"),
])
def test_no_credit_for_waiting_or_for_merely_beating_a_falling_market(action, close, bench, expect):
    dates = SESSIONS[:5]
    call = dict(proposal()[0], action=action)
    result = ad.settled_result(call, prices(dates, close), prices(dates, bench), dates)
    assert result["verdict"] == expect
    line, = ad.summarize([(DAY, dict(call, result=result))])
    assert ("命中" in line) == (action == ad.BUY)


def test_not_tradable_and_missing_sessions_stay_unscored():
    dates = SESSIONS[:5]
    bars = prices(dates)
    del bars[dates[2]]
    assert ad.settled_result(proposal()[0], bars, prices(dates), dates) is None
    bars = prices(dates)
    bars[dates[0]] = (10, 10, 10, 10, 10)
    assert ad.settled_result(proposal()[0], bars, prices(dates), dates) is None


def test_no_retroactive_calls_or_empty_receipt():
    for stamp in [None, DAY + "T20:00:00", SESSIONS[0]+"T09:15:00+08:00", DAY+"T12:00:00+08:00"]:
        assert not ad.timely({"confirmed_at": stamp}, DAY, SESSIONS[0])
    assert ad.timely({"confirmed_at": SESSIONS[0]+"T08:59:00+08:00"}, DAY, SESSIONS[0])
    for published, edited, match in [(False, False, True), (True, True, True), (True, False, False)]:
        rec = {"published": published, "calls": proposal()}
        ad.bind_delivery(rec, {"confirmed_at": STAMP, "edited": edited,
                              "cards": [rec["calls"][0]["mark"] if match else "another call"]})
        assert not any(c.get("confirmed_at") for c in rec["calls"])


def test_recovered_message_id_does_not_prove_the_advice_text(monkeypatch):
    from scripts import publish_watchlist_cards as sender
    monkeypatch.setattr(sender, "find_receipts", lambda *_: {"id": "收盘观察 · " + DAY})
    cards = [{"content": proposal()[0]["mark"]}]
    recovered = []
    ids = sender.deliver(DAY, cards, {}, "chat", datetime.fromisoformat(STAMP), recovered=recovered)
    assert ids == recovered == ["id"]
    record = {"published": True, "calls": proposal()}
    ad.bind_delivery(record, dict(confirmed_at=STAMP, recovered=bool(recovered), cards=cards))
    assert not any(c.get("confirmed_at") for c in record["calls"])


def test_repetitions_are_not_extra_wins_and_changes_cannot_erase_losses():
    first, second, third = entry(), entry(), entry()
    for i, rec in enumerate((second, third)):
        for call in rec["calls"]:
            call.update(confirmed_at=SESSIONS[i]+"T21:10:00+08:00", due=SESSIONS[i+call["term"]])
    third["calls"][0]["action"] = ad.AVOID
    hist = {DAY: first, SESSIONS[0]: second, SESSIONS[1]: third}
    grade = ad.review_calls(hist, SESSIONS[6], CAL, prices(SESSIONS), lambda code, end: prices([s for s in SESSIONS if s <= end], 9))
    assert grade["count"] == 2 and grade["waiting"] == 2
    assert second["calls"][0]["repeat"]
    assert "亏损" in grade["changes"][0] and "避开下跌" in grade["changes"][1]


def test_card_receipt_and_next_stage_use_the_same_marks(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    bars = prices([d.date().isoformat() for d in CAL.sessions_in_range("2026-04-08", DAY)])
    hist = {}
    path = compose(DAY, [CODE], hist, CAL, [], {}, [], {CODE: ROW.copy()},
                   ({CODE: bars}, {CODE: FACT}, {}, {}), datetime.fromisoformat(STAMP), fetch=lambda _: [])
    for file in issue.paths(DAY).values():
        assert all(term in file.read_text() for term in ad.TERMS.values())
    cards = json.loads(path.with_suffix(".cards.json").read_text())
    vault = {issue.ARCHIVE: {"day": DAY, "history": hist},
             issue.RECEIPT: dict(day=DAY, cards=cards, receipts=["sent"], confirmed_at=STAMP)}
    monkeypatch.setattr(issue, "box", lambda: None)
    monkeypatch.setattr(issue, "latest", vault.get)
    assert issue.plan(SESSIONS[0], "watchlist-stage", now=datetime.fromisoformat(
        SESSIONS[0]+"T19:00:00+08:00")) == "generate"
    saved = json.loads(issue.HISTORY.read_text())[DAY]
    assert len(saved["calls"]) == 3 and all(c["confirmed_at"] == STAMP for c in saved["calls"])
    compose(DAY, [CODE], hist, CAL, [], {}, [], {CODE: ROW.copy()},
            ({CODE: bars}, {CODE: FACT}, {}, {}), datetime.fromisoformat(STAMP), replay=True)
    assert hist[DAY]["calls"] == []


def test_eps_as_of_and_incomplete_calendar():
    def fact(period, notice, eps):
        return dict(REPORTDATE=period, NOTICE_DATE=notice, BASIC_EPS=eps, SECURITY_CODE=CODE)
    rows = [fact("2026-03-31", "2026-04-25", .3), fact("2025-12-31", "2026-04-20", .5),
            fact("2025-03-31", "2025-04-29", .15)]
    assert data.trailing_eps(CODE, rows, DAY, "2026-03-31") == pytest.approx(.65)
    rows[2]["UPDATE_DATE"] = "2026-06-10"
    assert data.trailing_eps(CODE, rows, DAY, "2026-03-31") is None
    short = xc.get_calendar("XSHG", start="2026-03-02", end=SESSIONS[6])
    assert set(ad.deadlines(short, DAY)) == {1, 5}
    hist = {DAY: entry()}
    for c in hist[DAY]["calls"]:
        c["due"] = None
    ad.review_calls(hist, SESSIONS[4], short, prices(SESSIONS), lambda *_: {})
    assert hist[DAY]["calls"][-1]["due"] is None
    grade = ad.review_calls(hist, SESSIONS[59], CAL, prices(SESSIONS), lambda *_: prices(SESSIONS))
    assert grade["count"] == 3


def test_comparison_drops_incomplete_dates_and_weights_dates_equally():
    def item(day, action, gross):
        return day, dict(action=action, term=5, result=dict(gross=gross))

    d1, d2, d3 = SESSIONS[:3]
    calls = [item(d1, ad.BUY, 2), item(d1, ad.WAIT, 1), item(d1, ad.AVOID, 1),
             item(d2, ad.BUY, 4), item(d2, ad.WAIT, 1),
             item(d3, ad.BUY, -20), item(d3, ad.WAIT, 1)]
    summary = ad.matched_comparison(calls, 5, {(d3, 5)})
    assert "2期" in summary and "领先2.00" in summary and "样本少" in summary
    assert not ad.matched_comparison(calls, 20, set())


def test_adjusted_returns_require_the_requested_basis(monkeypatch):
    prices = [[DAY, 11, 10, 11, 9, 10]]
    result = {"data": {"sz000001": {"day": prices}}}
    monkeypatch.setattr(data, "get", lambda *args, **kwargs: result)
    with pytest.raises(KeyError):
        ad.adjusted(CODE, DAY)
    result["data"]["sz000001"]["qfqday"] = [[DAY, 10, 9, 11, 8, 10]]
    assert ad.adjusted(CODE, DAY)[DAY][1] == 9
    assert data.daily(CODE, DAY)[DAY][1] == 10
