#!/usr/bin/env python3
"""
Export all messages of a Telegram group/channel you are a member of
to CSV + JSON. Uses the same login session as wordseek_solver.py.

Usage:
  python export_chat.py @groupusername
  python export_chat.py -1001234567890            # chat id
  python export_chat.py "https://t.me/groupname" --limit 5000
  python export_chat.py @group --since 2026-11-01 --media   # also download media

Needs TG_API_ID and TG_API_HASH env vars (same as the solver).
"""

import argparse
import asyncio
import csv
import json
import os
import re
from datetime import datetime, timezone

from telethon import TelegramClient, errors
from telethon.tl.types import User, Channel, Chat

HERE = os.path.dirname(os.path.abspath(__file__))
API_ID = int(os.getenv("TG_API_ID") or 0)
API_HASH = os.getenv("TG_API_HASH") or ""
SESSION = os.path.join(HERE, "wordseek_session")


def sender_info(s):
    if isinstance(s, User):
        name = " ".join(x for x in (s.first_name, s.last_name) if x)
        return s.id, name, s.username or "", bool(s.bot)
    if isinstance(s, (Channel, Chat)):
        return s.id, s.title, getattr(s, "username", "") or "", False
    return None, "", "", False


def media_kind(m):
    if m.photo:
        return "photo"
    if m.sticker:
        return "sticker"
    if m.gif:
        return "gif"
    if m.voice:
        return "voice"
    if m.video:
        return "video"
    if m.audio:
        return "audio"
    if m.document:
        return "document"
    if m.poll:
        return "poll"
    return ""


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("chat", help="@username, t.me link, or numeric chat id")
    ap.add_argument("--limit", type=int, default=None, help="max messages (default: all)")
    ap.add_argument("--since", help="only messages on/after this date, YYYY-MM-DD")
    ap.add_argument("--media", action="store_true", help="also download photos/files")
    ap.add_argument("--out", default=os.path.join(HERE, "exports"))
    a = ap.parse_args()

    if not API_ID or not API_HASH:
        raise SystemExit("Set TG_API_ID and TG_API_HASH first.")

    target = a.chat.strip()
    if re.fullmatch(r"-?\d+", target):
        target = int(target)
    elif "t.me/" in target:
        target = target.rstrip("/").split("t.me/")[-1]

    since = datetime.strptime(a.since, "%Y-%m-%d").replace(tzinfo=timezone.utc) if a.since else None

    client = TelegramClient(SESSION, API_ID, API_HASH)
    await client.start()
    entity = await client.get_entity(target)
    title = getattr(entity, "title", None) or getattr(entity, "first_name", "chat")
    safe = re.sub(r"[^\w\- ]", "", title).strip().replace(" ", "_")[:50] or "chat"
    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    os.makedirs(a.out, exist_ok=True)
    base = os.path.join(a.out, f"{safe}_{stamp}")
    media_dir = base + "_media"
    if a.media:
        os.makedirs(media_dir, exist_ok=True)

    print(f"Exporting: {title} -> {base}.csv / .json")
    fields = ["id", "date", "sender_id", "sender_name", "sender_username", "is_bot",
              "text", "reply_to", "forwarded", "media", "media_file", "views"]
    rows, count = [], 0

    with open(base + ".csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        while True:
            try:
                async for m in client.iter_messages(entity, limit=a.limit, offset_id=rows[-1]["id"] if rows else 0):
                    if since and m.date < since:
                        break
                    sid, sname, suser, sbot = sender_info(await m.get_sender())
                    kind = media_kind(m)
                    mfile = ""
                    if a.media and kind and kind != "poll":
                        try:
                            mfile = await m.download_media(file=media_dir) or ""
                        except Exception as e:
                            mfile = f"error: {e}"
                    row = {
                        "id": m.id,
                        "date": m.date.isoformat(),
                        "sender_id": sid,
                        "sender_name": sname,
                        "sender_username": suser,
                        "is_bot": sbot,
                        "text": m.message or "",
                        "reply_to": m.reply_to_msg_id or "",
                        "forwarded": bool(m.fwd_from),
                        "media": kind,
                        "media_file": os.path.relpath(mfile, a.out) if mfile and not mfile.startswith("error") else mfile,
                        "views": m.views or "",
                    }
                    w.writerow(row)
                    rows.append(row)
                    count += 1
                    if count % 500 == 0:
                        print(f"  {count} messages...")
                        f.flush()
                break
            except errors.FloodWaitError as e:
                print(f"  Telegram says wait {e.seconds}s, waiting...")
                await asyncio.sleep(e.seconds + 1)

    rows.reverse()  # oldest first in JSON
    with open(base + ".json", "w", encoding="utf-8") as f:
        json.dump({"chat": title, "chat_id": entity.id, "exported": stamp, "messages": rows},
                  f, ensure_ascii=False, indent=1)

    print(f"Done: {count} messages")
    print(f"  {base}.csv")
    print(f"  {base}.json")
    await client.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
