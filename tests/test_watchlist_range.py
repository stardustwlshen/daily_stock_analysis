"""Time alignment, secondary quotes and scoring of confirmed next-session ranges."""
import json
from datetime import datetime

import exchange_calendars as xc
import pytest

from src.core import watchlist_advice as advice, watchlist_data as data, watchlist_digest as digest
from src.core.watchlist_range import estimate, evaluate, forecast

CAL = xc.get_calendar("XSHG")
CODE = "000001"
DAY = "2026-06-10"
STAMP = DAY + "T21:04:00+08:00"
DATES = [CAL.session_offset(CAL.date_to_session(DAY), n).date().isoformat() for n in range(-60, 3)]
NEXT = DATES[-2]
ROW = dict(name="样本", valid=True, code=CODE, thesis="订单", watch="需求", risk="回款")


def quotes():
    return {d: (10, 10, 10.5 if i <= 48 else 11, 9.8, 5) for i, d in enumerate(DATES)}


def test_rank_only_consumes_60_completed_sessions():
    bars = quotes()
    band = estimate(DAY, CAL, bars)
    assert band["high"] == 11 and band["low"] == 9
    bars[DATES[49]] = (10, 10, 10.5, 9.8, 5)
    bars[NEXT] = (10, 19, 19, 8, 100)
    assert estimate(DAY, CAL, bars)["high"] == 10.5
    del bars[DATES[11]]
    assert estimate(DAY, CAL, bars) is None


def test_grade_only_published_mark_and_exact_next_session(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    bars = {CODE: quotes()}
    hist = {}
    path = digest.compose(DAY, [CODE], hist, CAL, [], {}, [], {CODE: ROW.copy()},
                          (bars, {}, {}, {}), datetime.fromisoformat(STAMP), fetch=lambda _: [])
    entry = hist[DAY]
    band, = entry["ranges"]
    for suffix in [".txt", ".html", ".cards.json"]:
        assert band["mark"] in path.with_suffix(suffix).read_text()
    sent = json.loads(path.with_suffix(".cards.json").read_text())
    entry["published"] = True
    advice.bind_delivery(entry, dict(confirmed_at=STAMP, cards=sent, edited=True))
    assert not evaluate(hist, NEXT, CAL, bars)
    advice.bind_delivery(entry, dict(confirmed_at=STAMP, cards=sent))
    del bars[CODE][NEXT]
    assert "待核" in evaluate(hist, DATES[-1], CAL, bars)[0]
    bars[CODE][NEXT] = (10, 10, 11.01, 10, 1)
    summary = evaluate(hist, DATES[-1], CAL, bars)
    assert "0/1" in summary[0] and "越界" in summary[1]
    assert len(evaluate(hist, DATES[-1], CAL, bars)) == 1
    bars[CODE][NEXT] = (10, 10, 10, 10, 1)
    assert "0/1" in evaluate(hist, DATES[-1], CAL, bars)[0]


def test_conflicting_and_missing_hourly_prices(monkeypatch):
    bars = quotes()
    rows = [dict(day=d+" "+t+":00", open="10", close="10", volume="50")
            for d in DATES for t in ("10:30", "11:30", "14:00", "15:00")]
    monkeypatch.setattr(data, "get", lambda *a, **kw: rows)
    assert "1.00 倍" in data.session_detail(CODE, DAY, bars)["session"]
    rows[-9]["close"] = "11"
    conflict = data.session_detail(CODE, DAY, bars)
    assert conflict["price_conflict"]
    assert not forecast(DAY, CAL, [CODE], {CODE: ROW.copy()}, {CODE: bars}, {CODE: conflict})
    assert advice.views(DAY, ROW, {}, conflict, [])[5][0] == advice.NONE
    assert "不一致" in digest.reject({}, ROW, {}, conflict, [])
    rows.pop(-9)
    assert not data.session_detail(CODE, DAY, bars)


@pytest.mark.parametrize("confirmed", [DAY+"T14:59:00+08:00", NEXT+"T09:15:00+08:00"])
def test_unconfirmed_or_late_ranges_do_not_count(confirmed):
    band = dict(code=CODE, due=NEXT, confirmed_at=confirmed)
    assert evaluate({DAY: dict(published=True, ranges=[band])}, NEXT, CAL, {CODE: quotes()}) == []


def test_limited_calendar_and_new_earnings_field():
    short = xc.get_calendar("XSHG", start=DATES[-20], end=NEXT)
    assert estimate(DAY, short, quotes()) is None
    facts = data.dated_fact(CODE, [dict(SECURITY_CODE=CODE, NOTICE_DATE=DAY, REPORTDATE="2026-03-31",
                                       DEDUCT_BASIC_EPS=-0.45)], DAY)
    assert "扣非每股收益-0.45元" in facts["text"]
