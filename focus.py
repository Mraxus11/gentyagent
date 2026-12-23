"""Fokus taymeri: vaqt tugaganda bot "endi 1 marta kubik tering" deb yozadi, ilova yopiq bo'lsa ham.

Vaqt "cube" yozuvida turadi (cube.py), shuning uchun deploydan keyin ham davom etadi.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta

from aiogram import Bot, F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup

import cube
import planner
import webapp

log = logging.getLogger("genty.focus")
router = Router()

LATE = 15 * 60  # bot shundan uzoq ishlamay tursa, kechikkan xabarni yubormaymiz
ACTIONS = {"w": "cube_warmup", "b": "cube_break", "p": "cube_prize"}

_storage = None
_bot: Bot | None = None
_timers: dict[int, tuple[int, asyncio.Task]] = {}  # user_id -> (tugash vaqti ms, kutayotgan vazifa)


async def setup(storage, bot: Bot, allowed: set[int]) -> None:
    global _storage, _bot
    _storage, _bot = storage, bot
    webapp.watchers.append(on_item)
    for user_id in allowed:
        on_item(user_id, cube.of((await planner.load(user_id)).items))


def on_item(user_id: int, item: dict) -> None:
    """Ilova yoki chat "cube" yozuvini saqlaganda chaqiriladi."""
    if item.get("kind") != "cube":
        return
    focus = item.get("focus")
    until = focus.get("until") if isinstance(focus, dict) and not focus.get("quiet") else None
    if not isinstance(until, (int, float)) or not -LATE < until / 1000 - time.time() <= cube.FOCUS_MINUTES[1] * 60 + 60:
        until = None
    old = _timers.get(user_id)
    if old and old[0] == until:
        return
    if old:
        old[1].cancel()
        del _timers[user_id]
    if until is not None:
        _timers[user_id] = (until, asyncio.create_task(_wait(user_id, until)))


async def _wait(user_id: int, until: int) -> None:
    try:
        await asyncio.sleep(max(0, until / 1000 - time.time()))
        state = cube.of((await planner.load(user_id)).items)
        focus = state.get("focus") or {}
        if focus.get("until") != until or focus.get("quiet"):
            return
        user = await _storage.user(user_id)
        if user and user["blocked"]:
            return
        # Deploy paytida ikki nusxa ishlab tursa ham, xabar bitta boradi
        if not await _storage.setting_claim(f"focus_sent:{user_id}", str(until)):
            return
        await _bot.send_message(
            user_id, f"⏱ {focus.get('min', 25)} daqiqa fokus tugadi.\n\n🧊 Telefon titkilash o'rniga 1 marta kubik tering, 3–5 daqiqa.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[button("✅ Terdim", "b", planner.now().date().isoformat())]]))
        log.info("Fokus tugagani yuborildi")
    except Exception:  # noqa: BLE001 — fon vazifasi, xato faqat logga
        log.exception("Fokus xabari yuborilmadi")


def button(text: str, what: str, day: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=f"pc:{what}:{day.replace('-', '')}")


@router.callback_query(F.data.startswith("pc:"))
async def on_button(cb: CallbackQuery) -> None:
    """pc:<w|b|p>:<kun>. Bosilgan tugma xabardan olinadi, matn va qolgan tugmalar qoladi."""
    if not planner.permitted(cb):
        await cb.answer("Ruxsat yo'q")
        return
    _, what, day_raw = cb.data.split(":", 2)
    day = datetime.strptime(day_raw, "%Y%m%d").date()
    if what not in ACTIONS or not timedelta(0) <= planner.now().date() - day <= timedelta(days=1):
        await cb.answer("Bu tugma eskirgan")
        return
    try:
        plan = await planner.edit(cb.from_user.id, ACTIONS[what], {}, day)
        again = what == "p" and cube.prizes(plan.items, plan.day)
        await cb.answer("Belgilandi")
    except planner.PlanError:
        again = False
        await cb.answer("Bu allaqachon belgilangan")
    markup = getattr(cb.message, "reply_markup", None)
    if markup and not again:
        rows = [[b for b in row if b.callback_data != cb.data] for row in markup.inline_keyboard]
        await planner.redraw(cb, None, InlineKeyboardMarkup(inline_keyboard=[r for r in rows if r]))
