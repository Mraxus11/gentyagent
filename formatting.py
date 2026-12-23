"""Markdown -> Telegram HTML.

Model odatda Markdown yozadi (**qalin**, `kod`, [havola](url) ...). Telegram esa faqat
cheklangan HTML ni tushunadi. Bu modul matnni xavfsiz HTML ga aylantiradi: avval hamma narsa
escape qilinadi, keyin faqat ruxsat etilgan teglar qo'yiladi, shuning uchun noto'g'ri teg chiqmaydi.

Qo'llanadi: **qalin**, *kursiv* / _kursiv_, __tagiga chizilgan__, ~~o'chirilgan~~, ||spoiler||,
`kod`, ```kod bloki```, [matn](https://url), "> iqtibos", "# sarlavha" (qalin bo'ladi),
"- ro'yxat" (• bo'ladi).
"""

import html
import logging
import os
import re

log = logging.getLogger("genty.format")

# Telegram rich messages (Bot API 10.1). false qilsangiz, oddiy HTML xabarlar ishlatiladi.
RICH_MESSAGES = os.getenv("RICH_MESSAGES", "true").lower() not in ("0", "false", "no")

TELEGRAM_LIMIT = 4096

_CODE_BLOCK = re.compile(r"```[ \t]*([\w+#.-]*)[ \t]*\n?(.*?)```", re.S)
_INLINE_CODE = re.compile(r"`([^`\n]+)`")
_LINK = re.compile(r"\[([^\]\n]+)\]\((https?://[^)\s]+)\)")
_BOLD = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*", re.S)
_UNDERLINE = re.compile(r"(?<!\w)__(?=\S)(.+?)(?<=\S)__(?!\w)", re.S)
_ITALIC_STAR = re.compile(r"(?<![\w*])\*(?=[^\s*])([^*\n]+?)(?<=\S)\*(?![\w*])")
_ITALIC_UND = re.compile(r"(?<![\w_])_(?=[^\s_])([^_\n]+?)(?<=\S)_(?![\w_])")
_STRIKE = re.compile(r"~~(?=\S)(.+?)(?<=\S)~~", re.S)
_SPOILER = re.compile(r"\|\|(?=\S)(.+?)(?<=\S)\|\|", re.S)
_HEADING = re.compile(r"^#{1,6}[ \t]+(.+?)[ \t]*#*$", re.M)
_BULLET = re.compile(r"^([ \t]*)[-*+][ \t]+", re.M)
_HR = re.compile(r"^[ \t]*([-*_])(?:[ \t]*\1){2,}[ \t]*$", re.M)
_TAG = re.compile(r"<[^>]+>")


def md_to_html(text: str) -> str:
    if not text:
        return ""
    placeholders: list[str] = []

    def hold(fragment: str) -> str:
        placeholders.append(fragment)
        return f"\x00{len(placeholders) - 1}\x00"

    # 1) Kod bloklari va inline kod ichida formatlash ishlamasligi uchun ularni chetga olamiz
    def code_block(m: re.Match) -> str:
        lang, code = m.group(1), m.group(2).rstrip("\n")
        body = html.escape(code, quote=False)
        if lang:
            return hold(f'<pre><code class="language-{html.escape(lang)}">{body}</code></pre>')
        return hold(f"<pre>{body}</pre>")

    text = _CODE_BLOCK.sub(code_block, text)
    text = _INLINE_CODE.sub(lambda m: hold(f"<code>{html.escape(m.group(1), quote=False)}</code>"), text)

    # 2a) Premium emoji: ![🔥](tg://emoji?id=123) -> <tg-emoji>
    text = re.sub(
        r"!\[([^\]\n]{1,16})\]\(tg://emoji\?id=(\d+)\)",
        lambda m: hold(f'<tg-emoji emoji-id="{m.group(2)}">') + m.group(1) + hold("</tg-emoji>"),
        text,
    )

    # 2) Havolalar (URL ichida * yoki _ bo'lsa buzilmasin)
    def link(m: re.Match) -> str:
        label = html.escape(m.group(1), quote=False)
        url = html.escape(m.group(2), quote=True)
        return hold(f'<a href="{url}">') + label + hold("</a>")

    text = _LINK.sub(link, text)

    # 3) Qolgan hamma narsani escape qilamiz
    text = html.escape(text, quote=False)

    # 4) Qator darajasidagi formatlar
    text = _HR.sub("", text)
    text = _HEADING.sub(lambda m: f"<b>{m.group(1)}</b>", text)
    text = _BULLET.sub(lambda m: f"{m.group(1)}• ", text)
    text = _blockquotes(text)

    # 5) Ichki formatlar
    text = _BOLD.sub(r"<b>\1</b>", text)
    text = _UNDERLINE.sub(r"<u>\1</u>", text)
    text = _STRIKE.sub(r"<s>\1</s>", text)
    text = _SPOILER.sub(r"<tg-spoiler>\1</tg-spoiler>", text)
    text = _ITALIC_STAR.sub(r"<i>\1</i>", text)
    text = _ITALIC_UND.sub(r"<i>\1</i>", text)

    # 6) Chetga olinganlarni qaytaramiz
    text = re.sub(r"\x00(\d+)\x00", lambda m: placeholders[int(m.group(1))], text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _blockquotes(text: str) -> str:
    """'&gt; ' bilan boshlanuvchi ketma-ket qatorlarni <blockquote> ga o'raydi (escape'dan keyin)."""
    out, quote = [], []
    for line in text.split("\n"):
        m = re.match(r"^&gt;[ \t]?(.*)$", line)
        if m:
            quote.append(m.group(1))
            continue
        if quote:
            out.append("<blockquote>" + "\n".join(quote) + "</blockquote>")
            quote = []
        out.append(line)
    if quote:
        out.append("<blockquote>" + "\n".join(quote) + "</blockquote>")
    return "\n".join(out)


def html_to_plain(text: str) -> str:
    """HTML yuborib bo'lmasa, zaxira uchun oddiy matn."""
    return html.unescape(_TAG.sub("", text))


def plain_len(html_text: str) -> int:
    """Telegram limiti teglarsiz matn uzunligi bo'yicha hisoblanadi."""
    return len(html_to_plain(html_text))


def split_markdown(text: str, limit: int = 3500) -> list[str]:
    """Markdown matnni bo'laklarga ajratadi (HTML ga o'girishdan oldin, teglar buzilmasligi uchun).

    Kod bloklari o'rtasidan kesmaslikka harakat qiladi; limit 4096 dan kichik, chunki
    HTML teglari qo'shiladi.
    """
    if len(text) <= limit:
        return [text]
    parts, current = [], ""
    for para in re.split(r"(\n\n)", text):
        if len(current) + len(para) <= limit:
            current += para
            continue
        if current.strip():
            parts.append(current)
        current = ""
        while len(para) > limit:  # juda uzun bitta paragraf
            cut = para.rfind("\n", 0, limit)
            if cut < limit // 2:
                cut = para.rfind(" ", 0, limit)
            if cut <= 0:
                cut = limit
            parts.append(para[:cut])
            para = para[cut:].lstrip()
        current = para
    if current.strip():
        parts.append(current)
    # Kesilgan kod blokini yopib/ochib qo'yamiz
    fixed, open_fence = [], False
    for p in parts:
        if open_fence:
            p = "```\n" + p
        if p.count("```") % 2 == 1:
            p += "\n```"
            open_fence = True
        else:
            open_fence = False
        fixed.append(p)
    return fixed


async def send_rich(bot, chat_id, md_text: str, reply_markup=None, photo: str | None = None, reply_to: int | None = None):
    """Markdown matnni eng boy ko'rinishda yuboradi, xato bo'lsa soddaroq usulga o'tadi:

    1) Telegram "rich message" (Bot API 10.1+): sarlavha, jadval, ro'yxat, iqtibos, premium emoji;
    2) oddiy xabar + HTML formatlash (premium emoji bilan);
    3) premium emojisiz HTML;  4) oddiy matn.
    photo berilsa, rasm + izoh (caption, 1024 belgigacha) sifatida yuboriladi.
    """
    from aiogram.enums import ParseMode
    from aiogram.exceptions import TelegramBadRequest
    from aiogram.types import InputRichMessage

    import premium_emoji

    from aiogram.types import ReplyParameters

    md_text = md_text or "..."
    rich_md = premium_emoji.apply(md_text)
    reply = ReplyParameters(message_id=reply_to, allow_sending_without_reply=True) if reply_to else None

    if photo:
        for variant in (rich_md, md_text):
            try:
                return await bot.send_photo(chat_id, photo, caption=md_to_html(variant) or None,
                                            parse_mode=ParseMode.HTML, reply_markup=reply_markup)
            except TelegramBadRequest as e:
                log.warning("Rasmli post HTML xatosi: %s", e)
        return await bot.send_photo(chat_id, photo, caption=html_to_plain(md_to_html(md_text)) or None,
                                    reply_markup=reply_markup)

    if RICH_MESSAGES:
        try:
            return await bot.send_rich_message(
                chat_id=chat_id, rich_message=InputRichMessage(markdown=rich_md), reply_markup=reply_markup,
                reply_parameters=reply,
            )
        except TelegramBadRequest as e:
            log.warning("Rich message yuborilmadi, HTML ga o'tiladi: %s", e)

    sent = None
    chunks = split_markdown(rich_md) or [""]
    for i, chunk in enumerate(chunks):
        markup = reply_markup if i == len(chunks) - 1 else None
        for body in (md_to_html(chunk), md_to_html(premium_emoji.strip(chunk))):
            try:
                sent = await bot.send_message(chat_id, body or "...", parse_mode=ParseMode.HTML, reply_markup=markup,
                                              reply_parameters=reply if i == 0 else None)
                break
            except TelegramBadRequest as e:
                log.warning("HTML xatosi: %s", e)
        else:
            sent = await bot.send_message(
                chat_id, html_to_plain(md_to_html(premium_emoji.strip(chunk)))[:TELEGRAM_LIMIT] or "...",
                reply_markup=markup, reply_parameters=reply if i == 0 else None,
            )
    return sent


def rich_plain_text(obj, limit: int = 1500) -> str:
    """Rich message (bloklar daraxti) ichidagi barcha matnlarni oddiy matn qilib yig'adi."""
    out: list[str] = []

    def walk(x):
        if isinstance(x, str):
            out.append(x)
        elif isinstance(x, dict):
            for k, v in x.items():
                if k in ("text", "texts", "blocks", "items", "cells", "caption", "credit") or isinstance(v, (list, dict)):
                    walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)

    data = obj.model_dump(exclude_none=True) if hasattr(obj, "model_dump") else obj
    walk(data)
    return " ".join(t.strip() for t in out if t and t.strip() and not t.startswith(("http", "tg://")))[:limit]


STREAMING = os.getenv("STREAMING", "true").lower() not in ("0", "false", "no")

TOOL_STATUS = {
    "web_search": "🔎 Ishonchli saytlardan qidirilmoqda...",
    "open_page": "📄 Sahifa o'qilmoqda...",
    "read_telegram_channel": "📡 Kanal postlari o'qilmoqda...",
    "read_my_channel": "📚 Kanal arxivi o'qilmoqda...",
    "find_telegram_channels": "🔭 Kanallar qidirilmoqda...",
    "channel_stats": "📊 Statistika yig'ilmoqda...",
    "draft_channel_post": "✍️ Post tayyorlanmoqda...",
    "channel_schedule": "🕒 Postlar rejasi ochilmoqda...",
    "planner_edit": "🗓 Reja yangilanmoqda...",
    "planner_split": "🎯 Maqsad bo'linmoqda...",
    "planner_reminders": "⏰ Eslatmalar sozlanmoqda...",
    "planner_history": "🗓 Reja o'qilmoqda...",
}


class Drafter:
    """Javobni yozilish jarayonida ko'rsatadi (Bot API 10.1: sendRichMessageDraft).

    Faqat shaxsiy chatda ishlaydi. Qoralama vaqtinchalik: yakuniy javob baribir send_rich bilan yuboriladi.
    Xato bo'lsa jim o'tkazib yuboradi (chala Markdown ba'zan qabul qilinmaydi).
    """

    INTERVAL = 0.8

    def __init__(self, bot, chat_id: int):
        import random

        self.bot = bot
        self.chat_id = chat_id
        self.draft_id = random.randint(1, 2**31 - 1)
        self.enabled = True
        self.failures = 0
        self._last = 0.0
        self._shown = ""

    async def thinking(self, text: str = "O'ylanmoqda…") -> None:
        """"Thinking…" bloki (faqat qoralamada ishlaydi): animatsiyali o'ylash/jarayon ko'rsatkichi."""
        from aiogram.types import InputRichBlockThinking

        await self._send(f"<thinking>{text}", {"blocks": [InputRichBlockThinking(text=text)]}, force=True)

    async def update(self, md_text: str, force: bool = False) -> None:
        import premium_emoji

        md_text = md_text.strip()
        if md_text:
            await self._send(md_text, {"markdown": premium_emoji.apply(md_text)}, force)

    async def _send(self, key: str, payload: dict, force: bool = False) -> None:
        import time

        from aiogram.exceptions import TelegramBadRequest
        from aiogram.types import InputRichMessage

        if not self.enabled or key == self._shown:
            return
        now = time.monotonic()
        if not force and now - self._last < self.INTERVAL:
            return
        self._last = now
        try:
            await self.bot.send_rich_message_draft(
                chat_id=self.chat_id,
                draft_id=self.draft_id,
                rich_message=InputRichMessage(**payload),
            )
            self._shown = key
            self.failures = 0
        except TelegramBadRequest as e:
            # Chala formatlash (yopilmagan ** yoki $) — keyingi bo'lakda o'tib ketadi
            self.failures += 1
            log.debug("Qoralama yuborilmadi: %s", e)
        except Exception as e:  # noqa: BLE001
            self.failures += 3
            log.warning("Qoralama xatosi: %s", e)
        if self.failures >= 6:
            self.enabled = False

    async def status(self, tool_names: list[str]) -> None:
        labels = list(dict.fromkeys(TOOL_STATUS.get(n, "⚙️ Ishlanmoqda...") for n in tool_names))
        await self.thinking(" ".join(labels))
