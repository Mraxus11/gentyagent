"""Premium (custom) emojilar.

Telegram qoidasi (Bot API 9.4): bot custom emojini faqat bot egasida Telegram Premium bo'lsa
ishlata oladi, va faqat shaxsiy chat, guruh va superguruhlarda (kanallar ro'yxatda yo'q).

Bot premium emojilarni o'zi "o'rganadi": egasi botga premium emoji yuborsa, uning ID si
bazaga yoziladi (oddiy emoji -> premium ID). Keyin AI javobida shu oddiy emoji uchrasa,
bot uni premium versiyasi bilan almashtiradi. Ishlamasa, oddiy emoji qoladi.
"""

import logging
import re

log = logging.getLogger("genty.emoji")

# alt emoji -> custom_emoji_id
_cache: dict[str, str] = {}
_storage = None

# Markdown'dagi custom emoji ko'rinishi: ![🔥](tg://emoji?id=123)
MD_EMOJI_RE = re.compile(r"!\[([^\]\n]{1,16})\]\(tg://emoji\?id=(\d+)\)")


async def load(storage) -> None:
    global _storage
    _storage = storage
    _cache.update(await storage.emoji_all())
    if _cache:
        log.info("%s ta premium emoji yuklandi", len(_cache))


def available() -> list[str]:
    return list(_cache)


async def learn_from_message(message) -> int:
    """Xabardagi custom emojilarni saqlaydi. Nechta yangi emoji o'rganilganini qaytaradi."""
    entities = message.entities or message.caption_entities or []
    text = message.text or message.caption or ""
    if not entities:
        return 0
    # Telegram offsetlari UTF-16 birliklarida
    utf16 = text.encode("utf-16-le")
    new = 0
    for e in entities:
        if e.type != "custom_emoji" or not e.custom_emoji_id:
            continue
        alt = utf16[e.offset * 2 : (e.offset + e.length) * 2].decode("utf-16-le")
        if _cache.get(alt) != e.custom_emoji_id:
            _cache[alt] = e.custom_emoji_id
            if _storage:
                await _storage.emoji_set(alt, e.custom_emoji_id)
            new += 1
    return new


def apply(md_text: str) -> str:
    """Matndagi oddiy emojilarni o'rganilgan premium versiyasiga almashtiradi (markdown ko'rinishida)."""
    if not _cache or not md_text:
        return md_text
    # Uzunroq emojilarni birinchi almashtiramiz (masalan, bayroqlar, ZWJ ketma-ketliklari)
    pattern = re.compile("|".join(re.escape(a) for a in sorted(_cache, key=len, reverse=True)))
    # Kod bloklari ichiga tegmaymiz
    parts = re.split(r"(```.*?```|`[^`\n]+`)", md_text, flags=re.S)
    for i in range(0, len(parts), 2):
        parts[i] = pattern.sub(lambda m: f"![{m.group(0)}](tg://emoji?id={_cache[m.group(0)]})", parts[i])
    return "".join(parts)


def strip(md_text: str) -> str:
    """Premium emojilarni oddiy emojiga qaytaradi (zaxira uchun)."""
    return MD_EMOJI_RE.sub(lambda m: m.group(1), md_text or "")
