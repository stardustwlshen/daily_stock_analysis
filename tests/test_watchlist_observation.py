"""Follow a dated question through rendering, receipt binding and subsequent reviews."""
import json
from datetime import datetime

import exchange_calendars as xc
import pytest

from src.core import watchlist_advice as ad
from src.core import watchlist_observation as obs
from src.core.watchlist_card import build_cards, encoded_size
from src.core.watchlist_data import INDEX, metrics
from src.core.watchlist_digest import compose, inputs

CAL = xc.get_calendar("XSHG")
DATES = [s.date().isoformat() for s in CAL.sessions_in_range("2026-04-01", "2026-08-31")]
CODE = "600001"
SIGNAL, START, NEXT = DATES[47:50]
FACT = dict(period="2026-03-31", notice="2026-04-28", profit_growth=12,
            revenue_growth=8, cash=.3, trailing_eps=.8)
ROW = dict(name="样本", code=CODE, valid=True, thesis="交付增加", watch="核对订单", risk="回款")


def prices():
    bars = {d: (10, 10, 11, 9, 100) for d in DATES}
    bars[SIGNAL] = (10, 11, 11.2, 10, 200)
    return bars


def setup_observation():
    series = prices()
    q = metrics(series, SIGNAL)
    item, = obs.prepare(SIGNAL, CAL, [CODE], {CODE: ROW.copy()}, {CODE: series}, {CODE: q}, {})
    return item, dict(published=True, picks=[], observations=[item])


def bind(record, **kwargs):
    receipt = dict(cards=[{"content": record["observations"][0]["mark"]}],
                   confirmed_at=SIGNAL+"T21:00:00+08:00")
    ad.bind_delivery(record, dict(receipt, **kwargs))


@pytest.mark.parametrize("overrides", [dict(edited=True), dict(recovered=True), dict(cards=[]),
                                       dict(confirmed_at=START+"T09:15:00+08:00")])
def test_require_exact_timely_publication(overrides):
    item, rec = setup_observation()
    bind(rec, **overrides)
    row = ROW.copy()
    obs.review(START, CAL, {SIGNAL: rec}, [CODE], {CODE: row}, [], {CODE: prices()}, {})
    assert "outcome" not in item and "trail" not in row


@pytest.mark.parametrize("close,volume,expected", [(11.01, 121, "放量站上"), (11.01, 120, "站上但未放量"),
                                                   (11, 200, "仍在区间"), (9, 200, "仍在区间"),
                                                   (8.99, 110, "跌破原低点")])
def test_frozen_thresholds_and_strict_boundaries(close, volume, expected):
    item, rec = setup_observation()
    assert item["high"] == 11 and item["low"] == 9 and item["volume"] == 120
    bind(rec)
    series = {START: (10, close, 12, 8, volume)}
    obs.review(START, CAL, {SIGNAL: rec}, [], {}, [], {CODE: series}, {})
    assert item["outcome"]["verdict"] == expected
    obs.review(NEXT, CAL, {SIGNAL: rec}, [], {}, [], {CODE: prices()}, {})
    assert item["outcome"]["close"] == close


def test_missing_session_does_not_roll_and_delisted_candidate_remains_traceable():
    item, rec = setup_observation()
    bind(rec)
    old = dict(code=CODE, signal=SIGNAL)
    history = {SIGNAL: rec}
    assert CODE in inputs(NEXT, [], history, CAL, lambda _: [])[3]
    series = prices()
    first = series.pop(START)
    obs.review(NEXT, CAL, history, [], {}, [old], {CODE: series}, {})
    assert "行情待核" in old["observation"] and "outcome" not in item
    series[START] = first
    obs.review(NEXT, CAL, history, [], {}, [old], {CODE: series}, {CODE: dict(price_conflict=True)})
    assert "outcome" not in item
    obs.review(NEXT, CAL, history, [], {}, [old], {CODE: series}, {})
    assert "仍在区间" in old["observation"] and item["due"] == START
    assert CODE not in inputs(NEXT, [], history, CAL, lambda _: [])[3]


def test_missing_lookback_and_disputed_quote_abstain():
    series = prices()
    series.pop(DATES[31])
    q = {CODE: metrics(series, SIGNAL)}
    for bars, facts in [(series, {}), (prices(), {CODE: dict(price_conflict=True)})]:
        row = ROW.copy()
        assert not obs.prepare(SIGNAL, CAL, [CODE], {CODE: row}, {CODE: bars}, q, facts)
        assert "待核" in row["question"]


def render(day, history, series, *, replay=False):
    rows = {CODE: ROW.copy()}
    path = compose(day, [CODE], history, CAL, [], {}, [], rows,
                   ({INDEX: prices(), CODE: series}, {CODE: FACT}, {}, {}),
                   datetime.fromisoformat(day+"T21:00:00+08:00"), fetch=lambda _: [], replay=replay)
    return [path.with_suffix(s).read_text() for s in (".html", ".txt", ".cards.json")]


def test_issued_calls_change_and_recover_without_creating_duplicate_trials(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    series, history = prices(), {}
    docs = render(SIGNAL, history, series)
    assert all("待 " + START[5:] + " 开盘观察" in doc for doc in docs)
    rec = history[SIGNAL]
    rec["published"] = True
    bind(rec, cards=json.loads(docs[-1]))
    assert len(rec["calls"]) == 3 and all(c["check"]["verified"] for c in rec["calls"])
    assert rec["observations"][0]["confirmed_at"]
    series[START] = (10, 8, 11, 7, 250)
    docs = render(START, history, series)
    for doc in docs:
        assert "跌破原低点" in doc and "首次跌破" in doc and "尚未收复" in doc
        assert "今日回避" in doc and "第 1/5 日" in doc and "改判" in doc
    series[NEXT] = (10, 12, 13, 9, 300)
    docs = render(NEXT, history, series)
    assert all("已收复" in doc and "原复查价 9.00 元" in doc for doc in docs)
    assert all(c.get("overlap_of") == SIGNAL for c in history[NEXT]["calls"] if c["action"] == ad.BUY)
    assert rec["calls"][0]["check"]["first"] == START and rec["calls"][0]["action"] == ad.BUY


def test_replay_is_explanatory_only_and_never_uses_future_bars(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    series, history = prices(), {}
    series[START] = (10, 99, 100, 9, 900)
    docs = render(SIGNAL, history, series, replay=True)
    assert all("历史回放" in doc and "99.00 元" not in doc for doc in docs[:2])
    assert not history[SIGNAL]["observations"] and not history[SIGNAL]["calls"]


def test_prior_trial_after_leaving_list_and_dated_financial_review():
    series = prices()
    calls = ad.propose(SIGNAL, CAL, [CODE], {CODE: ROW}, {CODE: metrics(series, SIGNAL)}, {CODE: FACT}, {})
    for c in calls:
        c.update(confirmed_at=SIGNAL+"T21:00:00+08:00")
        c["check"]["verified"] = True
    history = {SIGNAL: dict(published=True, calls=calls, picks=[dict(code=CODE)])}
    for fact, expected in [(FACT, "等新财报"), ({}, "财报待核"),
                           (dict(FACT, period="2026-06-30", notice="2026-07-15", cash=-1), "财报待核")]:
        monitored = []
        ad.review_calls(history, START, CAL, series, bars={CODE: series}, facts={CODE: fact}, monitored=monitored)
        group, = obs.simulations(START, CAL, monitored, [], [], {CODE: series}, {CODE: fact})
        assert group["scope"] == "候选" and len(group["entries"]) == 3
        assert expected in str(group) and "今日待核" not in str(group)
    day = "2026-07-15"
    fact = dict(FACT, period="2026-06-30", notice=day, cash=-1)
    monitored = []
    ad.review_calls(history, day, CAL, series, fetch=lambda *_: series, bars={CODE: series},
                    facts={CODE: fact}, monitored=monitored)
    group, = obs.simulations(day, CAL, monitored, [], [], {}, {CODE: fact})
    assert len(group["entries"]) == 1 and "财报触发复查" in str(group)


def test_large_simulation_book_keeps_each_name_once_and_escapes_markdown():
    groups = [dict(code=str(i), name=f"公司{i:04d}<at>", scope="候选",
                   entries=[dict(line="模拟"*45, why="原因"*45)]*3) for i in range(80)]
    cards = build_cards(START, [], [], [], [], {}, "", edition=dict(simulations=groups))
    assert max(map(encoded_size, cards)) < 27000
    assert "<at>" not in str(cards)
    assert all(str(cards).count(f"公司{i:04d}") == 1 for i in range(len(groups)))


def test_price_dispute_cannot_silently_clear_on_a_later_day():
    item, rec = setup_observation()
    bind(rec)
    history = {SIGNAL: rec}
    obs.review(START, CAL, history, [], {}, [], {CODE: prices()}, {CODE: dict(price_conflict=True)})
    obs.review(NEXT, CAL, history, [], {}, [], {CODE: prices()}, {})
    assert "outcome" not in item


def test_observation_only_issue_binds_on_the_next_stage(tmp_path, monkeypatch):
    from scripts import watchlist_issue as issue
    monkeypatch.chdir(tmp_path)
    item, rec = setup_observation()
    rec["published"] = False
    vault = {issue.ARCHIVE: dict(day=SIGNAL, history={SIGNAL: rec}),
             issue.RECEIPT: dict(day=SIGNAL, receipts=["receipt"], cards=[{"content": item["mark"]}],
                                 confirmed_at=SIGNAL+"T21:00:00+08:00")}
    monkeypatch.setattr(issue, "box", lambda: None)
    monkeypatch.setattr(issue, "latest", vault.get)
    issue.plan(START, "watchlist-stage", now=datetime.fromisoformat(START+"T19:00:00+08:00"))
    saved = json.loads(issue.HISTORY.read_text())[SIGNAL]
    assert saved["observations"][0]["confirmed_at"] == SIGNAL+"T21:00:00+08:00"
