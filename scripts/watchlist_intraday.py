"""One scheduled, receipt-bound card. Never dispatch the evening analysis or a broker."""
import json
import os
import time
import uuid
from datetime import datetime, time as wall_time
from pathlib import Path

import requests

from scripts.publish_watchlist_cards import API, authenticate, find_receipts
from scripts.watchlist_issue import ARCHIVE, RECEIPT, TZ, box, complete_receipt, latest, seal
from src.core.watchlist_advice import bind_delivery
from src.core.watchlist_calendar import prepare_calendar
from src.core.watchlist_checkpoints import FOLLOW, HOURS, observe
from src.core.watchlist_intraday import scan
from src.core.watchlist_paper import END, SIGNALS, START, valid_signal


def now():
    return datetime.now(TZ)


def ready(day, clock):
    local = clock.astimezone(TZ)
    return local.date().isoformat() == day and START <= local.time() < END


def wait_until(day, target):
    stamp = datetime.combine(datetime.fromisoformat(day).date(), target, TZ)
    delay = (stamp - now()).total_seconds()
    if delay > 0:
        time.sleep(delay)


def send(report):
    day = report["day"]
    if not ready(day, now()):
        return False
    headers, chat = authenticate()
    title = report["card"]["header"]["title"]["content"]
    if title != "A 股盘中观察 · " + day:
        raise ValueError("Wrong intraday marker")

    def existing():
        return any(title in body for body in find_receipts(headers, chat, day, start_hour=10).values())

    if existing():
        print("intraday-already-delivered")
        return False
    if not ready(day, now()):
        return False
    # Single POST. Never blindly retry a timeout, or attribute a recovered message to a new scan.
    try:
        response = requests.post(API + "/im/v1/messages", headers=headers, params={"receive_id_type": "chat_id"},
                                 json={"receive_id": chat, "msg_type": "interactive",
                                       "content": json.dumps(report["card"], ensure_ascii=False),
                                       "uuid": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{chat}/intraday-v1/{day}"))},
                                 timeout=20)
        response.raise_for_status()
        result = response.json()
        receipt = result.get("data", {}).get("message_id") if result.get("code") == 0 else None
        if not receipt:
            raise ValueError("Missing intraday receipt")
    except (requests.RequestException, ValueError):
        if existing():
            print("::warning::Message found, exact contents unverified. No repeat or adjustment.")
            return False
        raise RuntimeError("Intraday receipt unavailable") from None
    seal(SIGNALS, **report, receipt=receipt, confirmed_at=now().isoformat())
    return True


def checkpoint(day, hour):
    """Read-only observations have a separate archive and cannot authorize paper trades."""
    wait_until(day, wall_time(hour, 30, 40))
    stamp = now()
    if stamp.date().isoformat() != day or not wall_time(hour, 30) <= stamp.time() < wall_time(hour, 45):
        return "outside-window"
    old = latest(FOLLOW) or {}
    if (old.get("day", ""), old.get("hour", 0)) >= (day, hour):
        return "already-checked"
    baseline = latest(SIGNALS)
    if not valid_signal(baseline, day) or not baseline.get("reference"):
        return "no-confirmed-reference"
    start = time.monotonic()
    snapshot = observe(day, hour, baseline["reference"], old)
    check = snapshot["checks"][-1]
    print(f"checkpoint {hour}:30 seconds={time.monotonic() - start:.2f} "
          f"quotes={check['valid']}/{check['total']} index={check['index'] is not None} "
          f"notices={check['news']} events={len(check['events'])}")
    seal(FOLLOW, **snapshot)
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as out:
        print("observed=true", file=out)
    return "checkpoint-saved"


def run():
    if (os.getenv("GITHUB_EVENT_NAME") != "schedule" or os.getenv("GITHUB_REF") != "refs/heads/main"
            or os.getenv("GITHUB_REPOSITORY") != "stardustwlshen/daily_stock_analysis"):
        return "not-scheduled-main"
    clock = now()
    day = clock.date().isoformat()
    follow = clock.hour in HOURS and 5 <= clock.minute < 45
    if not follow and not wall_time(9, 30) <= clock.time() < END:
        return "outside-window"
    calendar = prepare_calendar(clock.date())
    if not calendar.is_session(day):
        return "market-closed"
    box()
    if follow:
        return checkpoint(day, clock.hour)
    wait_until(day, wall_time(10, 30, 40))
    if now().date().isoformat() != day or now().time() >= END:
        return "outside-window"
    if (latest(SIGNALS) or {}).get("day", "") >= day:
        return "already-recorded"
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=2) as pool:
        issue, receipt = pool.map(latest, (ARCHIVE, RECEIPT))
    if not issue or issue["day"] >= day:
        return "no-safe-history"
    history = issue["history"]
    record = history[issue["day"]]
    record["published"] = complete_receipt(receipt, issue["day"])
    bind_delivery(record, receipt)
    start = time.monotonic()
    report = scan(day, calendar, history)
    print(f"first-hour seconds={time.monotonic() - start:.2f} complete={bool(report and report['complete'])}")
    if report and not report["complete"] and now().time() < wall_time(10, 33):
        wait_until(day, wall_time(10, 33))
        retry = scan(day, calendar, history)
        if retry and (retry["complete"] or len(retry["opens"]) > len(report["opens"])):
            report = retry
    if not report:
        return "no-active-names"
    wait_until(day, START)
    if not send(report):
        return "skipped"
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as out:
        print("saved=true", file=out)
    return "receipt-sealed"


if __name__ == "__main__":
    print("intraday-" + run())
