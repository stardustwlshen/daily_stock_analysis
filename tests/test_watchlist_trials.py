"""The old signal series is a comparison, independent of delivered trial positions."""
import json

import exchange_calendars as xc

from src.core import watchlist_advice as ad
from src.core.watchlist_digest import trial_summary, week_end, write_report

CAL = xc.get_calendar("XSHG")
DAYS = [s.date().isoformat() for s in CAL.sessions_in_range("2026-06-08", "2026-06-30")]
CODE = "000001"
PRICES = {d: (10, 11, 12, 9, 100) for d in DAYS}


def issue(i, action, term=5):
    call = dict(code=CODE, name="甲", term=term, action=action, version=ad.VERSION, why="历史条件",
                cost=ad.COST, confirmed_at=DAYS[i]+"T21:10:00+08:00", due=ad.deadlines(CAL, DAYS[i])[term])
    return dict(published=True, calls=[call], watch={CODE: {}})


def review(history, i):
    ongoing = {}
    grade = ad.review_calls(history, DAYS[i], CAL, PRICES, lambda *_: PRICES, ongoing=ongoing)
    return grade, ongoing


def next_plan(ongoing, i):
    row = dict(code=CODE, name="甲", risk="库存", watch="回款", valid=True)
    quote = dict(price=10, low=9.3, ma5=9.8, ma20=9.6, change=2, ratio=1.3)
    fact = dict(period="2026-03-31", revenue_growth=9, profit_growth=12, cash=.3, trailing_eps=.6)
    calls = ad.propose(DAYS[i], CAL, [CODE], {CODE: row}, {CODE: quote}, {CODE: fact}, {}, ongoing=ongoing)
    return calls, row


def test_turn_back_keeps_the_original_dates_and_price(tmp_path, monkeypatch):
    history = {DAYS[0]: issue(0, ad.BUY), DAYS[1]: issue(1, ad.AVOID)}
    history[DAYS[0]]["calls"][0].update(check=dict(verified=True, level=9.4))
    grade, ongoing = review(history, 2)
    calls, row = next_plan(ongoing, 2)
    assert grade["waiting"] == 2 and not grade["comparison"]
    assert "短线跟踪" in row["plan_mark"] and DAYS[5][5:] in row["plan_lines"][0]
    assert "9.40元" in row["plan_lines"][0] and "9.30" not in row["plan_lines"][0]
    assert calls[0]["overlap_of"] == DAYS[0] and "check" not in calls[0]
    assert trial_summary(calls) == "新增模拟试买 甲 20/60日 · 1项延续信号不加仓"
    assert trial_summary(calls[:1]).startswith("无新增")
    assert not trial_summary([])
    monkeypatch.chdir(tmp_path)
    path = write_report(DAYS[2], [CODE], {CODE: row}, history, [], {}, [], [],
                        edition=dict(trials=trial_summary(calls), comparison=["对照样本"]))
    for ext in [".html", ".txt", ".cards.json"]:
        body = path.with_suffix(ext).read_text()
        assert "今日建议" in body and "沿用06-08试买" in body and "对照样本" in body
    record = dict(published=True, calls=calls)
    ad.bind_delivery(record, dict(cards=json.loads(path.with_suffix(".cards.json").read_text()),
                                  confirmed_at=DAYS[2]+"T21:10:00+08:00"))
    assert all(c.get("confirmed_at") for c in calls)
    history[DAYS[2]] = record
    grade, ongoing = review(history, 5)
    assert grade["count"] == 1 and grade["waiting"] == 3
    assert "短线观察" in next_plan(ongoing, 5)[1]["plan_mark"]
    final, ongoing = review(history, 7)
    assert final["count"] == 2 and len(final["changes"]) == 1
    assert "重叠1笔" in final["comparison"][0] and "短线试买" in next_plan(ongoing, 7)[1]["plan_mark"]


def test_old_issues_can_be_replayed_without_changing_the_delivered_text_or_double_counting():
    history = {DAYS[i]: issue(i, action) for i, action in enumerate([ad.BUY, ad.WAIT, ad.BUY, ad.BUY])}
    grade, _ = review(history, 8)
    assert grade["count"] == 2 and len(grade["changes"]) == 2
    assert history[DAYS[2]]["calls"][0]["overlap_of"] == DAYS[0]
    assert history[DAYS[3]]["calls"][0]["repeat"]
    assert "命中0/1" in grade["comparison"][0] and "命中0/2" in grade["comparison"][0]
    again, _ = review(history, 8)
    assert again["scores"] == grade["scores"] and not again["changes"]
    del history[DAYS[0]]
    assert review(history, 8)[0]["count"] == 1


def test_expiry_unblocks_same_close_and_unverified_calls_never_block():
    history = {DAYS[0]: issue(0, ad.BUY)}
    assert not review(history, 5)[1]
    history[DAYS[0]]["calls"][0]["confirmed_at"] = DAYS[1]+"T09:15:00+08:00"
    assert not review(history, 2)[1]
    history[DAYS[0]] = issue(0, ad.BUY)
    history[DAYS[0]]["published"] = False
    assert not review(history, 2)[1]


def test_separate_same_day_controls_and_skip_incomplete_dates():
    history = {DAYS[0]: issue(0, ad.BUY)}
    control = dict(issue(0, ad.WAIT)["calls"][0], code="000002")
    history[DAYS[0]].update(picks=[dict(code="000002")])
    history[DAYS[0]]["calls"].append(control)
    assert not any("同日对照" in line for line in review(history, 5)[0]["scores"])
    history[DAYS[0]]["watch"]["000002"] = {}
    assert any("自选 · 短线同日对照" in line for line in review(history, 5)[0]["scores"])
    pairs = [(DAYS[0], history[DAYS[0]]["calls"][0]), (DAYS[2], dict(control, action=ad.BUY, overlap_of=DAYS[0]))]
    clean, = ad.overlap_comparison(pairs, {(DAYS[2], 5)})
    assert "含重叠" not in clean and "命中0/1" in clean


def test_weekly_concentration_removes_the_whole_stock_and_preserves_losses():
    pairs = []
    for i, (name, alpha) in enumerate([("甲", 8), ("乙", -3), ("甲", 2), ("丙", -1), ("乙", -2)]):
        pairs.append((DAYS[i], dict(code=name, name=name, term=20, action=ad.BUY, result=dict(alpha=alpha, win=alpha > 0))))
    line, = ad.overlap_comparison(pairs, set())
    assert "平均超额+0.80" in line and "超额中位数-1.00" in line
    assert "剔除贡献最高的甲后-2.00" in line and "样本少" in line


def test_last_session_of_week_including_holiday_friday():
    assert not week_end("2026-06-11", CAL)
    assert week_end("2026-06-12", CAL)
    assert week_end("2026-06-18", CAL)
    assert not week_end("2026-06-17", CAL)
