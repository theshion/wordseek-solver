#!/usr/bin/env python3
"""
WordSeek Auto-Solver — Telegram userbot (runs on YOUR account)

Reads the WordSeek bot's board in real time (the colored letter buttons),
filters every possible word, and sends the best next guess. When anyone
else guesses, it recalculates from the new board and guesses again.

Setup:
  1. pip install -U telethon
  2. Get api_id and api_hash from https://my.telegram.org (API development tools)
  3. Fill in CONFIG below (or set TG_API_ID / TG_API_HASH env vars)
  4. python wordseek_solver.py         (first run asks for phone + OTP)

Controls (type these yourself in any chat):
  .ws on        start auto-play in this chat
  .ws off       stop auto-play in this chat
  .ws new 5     start a /new5 game and play it (4, 5 or 6)
  .ws status    show what the solver currently thinks
  .ws debug     dump the raw data of the latest WordSeek board (for fixing color detection)
"""

import asyncio
import os
import random
import re
import time
import urllib.request
from collections import Counter

from telethon import TelegramClient, events, errors

# ============================ CONFIG ============================
API_ID = int(os.getenv("TG_API_ID") or 0)          # e.g. 1234567
API_HASH = os.getenv("TG_API_HASH") or ""          # e.g. "abcdef0123..."
SESSION_NAME = "wordseek_session"

BOT_NAME_MATCH = "wordseek"     # WordSeek's username or name contains this (case-insensitive)
DELAY_RANGE = (0.8, 2.0)        # seconds to wait before each guess (0 = instant, riskier)
AUTO_RESTART = False            # after a game ends, start a new one automatically?
RESTART_LENGTH = 5
START_ENABLED_CHATS = []        # chat ids / @usernames to auto-play from the start; else use ".ws on"
# ===============================================================

HERE = os.path.dirname(os.path.abspath(__file__))
DICT_URL = "https://raw.githubusercontent.com/dwyl/english-words/master/words_alpha.txt"
FREQ_URL = "https://raw.githubusercontent.com/hermitdave/FrequencyWords/master/content/2018/en/en_50k.txt"


# ------------------------- word lists -------------------------
def _download(url, path):
    if not os.path.exists(path):
        print(f"[words] downloading {os.path.basename(path)} ...")
        urllib.request.urlretrieve(url, path)
    with open(path, encoding="utf-8", errors="ignore") as f:
        return f.read().splitlines()


def load_words():
    valid = {w.strip().lower() for w in _download(DICT_URL, os.path.join(HERE, "words_alpha.txt"))}
    valid = {w for w in valid if w.isalpha() and 4 <= len(w) <= 6}
    rank = {}
    for i, line in enumerate(_download(FREQ_URL, os.path.join(HERE, "en_50k.txt"))):
        parts = line.split()
        if parts:
            w = parts[0].lower()
            if w in valid and w not in rank:
                rank[w] = i
    by_len = {n: sorted(w for w in valid if len(w) == n) for n in (4, 5, 6)}
    common = {n: sorted((w for w in by_len[n] if w in rank), key=rank.get) for n in (4, 5, 6)}
    print("[words] loaded: " + ", ".join(f"{n}L={len(by_len[n])} (common {len(common[n])})" for n in (4, 5, 6)))
    return by_len, common, rank


# ------------------------- solver logic -------------------------
def score(guess, answer):
    """Standard Wordle feedback: G = right spot, Y = wrong spot, B = not in word."""
    res = ["B"] * len(guess)
    left = Counter()
    for i, (g, a) in enumerate(zip(guess, answer)):
        if g == a:
            res[i] = "G"
        else:
            left[a] += 1
    for i, g in enumerate(guess):
        if res[i] != "G" and left[g] > 0:
            res[i] = "Y"
            left[g] -= 1
    return "".join(res)


def loose_ok(word, guess, pat):
    """Fallback filter that ignores tricky duplicate-letter rules."""
    for i, (g, p) in enumerate(zip(guess, pat)):
        if p == "G" and word[i] != g:
            return False
        if p == "Y" and (g not in word or word[i] == g):
            return False
        if p == "B" and g not in [guess[j] for j in range(len(guess)) if pat[j] != "B"] and g in word:
            return False
    return True


def candidates(pool, history, banned):
    out = [w for w in pool if w not in banned and all(score(g, w) == p for g, p in history)]
    if not out:
        out = [w for w in pool if w not in banned and all(loose_ok(w, g, p) for g, p in history)]
    return out


def best_guess(cands, rank, tried):
    cands = [w for w in cands if w not in tried]
    if not cands:
        return None
    if len(cands) <= 3:  # few left: just go for the most common word
        return min(cands, key=lambda w: rank.get(w, 10**9))
    n = len(cands[0])
    letter_freq = Counter(c for w in cands for c in set(w))
    pos_freq = [Counter(w[i] for w in cands) for i in range(n)]

    def value(w):
        s = sum(letter_freq[c] for c in set(w)) + 0.5 * sum(pos_freq[i][c] for i, c in enumerate(w))
        return s - 0.001 * rank.get(w, 60000)  # tiny nudge toward common words

    return max(cands, key=value)


# ------------------------- reading the board -------------------------
def _walk(obj, path=""):
    if hasattr(obj, "to_dict"):
        obj = obj.to_dict()
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from _walk(v, f"{path}.{k}")
    elif isinstance(obj, (list, tuple)):
        for i, v in enumerate(obj):
            yield from _walk(v, f"{path}[{i}]")
    else:
        yield path, obj


def status_from_style(btn):
    """Look for a color/style field on the button (newer Telegram layers)."""
    for k, v in _walk(btn):
        kl = k.lower()
        if not any(t in kl for t in ("style", "color", "bg", "kind")):
            continue
        token = kl if v is True else (str(v).lower() if isinstance(v, str) else "")
        if any(t in token for t in ("success", "green", "positive")):
            return "G"
        if any(t in token for t in ("danger", "red", "destructive", "negative")):
            return "B"
    return None


def status_from_data(btn):
    data = getattr(btn, "data", None)
    if not data:
        return None
    d = data.decode("utf-8", "ignore").lower() if isinstance(data, bytes) else str(data).lower()
    if re.search(r"present|yellow|misplace|wrong.?spot|partial", d):
        return "Y"
    if re.search(r"correct|green|exact|right", d):
        return "G"
    if re.search(r"absent|red|grey|gray|miss|not", d):
        return "B"
    return None


def status_from_popup(text):
    t = (text or "").lower()
    if re.search(r"isn.?t in|not in|absent", t):
        return "B"
    if re.search(r"wrong|different|another|somewhere|elsewhere", t):
        return "Y"
    if re.search(r"right|correct", t):
        return "G"
    return None


def board_rows(msg):
    rm = getattr(msg, "reply_markup", None)
    rows = []
    for row in getattr(rm, "rows", []) or []:
        letters = [(b.text or "").strip().lower() for b in row.buttons]
        if letters and all(len(l) == 1 and l.isalpha() for l in letters):
            rows.append((row.buttons, "".join(letters)))
    return rows


# ------------------------- game state -------------------------
class Game:
    def __init__(self, length=None):
        self.length = length
        self.known = {}       # guess word -> pattern (from the board)
        self.banned = set()   # words WordSeek rejected
        self.sent = set()
        self.version = 0
        self.over = False
        self.last_board = None
        self.last_guess_msg = None


class Solver:
    def __init__(self, client, by_len, common, rank):
        self.client, self.by_len, self.common, self.rank = client, by_len, common, rank
        self.enabled = set()
        self.games = {}
        self.locks = {}

    def game(self, chat_id):
        return self.games.setdefault(chat_id, Game())

    async def read_patterns(self, msg, g):
        rows = board_rows(msg)
        styled = {}
        any_signal = False
        for r, (btns, word) in enumerate(rows):
            sts = []
            for b in btns:
                s = status_from_style(b) or status_from_data(b)
                any_signal |= s is not None
                sts.append(s)
            styled[r] = sts
        for r, (btns, word) in enumerate(rows):
            if word in g.known:
                continue
            sts = styled[r]
            if any_signal:
                pat = "".join(s or "Y" for s in sts)   # no color = right letter, wrong spot
            else:  # no metadata at all: tap each letter and read the popup
                pat = ""
                for c in range(len(btns)):
                    try:
                        ans = await msg.click(r, c)
                        pat += status_from_popup(getattr(ans, "message", "")) or "Y"
                    except Exception as e:
                        print(f"[warn] click failed: {e}")
                        pat += "Y"
            g.known[word] = pat
        return rows

    async def on_bot_message(self, msg):
        chat_id = msg.chat_id
        text = msg.raw_text or ""
        g = self.game(chat_id)
        low = text.lower()

        if re.search(r"congrat|correct word|game (is )?over|game ended|has ended|no active game", low):
            g.over = True
            print(f"[{chat_id}] game over: {text[:80]!r}")
            if AUTO_RESTART and chat_id in self.enabled:
                await asyncio.sleep(random.uniform(*DELAY_RANGE))
                self.games[chat_id] = Game(RESTART_LENGTH)
                await self.client.send_message(chat_id, f"/new{RESTART_LENGTH}")
            return

        rows = board_rows(msg)
        m = re.search(r"([456])\s*-?\s*letter", low)

        if not rows:
            # game start announcement?
            if m and re.search(r"start|new game|guess", low):
                self.games[chat_id] = Game(int(m.group(1)))
                print(f"[{chat_id}] new {m.group(1)}-letter game")
                await self.play(chat_id)
                return
            # reply to our guess that isn't a board = rejected word
            if g.last_guess_msg and msg.reply_to_msg_id == g.last_guess_msg[0]:
                bad = g.last_guess_msg[1]
                print(f"[{chat_id}] '{bad}' rejected: {text[:60]!r}")
                g.banned.add(bad)
                await self.play(chat_id)
            return

        length = len(rows[0][1])
        if g.over or (g.length and g.length != length) or len(rows) < len(g.known):
            g = self.games[chat_id] = Game(length)   # a fresh game started
        g.length = length
        g.last_board = msg
        await self.read_patterns(msg, g)
        if any(p == "G" * length for p in g.known.values()):
            g.over = True
            return
        await self.play(chat_id)

    async def play(self, chat_id):
        if chat_id not in self.enabled:
            return
        g = self.game(chat_id)
        if g.over or not g.length:
            return
        g.version += 1
        my_version = g.version
        await asyncio.sleep(random.uniform(*DELAY_RANGE))
        if g.version != my_version or g.over:
            return  # a newer board arrived while waiting; that handler will guess
        lock = self.locks.setdefault(chat_id, asyncio.Lock())
        async with lock:
            hist = list(g.known.items())
            tried = set(g.known) | g.sent
            pool = self.common[g.length]
            cands = candidates(pool, hist, g.banned)
            if not [w for w in cands if w not in tried]:
                cands = candidates(self.by_len[g.length], hist, g.banned)
            guess = best_guess(cands, self.rank, tried)
            if not guess:
                print(f"[{chat_id}] no candidates left :(")
                return
            g.sent.add(guess)
            print(f"[{chat_id}] {len(cands)} possible -> guessing {guess.upper()}")
            try:
                sent = await self.client.send_message(chat_id, guess)
                g.last_guess_msg = (sent.id, guess)
            except errors.FloodWaitError as e:
                print(f"[flood] waiting {e.seconds}s")
                await asyncio.sleep(e.seconds)


# ------------------------- main -------------------------
async def main():
    if not API_ID or not API_HASH:
        raise SystemExit("Set API_ID and API_HASH in CONFIG (from my.telegram.org).")
    by_len, common, rank = load_words()
    client = TelegramClient(os.path.join(HERE, SESSION_NAME), API_ID, API_HASH)
    await client.start()
    solver = Solver(client, by_len, common, rank)
    for c in START_ENABLED_CHATS:
        solver.enabled.add((await client.get_entity(c)).id if isinstance(c, str) else c)

    @client.on(events.NewMessage(incoming=True))
    @client.on(events.MessageEdited(incoming=True))
    async def incoming(event):
        sender = await event.get_sender()
        name = f"{getattr(sender, 'username', '') or ''} {getattr(sender, 'first_name', '') or ''}".lower()
        if BOT_NAME_MATCH in name:
            try:
                await solver.on_bot_message(event.message)
            except Exception as e:
                print(f"[error] {e!r}")

    @client.on(events.NewMessage(outgoing=True, pattern=r"^\.ws\b"))
    async def control(event):
        args = event.raw_text.split()[1:]
        cid = event.chat_id
        cmd = args[0] if args else "status"
        if cmd == "on":
            solver.enabled.add(cid)
            await event.edit("WordSeek solver: ON")
            await solver.play(cid)
        elif cmd == "off":
            solver.enabled.discard(cid)
            await event.edit("WordSeek solver: OFF")
        elif cmd == "new":
            n = int(args[1]) if len(args) > 1 and args[1] in ("4", "5", "6") else 5
            solver.enabled.add(cid)
            solver.games[cid] = Game(n)
            await event.delete()
            await client.send_message(cid, f"/new{n}")
            await solver.play(cid)
        elif cmd == "debug":
            g = solver.game(cid)
            if not g.last_board:
                await event.edit("No WordSeek board seen in this chat yet.")
                return
            dump = []
            for r, (btns, word) in enumerate(board_rows(g.last_board)[:2]):
                for b in btns[:2]:
                    dump.append(str(b.to_dict())[:300])
            print("\n".join(dump))
            await event.edit("Debug dump printed in terminal.")
        else:
            g = solver.game(cid)
            hist = list(g.known.items())
            left = candidates(solver.common.get(g.length, []), hist, g.banned) if g.length else []
            await event.edit(
                f"ON: {cid in solver.enabled} | length: {g.length} | guesses: {len(hist)}\n"
                + "\n".join(f"{w.upper()} {p}" for w, p in hist[-6:])
                + f"\npossible: {len(left)} {', '.join(left[:8])}"
            )

    print("Solver running. Type '.ws on' in the group to start. Ctrl+C to stop.")
    await client.run_until_disconnected()


if __name__ == "__main__":
    asyncio.run(main())
