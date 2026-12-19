"""One entry across holding periods, using evidence frozen in the actual close report."""
from copy import deepcopy
from datetime import datetime
import json

import exchange_calendars as xc
import pytest

from src.core import watchlist_advice as ad
from src.core import watchlist_horizons as windows
from src.core.watchlist_data import INDEX
from src.core.watchlist_digest import compose
from src.core.watchlist_earnings import forecast_value

CODE = "600995"
CAL = xc.get_calendar("XSHG")
DATES = [s.date().isoformat() for s in CAL.sessions_in_range("2026-05-06", "2026-11-30")]
DAY = DATES[45]
STAMP = DAY+"T20:00:00+08:00"
FY = dict(period="2025-12-31", notice="2026-03-31", eps=.5, quality=True, cash=.6, sales=4,
          profit=120000000, growth=9, status="预告内", keep=True,
          estimates=[dict(org="1", value=.9), dict(org="2", value=1.1)])


def test_unambiguous_profit_table():
    table = "预测表 2023A 2024A 2025E 2026E 2027E\n营业收入 3 4 5 6 7\n归母净利润（百万元） 700 800 1,235 1,240 1,450\n同比"
    def parse(text, year, prior=8e8):
        return forecast_value(text, year, prior)

    assert parse(table, 2025) == 12.35
    assert parse(table, 2025, 8e9) is None
    assert parse(table, 2025, None) is None
    assert parse(table.replace("百万元", "亿元"), 2025, 8e10) == 1235
    assert parse(table.replace("1,235", "-13.5"), 2025) == -.135
    for a, b in [("2023A", "2022A"), ("2025E", "2025A"), ("百万元", "万元"), ("归母", "扣非归母"),
                 ("800 ", ""), ("1,235", "12,35"), ("1,450", "1,450 6"), ("2027E", "2028E")]:
        assert parse(table.replace(a, b), 2025) is None
    assert parse(table, 2026) is None
    assert parse(table + "\n预计2025-2027年归母净利润18/20/30亿元", 2025) is None
    assert parse(table + "\n" + table.replace("1,235", "1,365"), 2025) is None


def prices():
    b = {d: (10, 10, 11, 9, 100) for d in DATES}
    b[DAY] = (10, 11, 12, 9, 200)
    for h in (10, 20, 40):
        b[DATES[45+h]] = (10, 10+h/10, 15, 9, 100)
    m = {d: (100, 100, 101, 99, 100) for d in DATES}
    return b, m


def test_no_future_or_missing_evidence():
    b, m = prices()
    assert windows.context(FY, b, m, DAY)["lead"] == pytest.approx(10)
    assert windows.context(dict(FY, notice=DAY), b, m, DAY)["quality"] is None
    assert windows.context(dict(FY, eps=0), b, m, DAY)["pe"] is None
    b.pop(DATES[32])
    assert windows.context(FY, b, m, DAY)["lead"] is None
    assert windows.context(dict(FY, estimates=FY["estimates"][:1]*2), b, m, DAY)["estimate"] is None


def test_receipt_matching_and_complete_horizons(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    b, m = prices()
    row = dict(code=CODE, name="测试", valid=True, risk="回款", watch="收盘", advice="跟踪", thesis="量价")
    fact = dict(period="2026-03-31", cash=1, profit_growth=10, earnings=FY, industry="电力")
    hist = {}
    path = compose(DAY, [CODE], hist, CAL, [], {}, [], {CODE: row}, ({CODE: b, INDEX: m}, {CODE: fact}, {}, {}),
                   datetime.fromisoformat(STAMP), fetch=lambda _: [])
    cards = json.loads(path.with_suffix(".cards.json").read_text())
    rec = hist[DAY]
    rec["published"] = True
    call = rec["calls"][0]
    trial = call["horizons"]
    assert "静态市盈率22.0倍" in trial["line"] and "中位数+20.0%" in trial["line"]
    assert trial["line"] in path.read_text()
    receipt = dict(cards=cards, confirmed_at=STAMP)
    for change in [dict(edited=True), dict(recovered=True), dict(cards=[call["mark"], call["check"]["line"]])]:
        bad = deepcopy(rec)
        ad.bind_delivery(bad, dict(receipt, **change))
        assert not bad["calls"][0]["horizons"].get("verified")
    late = deepcopy(rec)
    ad.bind_delivery(late, dict(receipt, confirmed_at=DATES[46]+"T09:15:00+08:00"))
    busy = {}
    ad.review_calls({DAY: late}, DATES[66], CAL, m, lambda *_: b, ongoing=busy)
    assert (CODE, 40) not in busy
    ad.bind_delivery(rec, receipt)
    assert trial["verified"]
    ad.review_calls(hist, DATES[84], CAL, m, lambda *_: b, ongoing=busy)
    assert (CODE, 40) in busy and "results" not in trial
    new = {k: v for k, v in call.items() if k != "horizons"}
    windows.annotate([new], {CODE: row}, {}, {}, m, DAY, busy)
    assert "horizons" not in new
    flat = dict(b)
    flat[DATES[65]] = (10, 10, 10, 10, 100)
    missing = ad.review_calls(hist, DATES[85], CAL, m, lambda *_: flat)
    assert "results" not in trial and "到期待核1批" in missing["comparison"][-1]
    grade = ad.review_calls(hist, DATES[86], CAL, m, lambda *_: b)
    assert any("同起点10/20/40" in s for s in grade["changes"])
    values = list(trial["results"].values())
    assert {r["start"] for r in values} == {DATES[46]}
    assert [r["net"] for r in values] == pytest.approx([9.8, 19.8, 39.8])
    assert "同起点模拟" in grade["comparison"][-1]
    again = ad.review_calls(hist, DATES[87], CAL, m, lambda *_: {})
    assert not any("同起点" in s for s in again["changes"])
    other = dict(horizons=dict(trial, pe=26))
    assert "经营达标" in windows.summary([(DAY, call, "", ""), (DAY, other, "", "")])[1]
    assert len(windows.summary([(DAY, call, "", ""), (DAY, dict(horizons={}), "", "")])) == 1


def test_later_guidance_does_not_reopen_research_window(monkeypatch):
    from src.core import watchlist_sources as sources
    from src.core.watchlist_earnings import annual, comparison

    row = dict(SECURITY_CODE=CODE, REPORTDATE=FY["period"], NOTICE_DATE=FY["notice"],
               BASIC_EPS=.5, MGJYXJJE=1, SJLTZ=3, YSTZ=2, PARENT_NETPROFIT=12e8)
    prior = dict(row, REPORTDATE="2024-12-31", NOTICE_DATE="2025-03-31", PARENT_NETPROFIT=8e8)
    item = annual(CODE, [row, prior], DAY)
    assert item["prior_profit"] == 8e8
    assert annual(CODE, [row, dict(prior, UPDATE_DATE=DAY)], DAY)["prior_profit"] is None
    g = dict(SECURITY_CODE=CODE, REPORT_DATE=FY["period"], NOTICE_DATE="2025-11-03",
             PREDICT_FINANCE_CODE="004", PREDICT_AMT_LOWER=10e8, PREDICT_AMT_UPPER=13e8)
    item = comparison(CODE, item, [g, dict(g, NOTICE_DATE="2026-01-03")], [])
    assert item["first_guidance"] == "2025-11-03" and item["forecast"] == "2026-01-03"
    r = dict(stockCode=CODE, publishDate="2025-11-04", orgCode="80000031", infoCode="AP2025110412345678")
    monkeypatch.setattr(sources, "document", lambda *a, **kw: json.dumps({"data": [r]}))
    assert not sources.report_sample(CODE, item)


def test_annual_event_does_not_require_buy_or_repeat(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    b, m = prices()
    b[DAY] = (10, 10, 11, 9, 100)
    row = dict(code=CODE, name="测试", valid=True, risk="回款", watch="收盘", advice="跟踪", thesis="量价")
    fy = dict(FY, notice=DATES[44], flash=DATES[15])
    fact = dict(period="2026-03-31", cash=-1, profit_growth=10, earnings=fy, industry="电力")
    hist = {}
    path = compose(DAY, [CODE], hist, CAL, [], {}, [], {CODE: row}, ({CODE: b, INDEX: m}, {CODE: fact}, {}, {}),
                   datetime.fromisoformat(STAMP), fetch=lambda _: [])
    cards = json.loads(path.with_suffix(".cards.json").read_text())
    r = hist[DAY]
    r["published"] = True
    assert all(c["action"] != ad.BUY for c in r["calls"])
    event, = r["annual_events"]
    assert event["horizons"]["prior"] and "已有预告" in event["horizons"]["line"]
    assert not windows.annual_events([CODE], {CODE: row}, {CODE: fact}, {CODE: b}, m, DATES[46], DAY, ad.COST)
    ad.bind_delivery(r, dict(cards=cards, confirmed_at=STAMP, edited=True))
    ad.bind_delivery(r, dict(cards=[event["mark"]], confirmed_at=STAMP))
    assert "confirmed_at" not in event
    ad.bind_delivery(r, dict(cards=cards, confirmed_at=STAMP))
    assert event["confirmed_at"] == STAMP
    r["calls"], r["ranges"] = [], []
    assert not ad.review_calls(hist, DATES[84], CAL, m, lambda *_: b)["changes"]
    grade = ad.review_calls(hist, DATES[85], CAL, m, lambda *_: b)
    assert grade["count"] == 0 and "年报观察" in grade["changes"][0]
    assert "高于预测1笔" in grade["comparison"][-1]
    assert not ad.review_calls(hist, DATES[86], CAL, m, lambda *_: b)["changes"]
