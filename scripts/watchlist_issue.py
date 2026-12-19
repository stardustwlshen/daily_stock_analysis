"""Select a completed session and retain only authenticated, encrypted issue files in Actions."""
import argparse
import base64
import io
import json
import os
import subprocess
import zipfile
from datetime import date, datetime
from pathlib import Path

import exchange_calendars as xcals
from nacl.secret import SecretBox

from scripts.watchlist_clock import AUCTION, TZ, due_date
from src.core.trading_calendar import get_effective_trading_date

HISTORY = Path("data/watchlist-digest/history.json")
ARCHIVE = "watchlist-private-v2"
RECEIPT = "watchlist-receipt-v2"
AUTOMATIC = ("schedule", "watchlist-auto", "watchlist-check", "watchlist-stage")


def choose_day(now, mode, expected):
    now = now.astimezone(TZ)
    if mode in AUTOMATIC:
        target = now.date() if mode == "watchlist-stage" else due_date(now)
        if mode != "schedule" and expected != target.isoformat():
            raise ValueError("Clock request does not match the due Shanghai date")
        # Do not use a fail-open calendar for unattended publication.
        return target.isoformat() if xcals.get_calendar("XSHG").is_session(target) else None
    day = get_effective_trading_date("cn", now)
    if mode in ("watchlist-publish", "watchlist-prepare"):
        if expected != day.isoformat():
            raise ValueError("Specify the most recent completed trading date, YYYY-MM-DD")
    elif mode != "watchlist-discovery":
        raise ValueError("Unknown watchlist mode")
    return day.isoformat()


def expired(day, now):
    local = now.astimezone(TZ)
    if (local.date().isoformat() > day and local.time() >= AUCTION
            and xcals.get_calendar("XSHG").is_session(local.date())):
        return True
    return get_effective_trading_date("cn", local).isoformat() != day


def guard_generation(day, now):
    """The live pipeline cannot reconstruct yesterday after the next opening auction."""
    if expired(day, now):
        raise RuntimeError(f"Missing safe pre-open draft for {day}; refusing to mix trading sessions")


def box():
    key = os.environ.get("WATCHLIST_ARCHIVE_KEY", "").strip()
    if not key:
        raise RuntimeError("Missing WATCHLIST_ARCHIVE_KEY in stock-daily")
    return SecretBox(base64.b64decode(key, validate=True))


def seal(kind, **data):
    raw = json.dumps(dict(kind=kind, **data), ensure_ascii=False).encode()
    Path("private").mkdir(exist_ok=True)
    Path("private", kind + ".box").write_bytes(box().encrypt(raw))


def unpack(kind, content):
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        info = z.getinfo(kind + ".box")
        if info.file_size > 8 * 1024 * 1024:
            raise ValueError("Oversized archive")
        data = json.loads(box().decrypt(z.read(info)))
    if data["kind"] != kind:
        raise ValueError("Wrong artifact type")
    date.fromisoformat(data["day"])
    return data


def saved_issues(kind, *, limit=1):
    # Don't restore files from a fork or a different branch. Never extract arbitrary ZIP paths.
    base = "repos/" + os.environ["GITHUB_REPOSITORY"] + "/actions/artifacts"

    def fetch(path):
        return subprocess.check_output(["gh", "api", base + path], timeout=60)

    artifacts = json.loads(fetch("?name=" + kind + "&per_page=50"))["artifacts"]
    for item in sorted(artifacts, key=lambda x: x["id"], reverse=True):
        run = item.get("workflow_run") or {}
        if (item["name"] == kind and not item["expired"] and run.get("head_branch") == "main"
                and str(run.get("head_repository_id")) == os.environ["GITHUB_REPOSITORY_ID"]):
            yield unpack(kind, fetch(f"/{int(item['id'])}/zip"))
            limit -= 1
            if not limit:
                break


def latest(kind):
    return next(saved_issues(kind), None)


def complete_receipt(receipt, day):
    ids = (receipt or {}).get("receipts") or []
    return bool(ids and all(ids) and len(ids) == len(set(ids)) and receipt.get("day") == day
                and len(receipt.get("cards", ids)) == len(ids))


def enrich_old_picks(record, draft):
    """Only recover the original view from the matching stock section of this draft."""
    from lxml import html
    body = draft.get("reports", {}).get("html")
    if not body:
        return
    doc = html.fromstring(body)
    for pick in record["picks"]:
        code = pick.get("code")
        sections = doc.xpath("//article[@id=$identity]", identity=f"stock-{code}")
        if len(sections) != 1:
            continue
        for label in sections[0].xpath("./dl/dt"):
            key = label.text_content().strip()
            value = label.getnext()
            if value is None or value.tag != "dd":
                continue
            if key.startswith("模型复核 · "):
                pick.setdefault("advice", key.split("·", 1)[1].strip()[:40])
                field = "thesis"
            else:
                field = {"主要风险": "risk", "下个交易日观察": "watch"}.get(key)
            if field:
                pick.setdefault(field, value.text_content().strip()[:160])


def recover_old_views(history, current, sent):
    """Read a bounded number of authenticated archives only during a new issue."""
    from nacl.exceptions import CryptoError
    from lxml.etree import ParserError
    cutoff = date.fromisoformat(current["day"]).toordinal() - 30
    wanted = {day for day, rec in history.items() if day <= current["day"] and rec.get("picks")
              and date.fromisoformat(day).toordinal() >= cutoff
              and rec.get("published") is not False and "baseline" not in rec and not rec.get("restored")}
    if not wanted:
        return

    checked = set()

    def confirm(receipt):
        stamp = (receipt or {}).get("day")
        if stamp not in wanted or not complete_receipt(receipt, stamp) or not receipt.get("cards"):
            return
        # Verify the code and name are both present on the original sent card.
        content = json.dumps(receipt["cards"], ensure_ascii=False)
        if all(p.get("code") and p["code"] in content and p.get("name") and p["name"] in content
               for p in history[stamp]["picks"]):
            history[stamp]["published"] = True
            checked.add(stamp)

    def recover(draft):
        stamp = draft["day"]
        if stamp not in wanted or stamp not in checked:
            return
        rec = history[stamp]
        original = draft.get("history", {}).get(stamp, {}).get("picks", [])

        def identities(rows):
            return [(p.get("code"), p.get("run_id")) for p in rows]

        if identities(original) != identities(rec["picks"]):
            return
        if not draft.get("reports", {}).get("html"):
            return
        enrich_old_picks(rec, draft)
        rec["restored"] = True
        wanted.remove(stamp)

    try:
        confirm(sent)
        recover(current)
        if not wanted or not os.getenv("GITHUB_REPOSITORY_ID"):
            return
        for receipt in saved_issues(RECEIPT, limit=10):
            confirm(receipt)
            if wanted.issubset(checked):
                break
        if checked & wanted:
            for draft in saved_issues(ARCHIVE, limit=12):
                recover(draft)
                if not wanted:
                    break
    except (OSError, subprocess.SubprocessError, zipfile.BadZipFile, CryptoError, ParserError,
            ValueError, TypeError, KeyError, AttributeError):
        # Never fall back to another issue for generation or to make a delivery decision.
        print("Historical view recovery deferred. Existing delivery checks unchanged.")


def paths(day):
    return {ext: Path(f"reports/watchlist-{day}.{ext}") for ext in ("txt", "html", "cards.json")}


def plan(day, mode, *, now=None):
    if not day:
        return "skip"
    box()
    preview = mode == "watchlist-discovery"
    sent = None
    if not preview:
        sent = latest(RECEIPT)
        if sent and sent["day"] > day:
            raise RuntimeError("Refusing to rewind the delivered issue")
        if sent and sent["day"] == day:
            receipts = sent["receipts"]
            if not receipts or not all(receipts) or len(set(receipts)) != len(receipts):
                raise RuntimeError("Invalid receipt archive")
            if "cards" in sent and len(sent["cards"]) != len(receipts):
                raise RuntimeError("Incomplete receipt archive")
            print(f"Already delivered through {day}, no resend.")
            return "skip"
    now = now or datetime.now(TZ)
    issue = latest(ARCHIVE)
    if mode == "watchlist-check":
        if issue and issue["day"] == day:
            return "restore"
        return "expired" if expired(day, now) else "generate"
    if issue:
        if issue["day"] > day:
            raise RuntimeError("Refusing to rewind the production history")
        # A saved draft alone is not evidence of delivery. Legacy rows without
        # a matching receipt are still visible but excluded from performance.
        previous = issue["history"].get(issue["day"])
        if previous is not None and issue["day"] < day and not preview:
            previous["published"] = complete_receipt(sent, issue["day"])
            if previous["published"] and sent.get("cards") and previous.get("picks"):
                body = json.dumps(sent["cards"], ensure_ascii=False)
                if not all(p["code"] in body and p["name"] in body for p in previous["picks"]):
                    previous["published"] = None
            recover_old_views(issue["history"], issue, sent)
            if any(previous.get(key) for key in ("calls", "ranges", "screened", "observations")):
                from src.core.watchlist_advice import bind_delivery
                bind_delivery(previous, sent)
        HISTORY.parent.mkdir(parents=True, exist_ok=True)
        HISTORY.write_text(json.dumps(issue["history"]), encoding="utf-8")
        if issue["day"] == day and not preview:
            for ext, path in paths(day).items():
                path.parent.mkdir(exist_ok=True)
                path.write_text(issue["reports"][ext], encoding="utf-8")
            return "restore"
    if not preview:
        guard_generation(day, now)
    return "generate"


def archive(day, preview):
    files = {ext: path.read_text(encoding="utf-8") for ext, path in paths(day).items()}
    history = json.loads(HISTORY.read_text(encoding="utf-8"))
    if day not in history or not json.loads(files["cards.json"]):
        raise ValueError("Incomplete or mismatched issue")
    seal("watchlist-preview" if preview else ARCHIVE, day=day, reports=files, history=history)
    print(f"Sealed {day} report, text and cards.")


def stage_experiment(day):
    """Only the production generator consumes intraday receipts. Never expose keys to analysis."""
    from src.core.watchlist_paper import DAYS, SIGNALS, previous, sessions

    history = json.loads(HISTORY.read_text(encoding="utf-8")) if HISTORY.exists() else {}
    state = previous(history, day)
    path = HISTORY.with_name("paper-input.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    receipts = {}
    dates = sessions(xcals.get_calendar("XSHG"), state, day)
    if dates:
        try:
            for item in saved_issues(SIGNALS, limit=len(dates)):
                if item["day"] < dates[0]:
                    break
                if item["day"] in dates:
                    receipts.setdefault(item["day"], item)
        except Exception as exc:
            print(f"::warning::Intraday evidence unavailable ({type(exc).__name__}). No unverified adjustment.")
    try:
        from src.core.watchlist_checkpoints import FOLLOW
        follow = latest(FOLLOW)
        if follow and follow["day"] == day:
            receipts["checkpoints"] = follow["checks"]
    except Exception as exc:
        print(f"::warning::Intraday checkpoint archive unavailable ({type(exc).__name__}).")
    path.write_text(json.dumps(receipts), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["prepare", "archive"])
    args = parser.parse_args()
    from src.core.watchlist_calendar import prepare_calendar
    prepare_calendar(datetime.now(TZ).date())
    mode = os.environ["ISSUE_MODE"]
    if args.action == "archive":
        day = date.fromisoformat(os.environ["ISSUE_DAY"]).isoformat()
        if mode != "watchlist-discovery":
            guard_generation(day, datetime.now(TZ))
        archive(day, mode == "watchlist-discovery")
        return
    now = datetime.now(TZ)
    day = choose_day(now, mode, os.getenv("EXPECTED_DAY"))
    if mode in AUTOMATIC:
        print(f"Shanghai target: {day or 'market closed'}, local start: {now:%F %T}, "
              f"clock: {os.getenv('SCHEDULE_CRON') or mode}")
    action = plan(day, mode, now=now)
    if action == "generate" and mode not in ("watchlist-check", "watchlist-discovery"):
        try:
            stage_experiment(day)
        except Exception as exc:
            print(f"::warning::Paper inputs unavailable ({type(exc).__name__}). Evening issue remains independent.")
    if mode == "watchlist-check":
        if action == "expired":
            print(f"::warning::No draft or receipt for {day}. Live regeneration is unsafe.")
        print(f"Read-only check: {day or 'market closed'}, plan: {action}. No generation or send.")
        action = "check"
    else:
        print(f"Shanghai session: {day or 'market closed'}, action: {action}")
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
        print(f"day={day or ''}", file=out)
        print(f"action={action}", file=out)


if __name__ == "__main__":
    main()
