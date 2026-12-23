"""«Uch ish» web app (Telegram Mini App): sahifa va uning ma'lumotlar API'si.

Admin panel bilan bitta veb-serverda /app manzilida ishlaydi. Sahifa ochiq, lekin ma'lumot emas:
har bir API so'rovida Telegram imzolagan initData tekshiriladi, foydalanuvchi ID shundan olinadi.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, MenuButtonWebApp, WebAppInfo
from aiogram.utils.web_app import safe_parse_webapp_init_data
from aiohttp import web

log = logging.getLogger("genty.webapp")

PATH = "/app"
_domain = os.getenv("RAILWAY_PUBLIC_DOMAIN", "")  # Railway domen ochilganda o'zi beradi
URL = os.getenv("WEBAPP_URL") or (f"https://{_domain}{PATH}" if _domain else "")
ENABLED = URL.startswith("https://")  # Telegram faqat HTTPS manzilni ochadi

TITLE = "Uch ish"
MAX_AGE = timedelta(hours=24)  # initData shundan eski bo'lsa, ilovani qayta ochish kerak
MAX_ITEM_BYTES = 64 * 1024
MAX_ITEMS = 10_000
KINDS = {"task", "week", "target", "sum", "habit", "cube"}
ITEM_ID = re.compile(r"[A-Za-z0-9-]{1,64}")

watchers: list = []  # f(user_id, item): yozuv saqlangach chaqiriladi (focus.py)

_storage = None
_token = ""
_allowed: set[int] = set()

_html = (Path(__file__).parent / "static" / "uch-ish.html").read_text(encoding="utf-8")
# Admin panel ham shu domenda, shuning uchun sahifada faqat o'zimizning skriptga ruxsat beramiz
_script_hashes = " ".join(
    "'sha256-" + base64.b64encode(hashlib.sha256(s.encode()).digest()).decode() + "'"
    for s in re.findall(r"<script>(.*?)</script>", _html, re.S)
)
PAGE_HEADERS = {
    "Content-Security-Policy": (
        f"default-src 'none'; script-src https://telegram.org {_script_hashes}; "
        "style-src 'unsafe-inline' https://fonts.googleapis.com; font-src https://fonts.gstatic.com; "
        "img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'none'; "
        "frame-ancestors https://web.telegram.org https://*.telegram.org"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-cache",
}


def owns(path: str) -> bool:
    return ENABLED and (path == PATH or path.startswith(PATH + "/"))


def keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=f"🗓 {TITLE} ilovasi", web_app=WebAppInfo(url=URL))]])


async def setup(storage, bot: Bot, allowed: set[int]) -> None:
    """Saqlash joyini ulaydi va chat pastiga "Uch ish" menyu tugmasini qo'yadi."""
    global _storage, _token, _allowed
    _storage, _token, _allowed = storage, bot.token, allowed
    if not ENABLED:
        log.info("Web app o'chiq (WEBAPP_URL yoki Railway domeni yo'q)")
        return
    button = MenuButtonWebApp(text=TITLE, web_app=WebAppInfo(url=URL))
    for chat_id in allowed or {None}:  # None — hamma uchun standart tugma
        try:
            await bot.set_chat_menu_button(chat_id=chat_id, menu_button=button)
        except Exception as e:  # noqa: BLE001 — tugma chiqmasa ham /ishlar ishlaydi
            log.warning("Menyu tugmasini qo'yib bo'lmadi: %s", e)
    log.info("Web app yoqilgan: %s", URL)


def _error(status: int, text: str) -> web.Response:
    return web.json_response({"error": text}, status=status)


def _authed(handler):
    """Authorization: tma <initData>. Imzo, muddat va ruxsatni tekshirib, handler'ga user_id beradi."""

    async def wrapper(request: web.Request) -> web.Response:
        scheme, _, init_data = request.headers.get("Authorization", "").partition(" ")
        try:
            if scheme != "tma":
                raise ValueError("sxema")
            data = safe_parse_webapp_init_data(_token, init_data)
        except ValueError:
            return _error(401, "Telegram imzosi noto'g'ri")
        if data.user is None or datetime.now(timezone.utc) - data.auth_date > MAX_AGE:
            return _error(401, "Sessiya eskirgan")
        user_id = data.user.id
        if _allowed and user_id not in _allowed:
            return _error(403, "Ruxsat yo'q")
        user = await _storage.user(user_id)
        if user and user["blocked"]:
            return _error(403, "Ruxsat yo'q")
        resp = await handler(request, user_id)
        resp.headers["Cache-Control"] = "no-store"
        return resp

    return wrapper


async def page(request: web.Request) -> web.Response:
    return web.Response(text=_html, content_type="text/html", headers=PAGE_HEADERS)


@_authed
async def items_get(request: web.Request, user_id: int) -> web.Response:
    return web.json_response({"items": await _storage.app_items(user_id)})


@_authed
async def item_put(request: web.Request, user_id: int) -> web.Response:
    item_id = request.match_info["item_id"]
    if (request.content_length or 0) > MAX_ITEM_BYTES:
        return _error(413, "Yozuv juda katta")
    body = await request.read()
    if len(body) > MAX_ITEM_BYTES:
        return _error(413, "Yozuv juda katta")
    try:
        data = json.loads(body)
    except ValueError:
        return _error(400, "JSON noto'g'ri")
    if (not ITEM_ID.fullmatch(item_id) or not isinstance(data, dict)
            or data.get("id") != item_id or data.get("kind") not in KINDS):
        return _error(400, "Yozuv noto'g'ri")
    if not await _storage.app_item_set(user_id, item_id, data, MAX_ITEMS):
        return _error(409, "Yozuvlar soni chegaraga yetdi")
    for watch in watchers:
        watch(user_id, data)
    return web.json_response({"ok": True})


@_authed
async def item_delete(request: web.Request, user_id: int) -> web.Response:
    await _storage.app_item_delete(user_id, request.match_info["item_id"])
    return web.json_response({"ok": True})


def routes() -> list[web.RouteDef]:
    return [
        web.get(PATH, page),
        web.get(PATH + "/api/items", items_get),
        web.put(PATH + "/api/items/{item_id}", item_put),
        web.delete(PATH + "/api/items/{item_id}", item_delete),
    ]
