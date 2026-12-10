"""Publish today's cards with a Feishu application bot."""
import hashlib
import json
import os
import uuid
from pathlib import Path

import requests

API = "https://open.feishu.cn/open-apis"
GROUP_NAME_DIGEST = "1bf527aefcab6d461840a0f986ce808c4ca698df0361c04e7c737253b7042ad5"


def api(method, path, **kwargs):
    response = requests.request(method, API + path, timeout=25, **kwargs)
    response.raise_for_status()
    payload = response.json()
    if payload.get("code") != 0:
        raise RuntimeError(f"Feishu API error {payload.get('code')}")
    return payload


def main():
    files = list(Path("reports").glob("watchlist-*.cards.json"))
    if len(files) != 1:
        raise ValueError("Expected one generated issue")
    cards = json.loads(files[0].read_text(encoding="utf-8"))
    if not cards:
        raise ValueError("Empty issue")
    auth = api("POST", "/auth/v3/tenant_access_token/internal", json={
        "app_id": os.environ["FEISHU_APP_ID"], "app_secret": os.environ["FEISHU_APP_SECRET"]})
    headers = {"Authorization": "Bearer " + auth["tenant_access_token"]}
    params = {"page_size": 100}
    matches = []
    while True:
        data = api("GET", "/im/v1/chats", headers=headers, params=params)["data"]
        matches.extend(chat["chat_id"] for chat in data.get("items", [])
                       if hashlib.sha256(chat["name"].encode()).hexdigest() == GROUP_NAME_DIGEST)
        if not data.get("has_more"):
            break
        params["page_token"] = data["page_token"]
    configured = os.getenv("FEISHU_CHAT_ID", "").strip()
    if configured in matches:
        matches = [configured]
    if len(matches) != 1:
        raise ValueError("The report group could not be uniquely identified")
    for index, card in enumerate(cards):
        result = api("POST", "/im/v1/messages", params={"receive_id_type": "chat_id"},
                     headers=headers, json={"receive_id": matches[0], "msg_type": "interactive",
                     "content": json.dumps(card, ensure_ascii=False),
                     "uuid": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{matches[0]}/{files[0].stem}/{index}"))})
        if not result.get("data", {}).get("message_id"):
            raise RuntimeError("Missing Feishu message receipt")
    print(f"Feishu accepted {len(cards)} report card(s)")


if __name__ == "__main__":
    main()
