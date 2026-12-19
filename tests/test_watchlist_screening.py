"""Audit the model's preselection vetoes without promoting them into published recommendations."""
import json
from datetime import datetime

import exchange_calendars as xc
import pytest

from scripts import watchlist_issue as issue
from src.core import watchlist_advice as ad
from src.core.watchlist_digest import compose, write_report

CAL = xc.get_calendar("XSHG")
DAY = "2026-06-08"
STAMP = DAY + "T20:15:00+08:00"
CODE = "000001"
DATES = [d.date().isoformat() for d in CAL.sessions_in_range(DAY, "2026-10-30")][1:]


def generate(count=1, replay=False, news=None, price=10.3, profit=15, conflict=False):
    pool, analyses, bars, facts, releases = [], {}, {}, {}, {}
    for i in range(count):
        c = f"{i+1:06d}"
        name = f"样本_{c}"
        pool.append(dict(code=c, name=name, strategy="dual_low", run_id="id", rank=i+1,
                         price=price, reason="规则入围"))
        analyses[c] = dict(code=c, name=name, valid=True, risk="回款", watch="复核订单", thesis="收入增长",
                           model="openai/gpt-example", score=30 if i == count-1 else 80)
        prices = {s.date().isoformat(): (9, 9.5, 10, 8, 10) for s in CAL.sessions_in_range("2026-03-02", DAY)}
        prices[DAY] = (10, price, price+.1, 9, 30)
        bars[c] = prices
        facts[c] = dict(text="一季报", period="2026-03-31", profit_growth=profit, cash=1,
                        revenue_growth=13, trailing_eps=1, price_conflict=conflict)
        releases[c] = [dict(title=news, time=DAY, url="https://example.org", id="a")] if news else []
    hist = {}
    path = compose(DAY, [], hist, CAL, pool, {}, [], analyses, (bars, facts, releases, {}),
                   datetime.fromisoformat(STAMP), fetch=lambda _: [], replay=replay)
    return hist[DAY], json.loads(path.with_suffix(".cards.json").read_text())


def bars(close=11):
    return {s: (10, close, 13, 8, 10) for s in DATES}


def test_only_vetoes_with_verified_issue_text_are_reviewed(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    original, cards = generate()
    assert not original["calls"] and not original["ranges"] and not original["picks"]
    assert [r["term"] for r in original["screened"]] == [5, 20, 60]
    assert CODE in original["financials"]
    assert "GPT未选" in str(cards) and "openai/gpt-example" not in str(cards)
    vault = {issue.ARCHIVE: dict(day=DAY, history={DAY: original}),
             issue.RECEIPT: dict(day=DAY, cards=cards, receipts=["sent"], confirmed_at=STAMP)}
    monkeypatch.setattr(issue, "box", lambda: None)
    monkeypatch.setattr(issue, "latest", vault.get)
    assert issue.plan(DATES[0], "watchlist-stage", now=datetime.fromisoformat(
        DATES[0]+"T19:00:00+08:00")) == "generate"
    history = json.loads(issue.HISTORY.read_text())
    assert all(c["confirmed_at"] == STAMP for c in history[DAY]["screened"])
    grade = ad.review_calls(history, DATES[4], CAL, bars(10), lambda *_: bars(11))
    assert grade["count"] == grade["missing"] == grade["waiting"] == 0
    assert not grade["scores"] and not grade["changes"]
    assert "已评1笔" in grade["screened"][0] and "跟踪2笔" in grade["screened"][0]
    assert "盈利且跑赢1笔" in grade["screened"][-1] and "净收益+9.80%" in grade["screened"][-1]
    path = write_report(DATES[4], [], {}, history, [], {}, [], [], edition={"assessment": grade})
    for file in (path, path.with_suffix(".txt"), path.with_suffix(".cards.json")):
        assert "若买入净+9.80%" in file.read_text()
    again = ad.review_calls(history, DATES[5], CAL, bars(10), lambda *_: bars(8))
    assert not any("若买入净" in line for line in again["screened"])
    assert "平均净收益+9.80%" in again["screened"][-1]


@pytest.mark.parametrize("extra", [
    dict(news="问询回复"), dict(news="立案调查"), dict(profit=-55), dict(price=12),
    dict(conflict=True), dict(count=4), dict(replay=True),
])
def test_other_reasons_cannot_be_credited_to_model(tmp_path, monkeypatch, extra):
    monkeypatch.chdir(tmp_path)
    original, _ = generate(**extra)
    assert not original["screened"]


@pytest.mark.parametrize("override", [
    dict(edited=True), dict(recovered=True), dict(cards=[]), dict(confirmed_at=DATES[0]+"T09:15:00+08:00"),
])
def test_invalid_receipts_leave_no_control_sample(tmp_path, monkeypatch, override):
    monkeypatch.chdir(tmp_path)
    record, cards = generate()
    record["published"] = True
    ad.bind_delivery(record, dict({"confirmed_at": STAMP, "cards": cards}, **override))
    grade = ad.review_calls({DAY: record}, DATES[4], CAL, bars(), lambda *_: pytest.fail("unverified"))
    assert not grade["screened"]


def test_independent_deduplication_and_backfill(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    record, cards = generate()
    record["published"] = True
    ad.bind_delivery(record, dict(confirmed_at=STAMP, cards=cards))
    veto = record["screened"][0]
    formal = dict(veto, screened=False, why="当期观察")
    repeated = dict(veto, confirmed_at=DATES[0]+"T20:30:00+08:00", due=DATES[5])
    history = {DAY: dict(published=True, screened=[veto]),
               DATES[0]: dict(published=True, screened=[repeated], calls=[dict(formal,
                              confirmed_at=repeated["confirmed_at"], due=DATES[5])])}
    grade = ad.review_calls(history, DATES[5], CAL, bars(), lambda c, end: bars() if end == DATES[5] else {})
    assert grade["count"] == 1 and grade["missing"] == 0 and "待补1笔" in grade["screened"][0]
    assert repeated["repeat"] and "result" not in repeated
    grade = ad.review_calls(history, DATES[6], CAL, bars(), lambda *_: bars(9))
    assert "净亏1笔" in grade["screened"][-1] and "待补0笔" in grade["screened"][0]
    assert grade["count"] == 1 and veto["result"]["end"] == DATES[4]


def test_weekly_review_effect_pairs_changed_lists_on_identical_windows():
    from src.core.watchlist_tracking import scorecard, stat_line

    def item(day, code, baseline, gain, end=DATES[4]):
        return dict(published=True, signal=day, code=code, baseline=baseline, results={
            "5": dict(entry_date=DATES[0], exit_date=end, return_pct=gain, excess_return_pct=gain-1)})

    # Day one improves by 3 points. The larger day two deteriorates by one point.
    rows = [item("a", "x", True, 6), item("a", "y", True, 0), item("a", "x", False, 6),
            item("b", "x", True, 2), item("b", "y", True, 2), item("b", "z", True, 5),
            item("b", "x", False, 2), item("b", "y", False, 2)]
    # Unchanged, mismatched, delayed, duplicate and incomplete observations cannot dilute this estimate.
    rows.extend([item("c", "x", True, 3), item("c", "x", False, 3),
                 item("d", "x", True, 5), item("d", "y", True, 0), item("d", "z", False, 7),
                 item("e", "x", True, 9), item("e", "y", True, 2, DATES[5]), item("e", "x", False, 9),
                 item("f", "x", True, 8), item("f", "y", True, 2), item("f", "x", True, 8),
                 item("f", "x", False, 8), item("g", "x", True, 6), item("g", "x", False, 6),
                 dict(item("g", "y", True, 3), results={})])
    comparison, = [s for s in scorecard(rows) if "gap" in s]
    assert comparison["days"] == 2 and comparison["ahead"] == 1
    assert comparison["gap"] == comparison["median"] == 1
    assert "复核相对初筛" in stat_line(comparison) and "样本少" in stat_line(comparison)
