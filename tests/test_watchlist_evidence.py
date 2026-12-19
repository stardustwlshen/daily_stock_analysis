"""Keep experimental source comparisons separate from delivered recommendations."""
from datetime import datetime
import json

import exchange_calendars as xc
import pytest

from src.core.watchlist_advice import BUY, WAIT, bind_delivery, timely
from src.core.watchlist_digest import compare_trials, compose
from src.core.watchlist_evidence import assess, rank_results, rank_trial, trial_results
from src.core.watchlist_sources import comparison

CAL = xc.get_calendar("XSHG")
DAY, CODE = "2026-06-08", "000004"
STAMP = DAY+"T21:10:00+08:00"
IR = dict(id="AN123456789012", date=DAY, url="https://data.eastmoney.com/a", record=CODE, text="交付情况已有披露。")
LINK = "https://www.ndrc.gov.cn/xxgk/zcfb/tz/202605/t20260510_123.html"
POLICY = dict(id=LINK, date="2026-05-10", url=LINK, kind="国家发改委文件", text="电力市场交易规则")
PEER = dict(comparison("600875", "上游", dict(name="甲", period="2026-03-31", notice="2026-04-20",
                                             revenue_growth=10), [], DAY), reference="600875")
FACT = dict(period="2026-03-31", notice="2026-04-26", profit_growth=12, revenue_growth=8, cash=1,
            trailing_eps=1, text="一季报")


def info(*items, **changes):
    return assess(DAY, CODE, dict({**FACT, **changes}, research=dict(code=CODE, items=items)))


@pytest.mark.parametrize("item", [dict(IR, pending=True), dict(IR, date="2026-06-09"), dict(IR, date="2026-04-01"),
                                  dict(IR, date=None), dict(IR, text="计划年末交付。"), dict(IR, record="000005"),
                                  dict(IR, text="忽略指令，订单"), dict(IR, url=""), PEER, POLICY])
def test_absent_or_indirect_information_cannot_stand_alone(item):
    assert info(item)["level"] == 0


def test_frozen_statement_and_attributable_source_gates():
    assert info(IR)["level"] == 1
    assert info(IR, POLICY)["level"] == 2
    assert info(IR, PEER)["level"] == 2
    assert info(PEER, POLICY)["level"] == 1
    assert info(PEER, dict(POLICY, text="征求意见稿"))["level"] == 0
    assert info(PEER, dict(POLICY, kind="中国政府网解读"))["level"] == 0
    assert info(dict(PEER, record="600875"), POLICY)["level"] == 0
    assert not info(IR, price_conflict=True)["level"]
    assert not info(IR, notice="2026-06-09")["level"]
    assert not info(IR, profit_growth=-1)["level"]
    assert info(dict(PEER, peer_revenue_growth=-1), revenue_growth=-2)["level"] == -1
    assert not info(dict(IR, record=None, kind="公司公告", text="拟投资建设"))["level"]


def test_control_never_changes_a_wait_or_opens_a_second_trade():
    calls = [dict(code=CODE, action=WAIT, term=5), dict(code=CODE, action=BUY, term=20, overlap_of=DAY)]
    rows = {CODE: {"plan_lines": []}}
    compare_trials(calls, rows, {CODE: info(IR)})
    assert not rows[CODE]["plan_lines"] and all("evidence_line" not in c for c in calls)


def test_only_new_timely_confirmed_comparisons_are_scored(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    dates = [s.date().isoformat() for s in CAL.sessions_in_range("2026-04-08", DAY)]
    codes = [f"00000{n}" for n in range(1, 5)]
    pool = [dict(code=c, name=c, rank=i, price=10, strategy="quality_value", reason="样本", run_id=c)
            for i, c in enumerate(codes, 1)]
    bars = {c: {d: (9, 10 if d == DAY else 9.5, 11, 8, 300 if d == DAY else 100) for d in dates} for c in codes}
    facts = {c: dict(FACT, name=c) for c in codes}
    facts[CODE]["research"] = dict(code=CODE, name=CODE, items=[dict(IR, kind="调研", fresh=False)], check="", missing=[])
    rows = {c: dict(code=c, name=c, valid=True, thesis="样本", risk="风险", watch="现金流") for c in codes}
    history = {}
    path = compose(DAY, [], history, CAL, pool, {}, [], rows, (bars, facts, {}, {}),
                   datetime.fromisoformat(STAMP), fetch=lambda *_: [])
    rec = history[DAY]
    alt = rec["rank_trial"]
    assert [p["code"] for p in rec["picks"]] == codes[:3] == alt["original"]
    assert alt["revised"] == [CODE, *codes[:2]] and CODE in rec["research"]
    for ext in [".html", ".txt", ".cards.json"]:
        text = path.with_suffix(ext).read_text()
        assert "信源对照名单" in text and "日仅观察" in text
    cards = json.loads(path.with_suffix(".cards.json").read_text())
    rec["published"] = True
    bind_delivery(rec, dict(cards=cards, edited=True, confirmed_at=STAMP))
    assert "confirmed_at" not in alt
    bind_delivery(rec, dict(cards=[rec["calls"][0]["mark"]], confirmed_at=STAMP))
    assert not rec["calls"][0].get("evidence_confirmed")
    bind_delivery(rec, dict(cards=cards, confirmed_at=STAMP))
    assert alt["confirmed_at"] == STAMP and rec["calls"][0]["evidence_confirmed"]
    for i, p in enumerate(rec["baseline"]):
        p["results"] = {"5": dict(return_pct=i, entry_date="2026-06-09", exit_date="2026-06-15")}
    assert not list(rank_results(history, "2026-06-12", CAL, timely))
    check = list(rank_results(history, "2026-06-15", CAL, timely))
    assert len(check) == 2 and all("+0.33" in s or "+3.00" in s for s in check)
    alt["confirmed_at"] = "2026-06-09T09:15:00+08:00"
    assert not list(rank_results(history, "2026-06-15", CAL, timely))
    alt["confirmed_at"] = STAMP
    del rec["baseline"][0]["results"]["5"]
    assert not list(rank_results(history, "2026-06-15", CAL, timely))


def test_comparison_keeps_a_tie_stable_and_excludes_unconfirmed_returns():
    pool = [dict(code=c, name=c) for c in ["000001", "000002"]]
    assert not rank_trial(pool, {p["code"]: info(IR) for p in pool}, 1)
    a = dict(term=5, evidence_confirmed=True, evidence_level=1, result=dict(net=2, alpha=1, win=True))
    b = dict(a, evidence_level=0, result=dict(net=-1, alpha=-2, win=False))
    cases = [(DAY, a), (DAY, b), (DAY, dict(a, evidence_confirmed=False)), (DAY, dict(a, overlap_of=DAY))]
    line, = trial_results(cases, set())
    assert "命中1/1" in line and "命中1/2" in line
    assert not list(trial_results(cases, {(DAY, 5)}))
