"""Receipt-bound ten-session comparisons and fiscal-year evidence."""
from copy import deepcopy

import exchange_calendars as xc
import pytest

from src.core import watchlist_advice as ad
from src.core import watchlist_data as data
from src.core import watchlist_earnings as e
from src.core.watchlist_card import analysis_lines

CAL = xc.get_calendar("XSHG")
CODE = "600000"
DAY = "2026-06-08"
DATES = [d.date().isoformat() for d in CAL.sessions_in_range(DAY, "2026-07-31")]
REPORT = dict(SECURITY_CODE=CODE, REPORTDATE="2025-12-31", NOTICE_DATE="2026-04-01",
              YSTZ=2, SJLTZ=20, MGJYXJJE=1, PARENT_NETPROFIT=110000000)
FORECAST = dict(SECURITY_CODE=CODE, REPORT_DATE="2025-12-31", NOTICE_DATE="2026-01-27",
                PREDICT_FINANCE_CODE="004", PREDICT_AMT_LOWER=100000000, PREDICT_AMT_UPPER=112000000)


def test_asof():
    fy = e.annual(CODE, [REPORT], DAY)
    assert fy["quality"]
    assert not e.annual(CODE, [REPORT], REPORT["NOTICE_DATE"])
    for other in [dict(UPDATE_DATE=DAY), dict(EITIME="bad"), dict(SECURITY_CODE="600001"),
                  dict(REPORTDATE="2025-09-30"), dict(YSTZ=float("nan"))]:
        assert not e.annual(CODE, [{**REPORT, **other}], DAY)
    assert not e.annual(CODE, [REPORT], "2027-06-08")
    assert not e.annual(CODE, [REPORT, REPORT], DAY)
    for field in ("SJLTZ", "YSTZ", "MGJYXJJE", "PARENT_NETPROFIT"):
        assert not e.annual(CODE, [{**REPORT, field: -1}], DAY)["quality"]


def test_issuer_band():
    fy = e.annual(CODE, [REPORT], DAY)
    later = dict(FORECAST, NOTICE_DATE="2026-02-27", PREDICT_AMT_LOWER=111000000)
    flash = dict(FORECAST, NOTICE_DATE="2026-02-06")
    assert e.comparison(CODE, fy, [FORECAST, later], [])["keep"] is False
    item = e.comparison(CODE, fy, [FORECAST, later], [flash])
    assert item["keep"] and item["status"] == "预告内" and "1.10亿元" in e.explanation(item)
    for wrong in [dict(NOTICE_DATE="2026-04-01"), dict(SECURITY_CODE="600001"),
                  dict(REPORT_DATE="2025-09-30"), dict(PREDICT_FINANCE_CODE="005")]:
        assert e.comparison(CODE, fy, [{**FORECAST, **wrong}], [])["status"] == "无可比预告"
    for bad in [None, [dict(FORECAST, PREDICT_AMT_LOWER=120000000)],
                [FORECAST, dict(FORECAST, PREDICT_AMT_LOWER=0)], [dict(FORECAST, PREDICT_AMT_UPPER=None)]]:
        assert e.comparison(CODE, fy, bad, [])["keep"] is None
    assert e.comparison(CODE, fy, [], None)["keep"] is None


def test_batch(monkeypatch):
    def stub(url, **params):
        assert params["reportName"] == "RPT_PUBLIC_OP_NEWPREDICT"
        assert CODE in params["filter"] and "004" in params["filter"]
        return {"result": {"data": [FORECAST], "pages": 1}}
    monkeypatch.setattr(data, "get", stub)
    assert data.earnings_rows([CODE], DAY, True) == [FORECAST]
    monkeypatch.setattr(data, "get", lambda *a, **k: {"result": {"data": [FORECAST], "pages": 2}})
    assert data.earnings_rows([CODE], DAY, False) is None


def issue(day=DAY, busy=()):
    rows = {CODE: dict(name="样本", valid=True, risk="回款", watch="跟踪库存")}
    quote = dict(price=10, low=9, ma5=9.8, ma20=9.6, change=2, ratio=1.3)
    facts = {CODE: dict(period="2026-03-31", profit_growth=20, cash=.2,
                        earnings=e.comparison(CODE, e.annual(CODE, [REPORT], day), [FORECAST], []))}
    calls = ad.propose(day, CAL, [CODE], rows, {CODE: quote}, facts, {})
    e.annotate(calls, rows, facts, busy)
    record = dict(published=True, calls=calls[:1])
    return record, dict(confirmed_at=day+"T20:00:00+08:00", cards=[calls[0]["mark"], *analysis_lines(rows[CODE])])


def test_forward_ten():
    r, receipt = issue()
    trial = r["calls"][0]["ten"]
    for changed in [dict(receipt, edited=True), dict(receipt, recovered=True),
                    dict(receipt, cards=receipt["cards"][:1])]:
        tmp = deepcopy(r)
        ad.bind_delivery(tmp, changed)
        assert not tmp["calls"][0]["ten"].get("verified")
    ad.bind_delivery(r, receipt)
    assert trial["verified"]
    prices = {d: (10, 11, 12, 9, 100) for d in DATES}
    market = {d: (10, 10, 12, 9, 100) for d in DATES}
    busy = {}
    hist = {DAY: r}
    ad.review_calls(hist, DATES[6], CAL, market, lambda *a: prices, ongoing=busy)
    assert (CODE, 10) in busy and "result" not in trial
    assert "ten" not in issue(DATES[6], {CODE})[0]["calls"][0]
    old, rec = issue(DATES[6])
    ad.bind_delivery(old, rec)
    hist[DATES[6]] = old
    pending = ad.review_calls(hist, DATES[10], CAL, market, lambda *a: {})
    assert "待补1批" in pending["comparison"][-1] and "result" not in trial
    grade = ad.review_calls(hist, DATES[16], CAL, market, lambda *a: prices)
    assert trial["result"]["net"] == pytest.approx(9.8)
    assert trial["result"]["end"] == DATES[10] and "1/1命中" in grade["comparison"][-1]
    assert "result" not in old["calls"][0]["ten"]
    assert not ad.review_calls(hist, DATES[17], CAL, market, lambda *a: {})["changes"]
    assert "无样本" in e.summary([(DAY, trial)], {DAY})[0]


def test_forecast_explicit_target_and_units(monkeypatch):
    import json
    from src.core import watchlist_sources as sources

    example = "预计2025-2027年公司归母净利润分别为1.1/1.2/1.3亿元"
    assert e.forecast_value(example, "2025") == 1.1
    for s in (example.replace("归母净利", "扣非净利"), example.replace("亿元", "万元"),
              example.replace("2025", "2024"), example + example.replace("1.1", "1.8")):
        assert e.forecast_value(s, "2025") is None
    r = dict(publishDate="2025-10-30", stockCode=CODE, orgCode="10002222", infoCode="AP2025103012345678")
    reports = [r, dict(r, orgCode="10003333", stockCode="000001"), dict(r, orgCode="10004444"),
               dict(r, orgCode="10005555", infoCode="AP2026010112345678"), dict(r, publishDate="2025-10-29")]
    monkeypatch.setattr(sources, "document", lambda *a, **k: json.dumps({"data": reports}))
    monkeypatch.setattr(sources, "extract_record", lambda _: example)
    item = e.comparison(CODE, e.annual(CODE, [REPORT], DAY), [FORECAST], [])
    sample = sources.report_sample(CODE, item)
    assert len(sample) == 2
    old = dict(item, estimates=[sources.read_estimate(row, "2025") for row in sample])
    assert "2家" in e.broker_line(old)
    names = {CODE: {"earnings": item}}
    prior = {"2026-06-03": dict(published=False, financials={CODE: {"earnings": old}})}
    assert sources.estimate_candidates([CODE], names, prior, DAY) == [CODE]
    prior["2026-06-03"]["published"] = True
    assert not sources.estimate_candidates([CODE], names, prior, DAY)
    assert e.broker_line(item) == e.broker_line(old)
