"""Inline rejim (@gentyagent savol — istalgan chatda) va guest rejim (Bot API 10.5).

Inline: foydalanuvchi "@gentyagent savol" yozadi -> bitta natija chiqadi -> tanlanganda chatga
"⏳" xabari tushadi -> bot javobni tayyorlab, o'sha xabarni tahrirlaydi (chosen_inline_result).
Guest: bot a'zo bo'lmagan chatda "@gentyagent savol" deb yozilsa, guest_message keladi ->
answerGuestQuery bilan "⏳" xabari joylanadi -> javob tayyor bo'lgach tahrirlanadi.

Ikkala rejimda ham Instagram/Pinterest havolasi bo'lsa, fayl yuklab beriladi (bitta media).
Sozlamalar (inline, guest, chosen natijalar) ishga tushganda setMySettings bilan yoqiladi,
BotFather'da qo'lda yoqish shart emas.
"""

import asyncio
import logging
import os
import re
import shutil
import tempfile
import uuid
from pathlib import Path

from aiogram import Bot, F, Router
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import (
    CallbackQuery,
    ChosenInlineResult,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InlineQuery,
    InlineQueryResultArticle,
    InputMediaDocument,
    InputMediaPhoto,
    InputMediaVideo,
    InputRichMessage,
    InputTextMessageContent,
    Message,
)

import downloader
import formatting
import premium_emoji

log = logging.getLogger("genty.inline")

ENABLED = os.getenv("INLINE_MODE", "true").lower() not in ("0", "false", "no", "off")
GUEST = os.getenv("GUEST_MODE", "true").lower() not in ("0", "false", "no", "off")
# "allowed" — faqat ALLOWED_USER_IDS dagilar; "all" — hamma foydalana oladi
ACCESS = os.getenv("INLINE_ACCESS", "allowed").lower()
PLACEHOLDER = os.getenv("INLINE_PLACEHOLDER", "Savol yozing yoki havola qo'ying…")
MAX_QUERY = 256  # inline so'rov uzunligi Telegram limiti

router = Router(name="inline")

# bot.py setup() orqali beradi (aylanma importdan qochish uchun)
_ask = None
_allowed = None
_incoming_text = None
_owner_id: int | None = None
_me_username = ""
_pending: dict[str, str] = {}  # result_id -> so'rov matni
_jobs: set[asyncio.Task] = set()

WAIT = "⏳ Javob yozilmoqda…"
WAIT_DL = "⏳ Yuklanmoqda…"


def _can_use(user_id: int | None) -> bool:
    if user_id is None:
        return False
    return ACCESS == "all" or (_allowed is not None and _allowed(user_id))


def _wait_markup() -> InlineKeyboardMarkup:
    # Tugmasiz inline xabar uchun Telegram inline_message_id bermaydi, shuning uchun tugma shart
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="⏳", callback_data="inl:wait")]])


def _spawn(coro) -> None:
    task = asyncio.create_task(coro)
    _jobs.add(task)
    task.add_done_callback(_jobs.discard)


async def setup(bot: Bot, ask, allowed, incoming_text, owner_id: int | None) -> None:
    global _ask, _allowed, _incoming_text, _owner_id, _me_username
    _ask, _allowed, _incoming_text, _owner_id = ask, allowed, incoming_text, owner_id
    try:
        _me_username = (await bot.get_me()).username or ""
    except Exception:  # noqa: BLE001
        pass
    if not (ENABLED or GUEST):
        return
    # Alohida chaqiramiz: biri rad etilsa (masalan guest), ikkinchisi baribir yoqilsin
    if ENABLED:
        try:
            await bot.set_my_settings(
                supports_inline_queries=True,
                inline_query_placeholder=PLACEHOLDER,
                # Har bir tanlangan natija kelishi kerak: javob shu orqali yoziladi
                inline_feedback_share_denominator=1,
            )
            log.info("Inline rejim yoqildi (ruxsat: %s)", ACCESS)
        except Exception as e:  # noqa: BLE001
            log.warning("Inline rejim yoqilmadi (BotFather: /setinline, /setinlinefeedback): %s", e)
    if GUEST:
        try:
            await bot.set_my_settings(supports_guest_queries=True)
            log.info("Guest rejim yoqildi")
        except Exception as e:  # noqa: BLE001
            # BOT_GUESTCHAT_FRAGMENT_USERNAME_REQUIRED: guest uchun botda Fragment'dan olingan
            # kolleksion username bo'lishi kerak
            log.warning("Guest rejim yoqilmadi: %s", e)


# ---------- javobni inline xabarga yozish ----------

async def _edit_text(bot: Bot, inline_id: str, md_text: str) -> None:
    md_text = (md_text or "...").strip()
    rich_md = premium_emoji.apply(md_text)
    attempts = [
        {"rich_message": InputRichMessage(markdown=rich_md)} if formatting.RICH_MESSAGES else None,
        {"text": formatting.md_to_html(md_text)[:4096], "parse_mode": ParseMode.HTML},
        {"text": formatting.html_to_plain(formatting.md_to_html(md_text))[:4096] or "..."},
    ]
    for kw in filter(None, attempts):
        try:
            await bot.edit_message_text(inline_message_id=inline_id, reply_markup=None, **kw)
            return
        except TelegramBadRequest as e:
            if "not modified" in str(e):
                return
            log.warning("Inline xabarni tahrirlab bo'lmadi: %s", e)


async def _answer_into(bot: Bot, inline_id: str, text: str, show_question: bool = False) -> None:
    try:
        answer = await _ask(text)
        if show_question:  # inline'da savol ko'rinmaydi, shuning uchun iqtibos qilib qo'yamiz
            answer = "> " + text.replace("\n", " ")[:300] + "\n\n" + answer
    except Exception:  # noqa: BLE001
        log.exception("Inline AI xatosi")
        answer = "Kechirasiz, hozir javob bera olmadim. Keyinroq urinib ko'ring."
    await _edit_text(bot, inline_id, answer)


async def _media_into(bot: Bot, inline_id: str, url: str, user_id: int) -> None:
    """Faylni yuklab, Telegram'ga bir marta yuklaymiz (file_id olish uchun), keyin inline xabarni
    shu media bilan almashtiramiz. Inline xabarga to'g'ridan-to'g'ri fayl yuklab bo'lmaydi."""
    workdir = Path(tempfile.mkdtemp(prefix="genty-inl-"))
    try:
        async with downloader._sem:
            media = await downloader.fetch_with_timeout(url, workdir)
        if not media:
            raise downloader.DownloadError("Fayl topilmadi.")
        m = media[0]
        caption = f"+{len(media) - 1} ta fayl: to'liq olish uchun havolani botga yuboring" if len(media) > 1 else None
        sent = None
        for chat_id in dict.fromkeys(filter(None, (user_id, _owner_id))):
            try:
                if m.kind == "video":
                    sent = await bot.send_video(chat_id, FSInputFile(m.path), width=m.width, height=m.height,
                                                duration=m.duration, supports_streaming=True,
                                                disable_notification=True)
                    item = InputMediaVideo(media=sent.video.file_id, caption=caption, width=m.width,
                                           height=m.height, duration=m.duration, supports_streaming=True)
                elif m.kind == "photo":
                    sent = await bot.send_photo(chat_id, FSInputFile(m.path), disable_notification=True)
                    item = InputMediaPhoto(media=sent.photo[-1].file_id, caption=caption)
                else:
                    sent = await bot.send_document(chat_id, FSInputFile(m.path), disable_notification=True)
                    item = InputMediaDocument(media=sent.document.file_id, caption=caption)
                break
            except TelegramBadRequest as e:  # foydalanuvchi botni boshlamagan bo'lsa — egasiga
                log.info("Vaqtinchalik yuklash %s ga bo'lmadi: %s", chat_id, e)
                sent = None
        if sent is None:
            await _edit_text(bot, inline_id, f"❌ Yuklab bo'lmadi. Avval @{_me_username} ni ishga tushiring.")
            return
        try:
            await bot.edit_message_media(inline_message_id=inline_id, media=item, reply_markup=None)
        finally:
            try:
                await sent.delete()
            except Exception:  # noqa: BLE001
                pass
    except downloader.DownloadError as e:
        await _edit_text(bot, inline_id, f"❌ {e}")
    except Exception:  # noqa: BLE001
        log.exception("Inline yuklash xatosi: %s", url)
        await _edit_text(bot, inline_id, "❌ Yuklab bo'lmadi.")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _download_url(text: str) -> str | None:
    if not downloader.ENABLED:
        return None
    urls = downloader.find_urls(text)
    if not urls:
        return None
    rest = downloader.URL_RE.sub("", text)
    if "?" in rest and not downloader.KEYWORDS.search(rest):
        return None  # havola haqida savol — AI javob beradi
    return urls[0]


# ---------- inline rejim ----------

@router.inline_query()
async def on_inline_query(query: InlineQuery) -> None:
    if not ENABLED:
        return
    text = (query.query or "").strip()
    if not _can_use(query.from_user.id):
        await query.answer([
            InlineQueryResultArticle(
                id="locked", title="🔒 Bu shaxsiy bot",
                input_message_content=InputTextMessageContent(message_text="🔒 Bu shaxsiy bot."),
            )
        ], cache_time=60, is_personal=True)
        return
    if not text:
        await query.answer([
            InlineQueryResultArticle(
                id="help", title="Savol yozing",
                description="Masalan: dollar kursi qancha? yoki Instagram/Pinterest havolasi",
                input_message_content=InputTextMessageContent(
                    message_text=f"🤖 @{_me_username} — istalgan chatda: @{_me_username} savol"),
            )
        ], cache_time=300, is_personal=True)
        return

    url = _download_url(text)
    rid = uuid.uuid4().hex
    _pending[rid] = text
    if len(_pending) > 500:  # eski tanlanmagan so'rovlarni tozalaymiz
        for k in list(_pending)[:250]:
            _pending.pop(k, None)
    if url:
        title, desc, wait = "📥 Yuklab yuborish", url, WAIT_DL
    else:
        title, desc, wait = "🤖 Javob olish", text[:100], WAIT
    await query.answer([
        InlineQueryResultArticle(
            id=rid, title=title, description=desc,
            input_message_content=InputTextMessageContent(message_text=f"❓ {text}\n\n{wait}"),
            reply_markup=_wait_markup(),
        )
    ], cache_time=0, is_personal=True)


@router.chosen_inline_result()
async def on_chosen(result: ChosenInlineResult, bot: Bot) -> None:
    if not result.inline_message_id or not _can_use(result.from_user.id):
        return
    text = _pending.pop(result.result_id, None) or (result.query or "").strip()
    if not text:
        return
    url = _download_url(text)
    if url:
        _spawn(_media_into(bot, result.inline_message_id, url, result.from_user.id))
    else:
        _spawn(_answer_into(bot, result.inline_message_id, text, show_question=True))


@router.callback_query(F.data == "inl:wait")
async def on_wait_button(call: CallbackQuery) -> None:
    await call.answer("Javob tayyorlanmoqda…")


# ---------- guest rejim ----------

def _strip_mention(text: str) -> str:
    if _me_username:
        text = re.sub(rf"@{re.escape(_me_username)}\b", "", text, flags=re.I)
    return text.strip()


@router.guest_message()
async def on_guest(message: Message, bot: Bot) -> None:
    if not GUEST or not message.guest_query_id:
        return
    user_id = message.from_user.id if message.from_user else None
    if not _can_use(user_id):
        await _answer_guest(bot, message.guest_query_id, "🔒 Bu shaxsiy bot.", wait=False)
        return
    raw = downloader.message_text(message)
    question = _strip_mention(_incoming_text(message) if _incoming_text else raw)
    url = _download_url(_strip_mention(raw))
    if not url and message.reply_to_message is not None:  # havolali xabarga javoban chaqirilgan
        url = _download_url(downloader.message_text(message.reply_to_message))
        if url and _strip_mention(raw) and "?" in raw:
            url = None
    if not question and not url:
        question = "Salom"
    inline_id = await _answer_guest(bot, message.guest_query_id, WAIT_DL if url else WAIT)
    if not inline_id:
        return
    if url:
        _spawn(_media_into(bot, inline_id, url, user_id))
    else:
        _spawn(_answer_into(bot, inline_id, question))


async def _answer_guest(bot: Bot, query_id: str, text: str, wait: bool = True) -> str | None:
    try:
        sent = await bot.answer_guest_query(
            guest_query_id=query_id,
            result=InlineQueryResultArticle(
                id=uuid.uuid4().hex, title="Genty",
                input_message_content=InputTextMessageContent(message_text=text),
                reply_markup=_wait_markup() if wait else None,
            ),
        )
        return sent.inline_message_id
    except Exception as e:  # noqa: BLE001
        log.warning("Guest so'roviga javob berilmadi: %s", e)
        return None
