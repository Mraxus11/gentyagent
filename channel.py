"""O'z Telegram kanalingizni boshqarish: post tayyorlash/chiqarish va statistika.

Sozlash:
  1. Botni kanalga administrator qilib qo'shing ("Post Messages" huquqi bilan).
  2. CHANNEL_ID=@kanal_username (yoki yopiq kanal uchun -100... raqamli ID).
  3. ALLOWED_USER_IDS da o'z ID ingiz bo'lishi shart — kanalni faqat egasi boshqaradi.

Bot hech qachon so'ramasdan post chiqarmaydi: avval qoralama ko'rsatiladi,
"Chiqarish" tugmasini bosgandagina kanalga yuboriladi.
"""

import json
import logging
import os
import uuid
from contextvars import ContextVar
from dataclasses import dataclass

from aiogram import Bot, F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup

from dotenv import load_dotenv

import tgchannels

load_dotenv()

log = logging.getLogger("genty.channel")

CHANNEL_ID = os.getenv("CHANNEL_ID", "").strip()
OWNER_IDS = {
    int(x) for x in os.getenv("ALLOWED_USER_IDS", "").replace(" ", "").split(",") if x
}
# Xavfsizlik: egasi belgilanmagan bo'lsa, kanal boshqaruvi o'chiq
ENABLED = bool(CHANNEL_ID and OWNER_IDS)
MAX_POST_CHARS = 4096


@dataclass
class TurnContext:
    bot: Bot
    chat_id: int
    user_id: int


# Joriy suhbat (vositalar qoralamani kimga ko'rsatishni bilishi uchun)
current: ContextVar[TurnContext | None] = ContextVar("current_turn", default=None)

# draft_id -> matn (operativ xotirada; bot qayta ishga tushsa, eski tugmalar ishlamaydi)
drafts: dict[str, str] = {}

router = Router()

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "draft_channel_post",
            "description": (
                "Foydalanuvchining kanali uchun post qoralamasini tayyorlaydi va unga "
                "'Chiqarish / Bekor qilish' tugmalari bilan ko'rsatadi. Post faqat foydalanuvchi "
                "tugmani bosganda chiqadi. Foydalanuvchi post yozish yoki kanalga chiqarishni so'rasa ishlat. "
                "O'zgartirish so'ralsa, yangi matn bilan qayta chaqir."
            ),
            "parameters": {
                "type": "object",
                "properties": {"text": {"type": "string", "description": "Postning to'liq matni"}},
                "required": ["text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "channel_stats",
            "description": (
                "Foydalanuvchining kanali statistikasi: obunachilar soni, so'nggi postlar ko'rishlari, "
                "o'rtacha ko'rish, eng ko'p ko'rilgan postlar."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "posts": {"type": "integer", "description": "Nechta so'nggi post tahlil qilinsin (1-30, standart 20)"}
                },
                "required": [],
            },
        },
    },
]

PROMPT = (
    "\n\nFoydalanuvchining o'z Telegram kanali ulangan ({channel}). Post yozish yoki chiqarish so'ralsa, "
    "draft_channel_post vositasi bilan qoralama ko'rsat: u avtomatik chiqmaydi, foydalanuvchi tugmani bosadi. "
    "Post chiqdi deb hech qachon aytma, faqat qoralama tayyor ekanini ayt. Statistika so'ralsa channel_stats "
    "dan foydalan va qisqa tahlil hamda maslahat ber."
)


def keyboard(draft_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Kanalga chiqarish", callback_data=f"pub:{draft_id}"),
                InlineKeyboardButton(text="❌ Bekor qilish", callback_data=f"cancel:{draft_id}"),
            ]
        ]
    )


async def draft_post(text: str) -> dict:
    ctx = current.get()
    if ctx is None or ctx.user_id not in OWNER_IDS:
        return {"error": "Kanalni faqat egasi boshqara oladi."}
    text = text.strip()
    if not text:
        return {"error": "Post matni bo'sh."}
    if len(text) > MAX_POST_CHARS:
        return {"error": f"Post juda uzun ({len(text)} belgi), {MAX_POST_CHARS} dan oshmasin. Qisqartir."}
    draft_id = uuid.uuid4().hex[:10]
    drafts[draft_id] = text
    await ctx.bot.send_message(ctx.chat_id, f"📝 Qoralama ({CHANNEL_ID} uchun):")
    await ctx.bot.send_message(ctx.chat_id, text, reply_markup=keyboard(draft_id))
    return {"status": "Qoralama foydalanuvchiga tugmalar bilan ko'rsatildi. Hali chiqarilmagan."}


async def stats(posts: int = 20) -> dict:
    ctx = current.get()
    if ctx is None or ctx.user_id not in OWNER_IDS:
        return {"error": "Kanal statistikasini faqat egasi ko'ra oladi."}
    chat = await ctx.bot.get_chat(CHANNEL_ID)
    result = {
        "title": chat.title,
        "username": chat.username,
        "subscribers": await ctx.bot.get_chat_member_count(CHANNEL_ID),
        "description": chat.description,
    }
    if chat.username:
        data = await tgchannels.read_channel(chat.username, posts or 20)
        items = data["posts"]
        views = [p["views"] for p in items if p["views"] is not None]
        result["recent_posts"] = len(items)
        if views:
            result["avg_views"] = round(sum(views) / len(views))
            result["max_views"] = max(views)
            result["min_views"] = min(views)
            if result["subscribers"]:
                result["avg_reach_percent"] = round(100 * result["avg_views"] / result["subscribers"], 1)
        result["top_posts"] = sorted(
            ({"url": p["url"], "views": p["views"], "date": p["date"], "text": (p["text"] or "")[:150]} for p in items),
            key=lambda p: p["views"] or 0,
            reverse=True,
        )[:5]
        result["posts_dates"] = [p["date"] for p in items]
    else:
        result["note"] = (
            "Kanal yopiq (username yo'q), shuning uchun postlar ko'rishlari mavjud emas. "
            "Bot faqat obunachilar sonini ko'ra oladi."
        )
    result["limits"] = "Telegram botlarga to'liq statistikani (o'sish grafigi, manbalar) bermaydi."
    return result


async def run_tool(name: str, arguments: str) -> str:
    try:
        args = json.loads(arguments or "{}")
        if name == "draft_channel_post":
            result = await draft_post(str(args["text"]))
        else:
            result = await stats(int(args.get("posts") or 20))
    except (json.JSONDecodeError, KeyError, ValueError) as e:
        result = {"error": f"Noto'g'ri argument: {e}"}
    except Exception as e:  # noqa: BLE001
        log.exception("Kanal vositasi xatosi")
        result = {"error": f"Kanal bilan ishlashda xato: {e}. Bot kanalda admin ekanini tekshiring."}
    return json.dumps(result, ensure_ascii=False, default=str)


@router.callback_query(F.data.startswith("pub:") | F.data.startswith("cancel:"))
async def on_draft_button(query: CallbackQuery, bot: Bot) -> None:
    if query.from_user.id not in OWNER_IDS:
        await query.answer("Ruxsat yo'q", show_alert=True)
        return
    action, draft_id = query.data.split(":", 1)
    text = drafts.pop(draft_id, None)
    if text is None:
        await query.answer("Bu qoralama eskirgan. Qaytadan so'rang.", show_alert=True)
        await query.message.edit_reply_markup(reply_markup=None)
        return

    if action == "cancel":
        await query.message.edit_reply_markup(reply_markup=None)
        await query.answer("Bekor qilindi")
        await query.message.reply("❌ Bekor qilindi, kanalga chiqmadi.")
        return

    try:
        sent = await bot.send_message(CHANNEL_ID, text)
    except Exception as e:  # noqa: BLE001
        drafts[draft_id] = text  # qayta urinish mumkin bo'lsin
        log.exception("Kanalga yuborib bo'lmadi")
        await query.answer("Xato", show_alert=True)
        await query.message.reply(f"Kanalga chiqarib bo'lmadi: {e}\nBot kanalda admin ekanini tekshiring.")
        return

    await query.message.edit_reply_markup(reply_markup=None)
    await query.answer("Chiqarildi!")
    link = f"https://t.me/{sent.chat.username}/{sent.message_id}" if sent.chat.username else ""
    await query.message.reply(f"✅ Kanalga chiqdi. {link}".strip())
