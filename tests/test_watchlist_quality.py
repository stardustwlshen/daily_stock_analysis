"""Offline checks for statement dates and forward-only watchlist comparisons."""
from datetime import datetime

import exchange_calendars as xc
import pytest

from src.core import watchlist_advice as advice
from src.core import watchlist_data as data
from src.core.watchlist_digest import brief, compose
from src.core.watchlist_financials import filing_link, financial_checks

CODE, DAY = "000001", "2025-11-03"
CAL = xc.get_calendar("XSHG")
STAMP = DAY + "T21:00:00+08:00"
FACT = dict(period="2025-09-30", profit_growth=12, cash=-.5, revenue_growth=2, trailing_eps=.75)
QUOTE = dict(price=10, low=9.3, ma5=9.9, ma20=9.6, ratio=1.3, change=2)
ROW = dict(valid=True, code=CODE, name="样本", watch="检查回款", risk="交付延期", thesis="收入增长")
DATES = [d.date().isoformat() for d in CAL.sessions_in_range(DAY, "2026-03-31")][1:]


def row(period, amount, **more):
    return dict(SECURITY_CODE=CODE, REPORT_TYPE_CODE="001", REPORT_DATE=period, NOTICE_DATE="2025-10-31",
                NETCASH_OPERATE=amount * 1e8, **more)


def statements():
    return dict(CASHFLOW=[row("2025-09-30", -4), row("2025-06-30", -6),
                          row("2024-12-31", 9), row("2024-09-30", 2)],
                BALANCE=[row("2025-09-30", 0, ACCOUNTS_RECE=150, INVENTORY=6),
                         row("2024-09-30", 0, ACCOUNTS_RECE=100, INVENTORY=0)],
                INCOME=[row("2025-09-30", 0, TOTAL_OPERATE_INCOME=102, DEDUCT_PARENT_NETPROFIT=25),
                        row("2024-09-30", 0, TOTAL_OPERATE_INCOME=100, DEDUCT_PARENT_NETPROFIT=20)])


def test_matched_evidence_and_primary_question():
    checks = financial_checks(FACT, CODE, DAY, statements())
    assert checks["cash_ttm"] == 3e8 and "单季+2.00亿元" in checks["cash_detail"]
    assert "年内仍净流出" in checks["challenge"]
    assert "应收账款+50.0%" in checks["balance_detail"] and "存货" not in checks["balance_detail"]
    assert "扣非净利+25.0%" in checks["balance_detail"]
    context = brief(dict(FACT, **checks), QUOTE, [], {}, "")
    assert all(checks[k] in context for k in ("cash_detail", "balance_detail", "challenge"))
    tables = statements()
    del tables["CASHFLOW"]
    assert "高出营收48.0个百分点" in financial_checks(FACT, CODE, DAY, tables)["challenge"]
    assert financial_checks(FACT, CODE, DAY, {}) == {}


@pytest.mark.parametrize("change", [
    {"SECURITY_CODE": "000002"}, {"NOTICE_DATE": "2025-11-04"}, {"UPDATE_DATE": "2025-11-04"},
    {"NOTICE_DATE": "2024-02-30"}, {"REPORT_TYPE_CODE": "002"}, {"NETCASH_OPERATE": float("nan")},
])
def test_rejects_unusable_prior_values(change):
    tables = statements()
    tables["CASHFLOW"][-1].update(change)
    result = financial_checks(FACT, CODE, DAY, tables)
    assert "cash_ttm" not in result and "上年同期" not in result["cash_detail"]
    assert "单季" in result["cash_detail"]


def test_first_and_last_quarter_duplicate_and_conflict():
    tables = statements()
    tables["CASHFLOW"].append(row("2025-03-31", -1))
    assert financial_checks(dict(FACT, period="2024-12-31", cash=.8), CODE, DAY, tables)["cash_ttm"] == 9e8
    q1 = financial_checks(dict(FACT, period="2025-03-31"), CODE, DAY, tables)
    assert "净流出1.00亿" in q1["challenge"] and "cash_ttm" not in q1
    bad = financial_checks(dict(FACT, cash=.1), CODE, DAY, tables)
    assert "不一致" in bad["challenge"] and "cash_ttm" not in bad
    tables["CASHFLOW"].append(row("2025-09-30", 1))
    assert "cash_detail" not in financial_checks(FACT, CODE, DAY, tables)


def calls(fact, row=ROW, news=(), previous=None, q=QUOTE):
    return advice.propose(DAY, CAL, [CODE], {CODE: row.copy()}, {CODE: q}, {CODE: fact}, {CODE: news}, previous)


def test_one_input_at_a_time_and_no_public_promotion():
    base = calls(FACT)
    marked = calls(dict(FACT, cash_ttm=3e8))
    assert [c["mark"] for c in marked] == [c["mark"] for c in base]
    assert marked[1]["action"] == advice.WAIT and marked[1]["cash_test"] == "新增"
    assert "cash_test" not in marked[2]
    assert calls(dict(FACT, cash=.2, cash_ttm=-5))[1]["cash_test"] == "剔除"
    caution = dict(ROW, score=30, model="route/gpt-5")
    positive = dict(FACT, cash=.2)
    assert all(c["veto_model"] == "GPT" for c in calls(positive, caution))
    assert "veto_model" not in calls(FACT, caution)[1]
    assert all("veto_model" not in c for c in calls(positive, caution, [{"title": "问询回复"}]))
    assert all("veto_model" not in c for c in calls(positive, caution, q=dict(QUOTE, price=12)))
    assert calls(positive, dict(caution, model="private/unknown"))[0]["veto_model"] == "其他或未知模型"


def test_comparisons_use_only_complete_dates_and_report_concentration():
    def item(day, code, net):
        return day, dict(code=code, name=code, term=20, result=dict(net=net, win=net > 0, alpha=net),
                         cash_test="新增")
    rows = [item(DAY, "甲", 50), item(DATES[0], "乙", -2), item(DATES[1], "乙", -3)]
    lines = list(advice.comparison_scores(rows, {(DATES[1], 20)}))
    assert len(lines) == 1 and "2期2股2笔" in lines[0]
    assert "净亏1笔" in lines[0] and "盈利且跑赢1笔" in lines[0]
    assert "平均超额+24.00" in lines[0] and "甲后-2.00" in lines[0]


def prices(end, close=11):
    return {s: (10, close, 12, 9, 20) for s in DATES if s <= end}


def test_interim_only_then_fixed_horizon_and_model_accountability():
    original = calls(dict(FACT, cash=.3))
    veto = calls(dict(FACT, cash=.3), dict(ROW, decision="sell", model="deepseek-flash"))
    record = dict(published=True, calls=[original[2], veto[0]])
    history = {DAY: record}
    issued = {"confirmed_at": STAMP, "cards": [c["mark"] for c in record["calls"]]}
    index = prices(DATES[65], 10.5)
    def fetch(code, end):
        return prices(end)
    assert advice.review_calls(history, DATES[24], CAL, index, fetch)["count"] == 0
    advice.bind_delivery(record, issued)
    grade = advice.review_calls(history, DATES[24], CAL, index, fetch)
    assert grade["count"] == 1 and grade["waiting"] == 1 and "result" not in original[2]
    assert "25/60日" in grade["scores"][0] and "未结算" in grade["scores"][0]
    assert "超额+4.80" in grade["scores"][0]
    assert "DeepSeek单独拦下" in grade["changes"][0]
    assert "盈利且跑赢1笔" in grade["scores"][-1]
    for i in (25, 59):
        grade = advice.review_calls(history, DATES[i], CAL, index, fetch)
        assert not any("未结算" in line for line in grade["scores"])
    assert grade["count"] == 2 and original[2]["result"]["end"] == DATES[59]


def test_full_edition_includes_changed_view_and_financial_evidence(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    old = calls(dict(FACT, cash=.3))[1]
    old.update(confirmed_at="2025-10-31T21:00:00+08:00")
    history = {"2025-10-31": dict(published=True, calls=[old], picks=[])}
    report = filing_link(dict(FACT, notice="2025-10-31"), CODE, DAY, [FILING])
    fact = dict(FACT, report=report, **financial_checks(FACT, CODE, DAY, statements()))
    bars = {s.date().isoformat(): (10, 10, 11, 9, 5) for s in CAL.sessions_in_range("2025-08-01", DAY)}
    path = compose(DAY, [CODE], history, CAL, [], {}, [], {CODE: ROW.copy()},
                   ({CODE: bars}, {CODE: fact}, {}, {}), datetime.fromisoformat(STAMP), fetch=lambda _: [])
    for file in (path, path.with_suffix(".txt"), path.with_suffix(".cards.json")):
        text = file.read_text()
        assert "试买 → 观望" in text and "年内仍净流出" in text and "单季+2.00" in text
        assert report["url"] in text
    assert old["action"] == advice.BUY
    assert history[DAY]["financials"][CODE]["cash_ttm"] == 3e8


def test_collect_keeps_core_evidence_when_optional_statements_fail(monkeypatch):
    def fail(*args):
        raise ValueError()
    monkeypatch.setattr(data, "daily", lambda *_: {})
    monkeypatch.setattr(data, "market", lambda *_: {"indices": []})
    monkeypatch.setattr(data, "announcements", lambda *_: {})
    monkeypatch.setattr(data, "financial", lambda *_: FACT.copy())
    monkeypatch.setattr(data, "statement", fail)
    monkeypatch.setattr(data, "report_index", fail)
    _, facts, notices, _ = data.collect([CODE], [], DAY, datetime.fromisoformat(STAMP))
    assert facts[CODE] == FACT and notices == {}


FILING = dict(secCode=CODE, announcementId="1234", announcementTitle="公司2025年第三季度报告",
              adjunctUrl="finalpage/2025-10-31/1234.pdf")


def test_full_report_must_match_issuer_period_date_and_id():
    fact = dict(FACT, notice="2025-10-31")
    assert filing_link(fact, CODE, DAY, [FILING])["url"].endswith("/1234.pdf")
    assert not filing_link(fact, CODE, "2025-10-30", [FILING])
    for bad in [dict(FILING, secCode="000002"), dict(FILING, announcementId="5678"),
                dict(FILING, announcementTitle="公司2025年第三季度报告摘要"),
                dict(FILING, announcementTitle="2024年第三季度报告"),
                dict(FILING, adjunctUrl="finalpage/2025-11-01/1234.pdf"),
                dict(FILING, adjunctUrl="//example.org/1234.pdf")]:
        assert not filing_link(fact, CODE, DAY, [bad])
    dup = dict(FILING, announcementId="2", adjunctUrl="finalpage/2025-10-31/2.PDF")
    assert not filing_link(fact, CODE, DAY, [FILING, dup])


def test_only_requested_codes_and_complete_directory_queries(monkeypatch):
    stock = dict(code=CODE, orgId="id1")
    monkeypatch.setattr(data, "get", lambda _: {"stockList": [stock, dict(stock, code="000002")]})
    result = {"totalAnnouncement": 2, "announcements": [FILING]}
    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return result

    def query(url, data, **kwargs):
        assert data["stock"] == CODE + ",id1" and data["seDate"].endswith(DAY)
        return Response()

    monkeypatch.setattr(data.requests, "post", query)
    assert not data.report_index([CODE], DAY)
    result["totalAnnouncement"] = 1
    assert data.report_index([CODE], DAY) == [FILING]


def test_truncating_future_observations_cannot_change_a_past_call():
    from src.core.watchlist_range import estimate
    dates = CAL.sessions_in_range("2025-07-01", DAY)
    original = {s.date().isoformat(): (10, 10, 11, 9, 5) for s in dates}
    original[DAY] = (10, 10.5, 11, 9, 10)
    extended = {**original, DATES[0]: (10, 40, 42, 2, 300)}

    def signal(ledger, bars):
        f = dict(FACT, **financial_checks(FACT, CODE, DAY, ledger))
        return calls(f, q=data.metrics(bars, DAY)), estimate(DAY, CAL, bars), f

    revised = statements()
    revised["CASHFLOW"].append(dict(row(FACT["period"], 100), UPDATE_DATE=DATES[0]))
    revised["INCOME"].append(dict(row(FACT["period"], 0, TOTAL_OPERATE_INCOME=900), NOTICE_DATE=DATES[0]))
    assert signal(statements(), original) == signal(revised, extended)


def test_compact_card_keeps_evidence_before_optional_commentary():
    from src.core.watchlist_card import analysis_lines, fit_card, panel
    details = [dict(label="行业", text="甲"*150) for _ in range(6)]
    details += [dict(label=label, text="已核对") for label in ("经营现金流", "盘中核对", "同比核对")]
    groups = [panel("个股", analysis_lines(dict(ROW, details=details))) for _ in range(13)]
    fit_card({"body": {"elements": groups}})
    for group in groups:
        text = group["elements"][0]["content"]
        assert all(label in text for label in ("经营现金流", "同比核对", "盘中核对", "主要风险"))
        assert text.endswith("…")
