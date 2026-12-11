"""Ochiq Telegram kanallarini o'qish (login va API kalitsiz, t.me/s/ orqali).

specialteam/TelegramScraper (MIT) kutubxonasidan foydalanadi.
TG_CHANNELS_ENABLED=false bo'lsa, bu imkoniyat o'chadi.
"""

import json
import logging
import os
import re

import tgscraper

log = logging.getLogger("genty.tgchannels")

ENABLED = os.getenv("TG_CHANNELS_ENABLED", "true").lower() not in ("0", "false", "no")
MAX_POSTS = 30
MAX_POST_CHARS = 1500

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "read_telegram_channel",
            "description": (
                "Ochiq Telegram kanalining so'nggi postlarini o'qiydi (yangiliklar, e'lonlar). "
                "Foydalanuvchi kanal nomi yoki t.me havolasini bersa, yoki kanal haqida so'rasa ishlat. "
                "query berilsa, kanal ichidan shu so'z bo'yicha qidiradi."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "channel": {
                        "type": "string",
                        "description": "Kanal: 'kunuzofficial', '@kunuzofficial' yoki 'https://t.me/kunuzofficial'",
                    },
                    "limit": {"type": "integer", "description": "Nechta post (1-30, standart 10)"},
                    "query": {"type": "string", "description": "Kanal ichida qidirish uchun so'z (ixtiyoriy)"},
                },
                "required": ["channel"],
            },
        },
    }
]


FIND_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "find_telegram_channels",
            "description": (
                "Mavzu bo'yicha ochiq Telegram kanallarini internetdan qidirib topadi "
                "(t.me, tgstat, telemetr). Kanal nomini bilmasang, taxmin qilish o'rniga shuni ishlat."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "topic": {"type": "string", "description": "Mavzu, masalan: 'AI agentlar', 'n8n avtomatlashtirish'"}
                },
                "required": ["topic"],
            },
        },
    }
]

CHANNEL_DIRECTORIES = ["t.me", "tgstat.com", "tgstat.ru", "telemetr.io"]
_USERNAME_RE = re.compile(
    r"(?:t\.me/(?:s/)?|tgstat\.(?:com|ru)/(?:[a-z]+/)*channel/@?|telemetr\.io/[a-z]+/channels/\d+-)"
    r"([A-Za-z][A-Za-z0-9_]{3,31})",
    re.I,
)
_NOT_CHANNELS = {"joinchat", "addstickers", "share", "proxy", "iv", "contact", "addlist", "boost"}


async def find_channels(topic: str) -> dict:
    import websearch  # TAVILY_API_KEY kerak

    found = {}
    for query in (f"{topic} telegram kanal", f"{topic} telegram channel"):
        res = await websearch.search_domains(query, CHANNEL_DIRECTORIES, max_results=10)
        for r in res:
            m = _USERNAME_RE.search(r.get("url") or "")
            if not m or m.group(1).lower() in _NOT_CHANNELS:
                continue
            name = m.group(1)
            found.setdefault(
                name.lower(),
                {"username": "@" + name, "url": f"https://t.me/{name}", "title": r.get("title"), "about": (r.get("content") or "")[:300]},
            )
    channels = list(found.values())[:10]
    return {"channels": channels} if channels else {"channels": [], "note": "Kanal topilmadi"}


def _post(m) -> dict:
    text = m.text or ""
    return {
        "url": m.url,
        "date": m.date.isoformat() if m.date else None,
        "text": text[:MAX_POST_CHARS] + ("..." if len(text) > MAX_POST_CHARS else ""),
        "views": m.views,
        "media": m.media_types or None,
        "forwarded_from": m.forwarded_from,
    }


async def read_channel(channel: str, limit: int = 10, query: str | None = None) -> dict:
    limit = max(1, min(int(limit or 10), MAX_POSTS))
    async with tgscraper.AsyncScraper(retries=2, delay=0.3) as s:
        messages = await s.get_messages(channel, limit, query=query or None, max_pages=5)
        info = await s.channel_info(channel)
    return {
        "channel": {
            "username": info.username,
            "title": getattr(info, "title", None),
            "subscribers": getattr(info, "subscribers", None),
            "url": info.url,
        },
        "posts": [_post(m) for m in messages],  # eng yangisi birinchi
    }


async def run_tool(name: str, arguments: str) -> str:
    try:
        args = json.loads(arguments or "{}")
        if name == "find_telegram_channels":
            return json.dumps(await find_channels(str(args["topic"])), ensure_ascii=False)
        result = await read_channel(str(args["channel"]), args.get("limit", 10), args.get("query"))
        if not result["posts"]:
            result["note"] = "Postlar topilmadi"
    except (json.JSONDecodeError, KeyError, ValueError) as e:
        result = {"error": f"Noto'g'ri kanal nomi yoki argument: {e}"}
    except tgscraper.ChannelNotFound:
        result = {"error": "Kanal topilmadi yoki u yopiq (faqat ochiq kanallarni o'qish mumkin)."}
    except tgscraper.ScraperError as e:
        log.warning("Kanal o'qishda xato: %s", e)
        result = {"error": "Telegram'dan ma'lumot olib bo'lmadi, keyinroq urinib ko'ring."}
    except Exception:  # noqa: BLE001 — bitta vosita xatosi butun javobni buzmasin
        log.exception("Vosita xatosi: %s", name)
        result = {"error": "Vositada kutilmagan xato yuz berdi."}
    return json.dumps(result, ensure_ascii=False)
