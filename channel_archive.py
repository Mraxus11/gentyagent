"""O'z kanalingizning barcha postlari arxivi (CHANNEL_ID).

Bot API kanal tarixini bermaydi, shuning uchun ikki yo'l birga ishlaydi:
  1. Ochiq kanal sahifasi (t.me/s/kanal) orqaga varaqlanib, butun tarix yig'iladi
     (birinchi marta to'liq, keyin har CHANNEL_SYNC_MINUTES daqiqada faqat yangilari).
  2. Bot kanalda admin bo'lgani uchun har yangi/tahrirlangan postni darhol saqlaydi.

Postlar storage'da (PostgreSQL bo'lsa doimiy, bo'lmasa xotirada) saqlanadi.
AI read_my_channel vositasi bilan ular ichidan qidiradi va varaqlaydi.
"""

import asyncio
import json
import logging
import os
import re
import time

import tgscraper
from aiogram import Bot, Router
from aiogram.types import Message

log = logging.getLogger("genty.archive")

SYNC_MINUTES = int(os.getenv("CHANNEL_SYNC_MINUTES", "30"))
MAX_PAGES = int(os.getenv("CHANNEL_ARCHIVE_MAX_PAGES", "500"))  # 1 sahifa ≈ 20 post
REFRESH_RECENT = 60  # har sinxronda so'nggi ~60 post ko'rishlari yangilanadi
MAX_LIMIT = 100

router = Router()

storage = None
channel_ref = ""  # CHANNEL_ID (@username yoki -100...)
username: str | None = None
chat_id: int | None = None
_lock = asyncio.Lock()
_last_sync = 0.0
_task: asyncio.Task | None = None

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "read_my_channel",
            "description": (
                "Egasining o'z kanalidagi BARCHA postlar arxividan o'qiydi (faqat so'nggilari emas). "
                "query bilan butun tarix ichidan qidiradi; before_id bilan eskiroq postlarga varaqlaydi; "
                "oldest_first=true bo'lsa kanalning eng birinchi postlaridan boshlaydi; post_id bilan "
                "havoladagi aniq postni (masalan t.me/kanal/78) to'liq ochadi. "
                "Javobda total (jami postlar soni) va next_before_id (keyingi sahifa) bor. "
                "Kanal haqida umumiy xulosa so'ralsa, bir necha marta chaqirib ko'proq postni ko'r."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Post matni ichidan qidiriladigan so'z (ixtiyoriy)"},
                    "limit": {"type": "integer", "description": f"Nechta post (1-{MAX_LIMIT}, standart 30)"},
                    "before_id": {"type": "integer", "description": "Shu ID dan eskiroq postlar (varaqlash uchun)"},
                    "oldest_first": {"type": "boolean", "description": "Eng eski postlardan boshlash"},
                    "sort": {
                        "type": "string",
                        "enum": ["newest", "oldest", "views"],
                        "description": "Tartib: views = eng ko'p ko'rilganlar birinchi (butun arxiv bo'yicha)",
                    },
                    "post_id": {
                        "type": "integer",
                        "description": "Bitta aniq post raqami: t.me/kanal/78 havolasi berilsa 78 ni yoz",
                    },
                },
            },
        },
    }
]


def _scraped(m) -> dict:
    return {
        "id": m.id,
        "date": m.date,
        "text": m.text or "",
        "views": m.views,
        "media": ",".join(m.media_types or []) or None,
        "url": m.url,
    }


async def sync(full: bool = False) -> int:
    """t.me/s sahifalaridan postlarni yig'adi. Saqlangan postlar sonini qaytaradi."""
    global _last_sync
    if not username:
        return 0
    async with _lock:
        meta = await storage.channel_posts_meta(username)
        full = full or not meta["count"] or not (await storage.settings_all()).get(f"archive_full:{username}")
        min_id = None if full else max(0, (meta["max_id"] or 0) - REFRESH_RECENT)
        saved, batch = 0, []
        started = time.monotonic()
        async with tgscraper.AsyncScraper(retries=3, delay=0.5) as s:
            async for m in s.iter_messages(username, None, min_id=min_id, max_pages=MAX_PAGES):
                batch.append(_scraped(m))
                if len(batch) >= 200:
                    await storage.channel_posts_upsert(username, batch)
                    saved, batch = saved + len(batch), []
        if batch:
            await storage.channel_posts_upsert(username, batch)
            saved += len(batch)
        if full:
            await storage.setting_set(f"archive_full:{username}", "1")
        _last_sync = time.monotonic()
        log.info(
            "Kanal arxivi @%s: %s ta post yangilandi (%s, %.1f s)",
            username, saved, "to'liq" if full else "yangilari", _last_sync - started,
        )
        return saved


async def _loop() -> None:
    while True:
        try:
            await sync()
        except Exception:  # noqa: BLE001 — keyingi safar yana urinamiz
            log.exception("Kanal arxivini sinxronlashda xato")
        await asyncio.sleep(SYNC_MINUTES * 60)


async def setup(bot: Bot, store, channel_id: str) -> None:
    global storage, channel_ref, username, chat_id, _task
    storage, channel_ref = store, channel_id
    if not channel_id:
        return
    try:
        chat = await bot.get_chat(channel_id)
        username, chat_id = chat.username, chat.id
    except Exception:  # noqa: BLE001
        log.exception("Kanal ma'lumotini olib bo'lmadi (%s)", channel_id)
        username = channel_id.lstrip("@") if channel_id.startswith("@") else None
    if not username:
        log.warning("Kanal yopiq (username yo'q): arxivga faqat bot ko'rgan yangi postlar tushadi")
        return
    _task = asyncio.create_task(_loop())


def _is_mine(message: Message) -> bool:
    if chat_id is not None:
        return message.chat.id == chat_id
    return bool(username and (message.chat.username or "").lower() == username.lower())


async def _save_update(message: Message) -> None:
    if storage is None or not _is_mine(message):
        return
    key = username or str(message.chat.id)
    media = [t for t in ("photo", "video", "document", "audio", "voice", "animation", "poll") if getattr(message, t)]
    await storage.channel_posts_upsert(key, [{
        "id": message.message_id,
        "date": message.date,
        "text": message.text or message.caption or "",
        "views": None,  # Bot API ko'rishlarni bermaydi, keyingi sinxronda to'ladi
        "media": ",".join(media) or None,
        "url": f"https://t.me/{username}/{message.message_id}" if username else None,
    }])


@router.channel_post()
async def on_channel_post(message: Message) -> None:
    await _save_update(message)


@router.edited_channel_post()
async def on_edited_channel_post(message: Message) -> None:
    await _save_update(message)


def _post_id_from(link) -> int | None:
    """read_telegram_channel ga 't.me/kanal/78' berilsa, 78 ni ajratadi."""
    m = re.search(r"/(\d+)/?$", str(link or ""))
    return int(m.group(1)) if m else None


def _name(link: str) -> str:
    parts = [p for p in str(link).strip().split("?")[0].split("/") if p]
    if parts and parts[-1].isdigit():
        parts = parts[:-1]
    return (parts[-1] if parts else "").lstrip("@").lower()


def is_own(arguments: str) -> bool:
    """read_telegram_channel o'z kanalimizga chaqirilganmi?"""
    if not username:
        return False
    try:
        name = str(json.loads(arguments or "{}").get("channel", ""))
    except (json.JSONDecodeError, AttributeError):
        return False
    return _name(name) == username.lower()


def _short(text: str, n: int) -> str:
    return text[:n] + ("..." if len(text) > n else "")


async def read_post(key: str, post_id: int) -> dict:
    posts, _ = await storage.channel_posts_query(key, None, 1, post_id + 1, False)
    post = posts[0] if posts and posts[0]["id"] == post_id else None
    if post is None and username:  # arxivda yo'q bo'lsa, to'g'ridan-to'g'ri olamiz
        try:
            async with tgscraper.AsyncScraper(retries=3, delay=0.5) as s:
                m = await s.get_message(username, post_id)
            if m:
                await storage.channel_posts_upsert(username, [_scraped(m)])
                posts, _ = await storage.channel_posts_query(key, None, 1, post_id + 1, False)
                post = posts[0] if posts and posts[0]["id"] == post_id else None
        except Exception:  # noqa: BLE001
            log.exception("Postni olib bo'lmadi: %s", post_id)
    if post is None:
        return {"error": f"{post_id}-post topilmadi (o'chirilgan bo'lishi mumkin)."}
    return {"channel": f"@{username}" if username else channel_ref, "post": {**post, "text": _short(post["text"] or "", 4000)}}


def _key() -> str | None:
    return username or (str(chat_id) if chat_id else None)


async def total() -> int:
    key = _key()
    return (await storage.channel_posts_meta(key))["count"] if key and storage else 0


async def top_posts(n: int = 5) -> list[dict]:
    """Butun arxiv bo'yicha eng ko'p ko'rilgan postlar."""
    key = _key()
    if not key or storage is None:
        return []
    posts, _ = await storage.channel_posts_query(key, None, n, None, False, by_views=True)
    return [p for p in posts if p["views"] is not None]


async def read(query: str | None = None, limit: int = 30, before_id: int | None = None,
               oldest_first: bool = False, post_id: int | None = None, sort: str | None = None) -> dict:
    key = username or (str(chat_id) if chat_id else None)
    if not key:
        return {"error": "Kanal ulanmagan (CHANNEL_ID)."}
    if post_id:
        return await read_post(key, int(post_id))
    meta = await storage.channel_posts_meta(key)
    # Arxiv bo'sh yoki eskirgan bo'lsa, darhol yangilaymiz
    if username and (not meta["count"] or time.monotonic() - _last_sync > 10 * 60) and not _lock.locked():
        try:
            await sync()
            meta = await storage.channel_posts_meta(key)
        except Exception:  # noqa: BLE001
            log.exception("Kanal arxivini yangilab bo'lmadi")
    limit = max(1, min(int(limit or 30), MAX_LIMIT))
    by_views = sort == "views"
    oldest_first = bool(oldest_first) or sort == "oldest"
    posts, matched = await storage.channel_posts_query(
        key, query or None, limit, None if by_views else before_id, oldest_first, by_views=by_views
    )
    chars = 1500 if limit <= 20 else 600 if limit <= 50 else 300
    result = {
        "channel": f"@{username}" if username else channel_ref,
        "total_posts": meta["count"],
        "first_post_date": meta["first_date"],
        "last_post_date": meta["last_date"],
        "matched": matched,
        "returned": len(posts),
        "posts": [
            {
                "id": p["id"],
                "date": p["date"],
                "url": p["url"],
                "views": p["views"],
                "media": p["media"],
                "text": _short(p["text"] or "", chars),
            }
            for p in posts
        ],
    }
    if _lock.locked() and not meta["count"]:
        result["note"] = "Arxiv hozir yig'ilmoqda, birozdan keyin to'liq bo'ladi."
    if posts and not oldest_first and not by_views and len(posts) == limit:
        result["next_before_id"] = posts[-1]["id"]
    if not posts:
        result["note"] = "Mos post topilmadi."
    return result


async def run_tool(arguments: str) -> str:
    try:
        args = json.loads(arguments or "{}")
        post_id = args.get("post_id") or _post_id_from(args.get("channel"))
        result = await read(args.get("query"), args.get("limit", 30), args.get("before_id"),
                            args.get("oldest_first", False), post_id, args.get("sort"))
    except (json.JSONDecodeError, ValueError, TypeError) as e:
        result = {"error": f"Noto'g'ri argument: {e}"}
    except Exception:  # noqa: BLE001
        log.exception("read_my_channel xatosi")
        result = {"error": "Kanal arxivini o'qishda xato yuz berdi."}
    return json.dumps(result, ensure_ascii=False, default=str)
