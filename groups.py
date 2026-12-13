"""Guruhlarda ishlash: bot faqat @username bilan chaqirilganda yoki uning xabariga javob yozilganda
javob beradi. Guruhdagi oxirgi xabarlar xotirada saqlanadi, shuning uchun "@gentyagent shu
suhbatni qisqacha yoz" kabi so'rovlarga kontekst bilan javob beradi.

Barcha xabarlarni ko'rishi uchun privacy mode o'chirilishi kerak (setMySettings
can_read_all_group_messages). Bu o'zgarish bot guruhga qayta qo'shilganda kuchga kiradi.
"""

import logging
import os
import re
import time
from collections import defaultdict, deque

from aiogram import BaseMiddleware, Bot
from aiogram.types import Message

log = logging.getLogger("genty.groups")

READ_ALL = os.getenv("GROUP_READ_ALL", "true").lower() not in ("0", "false", "no", "off")
CONTEXT_SIZE = int(os.getenv("GROUP_CONTEXT", "150"))  # har guruh uchun eslab qolinadigan xabarlar
CONTEXT_CHARS = int(os.getenv("GROUP_CONTEXT_CHARS", "12000"))  # AI ga beriladigan kontekst hajmi

GROUP_TYPES = ("group", "supergroup")
username = ""
bot_id = 0
_log: dict[int, deque] = defaultdict(lambda: deque(maxlen=CONTEXT_SIZE))


def is_group(message: Message) -> bool:
    return getattr(message.chat, "type", None) in GROUP_TYPES


def _text(message: Message) -> str:
    text = message.text or message.caption or ""
    if not text:
        if message.photo:
            text = "[rasm]"
        elif message.video:
            text = "[video]"
        elif message.voice:
            text = "[ovozli xabar]"
        elif message.sticker:
            text = f"[stiker {message.sticker.emoji or ''}]"
        elif message.document:
            text = f"[fayl {message.document.file_name or ''}]"
        elif message.poll:
            text = f"[so'rovnoma: {message.poll.question}]"
    return text


def _author(message: Message) -> str:
    if message.from_user:
        u = message.from_user
        return u.full_name + (f" (@{u.username})" if u.username else "")
    if message.sender_chat:
        return message.sender_chat.title or "kanal"
    return "noma'lum"


def remember(chat_id: int, author: str, text: str, ts: float | None = None) -> None:
    if text:
        _log[chat_id].append((ts or time.time(), author, text[:2000]))


def context(chat_id: int, exclude_last: bool = True) -> str:
    """Guruhning oxirgi xabarlari (eng yangisi pastda), CONTEXT_CHARS ga sig'adigan qismi."""
    items = list(_log.get(chat_id, ()))
    if exclude_last and items:
        items = items[:-1]  # joriy savolning o'zi alohida beriladi
    lines, total = [], 0
    for ts, author, text in reversed(items):
        line = f"[{time.strftime('%H:%M', time.gmtime(ts + 5 * 3600))}] {author}: {text}"
        total += len(line) + 1
        if total > CONTEXT_CHARS:
            break
        lines.append(line)
    return "\n".join(reversed(lines))


class RecordMiddleware(BaseMiddleware):
    """Guruhdagi har bir xabarni (bot javob bermasa ham) kontekst uchun yozib boradi."""

    async def __call__(self, handler, event: Message, data):
        if is_group(event):
            remember(event.chat.id, _author(event), _text(event), event.date.timestamp() if event.date else None)
        return await handler(event, data)


def addressed(message: Message) -> bool:
    """Bot chaqirilganmi: @username tilga olingan yoki botning xabariga javob yozilgan."""
    text = message.text or message.caption or ""
    if username and re.search(rf"@{re.escape(username)}\b", text, re.I):
        return True
    r = message.reply_to_message
    return bool(r and r.from_user and r.from_user.id == bot_id)


def strip_mention(text: str) -> str:
    if username:
        text = re.sub(rf"@{re.escape(username)}\b", "", text, flags=re.I)
    return text.strip()


async def setup(bot: Bot) -> None:
    global username, bot_id
    me = await bot.get_me()
    username, bot_id = me.username or "", me.id
    if READ_ALL:
        try:
            await bot.set_my_settings(can_join_groups=True, can_read_all_group_messages=True)
            log.info("Guruhlar: barcha xabarlarni o'qish yoqildi")
        except Exception as e:  # noqa: BLE001
            log.warning("Privacy mode o'chirilmadi (BotFather: /setprivacy -> Disable): %s", e)
