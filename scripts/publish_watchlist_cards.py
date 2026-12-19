"""Deliver an archived issue to the configured group and record Feishu receipts."""
import argparse
import base64
import hashlib
import json
import os
import time
import uuid
from pathlib import Path
from datetime import datetime, date

import requests

from scripts.watchlist_issue import HISTORY, RECEIPT, TZ, box, latest, paths, seal

API = "https://open.feishu.cn/open-apis"
GROUP_NAME_DIGEST = "1bf527aefcab6d461840a0f986ce808c4ca698df0361c04e7c737253b7042ad5"


def api(method, path, **kwargs):
    for attempt in range(3):
        try:
            response = requests.request(method, API + path, timeout=25, **kwargs)
            if response.status_code != 429 and response.status_code < 500:
                payload = response.json()
                code = payload.get("code")
                if code == 0 and response.ok:
                    return payload
                if code not in (99991400, 99991401):
                    raise RuntimeError(f"Feishu {path} failed (HTTP {response.status_code}, code {code})")
        except (requests.Timeout, requests.ConnectionError):
            pass
        if attempt < 2:
            time.sleep(2 ** (attempt + 1))
    raise RuntimeError(f"Feishu {path} unavailable after three attempts")


def authenticate():
    values = [os.getenv("FEISHU_" + k, "").strip() for k in ("APP_ID", "APP_SECRET", "CHAT_ID")]
    if not all(values):
        raise RuntimeError("Incomplete stock-daily Feishu credentials or chat ID")
    app_id, secret, chat = values
    auth = api("POST", "/auth/v3/tenant_access_token/internal",
               json={"app_id": app_id, "app_secret": secret})
    headers = {"Authorization": "Bearer " + auth["tenant_access_token"]}
    params = {"page_size": 100}
    while True:
        data = api("GET", "/im/v1/chats", headers=headers, params=params)["data"]
        for item in data.get("items", []):
            if (item["chat_id"] == chat
                    and hashlib.sha256(item["name"].encode()).hexdigest() == GROUP_NAME_DIGEST):
                return headers, chat
        if not data.get("has_more"):
            raise ValueError("Configured report group ID and name do not match")
        params["page_token"] = data["page_token"]


def find_receipts(headers, chat, day, *, start_hour=15):
    # Cover a crash after Feishu accepted a card but before its receipt was archived.
    start = datetime.fromisoformat(day).replace(hour=start_hour, tzinfo=TZ)
    params = {"container_id_type": "chat", "container_id": chat,
              "start_time": int(start.timestamp()), "page_size": 50, "sort_type": "ByCreateTimeDesc"}
    receipts = {}
    while True:
        data = api("GET", "/im/v1/messages", headers=headers, params=params)["data"]
        for item in data.get("items", []):
            if (not item.get("deleted") and item.get("msg_type") == "interactive"
                    and item.get("sender", {}).get("id") == os.environ["FEISHU_APP_ID"]):
                body = item["body"]["content"]
                receipts[item["message_id"]] = body
        if not data.get("has_more"):
            return receipts
        params["page_token"] = data["page_token"]


def deliver(day, cards, headers, chat, now, *, recovered=None):
    existing = find_receipts(headers, chat, day)
    receipts = []
    for index, card in enumerate(cards):
        marker = f"收盘观察 · {day}" + (f" · {index + 1}/{len(cards)}" if len(cards) > 1 else "")
        old = next((mid for mid, body in existing.items() if marker in body), None)
        if old:
            receipts.append(old)
            if recovered is not None:
                recovered.append(old)
            continue
        title = card["header"]["title"]
        title["content"] = "A 股" + marker
        subtitle = card["header"]["subtitle"]
        if day != now.date().isoformat():
            subtitle["content"] = f"{now:%Y-%m-%d %H:%M} 补发（北京时间） · 含收盘后更新"
        else:
            subtitle["content"] = f"{now:%H:%M} 发布（北京时间）"
        result = api("POST", "/im/v1/messages", params={"receive_id_type": "chat_id"},
                     headers=headers, json={"receive_id": chat, "msg_type": "interactive",
                     "content": json.dumps(card, ensure_ascii=False),
                     "uuid": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{chat}/watchlist-{day}.cards/{index}"))})
        mid = result.get("data", {}).get("message_id")
        if not mid:
            raise RuntimeError("Missing Feishu message receipt")
        receipts.append(mid)
    return receipts


def reviewed_cards(day, original, package):
    """Only a private, authenticated correction for this exact issue may replace its cards."""
    if not package:
        return json.loads(original)
    review = json.loads(box().decrypt(base64.b64decode(package, validate=True)))
    if (review.get("day") != day or review.get("source") != hashlib.sha256(original).hexdigest()
            or len(review["cards"]) != len(json.loads(original))):
        raise ValueError("Corrections do not match the staged cards")
    return review["cards"]


def check_history():
    """Cross-check the last encrypted receipt with the approved bot's actual group history."""
    headers, chat = authenticate()
    sent = latest(RECEIPT)
    if not sent:
        print("Group verified. No encrypted receipt available for comparison.")
        return
    day = sent["day"]
    messages = find_receipts(headers, chat, day)
    ids = sent["receipts"]
    if (not ids or len(set(ids)) != len(ids) or len(ids) != len(sent.get("cards", ids))
            or not all(f"收盘观察 · {day}" in messages.get(mid, "") for mid in ids)):
        raise RuntimeError(f"Cannot confirm archived Feishu receipt(s) for {day}. No resend.")
    print(f"Confirmed {len(ids)} archived Feishu receipt(s) in group history for {day}. No send.")


def refresh_notices(cards, day, now):
    """Check headlines only. No new analysis, extra messages or changes to reviewed corrections."""
    from src.core.watchlist_card import fit_card, literal, md
    from src.core.watchlist_data import announcements, optional
    if not HISTORY.exists():
        return
    record = json.loads(HISTORY.read_text(encoding="utf-8")).get(day, {}).get("refresh")
    if not record or not record.get("codes"):
        return
    since = datetime.fromisoformat(record["asof"])
    releases = optional(announcements, record["codes"], since, now)
    if releases is None:
        summary = f"晚间公告核查暂不可用，资料截至{since:%m-%d %H:%M}。"
    else:
        news = [a for values in releases.values() for a in values if a["id"] not in record["seen"]]
        if not news:
            return
        else:
            titles = [f"[{literal(a['title'][:60])}]({a['url']})" for a in news[:3]]
            summary = f"**晚间新增披露 {len(news)} 条 · 以下未纳入原判断**\n" + "\n".join(titles)
    cards[0]["body"]["elements"].insert(1, md(summary, "normal" if releases else "notation"))
    fit_card(cards[0])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check-only", action="store_true")
    args = parser.parse_args()
    mode = os.getenv("ISSUE_MODE")
    if mode == "watchlist-check":
        if not args.check_only:
            raise ValueError("A read-only check cannot publish")
        check_history()
        return
    if not args.check_only and mode not in ("watchlist-auto", "watchlist-publish"):
        raise ValueError("Publication not enabled for this mode")
    day = date.fromisoformat(os.environ["ISSUE_DAY"]).isoformat()
    package = None
    if mode == "watchlist-publish":
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
        package = event["inputs"].get("reviewed_cards")
    cards = reviewed_cards(day, paths(day)["cards.json"].read_bytes(), package)
    if not cards or any(not c["header"]["subtitle"]["content"].startswith(day) for c in cards):
        raise ValueError("Missing or wrong-day report")
    headers, chat = authenticate()
    if args.check_only:
        find_receipts(headers, chat, day)
        print(f"Verified Feishu authentication, group, history and {len(cards)} card(s). No send.")
        return
    if not package:
        refresh_notices(cards, day, datetime.now(TZ))
    recovered = []
    receipts = deliver(day, cards, headers, chat, datetime.now(TZ), recovered=recovered)
    seal(RECEIPT, day=day, receipts=receipts, cards=cards,
         confirmed_at=datetime.now(TZ).isoformat(), edited=bool(package), recovered=bool(recovered))
    print(f"Verified {len(receipts)} Feishu receipt(s) for {day}")


if __name__ == "__main__":
    main()
