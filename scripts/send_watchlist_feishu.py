"""Deliver a generated watchlist issue via an authenticated lark-cli bot."""

import argparse
import hashlib
import json
import subprocess
from datetime import date
from pathlib import Path


def text_parts(body, limit=12000):
    """Split between lines, leaving headroom below Feishu's text message limit."""
    part = ""
    for line in body.splitlines(keepends=True):
        if len(line.encode()) > limit:
            raise ValueError("单行正文超长，请检查日报内容")
        if part and len((part + line).encode()) > limit:
            yield part
            part = ""
        part += line
    if part:
        yield part


def deliver(day, directory, *, user_id=None, group_id=None, preview_card=False):
    if bool(user_id) == bool(group_id):
        raise ValueError("请选择私聊正文或正式群文件的一种投递方式")
    if preview_card and not user_id:
        raise ValueError("样卡仅支持私聊预览")
    stem = f"watchlist-{day.isoformat()}"
    base = ["lark-cli", "im"]
    send = [*base, "+messages-send", "--as", "bot"]

    def key(data):
        token = f"{stem}/{user_id or group_id}/".encode() + data
        return hashlib.sha256(token).hexdigest()[:40]

    report = directory / f"{stem}.html"
    card_path = report.with_suffix(".cards.json")
    if user_id and not preview_card and not card_path.exists():
        body = (directory / f"{stem}.txt").read_text(encoding="utf-8").strip()
        if not body:
            raise ValueError("私聊正文为空")
        for index, part in enumerate(text_parts(body)):
            subprocess.run([*send, "--user-id", user_id, "--text", "-", "--idempotency-key",
                            key(f"{index}/{part}".encode())], input=part, text=True, check=True)
        return

    if group_id:
        result = subprocess.run([*base, "chats", "get", "--as", "bot", "--chat-id", group_id],
                                capture_output=True, text=True, check=True)
        if json.loads(result.stdout).get("data", {}).get("chat_mode") != "group":
            raise ValueError("只有已核实的飞书群可以接收正式日报文件")
        file_key = key(report.read_bytes())
    if card_path.exists():
        cards = json.loads(card_path.read_text(encoding="utf-8"))
        if not isinstance(cards, list) or not cards:
            raise ValueError("日报卡片为空")
        for index, card in enumerate(cards):
            payload = json.dumps(card, ensure_ascii=False)
            destination = ["--user-id", user_id] if user_id else ["--chat-id", group_id]
            subprocess.run([*send, *destination, "--msg-type", "interactive", "--content", "-",
                            "--idempotency-key", key(f"card/{index}/{payload}".encode())],
                           input=payload, text=True, check=True)
    elif preview_card:
        raise FileNotFoundError(card_path)
    if user_id:
        return
    subprocess.run([*send, "--chat-id", group_id, "--file", report.name,
                    "--idempotency-key", file_key], cwd=directory, check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", required=True, type=date.fromisoformat)
    parser.add_argument("--directory", type=Path, default=Path("reports"))
    parser.add_argument("--preview-card", action="store_true", help="私聊查看正式群卡片样式")
    dest = parser.add_mutually_exclusive_group(required=True)
    dest.add_argument("--user-id", help="收取正文的个人 open_id")
    dest.add_argument("--group-id", help="收取正式 HTML 文件的群 chat_id")
    args = parser.parse_args()
    deliver(args.date, args.directory, user_id=args.user_id, group_id=args.group_id, preview_card=args.preview_card)
