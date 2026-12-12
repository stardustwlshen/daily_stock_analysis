"""Select a completed session and retain only authenticated, encrypted issue files in Actions."""
import argparse
import base64
import io
import json
import os
import subprocess
import zipfile
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from nacl.secret import SecretBox

from src.core.trading_calendar import get_effective_trading_date

TZ = ZoneInfo("Asia/Shanghai")
HISTORY = Path("data/watchlist-digest/history.json")
ARCHIVE = "watchlist-private-v2"
RECEIPT = "watchlist-receipt-v2"


def choose_day(now, mode, expected):
    now = now.astimezone(TZ)
    day = get_effective_trading_date("cn", now)
    if mode == "schedule":
        # Late runs may finish just after midnight. Never treat a daytime run as today's close.
        target = now.date()
        if now.time() < time(2):
            target -= timedelta(days=1)
        elif now.time() < time(21, 4):
            return None
        if day != target:
            return None
    elif mode in ("watchlist-publish", "watchlist-prepare"):
        if expected != day.isoformat():
            raise ValueError("Specify the most recent completed trading date, YYYY-MM-DD")
    elif mode != "watchlist-discovery":
        raise ValueError("Unknown watchlist mode")
    return day.isoformat()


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


def plan(day, mode):
    if not day:
        return "skip"
    box()
    preview = mode == "watchlist-discovery"
    if not preview:
        sent = latest(RECEIPT)
        if sent and sent["day"] >= day and sent["receipts"]:
            print(f"Already delivered through {sent['day']}, no resend.")
            return "skip"
    issue = latest(ARCHIVE)
    if issue:
        if issue["day"] > day:
            raise RuntimeError("Refusing to rewind the production history")
        HISTORY.parent.mkdir(parents=True, exist_ok=True)
        HISTORY.write_text(json.dumps(issue["history"]), encoding="utf-8")
        if issue["day"] == day and not preview:
            for ext, path in paths(day).items():
                path.parent.mkdir(exist_ok=True)
                path.write_text(issue["reports"][ext], encoding="utf-8")
            return "restore"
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
        archive(date.fromisoformat(os.environ["ISSUE_DAY"]).isoformat(), mode == "watchlist-discovery")
        return
    day = choose_day(datetime.now(TZ), mode, os.getenv("EXPECTED_DAY"))
    action = plan(day, mode)
    print(f"Shanghai session: {day or 'out of window or market closed'}, action: {action}")
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
        print(f"day={day or ''}", file=out)
        print(f"action={action}", file=out)


if __name__ == "__main__":
    main()
