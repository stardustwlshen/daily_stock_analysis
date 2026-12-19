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
from src.core.watchlist_intraday import scan
from src.core.watchlist_paper import END, SIGNALS, START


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


def run():
    if (os.getenv("GITHUB_EVENT_NAME") != "schedule" or os.getenv("GITHUB_REF") != "refs/heads/main"
            or os.getenv("GITHUB_REPOSITORY") != "stardustwlshen/daily_stock_analysis"):
        return "not-scheduled-main"
    clock = now()
    day = clock.date().isoformat()
    if not wall_time(9, 30) <= clock.time() < END:
        return "outside-window"
    calendar = prepare_calendar(clock.date())
    if not calendar.is_session(day):
        return "market-closed"
    box()
    wait_until(day, wall_time(10, 30, 40))
    if now().date().isoformat() != day or now().time() >= END:
        return "outside-window"
    if (latest(SIGNALS) or {}).get("day", "") >= day:
        return "already-recorded"
    issue, receipt = latest(ARCHIVE), latest(RECEIPT)
    if not issue or issue["day"] >= day:
        return "no-safe-history"
    history = issue["history"]
    record = history[issue["day"]]
    record["published"] = complete_receipt(receipt, issue["day"])
    bind_delivery(record, receipt)
    report = scan(day, calendar, history)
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
