import json

from src.core.watchlist_digest import previous_results, select_candidates, tracking_due, write_report


DAY = "2026-12-09"


def test_missing_future_calendar_defers_tracking_only(tmp_path, monkeypatch):
    import exchange_calendars as xcals

    monkeypatch.chdir(tmp_path)
    short = xcals.get_calendar("XSHG", start="2026-11-01", end="2026-12-10")
    assert tracking_due(short, DAY) is None
    history = {DAY: {"due": None, "picks": [{"name": "样例", "code": "000001"}]}}
    rows = previous_results(history, "2026-12-10", lambda _: 1 / 0)
    path = write_report("2026-12-10", [], {}, history, [], {}, [], rows)
    assert "待日历更新" in path.read_text()
    assert tracking_due(xcals.get_calendar("XSHG"), DAY) == "2026-12-16"


def ranking(strategy, *codes, **extra):
    run = dict(date=DAY, strategy=strategy, market="cn", track="rules", llm_ranked=False,
               degradation=0, run_id=strategy, snapshot_count=5000, after_filter_count=10,
               picks=[dict(code=c, name=c, rank=i+1, price=10) for i, c in enumerate(codes)])
    return dict(run, **extra)


def test_overlap_and_repeat_do_not_spend_extra_slots():
    a = ranking("quality_value", "000001", "000002", "000003")
    b = ranking("volume_breakout", "000001", "000003", "000004")
    picks, hits, notes = select_candidates([a, b], DAY, ["000001"], {"000002"})
    assert [p["code"] for p in picks] == ["000003", "000004"]
    assert hits == {"000001": ["稳健价值", "放量突破"]}
    assert not notes


def test_wrong_date_ai_and_degraded_sources_are_not_published():
    a = ranking("quality_value", "000001", date="2026-12-08")
    b = ranking("volume_breakout", "000002", degradation=1)
    picks, _, notes = select_candidates([a, b, dict(a, date=DAY, track="ai")], DAY, [], set())
    assert not picks and len(notes) == 2


def test_tracking_requires_actual_exit_and_benchmark():
    pick = {"run_id": "first", "code": "000001"}
    state = {"2026-12-02": {"due": DAY, "picks": [pick]}}
    ev = {"status": "ok", "entry_date": "2026-12-03", "exit_date": DAY,
          "return_pct": -1.25, "excess_return_pct": 0.12}
    def get(_):
        return [{"run_id": "first", "picks": [{"code": "000001", "evaluation": {"5": ev}}]}]
    assert "outcome" not in previous_results(state, "2026-12-08", lambda _: 1/0)[0]
    ev["exit_date"] = "2026-12-10"
    assert "outcome" not in previous_results(state, DAY, get)[0]
    ev["exit_date"] = DAY
    assert previous_results(state, DAY, get)[0]["outcome"]["return_pct"] == -1.25
    assert previous_results(state, "2026-12-10", lambda _: 1/0)[0]["outcome"]["excess_return_pct"] == 0.12


def test_missing_result_and_html_escaping(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    rows = {"000001": {"name": "<unsafe>", "valid": True, "score": 50, "advice": "观望"}}
    path = write_report(DAY, ["000001", "000002"], rows, {}, [], {}, ["数据待补"], [])
    html = path.read_text()
    assert "&lt;unsafe&gt;" in html and "<unsafe>" not in html
    assert "个股解读未完成" in html and "首份日报" in html
    body = path.with_suffix(".txt").read_text()
    assert "<unsafe>" in body and "000002" in body and "数据待补" in body
    assert "本期没有新增候选" in body
    card, = json.loads(path.with_suffix(".cards.json").read_text())
    assert card["schema"] == "2.0" and "<unsafe>" not in str(card)


def test_inline_issue_includes_watch_condition_and_candidate_evidence(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    analyses = {"000001": dict(code="000001", name="自选甲", valid=True, price=11.0, change=-0.5,
                               advice="观察", thesis="成交缩量", watch="核对成交量", risk="波动加大")}
    picks, hits, notes = select_candidates([ranking("quality_value", "000001", "000002")], DAY,
                                          ["000001"], set())
    path = write_report(DAY, ["000001"], analyses, {}, picks, hits, notes, [])
    body = path.with_suffix(".txt").read_text()
    assert all(s in body for s in ("自选甲（000001）", "1 只下跌", "11.00 元", "-0.50%",
                                   "成交缩量", "波动加大", "核对成交量", "入选稳健价值榜",
                                   "000002", "稳健价值第 2 名", "5000 只中有 10 只", "个股复核待补"))
    issue, = json.loads(path.with_suffix(".cards.json").read_text())
    sections = issue["body"]["elements"]
    assert sections[0]["tag"] == "column_set" and "000002" in str(sections[0])
    assert all(s in str(sections) for s in ("5,000", "10 只入围", "自选甲", "-0.50%", "核对成交量"))
    assert all(not x["expanded"] for x in sections if x["tag"] == "collapsible_panel")


def test_deliver_private_text_and_formal_group_file(tmp_path, monkeypatch):
    import subprocess
    from datetime import date
    from scripts.send_watchlist_feishu import deliver, text_parts
    import pytest

    calls = []
    mode = "p2p"

    def run(args, **kwargs):
        calls.append((args, kwargs))
        return subprocess.CompletedProcess(args, 0, '{"data":{"chat_mode":"' + mode + '"}}')

    monkeypatch.setattr(subprocess, "run", run)
    date_ = date.fromisoformat(DAY)
    (tmp_path / f"watchlist-{DAY}.txt").write_text("完整正文")
    (tmp_path / f"watchlist-{DAY}.html").write_text("<html>report</html>")
    deliver(date_, tmp_path, user_id="reader")
    assert len(calls) == 1 and "--text" in calls[0][0] and calls[0][1]["input"] == "完整正文"
    assert "--file" not in calls[0][0]
    with pytest.raises(ValueError, match="飞书群"):
        deliver(date_, tmp_path, group_id="private-chat")
    assert len(calls) == 2 and "get" in calls[-1][0]
    mode = "group"
    deliver(date_, tmp_path, group_id="approved-group")
    assert "--chat-id" in calls[-1][0] and "--file" in calls[-1][0] and calls[-1][1]["cwd"] == tmp_path
    (tmp_path / f"watchlist-{DAY}.cards.json").write_text('[{"schema":"2.0"}]')
    deliver(date_, tmp_path, group_id="approved-group")
    assert "interactive" in calls[-2][0] and "--file" in calls[-1][0]
    before = len(calls)
    deliver(date_, tmp_path, user_id="reader", preview_card=True)
    assert len(calls) == before + 1 and "interactive" in calls[-1][0] and "--user-id" in calls[-1][0]
    deliver(date_, tmp_path, user_id="reader")
    assert len(calls) == before + 2 and "interactive" in calls[-1][0]
    assert list(text_parts("甲乙\n丙丁", limit=7)) == ["甲乙\n", "丙丁"]


def test_candidate_profile_and_individual_readers(tmp_path, monkeypatch):
    from io import BytesIO
    from src.core import watchlist_digest as digest
    from lxml import html

    monkeypatch.chdir(tmp_path)
    picks, hits, notes = select_candidates([ranking("quality_value", "000001"),
                                          ranking("volume_breakout", "000002")], DAY, [], set())
    page = "<meta charset='utf-8'><title>测试公司(000001)</title><li><span>主营业务：</span><p>生产显示面板</p></li>"
    monkeypatch.setattr(digest, "urlopen", lambda *_args, **_kwargs: BytesIO(page.encode()))
    digest.fill_business_profiles(picks)
    assert picks[0]["business"] == "生产显示面板" and picks[1]["business"] == ""
    analyses = {"000001": {"valid": True, "details": [{"label": "成交量", "text": "甲的量能依据"}]},
                "000002": {"valid": True, "details": [{"label": "基本面", "text": "乙的基本面依据"}]}}
    issue = write_report(DAY, [], analyses, {}, picks, hits, notes, [])
    groups = json.loads(issue.with_suffix(".cards.json").read_text())[0]["body"]["elements"][0]["columns"][0]["elements"]
    first, second = [g for g in groups if g["tag"] == "collapsible_panel"]
    assert "甲的量能依据" in str(first) and "乙的基本面依据" not in str(first)
    assert "乙的基本面依据" in str(second) and "甲的量能依据" not in str(second)
    assert any("生产显示面板" in g.get("content", "") for g in groups)
    assert "生产显示面板" in issue.with_suffix(".txt").read_text()
    doc = html.fromstring(issue.read_text())
    assert doc.xpath("//nav/a/@href") == ["#stock-000001", "#stock-000002"]
    assert "甲的量能依据" in doc.get_element_by_id("stock-000001").text_content()


def test_disclosures_belong_to_this_stock_and_an_official_site():
    from types import SimpleNamespace
    from src.core.watchlist_digest import disclosure_links

    def item(code, url):
        return SimpleNamespace(code=code, url=url, title="季报")

    good = item("000001", "https://static.cninfo.com.cn/finalpage/a.pdf")
    rows = [item("000002", good.url), item("000001", "https://sse.com.cn.example.com/x"),
            item("000001", "https://sse.com.cn/"), good, good]
    assert disclosure_links("000001", rows) == [dict(title="季报", url=good.url)]
