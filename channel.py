"""O'z Telegram kanalingizni boshqarish: post tayyorlash/chiqarish va statistika.

Sozlash:
  1. Botni kanalga administrator qilib qo'shing ("Post Messages" huquqi bilan).
  2. CHANNEL_ID=@kanal_username (yoki yopiq kanal uchun -100... raqamli ID).
  3. ALLOWED_USER_IDS da o'z ID ingiz bo'lishi shart — kanalni faqat egasi boshqaradi.

Bot hech qachon so'ramasdan post chiqarmaydi: avval qoralama ko'rsatiladi,
"Chiqarish" tugmasini bosgandagina kanalga yuboriladi. Vaqt belgilansa, post shu vaqtda
chiqadi (channel_schedule.py), lekin rejaga ham faqat tugma bilan tushadi.
"""

import json
import logging
import os
import uuid
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime

from aiogram import Bot, F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup

from dotenv import load_dotenv

import channel_archive
import formatting
import post_time
import stats as stats_text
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
    user_text: str = ""  # foydalanuvchining joriy xabari (vositalar undan qo'shimcha ma'lumot oladi)
    quiet: bool = False  # vosita o'zi javob yuborgan bo'lsa (masalan test boshlandi), AI matni yuborilmaydi


# Joriy suhbat (vositalar qoralamani kimga ko'rsatishni bilishi uchun)
current: ContextVar[TurnContext | None] = ContextVar("current_turn", default=None)

# draft_id -> qoralama (operativ xotirada; bot qayta ishga tushsa, eski tugmalar ishlamaydi)
drafts: dict[str, dict] = {}
# user_id -> foydalanuvchi oxirgi yuborgan rasm (postga biriktirish uchun)
last_photo: dict[int, str] = {}
MAX_CAPTION_CHARS = 1024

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
                "properties": {
                    "text": {
                        "type": "string",
                        "description": "Postning to'liq matni, Markdown formatida (**qalin**, *kursiv*, [havola](url), > iqtibos, ||spoiler||, emoji)",
                    },
                    "attach_photo": {
                        "type": "boolean",
                        "description": "Foydalanuvchi suhbatda yuborgan oxirgi rasmni postga biriktirish (u rasm bilan post so'rasa true)",
                    },
                    "buttons": {
                        "type": "array",
                        "description": "Post ostidagi havola tugmalari (ixtiyoriy), masalan [{text: 'Saytga o'tish', url: 'https://...'}]",
                        "items": {
                            "type": "object",
                            "properties": {"text": {"type": "string"}, "url": {"type": "string"}},
                            "required": ["text", "url"],
                        },
                    },
                    "publish_at": {
                        "type": "string",
                        "description": (
                            "Post chiqadigan vaqt, YYYY-MM-DD HH:MM, Toshkent vaqti. Faqat foydalanuvchi "
                            "vaqt aytgan bo'lsa ber."
                        ),
                    },
                },
                "required": ["text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "channel_stats",
            "description": (
                "Kanal bo'yicha umumiy statistika hisoboti (jadval bilan): obunachilar, so'nggi postlar ko'rishlari, "
                "o'rtacha ko'rish, butun arxiv bo'yicha eng ko'p ko'rilgan postlar. Faqat umumiy statistika "
                "so'ralganda ishlat; bitta aniq savol uchun read_my_channel yetarli."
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
    "Post chiqdi deb hech qachon aytma, faqat qoralama tayyor ekanini ayt. channel_stats ni faqat foydalanuvchi "
    "umumiy statistika/tahlil so'raganda ishlat. Aniq savol (masalan eng ko'p ko'rilgan post) bo'lsa, "
    "read_my_channel bilan topib, faqat shu savolga qisqa javob ber, statistika jadvali va maslahat qo'shma."
)


def url_buttons(buttons: list[dict]) -> list[list[InlineKeyboardButton]]:
    return [[InlineKeyboardButton(text=b["text"], url=b["url"])] for b in buttons]


def keyboard(draft_id: str, buttons: list[dict], publish_at: datetime | None = None) -> InlineKeyboardMarkup:
    if publish_at:
        plan = InlineKeyboardButton(text=f"🕒 {post_time.label(publish_at, post_time.now())} ga qo'yish",
                                    callback_data=f"cs:at:{draft_id}:{int(publish_at.timestamp())}")
    else:
        plan = InlineKeyboardButton(text="🕒 Vaqtini belgilash", callback_data=f"cs:menu:{draft_id}")
    return InlineKeyboardMarkup(
        inline_keyboard=url_buttons(buttons)
        + ([[plan]] if publish_at else [])  # vaqt aytilgan bo'lsa, asosiy tugma birinchi turadi
        + [
            [
                InlineKeyboardButton(text="✅ Hozir chiqarish" if publish_at else "✅ Kanalga chiqarish", callback_data=f"pub:{draft_id}"),
                InlineKeyboardButton(text="❌ Bekor qilish", callback_data=f"cancel:{draft_id}"),
            ]
        ]
        + ([] if publish_at else [[plan]])
    )


def _clean_buttons(raw) -> list[dict]:
    out = []
    for b in raw or []:
        if not isinstance(b, dict):
            continue
        text, url = str(b.get("text", "")).strip(), str(b.get("url", "")).strip()
        if text and url.startswith(("https://", "http://", "tg://")):
            out.append({"text": text[:64], "url": url})
    return out[:6]


async def draft_post(text: str, attach_photo: bool = False, buttons=None, publish_at: str | None = None) -> dict:
    ctx = current.get()
    if ctx is None or ctx.user_id not in OWNER_IDS:
        return {"error": "Kanalni faqat egasi boshqara oladi."}
    text = text.strip()
    if not text:
        return {"error": "Post matni bo'sh."}
    when = post_time.parse(publish_at, post_time.now()) if publish_at else None
    photo = last_photo.get(ctx.user_id) if attach_photo else None
    if attach_photo and not photo:
        return {"error": "Foydalanuvchi hali rasm yubormagan. Avval rasm yuborishini so'ra."}
    limit = MAX_CAPTION_CHARS if photo else MAX_POST_CHARS
    length = formatting.plain_len(formatting.md_to_html(text))
    if length > limit:
        return {"error": f"Post juda uzun ({length} belgi), {limit} dan oshmasin. Qisqartir."}
    return await show_draft({"text": text, "photo": photo, "buttons": _clean_buttons(buttons), "publish_at": when,
                             "user_id": ctx.user_id})


async def show_draft(draft: dict) -> dict:
    ctx = current.get()
    draft_id = uuid.uuid4().hex[:10]
    drafts[draft_id] = draft
    await ctx.bot.send_message(ctx.chat_id, f"📝 Qoralama ({CHANNEL_ID} uchun). Kanalda xuddi shunday ko'rinadi:")
    await formatting.send_rich(ctx.bot, ctx.chat_id, draft["text"], photo=draft["photo"],
                               reply_markup=keyboard(draft_id, draft["buttons"], draft["publish_at"]))
    if draft["publish_at"]:
        return {"status": f"Qoralama ko'rsatildi. Hali rejaga tushmagan: {post_time.stamp(draft['publish_at'])} da "
                          "chiqishi uchun foydalanuvchi 🕒 tugmasini bosishi kerak."}
    return {"status": "Qoralama foydalanuvchiga tugmalar bilan ko'rsatildi. Hali chiqarilmagan."}


async def compute_stats(bot: Bot, posts: int = 20) -> dict:
    chat = await bot.get_chat(CHANNEL_ID)
    result = {
        "title": chat.title,
        "username": chat.username,
        "subscribers": await bot.get_chat_member_count(CHANNEL_ID),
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
        # Eng ko'p ko'rilganlar — butun arxivdan (faqat so'nggi postlardan emas)
        top = await channel_archive.top_posts(5)
        if top:
            result["top_posts_scope"] = f"butun kanal ({await channel_archive.total()} ta post)"
        else:
            top = sorted(items, key=lambda p: p["views"] or 0, reverse=True)[:5]
            result["top_posts_scope"] = f"so'nggi {len(items)} ta post"
        result["top_posts"] = [
            {"url": p["url"], "views": p["views"], "date": p["date"], "text": (p["text"] or "")[:150]} for p in top
        ]
        # Grafik uchun: eskidan yangiga
        result["series"] = [{"date": p["date"], "views": p["views"]} for p in reversed(items) if p["views"] is not None]
    else:
        result["note"] = (
            "Kanal yopiq (username yo'q), shuning uchun postlar ko'rishlari mavjud emas. "
            "Bot faqat obunachilar sonini ko'ra oladi."
        )
    result["limits"] = "Telegram botlarga to'liq statistikani (o'sish grafigi, manbalar) bermaydi."
    return result


async def stats(posts: int = 20) -> dict:
    ctx = current.get()
    if ctx is None or ctx.user_id not in OWNER_IDS:
        return {"error": "Kanal statistikasini faqat egasi ko'ra oladi."}
    result = await compute_stats(ctx.bot, posts)
    # Shaxsiy chatda jadval va grafikli statistikani darhol ko'rsatamiz
    if ctx.chat_id == ctx.user_id:
        await stats_text.send(ctx.bot, ctx.chat_id, result)
        result["shown"] = (
            "Statistika (jadval) foydalanuvchiga allaqachon ko'rsatildi. Raqamlarni va jadvalni takrorlama. "
            "Agar foydalanuvchi tahlil yoki maslahat so'ragan bo'lsa, 2-3 jumlada ber; aks holda bir jumla "
            "bilan yakunla yoki umuman qo'shimcha yozma."
        )
    result.pop("series", None)
    return result


async def run_tool(name: str, arguments: str) -> str:
    try:
        args = json.loads(arguments or "{}")
        if name == "draft_channel_post":
            result = await draft_post(str(args["text"]), bool(args.get("attach_photo")), args.get("buttons"),
                                      args.get("publish_at"))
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
    draft = drafts.pop(draft_id, None)
    if draft is None:
        await query.answer("Bu qoralama eskirgan. Qaytadan so'rang.", show_alert=True)
        await query.message.edit_reply_markup(reply_markup=None)
        return

    if action == "cancel":
        await query.message.edit_reply_markup(reply_markup=None)
        await query.answer("Bekor qilindi")
        await query.message.reply("❌ Bekor qilindi, kanalga chiqmadi.")
        return

    try:
        markup = InlineKeyboardMarkup(inline_keyboard=url_buttons(draft["buttons"])) if draft["buttons"] else None
        sent = await formatting.send_rich(bot, CHANNEL_ID, draft["text"], reply_markup=markup, photo=draft["photo"])
    except Exception as e:  # noqa: BLE001
        drafts[draft_id] = draft  # qayta urinish mumkin bo'lsin
        log.exception("Kanalga yuborib bo'lmadi")
        await query.answer("Xato", show_alert=True)
        await query.message.reply(f"Kanalga chiqarib bo'lmadi: {e}\nBot kanalda admin ekanini tekshiring.")
        return

    await query.message.edit_reply_markup(reply_markup=None)
    await query.answer("Chiqarildi!")
    link = f"https://t.me/{sent.chat.username}/{sent.message_id}" if sent.chat.username else ""
    await query.message.reply(f"✅ Kanalga chiqdi. {link}".strip())
