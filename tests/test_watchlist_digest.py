from src.core.watchlist_digest import previous_results, select_candidates, write_report


DAY = "2026-12-09"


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
