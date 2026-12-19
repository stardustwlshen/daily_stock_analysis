"""No live network, Feishu calls, credentials or real trades."""
import base64
from copy import deepcopy
from datetime import date, datetime
import json
import os
from pathlib import Path
from zipfile import ZipFile

import exchange_calendars as xcals
import pytest
import requests
import yaml

from scripts import watchlist_intraday as runner
from scripts import watchlist_issue as issue
from src.core import watchlist_calendar as calendar
from src.core import watchlist_intraday as live
from src.core import watchlist_paper as paper
from src.core.watchlist_advice import bind_delivery
from src.core.watchlist_data import INDEX
from src.core.watchlist_digest import write_report

PREV, DAY, NEXT = "2026-12-18", "2026-12-21", "2026-12-22"
CODE = "600001"
PLAN = dict(name="样本", action="试买", floor=960, cap=1000, target=1200, stop=930, ref=1000)
ORDERS = {CODE: PLAN}
QUOTE = dict(op=950, close=987, high=995, low=947, ratio=1.5, gain=-1.3)
BENCH = dict(gain=-1.5)
CAL = xcals.get_calendar("XSHG")


def report(day=DAY, price=950, side="enter"):
    return dict(day=day, version=1, receipt="ok", confirmed_at=day + "T10:35:05+08:00",
                changes={CODE: side}, opens={CODE: price}, complete=True)


def advance(state=None, day=DAY, row=(9.5, 10.1, 10.2, 9.4), signal=None, orders=ORDERS, split=(998, 990)):
    return paper.advance(state or paper.initial(), day, orders, {CODE: {day: row}} if row else {}, signal,
                         lambda *args: split)


def test_freeze_before_auction_and_no_repeated_or_edited_calls():
    bars = {d.date().isoformat(): [10, 10, 12, 9.60, 200] for d in CAL.sessions_in_range("2026-11-10", PREV)}
    bars[DAY] = [1, 1, 1000, 1, 10]
    c = dict(term=20, name="样本", code=CODE, version="v1", action="试买", mark="结论", check=dict(level=9.30, line="依据"))
    record = dict(calls=[c], published=True)
    sent = dict(confirmed_at=PREV + "T21:04+08:00", cards=[["结论", "依据"]])
    bind_delivery(record, dict(sent, edited=True))
    assert not paper.confirmed(record, PREV, DAY, {CODE: bars})
    bind_delivery(record, sent)
    frozen = paper.confirmed(record, PREV, DAY, {CODE: bars})
    assert frozen[CODE] == dict(PLAN, reason="")
    record["orders"] = frozen
    assert paper.confirmed(record, PREV, DAY, {}) == frozen
    c["confirmed_at"] = DAY + "T09:15+08:00"
    assert not paper.confirmed(record, PREV, DAY, {})
    c["overlap_of"] = PREV
    assert not paper.freeze(PREV, [c], {CODE: bars})[CODE].get("cap")


def test_same_open_no_same_day_sale_t1_pending_stop_and_missing_day():
    result = advance(row=(10, 9.2, 12.5, 9.0))
    assert result["A"] == result["B"]
    book = result["A"]
    assert book["holdings"][CODE]["size"] == 900 and book["fees"] == 900
    assert book["holdings"][CODE]["exit"] == "破位卖"
    missed = advance(result, NEXT, None)
    assert missed["A"]["nav"] == book["nav"] and missed["missing"] == 1
    sold = advance(missed, "2026-12-23", (9.1, 10, 10, 9))
    assert not sold["A"]["holdings"] and sold["A"]["closed"] == 1
    assert sold["A"]["cash"] == paper.INITIAL - 900 * 90 - 900 - 819
    assert sold["A"]["drawdown"] > 0
    assert result["A"] == book and result["n"] == 1


def test_live_alternative_requires_post_signal_price_never_reprices_at_1030():
    result = advance(signal=report())
    assert result["A"]["nav"] == paper.INITIAL
    assert result["log"]["B"][0]["price"] == 990
    assert result["B"]["nav"] == paper.INITIAL + 20 * 1000 - 990
    assert result["B"]["adjusted"] == result["coverage"] == 1
    for split in [None, (998, 1001), (998, 959)]:
        skipped = advance(signal=report(), split=split)
        assert skipped["A"] == skipped["B"]
    assert advance(signal=report(price=951))["missing"] == 1


@pytest.mark.parametrize("patch", [
    dict(day=PREV), dict(receipt=""), dict(confirmed_at=DAY + "T10:34:59+08:00"),
    dict(confirmed_at=DAY + "T10:45:00+08:00"), dict(confirmed_at=DAY + "T10:35:00"), dict(version=2)])
def test_late_stale_or_unconfirmed_does_not_change_either_book(patch):
    result = advance(signal=dict(report(), **patch))
    assert not result["coverage"] and result["A"] == result["B"]


def test_exit_respects_morning_target_and_t1():
    first = advance(row=(9.8, 10, 12.5, 9.5))
    sig = report(NEXT, 988, "exit")
    result = advance(first, NEXT, (9.88, 9.31, 9.9, 9.2), sig, split=(990, 940))
    assert result["A"]["holdings"] and result["B"]["closed"] == result["B"]["adjusted"] == 1
    assert result["log"]["B"][0]["price"] == 940
    target = advance(first, NEXT, (9.88, 9.31, 12.1, 9.2), sig, split=(1210, 940))
    assert target["A"] == target["B"] and target["log"]["B"][0]["price"] == 1200
    touch = advance(first, NEXT, (9.88, 9.31, 12, 9.2))
    assert touch["B"]["holdings"]


def test_sixty_real_sessions_then_no_restart_or_force_sale():
    days = [d.date().isoformat() for d in CAL.sessions_in_range("2026-06-01", DAY)][:61]
    state = paper.initial()
    for n, d in enumerate(days, 1):
        row = (9.8, 9.9, 10, 9.7)
        state = advance(state, d, row, orders=ORDERS if n in (1, 60) else {})
        assert state["n"] == min(n, 60)
        assert state["A"] == state["B"]
        if n == 20:
            assert state["log"]["A"][0]["reason"] == "到期卖"
        if n == 60:
            frozen = deepcopy(state)
    assert state == frozen and state["A"]["holdings"][CODE]["age"] == 1
    assert "期末" in paper.scoreboard(state) and "无法检验" in paper.scoreboard(state)
    assert paper.sessions(CAL, state, days[-1]) == []


def test_missing_evening_keeps_trading_session_count_and_never_reuses_prior_orders():
    old = advance(row=(9.8, 10, 10.1, 9.7))
    stamps = [NEXT, "2026-12-23"]
    bars = {CODE: {d: (9.8, 10, 10.1, 9.7) for d in stamps}}
    result = paper.close_books({DAY: {"duel": old}}, stamps[-1], CAL, bars, {})
    assert result["n"] == 3 and result["catchup"][0]["day"] == NEXT
    assert result["A"]["trades"] == 1 and result["A"]["holdings"][CODE]["age"] == 3
    assert old["n"] == 1


def test_first_hour_cutoff_and_afternoon_reconciliation(monkeypatch):
    dates = [d.date().isoformat() for d in CAL.sessions_in_range("2026-11-02", PREV)]
    series = {d: (10, 10, 10, 10, 100) for d in dates}
    rows = [dict(day=d + " 10:30:00", open=10, close=10, high=10, low=10, volume=100) for d in dates]
    rows.append(dict(rows[0], day=PREV + " 15:00:00"))
    for t, price in zip(["10:30", "11:30", "14:00", "15:00"], [9.5, 10, 9.9, 10.1]):
        rows.append(dict(day=DAY + " " + t + ":00", open=price, close=10, high=10.2, low=9.4, volume=150))
    monkeypatch.setattr(live, "hourly", lambda code: rows)
    facts = live.first_hour(CODE, DAY, PREV, series)
    assert facts["op"] == 950 and facts["ratio"] == 1.5
    assert live.afternoon(CODE, DAY, (950, 1000, 1020, 940)) == (1020, 990)
    assert not live.afternoon(CODE, DAY, (950, 1001, 1020, 940))
    rows[-2]["open"] = 10.15
    assert live.first_hour(CODE, DAY, PREV, series) == facts
    del rows[-4]
    with pytest.raises(ValueError):
        live.first_hour(CODE, DAY, PREV, series)


def test_decisions_and_card():
    state = paper.initial()
    quotes = {CODE: QUOTE, INDEX: BENCH}
    payload = live.render(DAY, state, ORDERS, {CODE: "样本"}, quotes, {})
    assert payload["changes"] == {CODE: "enter"}
    text = json.dumps(payload["card"], ensure_ascii=False)
    assert all(s in text for s in ("13:00", "9.60–10.00", "12.00", "9.30", "量 1.50"))
    for q, b, news in ((QUOTE, None, []), (QUOTE, BENCH, None), (QUOTE, BENCH, [{"title": "公司业绩预亏"}]),
                       (dict(QUOTE, ratio=.8), BENCH, []), (dict(QUOTE, close=1001), BENCH, [])):
        assert live.decision(PLAN, None, q, b, news, DAY, paper.LIMIT)[0] is None
    pos = dict(PLAN, entry=PREV, size=800)
    weak = dict(QUOTE, gain=-4, close=955)
    assert live.decision({}, pos, weak, BENCH, [], DAY, 0)[0] == "exit"
    assert live.decision({}, dict(pos, entry=DAY), weak, BENCH, [], DAY, 0)[0] is None
    assert not live.render(DAY, dict(state, n=60), ORDERS, {CODE: CODE}, quotes, {})["changes"]


def test_delivery_window_and_history(monkeypatch):
    card = live.render(DAY, paper.initial(), ORDERS, {CODE: CODE}, {CODE: QUOTE, INDEX: BENCH}, {})
    title = card["card"]["header"]["title"]["content"]
    monkeypatch.setattr(runner, "authenticate", lambda: ({}, "test"))
    monkeypatch.setattr(runner, "now", lambda: datetime.fromisoformat(DAY + "T10:35+08:00"))
    monkeypatch.setattr(runner, "find_receipts", lambda *a, **k: {"old": title})
    assert not runner.send(card)
    assert not runner.ready(DAY, datetime.fromisoformat(DAY + "T10:45+08:00"))
    assert runner.ready(DAY, datetime.fromisoformat(DAY + "T02:35Z"))
    attempts, history = [], iter([{}, {"id": title}])
    monkeypatch.setattr(runner, "find_receipts", lambda *a, **k: next(history))

    def timeout(*a, **kw):
        attempts.append(kw)
        raise requests.Timeout()

    monkeypatch.setattr(runner.requests, "post", timeout)
    assert not runner.send(card) and len(attempts) == 1


def test_scheduled_to_encrypted_receipt_then_evening(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_REPOSITORY", "stardustwlshen/daily_stock_analysis")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setenv("GITHUB_OUTPUT", "out")
    monkeypatch.setenv("WATCHLIST_ARCHIVE_KEY", base64.b64encode(os.urandom(32)).decode())
    assert runner.run() == "not-scheduled-main"
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    monkeypatch.setattr(runner, "now", lambda: datetime.fromisoformat("2026-12-19T10:35+08:00"))
    assert runner.run() == "market-closed"
    monkeypatch.setattr(runner, "now", lambda: datetime.fromisoformat(DAY + "T10:35+08:00"))
    call = dict(term=20, action="试买", code=CODE, mark="建议", check={"line": "复核"})
    record = dict(orders=ORDERS, calls=[call], watch={CODE: {}})
    data = {issue.ARCHIVE: dict(day=PREV, history={PREV: record}),
            issue.RECEIPT: dict(day=PREV, receipts=["id"], cards=[["建议", "复核"]],
                                confirmed_at=PREV + "T21:05+08:00")}
    monkeypatch.setattr(runner, "latest", data.get)
    monkeypatch.setattr(live, "hourly", lambda k: [])
    monkeypatch.setattr(live, "first_hour", lambda k, *a: QUOTE if k == CODE else BENCH)
    monkeypatch.setattr(live, "announcements", lambda *a: {})
    monkeypatch.setattr(live, "daily", lambda *a: {})
    monkeypatch.setattr(paper, "daily", lambda *a: {})
    monkeypatch.setattr(runner, "authenticate", lambda: ({}, "test"))
    monkeypatch.setattr(runner, "find_receipts", lambda *a, **k: {})
    sent = []

    class Result:
        def raise_for_status(self):
            pass

        def json(self):
            return dict(code=0, data=dict(message_id="id"))

    def post(*a, **kw):
        sent.append(kw["json"])
        return Result()

    monkeypatch.setattr(runner.requests, "post", post)
    assert runner.run() == "receipt-sealed"
    assert Path("out").read_text().strip() == "saved=true"
    file = Path("private", paper.SIGNALS + ".box")
    assert CODE.encode() not in file.read_bytes()
    with ZipFile("proof.zip", "w") as z:
        z.write(file, file.name)
    packet = issue.unpack(paper.SIGNALS, Path("proof.zip").read_bytes())
    data[paper.SIGNALS] = packet
    assert runner.run() == "already-recorded" and len(sent) == 1
    assert packet["card"] == json.loads(sent[0]["content"])
    assert packet["changes"] == {CODE: "enter"}
    monkeypatch.setattr(issue, "saved_issues", lambda *a, **k: iter([packet]))
    monkeypatch.setattr(issue, "latest", lambda _: None)
    issue.stage_experiment(DAY)
    receipts = json.loads(issue.HISTORY.with_name("paper-input.json").read_text())
    monkeypatch.setattr(live, "afternoon", lambda *a: (995, 990))
    state = paper.close_books({PREV: record}, DAY, CAL, {CODE: {DAY: (9.5, 10, 10.3, 9.4)}}, receipts)
    assert state["B"]["adjusted"] == 1 and not state["A"]["trades"]
    path = write_report(DAY, [], {}, {}, [], {}, [], [], edition=dict(paper=paper.evening(state, ORDERS)))
    for suffix in (".txt", ".html", ".cards.json"):
        text = path.with_suffix(suffix).read_text()
        assert "双账户模拟" in text and "1/60" in text and "盘中买" in text


def test_schedule_only_and_no_paid_keys():
    wf = yaml.safe_load(Path(".github/workflows/watchlist-intraday.yml").read_text())
    assert list(wf[True]) == ["schedule"]
    assert wf["permissions"] == {"contents": "read", "actions": "read"}
    job = wf["jobs"]["observe"]
    assert job["environment"] == "stock-daily"
    scan = next(s for s in job["steps"] if s.get("id") == "scan")
    assert set(scan["env"]) == {"GH_TOKEN", "FEISHU_APP_ID", "FEISHU_APP_SECRET",
                                "FEISHU_CHAT_ID", "WATCHLIST_ARCHIVE_KEY"}
    assert job["steps"][-1]["with"]["path"] == f"private/{paper.SIGNALS}.box"


def test_calendar_month_requires_full_official_flags(monkeypatch):
    # Synthetic exchange response. Never infer sessions from weekdays in production.
    start = date(2027, 1, 1)
    rows = [dict(jyrq=str(start.replace(day=i)), jybz=str(int(i in (5, 6, 7, 8)))) for i in range(1, 32)]
    monkeypatch.setattr(calendar, "get", lambda *a, **kw: dict(data=rows))
    base = xcals.get_calendar("XSHG", end="2026-12-31")
    extended = calendar.extend(base, date(2027, 1, 7))
    assert extended.is_session("2027-01-05") and not extended.is_session("2027-01-04")
    assert extended.previous_session("2027-01-05").date() == date(2026, 12, 31)
    rows.pop()
    with pytest.raises(ValueError):
        calendar.exchange_month(start)
