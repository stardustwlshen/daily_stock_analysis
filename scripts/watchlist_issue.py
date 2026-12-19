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


def latest(kind):
    # Don't restore files from a fork or a different branch. Never extract arbitrary ZIP paths.
    base = "repos/" + os.environ["GITHUB_REPOSITORY"] + "/actions/artifacts"

    def fetch(path):
        return subprocess.check_output(["gh", "api", base + path], timeout=60)

    artifacts = json.loads(fetch("?name=" + kind + "&per_page=50"))["artifacts"]
    for item in sorted(artifacts, key=lambda x: x["id"], reverse=True):
        run = item.get("workflow_run") or {}
        if (item["name"] == kind and not item["expired"] and run.get("head_branch") == "main"
                and str(run.get("head_repository_id")) == os.environ["GITHUB_REPOSITORY_ID"]):
            return unpack(kind, fetch(f"/{int(item['id'])}/zip"))
    return None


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
            ids = (sent or {}).get("receipts") or []
            verified = bool(ids and all(ids) and len(ids) == len(set(ids))
                            and sent["day"] == issue["day"] and len(sent.get("cards", ids)) == len(ids))
            previous["published"] = verified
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


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["prepare", "archive"])
    args = parser.parse_args()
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
