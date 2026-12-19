"""Verify the added scans cannot mutate the execution record or call a paid API."""
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from scripts import watchlist_intraday as runner, watchlist_issue as issue
from src.core import watchlist_checkpoints as extra, watchlist_paper as paper
from src.core.watchlist_data import INDEX
from src.core.watchlist_digest import search_totals

PREV, DAY, CODE = "2026-12-18", "2026-12-21", "600001"


def base():
    return dict(prev=PREV, watch={code: dict(name=code, op=1000, first=1000, last=1000, levels={})
                                  for code in (CODE, INDEX)}, notices=[], expected=1)


def test_only_completed_bars_exact_op_and_reference(monkeypatch):
    rows = [dict(day=stamp, open=10, high=11, low=9, close=price, volume=500)
            for stamp, price in [(PREV + " 15:00:00", 10), (DAY + " 10:00:00", 10),
                                 (DAY + " 10:30:00", 10), (DAY + " 11:30:00", 9.83),
                                 (DAY + " 13:30:00", 10.14), (DAY + " 15:00:00", 11)]]

    def fake_get(url, **params):
        assert "money.finance.sina.com.cn" in url and params["scale"] == 30
        return rows

    monkeypatch.setattr(extra, "get", fake_get)
    args = CODE, DAY, PREV, base()["watch"][CODE]
    assert extra.read_price(*args, 11) == 983
    assert extra.read_price(*args, 13) == 1014
    with pytest.raises(ValueError):
        extra.read_price(*args, 14)
    rows[1]["open"] = 10.2
    assert extra.read_price(*args, 11) is None


def test_parallel_checkpoints_report_only_transitions_retry_only_gaps(monkeypatch):
    seen, notice_calls = [], []

    def prices(k, *args):
        seen.append(k)
        if k == CODE:
            return None if seen.count(k) == 1 else 970
        return 1000

    def news(*args):
        notice_calls.append(args)
        return {} if len(notice_calls) > 1 else None

    monkeypatch.setattr(extra, "announcements", news)
    monkeypatch.setattr(extra, "read_price", prices)
    reference = base()
    old = deepcopy(reference)
    first = extra.observe(DAY, 11, reference, {})
    assert seen.count(CODE) == 2 and seen.count(INDEX) == 1 and len(notice_calls) == 2
    assert len(first["events"]) == 1 and "落后沪深300" in first["events"][0]
    second = extra.observe(DAY, 13, reference, first)
    assert not second["events"] and len(second["checks"]) == 2
    assert len(first["checks"]) == 1 and reference == old
    third = extra.observe(DAY, 14, reference, second)
    note = extra.close_note(third)
    assert note.count(CODE) == 1 and "3/3" in note
    assert not paper.valid_signal(third, DAY)
    assert not set(third).intersection({"changes", "receipt", "orders", "duel", "confirmed_at"})
    assert extra.observe(DAY, 11, reference, dict(third, day=PREV))["events"] == first["events"]
    monkeypatch.setattr(extra, "read_price", lambda code, *a: None if code == INDEX else 997)
    unverified = extra.observe(DAY, 13, reference, first)
    assert unverified["states"][CODE] == "weak" and not unverified["events"]
    assert "指数待核" in extra.close_note(unverified)


def test_disclosure_once_with_missing_quote_and_no_replacement_price(monkeypatch):
    monkeypatch.setattr(extra, "read_price", lambda *a: None)
    monkeypatch.setattr(extra, "announcements", lambda *a: {CODE: [dict(id="AN1", title="关于被立案调查的公告")]})
    first = extra.observe(DAY, 11, base(), None)
    assert "立案调查" in first["events"][0] and "0/3" in extra.close_note(first)
    assert first["prices"][CODE] is None
    assert not extra.observe(DAY, 13, base(), first)["events"]


def test_levels_and_cutoff():
    levels = dict(stop=900, floor=950, cap=1000, target=1200)
    for price, status in [(899, "stop"), (900, "below"), (950, "inside"), (1001, "normal"),
                          (1200, "normal"), (1201, "target")]:
        assert extra.condition(price, levels, 0, 0)[0] == status
    with pytest.raises(ValueError):
        extra.observe(DAY, 12, base(), {})


@pytest.mark.parametrize("hour", (11, 13, 14))
def test_scheduled_read_only_checkpoints_are_idempotent(tmp_path, monkeypatch, hour):
    monkeypatch.chdir(tmp_path)
    for key, value in dict(GITHUB_REPOSITORY="stardustwlshen/daily_stock_analysis", GITHUB_REF="refs/heads/main",
                           GITHUB_EVENT_NAME="schedule", GITHUB_OUTPUT="out").items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(runner, "now", lambda: datetime.fromisoformat(f"{DAY}T{hour}:35+08:00"))
    monkeypatch.setattr(runner, "box", lambda: None)
    monkeypatch.setattr(runner, "send", lambda *_: pytest.fail("No extra trade signal"))
    monkeypatch.setattr(runner, "authenticate", lambda: pytest.fail("No Feishu call"))
    monkeypatch.setattr(extra, "read_price", lambda *a: 1000)
    monkeypatch.setattr(extra, "announcements", lambda *a: {})
    data = {}
    monkeypatch.setattr(runner, "latest", data.get)
    monkeypatch.setattr(runner, "seal", lambda name, **p: data.update({name: p}))
    assert runner.run() == "no-confirmed-reference"
    confirmed = dict(version=1, day=DAY, receipt="one", confirmed_at=DAY + "T10:35+08:00",
                     changes={CODE: "enter"}, reference=base())
    data[paper.SIGNALS] = deepcopy(confirmed)
    assert runner.run() == "checkpoint-saved"
    assert Path("out").read_text().strip() == "observed=true"
    assert runner.run() == "already-checked" and confirmed == data[paper.SIGNALS]
    assert len(data[extra.FOLLOW]["checks"]) == 1
    monkeypatch.setattr(runner, "now", lambda: datetime.fromisoformat(f"{DAY}T{hour}:45+08:00"))
    assert runner.run() == "outside-window"


def test_aggregate_success_only_no_keys_or_private_queries():
    def provider(name, n):
        return SimpleNamespace(name=name, _key_usage={"private-value": n, "private-value-2": 1})

    service = SimpleNamespace(_providers=[provider("Bocha", 3), provider("Anspire", 5), provider("Other", 10)])
    assert search_totals(SimpleNamespace(search_service=service)) == "watchlist-search-success bocha=4 anspire=6"
    assert search_totals(None) == "watchlist-search-success bocha=0 anspire=0"


def test_separate_checkpoints_and_guard_expensive_install(tmp_path, monkeypatch):
    workflow = yaml.safe_load(Path(".github/workflows/watchlist-intraday.yml").read_text())
    assert "7 3,5,6 * * 1-5" in [s["cron"] for s in workflow[True]["schedule"]]
    uploads = [s for s in workflow["jobs"]["observe"]["steps"] if "upload-artifact" in s.get("uses", "")]
    assert {s["with"]["name"] for s in uploads} == {paper.SIGNALS, extra.FOLLOW}
    assert all(s["with"]["path"] == "private/" + s["with"]["name"] + ".box" for s in uploads)
    steps = yaml.safe_load(Path(".github/workflows/00-daily-analysis.yml").read_text())["jobs"]["analyze"]["steps"]
    cheap = next(i for i, s in enumerate(steps) if "exchange-calendars" in s.get("run", ""))
    gate = next(i for i, s in enumerate(steps) if s.get("id") == "issue")
    full = next(i for i, s in enumerate(steps) if "-r requirements.txt" in s.get("run", ""))
    run = next(i for i, s in enumerate(steps) if "python -m src.core.watchlist_digest" in s.get("run", ""))
    assert cheap < gate < full < run
    assert steps[full]["if"] == steps[run]["if"] and "== 'generate'" in steps[full]["if"]
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(issue, "saved_issues", lambda *a, **k: iter(()))
    monkeypatch.setattr(issue, "latest", lambda name: dict(day=PREV, checks=["stale"]))
    issue.stage_experiment(DAY)
    assert issue.HISTORY.with_name("paper-input.json").read_text() == "{}"
