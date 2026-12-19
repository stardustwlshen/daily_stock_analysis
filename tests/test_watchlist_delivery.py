"""Regression checks for the scheduled and manual close-of-day paths."""
import base64
import hashlib
import io
import json
import os
import subprocess
import sys
import zipfile
from datetime import datetime
from pathlib import Path

import pytest
import requests
import yaml
from nacl.exceptions import CryptoError

from scripts import publish_watchlist_cards as sender
from scripts import watchlist_clock as clock
from scripts import watchlist_issue as issue


DAY = "2026-12-11"


@pytest.mark.parametrize("deliver,steps,result", [
    (False, ["确认交易日、回执与加密存档", "只读核对飞书历史回执"], "check-only"),
    (True, ["到期日休市"], "market-closed"),
    (True, ["本期已有加密回执"], "already-delivered"),
    (True, ["验证飞书群并按运行模式投递", "保存加密回执"], "receipt-saved"),
])
def test_independent_clock_follows_its_own_dispatch(monkeypatch, deliver, steps, result):
    posts = []

    def fake_api(path, payload=None):
        if payload:
            assert path == "repos/owner/repo/actions/workflows/00-daily-analysis.yml/dispatches"
            posts.append(payload)
            return {"workflow_run_id": 42}
        assert path.startswith("repos/owner/repo/actions/runs/42")
        if path.endswith("/jobs"):
            return {"jobs": [{"steps": [{"name": s, "conclusion": "success"} for s in steps]}]}
        if path.endswith("/artifacts"):
            return {"artifacts": [{"name": issue.RECEIPT, "expired": False, "size_in_bytes": 100}]}
        return {"event": "workflow_dispatch", "head_branch": "main", "status": "completed",
                "path": ".github/workflows/00-daily-analysis.yml", "conclusion": "success"}

    monkeypatch.setattr(clock, "api", fake_api)
    assert clock.tick("owner/repo", datetime.fromisoformat("2026-12-15T00:04Z"), deliver=deliver) == result
    assert posts == [{"ref": "main", "inputs": {"mode": "watchlist-auto" if deliver else "watchlist-check",
                                                "trading_date": "2026-12-14"}}]


def test_success_without_matching_artifact_is_not_delivery(monkeypatch):
    steps = [{"name": s, "conclusion": "success"} for s in ("验证飞书群并按运行模式投递", "保存加密回执")]
    monkeypatch.setattr(clock, "api", lambda path: {"jobs": [{"steps": steps}],
                                                   "artifacts": [{"name": issue.ARCHIVE}]})
    with pytest.raises(RuntimeError, match="No verified"):
        clock.outcome("runs/42", False)


def test_lost_dispatch_response_is_not_reposted(monkeypatch):
    requests_sent = []

    def timeout(cmd, **kwargs):
        requests_sent.append(json.loads(kwargs["input"]))
        raise subprocess.TimeoutExpired(cmd, 45)

    monkeypatch.setattr(subprocess, "run", timeout)
    with pytest.raises(subprocess.TimeoutExpired):
        clock.tick("owner/repo", datetime.fromisoformat("2026-12-14T13:04Z"), deliver=True)
    assert len(requests_sent) == 1
    assert requests_sent[0]["inputs"]["mode"] == "watchlist-auto"


@pytest.mark.parametrize("stamp,day", [
    ("2026-12-11T06:32:14Z", "2026-12-10"), ("2026-12-11T13:03:59Z", "2026-12-10"),
    ("2026-12-11T13:04:00Z", DAY), ("2026-12-11T14:34:00Z", DAY),
    ("2026-12-11T15:34:00Z", DAY), ("2026-12-11T16:30:00Z", DAY),
    ("2026-12-11T18:00:00Z", DAY), ("2026-12-12T06:29:32Z", DAY),
    ("2026-12-15T00:04:00Z", "2026-12-14"), ("2026-12-15T13:04:00Z", "2026-12-15"),
    ("2026-12-14T00:04:00Z", None), ("2026-10-02T00:04:00Z", None),
    ("2026-12-12T13:04:00Z", None), ("2026-10-01T13:04:00Z", None),
])
def test_session_window(stamp, day):
    now = datetime.fromisoformat(stamp)
    assert issue.choose_day(now, "schedule", None) == day
    assert issue.choose_day(now, "watchlist-auto", issue.due_date(now).isoformat()) == day


@pytest.mark.parametrize("wrong", [None, "", "2026-12-11", "2026-12-15"])
def test_clock_cannot_advance_or_replay_an_issue(wrong):
    with pytest.raises(ValueError, match="due Shanghai"):
        issue.choose_day(datetime.fromisoformat("2026-12-15T08:04+08:00"), "watchlist-auto", wrong)


def test_calendar_failure_cannot_publish(monkeypatch):
    def unavailable(*args):
        raise RuntimeError("calendar unavailable")

    monkeypatch.setattr(issue.xcals, "get_calendar", unavailable)
    with pytest.raises(RuntimeError, match="unavailable"):
        issue.choose_day(datetime.fromisoformat("2026-12-15T21:04+08:00"), "schedule", None)


def test_cross_day_can_only_restore_after_opening_auction(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("WATCHLIST_ARCHIVE_KEY", base64.b64encode(os.urandom(32)).decode())
    data = {}
    monkeypatch.setattr(issue, "latest", data.get)
    monday = "2026-12-14"
    before = datetime.fromisoformat("2026-12-15T08:04+08:00")
    assert issue.plan(monday, "watchlist-auto", now=before) == "generate"
    assert issue.plan(DAY, "schedule", now=datetime.fromisoformat("2026-12-12T14:29+08:00")) == "generate"
    auction = before.replace(hour=9, minute=15)
    with pytest.raises(RuntimeError, match="mix trading sessions"):
        issue.plan(monday, "schedule", now=auction)
    with pytest.raises(RuntimeError, match="mix trading sessions"):
        issue.guard_generation(monday, auction)
    data[issue.ARCHIVE] = {"day": monday, "history": {}, "reports": dict.fromkeys(issue.paths(monday), "draft")}
    assert issue.plan(monday, "watchlist-auto", now=auction) == "restore"
    data[issue.RECEIPT] = {"day": monday, "receipts": ["a"], "cards": [{}, {}]}
    with pytest.raises(RuntimeError, match="Incomplete"):
        issue.plan(monday, "schedule", now=auction)
    data[issue.RECEIPT]["receipts"].append("b")
    assert issue.plan(monday, "schedule", now=auction) == "skip"
    assert issue.plan(monday, "watchlist-auto", now=auction) == "skip"


def test_check_does_not_restore_or_generate(tmp_path, monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return cls(2026, 12, 11, 22, 4, tzinfo=tz)

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(issue, "datetime", Clock)
    monkeypatch.setattr(sys, "argv", ["watchlist_issue", "prepare"])
    monkeypatch.setenv("WATCHLIST_ARCHIVE_KEY", base64.b64encode(os.urandom(32)).decode())
    monkeypatch.setenv("ISSUE_MODE", "watchlist-check")
    monkeypatch.setenv("EXPECTED_DAY", DAY)
    monkeypatch.setenv("GITHUB_OUTPUT", "output")
    monkeypatch.setattr(issue, "latest", {issue.ARCHIVE: {"day": DAY}}.get)
    issue.main()
    assert Path("output").read_text() == f"day={DAY}\naction=check\n"
    assert not Path("reports").exists() and not issue.HISTORY.exists()


def test_backfill_requires_latest_close():
    now = datetime.fromisoformat("2026-12-12T11:45:00+08:00")
    assert issue.choose_day(now, "watchlist-publish", DAY) == DAY
    for expected in ("", "2026-12-10", "2026-12-12"):
        with pytest.raises(ValueError):
            issue.choose_day(now, "watchlist-publish", expected)


def test_encrypted_handoff_and_dedup(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("WATCHLIST_ARCHIVE_KEY", base64.b64encode(os.urandom(32)).decode())
    issue.HISTORY.parent.mkdir(parents=True)
    issue.HISTORY.write_text(json.dumps({DAY: {"picks": []}}))
    Path("reports").mkdir()
    for file in issue.paths(DAY).values():
        file.write_text('["private stock"]')
    issue.archive(DAY, False)
    name = issue.ARCHIVE + ".box"
    ciphertext = (Path("private") / name).read_bytes()
    assert b"private stock" not in ciphertext
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(name, ciphertext)
    decoded = issue.unpack(issue.ARCHIVE, buf.getvalue())
    with pytest.raises(CryptoError):
        issue.box().decrypt(ciphertext[:-1] + bytes([ciphertext[-1] ^ 1]))
    data = {issue.ARCHIVE: decoded}
    monkeypatch.setattr(issue, "latest", data.get)
    for file in issue.paths(DAY).values():
        file.unlink()
    assert issue.plan(DAY, "schedule") == "restore"
    assert all(p.read_text() == '["private stock"]' for p in issue.paths(DAY).values())
    data[issue.RECEIPT] = {"day": DAY, "receipts": ["om_fake"]}
    assert issue.plan(DAY, "watchlist-publish") == "skip"
    assert issue.plan("2026-12-14", "schedule", now=datetime.fromisoformat("2026-12-14T21:04+08:00")) == "generate"
    assert issue.plan(DAY, "watchlist-discovery") == "generate"


def test_group_must_match_both_id_and_name(monkeypatch):
    for k in ["APP_ID", "APP_SECRET", "CHAT_ID"]:
        monkeypatch.setenv("FEISHU_" + k, "configured")
    monkeypatch.setattr(sender, "GROUP_NAME_DIGEST", sender.hashlib.sha256(b"approved").hexdigest())
    groups = [{"name": "approved", "chat_id": "wrong"}, {"name": "other", "chat_id": "configured"}]
    monkeypatch.setattr(sender, "api", lambda *a, **kw: {"tenant_access_token": "fake", "data": {"items": groups}})
    with pytest.raises(ValueError, match="do not match"):
        sender.authenticate()
    groups.append({"name": "approved", "chat_id": "configured"})
    assert sender.authenticate()[1] == "configured"
    monkeypatch.delenv("FEISHU_APP_SECRET")
    with pytest.raises(RuntimeError, match="Incomplete"):
        sender.authenticate()


def test_retry_preserves_id_and_marks_backfill(monkeypatch):
    monkeypatch.setattr(sender, "find_receipts", lambda *a: {})
    monkeypatch.setattr(sender.time, "sleep", lambda delay: None)
    calls = []

    def request(*args, **kwargs):
        calls.append(kwargs["json"])
        if len(calls) == 1:
            raise requests.Timeout()
        response = requests.Response()
        response.status_code = 200
        response._content = b'{"code":0,"data":{"message_id":"ok"}}'
        return response

    monkeypatch.setattr(requests, "request", request)
    card = {"header": {"title": {}, "subtitle": {}}}
    now = datetime(2026, 12, 12, 11, 42, tzinfo=issue.TZ)
    assert sender.deliver(DAY, [card], {}, "chat", now) == ["ok"]
    assert len(calls) == 2 and calls[0]["uuid"] == calls[1]["uuid"]
    assert "2026-12-12 11:42 补发" in calls[0]["content"]
    monkeypatch.setattr(sender, "find_receipts", lambda *a: {"ok": calls[0]["content"]})
    assert sender.deliver(DAY, [card], {}, "chat", now) == ["ok"]
    assert len(calls) == 2


def test_production_artifact_rejects_non_main_or_fork(monkeypatch):
    monkeypatch.setenv("GITHUB_REPOSITORY_ID", "1")
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    run = {"head_branch": "main", "head_repository_id": 2}
    item = {"id": 2, "workflow_run": run, "expired": False, "name": issue.ARCHIVE}
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: json.dumps({"artifacts": [item]}))
    assert issue.latest(issue.ARCHIVE) is None
    run.update(head_branch="feature", head_repository_id=1)
    assert issue.latest(issue.ARCHIVE) is None


def test_workflow_archives_before_delivery_and_excludes_plaintext():
    workflow = yaml.safe_load(Path(".github/workflows/00-daily-analysis.yml").read_text())
    steps = workflow["jobs"]["analyze"]["steps"]
    uploads = [s for s in steps if s.get("uses", "").startswith("actions/upload-artifact")]
    assert [s["with"]["path"] for s in uploads[:2]] == ["private/*.box", "private/watchlist-receipt-v2.box"]
    assert "env.IS_ISSUE != 'true'" in uploads[-1]["if"]
    publish = next(s for s in steps if s.get("id") == "delivery")
    audit = next(s for s in steps if s.get("name") == "只读核对飞书历史回执")
    assert audit["if"] == "steps.issue.outputs.action == 'check'"
    assert audit["run"] == "python -m scripts.publish_watchlist_cards --check-only"
    assert steps.index(uploads[0]) < steps.index(publish) < steps.index(uploads[1])
    assert "watchlist-prepare)" in publish["run"] and "--check-only" in publish["run"]
    assert all("WATCHLIST_APP_SECRET" not in str(s) for s in steps if s not in (publish, audit))
    for step in steps:
        if "run" in step:
            subprocess.run(["bash", "-n"], input=step["run"], text=True, check=True)

def test_review_must_be_authenticated_and_bound_to_staged_issue(monkeypatch):
    monkeypatch.setenv("WATCHLIST_ARCHIVE_KEY", base64.b64encode(os.urandom(32)).decode())
    raw = b'[{"value": "draft"}]'
    edit = {"day": DAY, "source": hashlib.sha256(raw).hexdigest(), "cards": [{"value": "checked"}]}
    package = base64.b64encode(issue.box().encrypt(json.dumps(edit).encode()))
    assert sender.reviewed_cards(DAY, raw, package) == edit["cards"]
    assert sender.reviewed_cards(DAY, raw, None) == json.loads(raw)
    with pytest.raises(ValueError, match="do not match"):
        sender.reviewed_cards("2026-12-10", raw, package)
    with pytest.raises(ValueError, match="do not match"):
        sender.reviewed_cards(DAY, raw + b" ", package)
    with pytest.raises(CryptoError):
        sender.reviewed_cards(DAY, raw, base64.b64encode(b"?" * 50))


@pytest.mark.parametrize("time,mode,day", [
    ("2026-12-15T10:45:24Z", "watchlist-stage", "2026-12-15"),
    ("2026-12-15T11:36:00Z", "watchlist-stage", "2026-12-15"),
    ("2026-12-15T13:03:59Z", "watchlist-stage", "2026-12-15"),
    ("2026-12-15T13:04:00Z", "watchlist-auto", "2026-12-15"),
    ("2026-12-15T16:00:00Z", "watchlist-auto", "2026-12-15"),
    ("2026-12-16T01:14:59Z", "watchlist-auto", "2026-12-15"),
    ("2026-12-16T01:15:00Z", "watchlist-check", "2026-12-15"),
    ("2026-12-16T06:28:03Z", "watchlist-check", "2026-12-15"),
    ("2026-12-16T10:44:59Z", "watchlist-check", "2026-12-15"),
    ("2026-12-16T10:45:00Z", "watchlist-stage", "2026-12-16"),
])
def test_clock_routes_by_actual_arrival(time, mode, day):
    now = datetime.fromisoformat(time)
    actual, target = clock.request_for(now, deliver=True)
    assert (actual, target.isoformat()) == (mode, day)
    assert issue.choose_day(now, actual, target.isoformat()) == day
    assert clock.request_for(now, deliver=False)[0] == "watchlist-check"


def test_arrivals_after_the_auction_cannot_recreate_yesterday(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("WATCHLIST_ARCHIVE_KEY", base64.b64encode(os.urandom(32)).decode())
    monkeypatch.setattr(issue, "latest", lambda _: None)
    now = datetime.fromisoformat("2026-12-16T06:28:03Z")
    assert issue.plan("2026-12-15", "watchlist-check", now=now) == "expired"
    for mode in ["watchlist-publish", "watchlist-prepare", "watchlist-auto"]:
        with pytest.raises(RuntimeError, match="mix trading sessions"):
            issue.plan("2026-12-15", mode, now=now)
    with pytest.raises(ValueError, match="due Shanghai"):
        issue.choose_day(now, "watchlist-stage", "2026-12-15")
    assert issue.choose_day(datetime.fromisoformat("2026-10-01T11:00Z"), "watchlist-stage", "2026-10-01") is None


def test_clock_can_only_dispatch_a_protected_main_job():
    workflow = yaml.safe_load(Path(".github/workflows/watchlist-clock.yml").read_text())
    daily = yaml.safe_load(Path(".github/workflows/00-daily-analysis.yml").read_text())
    triggers = workflow[True]
    assert set(triggers) == {"schedule", "workflow_dispatch"}
    assert "schedule" not in daily[True]
    assert sorted(row["cron"] for row in triggers["schedule"]) == sorted([
        "54 10 * * 1-5", "4 13 * * 1-5", "34 14 * * 1-5", "19 21 * * 1-5", "4 0 * * 2-6", "49 6 * * 1-5",
    ])
    assert workflow["permissions"] == {"actions": "write", "contents": "read"}
    job = workflow["jobs"]["tick"]
    assert job["if"] == "github.ref == 'refs/heads/main'"
    assert "environment" not in job and "secrets." not in str(job)
    assert "--deliver" in job["steps"][-1]["run"]
    assert daily["permissions"] == {"actions": "read", "contents": "read"}
    steps = daily["jobs"]["analyze"]["steps"]
    delivery = next(step for step in steps if step.get("id") == "delivery")
    assert "watchlist-stage|watchlist-prepare) python -m scripts.publish_watchlist_cards --check-only" in delivery["run"]
    assert "watchlist-auto|watchlist-publish) python -m scripts.publish_watchlist_cards ;;" in delivery["run"]
    receipt = next(step for step in steps if step.get("name") == "保存加密回执")
    assert "watchlist-stage" not in receipt["if"] and "watchlist-auto" in receipt["if"]


def test_stage_restore_send_and_audit_real_payloads(tmp_path, monkeypatch):
    from src.core.watchlist_digest import write_report

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("WATCHLIST_ARCHIVE_KEY", base64.b64encode(os.urandom(32)).decode())
    day = "2026-12-15"
    monkeypatch.setenv("ISSUE_DAY", day)
    monkeypatch.setenv("ISSUE_MODE", "watchlist-stage")
    data = {}
    monkeypatch.setattr(issue, "latest", data.get)
    monkeypatch.setattr(sender, "latest", data.get)
    stage = datetime.fromisoformat("2026-12-15T10:45:24Z")
    assert issue.plan(day, "watchlist-stage", now=stage) == "generate"
    write_report(day, ["000001"], {}, {}, [], {}, [], [])
    issue.HISTORY.parent.mkdir(parents=True)
    issue.HISTORY.write_text(json.dumps({day: {"picks": []}}))
    issue.archive(day, False)

    def load_encrypted(kind):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.write(Path("private", kind + ".box"), kind + ".box")
        data[kind] = issue.unpack(kind, buf.getvalue())

    load_encrypted(issue.ARCHIVE)
    sent = {}
    monkeypatch.setattr(sender, "authenticate", lambda: ({}, "approved"))
    monkeypatch.setattr(sender, "find_receipts", lambda *args: sent.copy())

    def send(method, path, **kwargs):
        assert method == "POST" and path == "/im/v1/messages"
        assert kwargs["json"]["receive_id"] == "approved"
        assert not sent
        sent["om_receipt"] = kwargs["json"]["content"]
        return {"data": {"message_id": "om_receipt"}}

    monkeypatch.setattr(sender, "api", send)
    monkeypatch.setattr(sys, "argv", ["publish_watchlist_cards", "--check-only"])
    sender.main()
    assert not sent and not Path("private", issue.RECEIPT + ".box").exists()
    monkeypatch.setattr(sys, "argv", ["publish_watchlist_cards"])
    with pytest.raises(ValueError, match="Publication not enabled"):
        sender.main()
    for file in issue.paths(day).values():
        file.unlink()
    publish = datetime.fromisoformat("2026-12-15T13:04Z")
    assert issue.plan(day, "watchlist-auto", now=publish) == "restore"
    monkeypatch.setenv("ISSUE_MODE", "watchlist-auto")
    sender.main()
    load_encrypted(issue.RECEIPT)
    assert len(sent) == 1
    assert issue.plan(day, "watchlist-auto", now=publish) == "skip"
    monkeypatch.setenv("ISSUE_MODE", "watchlist-check")
    monkeypatch.setattr(sys, "argv", ["publish_watchlist_cards", "--check-only"])
    sender.main()
    sent.clear()
    with pytest.raises(RuntimeError, match="Cannot confirm"):
        sender.main()
    assert not sent


def test_draft_success_needs_verification_and_storage(monkeypatch):
    steps = [{"name": s, "conclusion": "success"}
             for s in ("已验证待发稿", "验证飞书群并按运行模式投递", "执行股票分析")]
    monkeypatch.setattr(clock, "api", lambda path: {"jobs": [{"steps": steps}]})
    with pytest.raises(RuntimeError, match="not archived"):
        clock.outcome("runs/42", False)
    steps.append({"name": "留存密文", "conclusion": "success"})
    assert clock.outcome("runs/42", False) == "draft-ready"


def test_transient_clock_reads_do_not_dispatch_again(monkeypatch):
    results = iter([subprocess.TimeoutExpired("gh", 45), subprocess.CompletedProcess("gh", 1),
                    subprocess.CompletedProcess("gh", 0, stdout='{"ok": true}')])

    def run(*args, **kwargs):
        result = next(results)
        if isinstance(result, Exception):
            raise result
        assert kwargs["input"] is None
        return result

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(clock.time, "sleep", lambda _: None)
    assert clock.api("read-only") == {"ok": True}
