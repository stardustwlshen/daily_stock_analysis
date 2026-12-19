"""Dated risk and business inputs must not change recommendation history or send any messages."""
import json
from copy import deepcopy
from datetime import datetime

import exchange_calendars as xc
import pytest

from src.core import watchlist_advice as ad, watchlist_sources as src, watchlist_risk as risk
from src.core.watchlist_data import INDEX
from src.core.watchlist_digest import compose, followup_codes

CAL = xc.get_calendar("XSHG")
DATES = [x.date().isoformat() for x in CAL.sessions_in_range("2026-01-05", "2026-09-30")]
DAY = DATES[90]
CODE = "600995"
STAMP = DAY + "T20:15:00+08:00"


def quotes(sequence):
    return {d: (p, p, p+1, p-1, 100) for d, p in zip(DATES, sequence)}


def test_asof_and_risk_rules():
    index = quotes([100]*70 + [120]*20 + [110, 50])
    assert risk.regime(index, DAY)["weight"] == .5
    assert risk.regime(index, DATES[91])["weight"] == 0
    assert risk.regime(index, DATES[89])["weight"] == 1
    assert not risk.regime(index, DATES[58])
    s = risk.regime(index, DAY)
    assert risk.allocation(s, "行业", [], [])["weight"] == .5
    assert risk.allocation(s, "行业", ["行业"]*2, [0, 0])["weight"] == 0
    assert risk.allocation(s, "行业", ["其他"], [.75])["weight"] == 0
    assert risk.allocation(s, "行业", ["其他"], [None]) is None
    assert risk.allocation(s, "", [], []) is None
    prices = quotes(range(100, 200))
    assert risk.similarity(prices, prices, DATES[:61]) == pytest.approx(1)
    assert risk.similarity(prices, quotes([20]*30), DATES[:61]) is None
    assert risk.similarity(prices, quotes([20]*80), DATES[:61]) is None


def test_exit_after_weak_close():
    index = quotes([100]*91+[90]*10)
    bars = quotes([10]*92+[9]*9)
    dates = DATES[91:101]
    result = risk.early_exit(bars, index, dates, .2)
    assert result["end"] == dates[1] and result["net"] == pytest.approx(-10.2)
    bars[dates[1]] = (9, 9, 9, 9, 100)
    assert risk.early_exit(bars, index, dates, .2)["end"] == dates[2]
    assert risk.early_exit(bars, {}, dates, .2) is None


def test_card_freeze_settlement_and_expiry(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    bars = quotes([10]*90+[11]+[12]*40)
    bars[DAY] = (10, 10.8, 11, 9, 200)
    index = quotes([100]*90+[101]+[90]*40)
    info = dict(name="测试", code=CODE, valid=True, risk="回款", watch="复查",
                thesis="量价", decision="hold", advice="跟踪")
    fact = dict(period="2026-03-31", profit_growth=4, cash=1, revenue_growth=3, industry="电力",
                business_signals=[dict(id="AN123", date=DAY, kind="经营快报", text="测试经营数据",
                                       url="https://example.org/", fresh=True)])
    hist = {}
    path = compose(DAY, [CODE], hist, CAL, [], {}, [], {CODE: info},
                   ({CODE: bars, INDEX: index}, {CODE: fact}, {}, {}), datetime.fromisoformat(STAMP),
                   fetch=lambda _: [])
    cards = json.loads(path.with_suffix(".cards.json").read_text())
    record = hist[DAY]
    record["published"] = True
    assert "测试经营数据" in path.read_text()
    receipt = dict(cards=cards, confirmed_at=STAMP)
    before = deepcopy(record)
    ad.bind_delivery(before, dict(receipt, edited=True))
    assert not before["calls"][0]["ten"].get("verified")
    ad.bind_delivery(record, receipt)
    short, swing = record["calls"][:2]
    assert short["ten"]["verified"] and swing["swing_risk"]["verified"]
    assert short["action"] == swing["action"] == ad.BUY
    ad.review_calls(hist, DATES[96], CAL, index, lambda *_: bars)
    assert CODE in followup_codes(hist, DATES[97], CAL)[0]
    busy = {}
    grade = ad.review_calls(hist, DATES[110], CAL, index, lambda *_: bars, ongoing=busy)
    assert short["ten"]["result"]["end"] == DATES[100]
    assert short["ten"]["early"]["end"] == DATES[92]
    assert (CODE, 10) not in busy
    assert any("10日风控" in x for x in grade["comparison"])
    assert any("20日市场" in x for x in grade["comparison"])
    assert not risk.risk_summary([(DAY, short["ten"])], {DAY})
    assert not risk.swing_summary([(DAY, swing)], {(DAY, 20)})


def test_newest_pair_cutoff_and_year(monkeypatch):
    r = dict(stockCode=CODE, orgCode="12345", infoCode="AP2026050312345678", publishDate="2026-05-03")
    later = dict(r, infoCode="AP2026052512345678", publishDate="2026-05-25")
    rows = [r, later, dict(r, orgCode="65432"), dict(r, infoCode="AP2026053112345678"),
            dict(r, stockCode="600000", publishDate="2026-05-28")]
    monkeypatch.setattr(src, "document", lambda *a, **kw: json.dumps({"data": rows}))
    pair, = src.revision_pairs(CODE, "2026-05-31")
    new, old = dict(pair[0], value=11), dict(pair[1], value=10)
    assert "上调" in src.revision_item(new, old)["text"]
    for other in (dict(old, org="123456"), dict(old, date="2025-05-03"), dict(old, value=0), new):
        assert src.revision_item(new, other) is None
    assert not src.revision_pairs(CODE, "2026-10-19")
    rows.append(dict(later, infoCode="AP2026052512345679"))
    assert not src.revision_pairs(CODE, "2026-05-31")


def test_production_numbers_and_issuer():
    value = ("证券代码：600995 2026 年前三季度部分经营数据公告\n发电行业主营业务收入（万元）\n"
             "抽水蓄能 1268 1058 409,043.40 330,551.21 23.75%")
    assert "40.90亿元" in src.operating_metric(CODE, value)
    assert not src.operating_metric(CODE, value.replace("23.75%", "28.12%"))
    assert not src.operating_metric("600011", value)
    assert not src.operating_metric(CODE, value.replace("万元", "千元"))
    auto = ("证券代码：002594 2026年11月产销快报\n"
            "新能源汽车 500,229 474,175 4,127,279 4,117,552 0.24% 500,170 480,186 4,121,914 4,182,038 -1.44%")
    x = src.operating_metric("002594", auto)
    assert "500,170辆" in x and "累计同比-1.4%" in x


def test_materials_are_cached_only_after_publication(monkeypatch):
    stamp = datetime.fromisoformat("2026-11-14T20:00:00+08:00")
    day = "2026-11-14"
    report = dict(id="AN202610291831181702", title="2026年前三季度部分经营数据公告",
                  date="2026-10-30", url="https://example.org/")
    latest = dict(id="AP2026110112345678", org="80000031", date="2026-11-01")
    older = dict(id="AP2026080112345678", org="80000031", date="2026-08-01")
    monkeypatch.setattr(src, "revision_pairs", lambda *args: [[latest, older]])
    monkeypatch.setattr(src, "disclosures", lambda *args: ([report], False))
    monkeypatch.setattr(src, "read_estimate", lambda r, y: dict(r, value=10 if r == latest else 11))
    monkeypatch.setattr(src, "operating_item", lambda c, r: dict(r, kind="经营快报", text="经营数据"))
    facts = {CODE: dict(period="2026-09-30", name="测试公司")}
    src.collect_sources([CODE], facts, day, stamp, {})
    data = facts[CODE]
    assert len(data["revisions"]) == 2 and len(data["business_signals"]) == 2
    assert "下调" in data["business_signals"][1]["text"]
    history = {"2026-11-13": dict(published=True, research={CODE: dict(items=data["business_signals"])},
                                  financials={CODE: dict(revisions=data["revisions"])})}
    monkeypatch.setattr(src, "read_estimate", lambda *a: pytest.fail("unexpected PDF request"))
    monkeypatch.setattr(src, "operating_item", lambda *a: pytest.fail("unexpected issuer request"))
    other = {CODE: dict(period="2026-09-30", name="测试公司")}
    src.collect_sources([CODE], other, day, stamp, history)
    assert "business_signals" not in other[CODE] and len(other[CODE]["revisions"]) == 2
