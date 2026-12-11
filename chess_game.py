"""Bot bilan shaxmat: taxta inline tugmalar ko'rinishida, bir xabar ichida yangilanib boradi.

Donani bosing (ko'k bo'ladi), keyin boradigan katakni bosing: "•" — bo'sh katak, qizil — urish.
Bot (Genty) javob yurishini o'zi qiladi. O'yin holati xotirada saqlanadi.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from collections import defaultdict
from dataclasses import dataclass, field

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

import chess_engine as ce

log = logging.getLogger("genty.chess")
router = Router()

DEPTH = int(os.getenv("CHESS_DEPTH", "3"))
ALLOWED = {int(x) for x in os.getenv("ALLOWED_USER_IDS", "").replace(" ", "").split(",") if x}

SYMBOL = {
    "K": "♔", "Q": "♕", "R": "♖", "B": "♗", "N": "♘", "P": "♙",
    "k": "♚", "q": "♛", "r": "♜", "b": "♝", "n": "♞", "p": "♟",
}
EMPTY = "·"


@dataclass
class Game:
    pos: ce.Position
    user_white: bool
    chat_id: int
    message_id: int | None = None
    selected: int | None = None
    history: list[str] = field(default_factory=list)
    last: ce.Move | None = None
    result: str | None = None
    thinking: bool = False


games: dict[int, Game] = {}
locks: defaultdict[int, asyncio.Lock] = defaultdict(asyncio.Lock)


def allowed(user_id: int) -> bool:
    return not ALLOWED or user_id in ALLOWED


def _targets(g: Game) -> dict[int, ce.Move]:
    if g.selected is None:
        return {}
    out = {}
    for m in g.pos.legal_moves():
        if m.frm == g.selected and (m.promo in (None, "q")):  # o'zgarishda avtomatik farzin
            out[m.to] = m
    return out


def keyboard(g: Game) -> InlineKeyboardMarkup:
    targets = _targets(g)
    rows = []
    ranks = range(7, -1, -1) if g.user_white else range(8)
    files = range(8) if g.user_white else range(7, -1, -1)
    for r in ranks:
        row = []
        for f in files:
            s = r * 8 + f
            p = g.pos.board[s]
            text = SYMBOL.get(p, EMPTY)
            style = None
            if s == g.selected:
                style = "primary"
            elif s in targets:
                if p == ".":
                    text = "•"
                    style = "success"
                else:
                    style = "danger"
            elif g.last and s in (g.last.frm, g.last.to) and g.selected is None:
                style = "success" if p != "." else None
            row.append(InlineKeyboardButton(text=text, callback_data=f"ch:{s}", style=style))
        rows.append(row)
    if g.result:
        rows.append([InlineKeyboardButton(text="🔄 Yangi o'yin", callback_data="ch:new", style="primary")])
    else:
        rows.append([
            InlineKeyboardButton(text="🏳 Taslim bo'lish", callback_data="ch:resign", style="danger"),
            InlineKeyboardButton(text="🔄 Yangi o'yin", callback_data="ch:new"),
        ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


RESULT_TEXT = {
    "pat": "🤝 Pat — durang.",
    "durang": "🤝 Durang.",
    "taslim": "🏳 Siz taslim bo'ldingiz. Genty yutdi.",
}


def caption(g: Game) -> str:
    side = "oqlar ♔" if g.user_white else "qoralar ♚"
    lines = [f"♟ <b>Shaxmat</b> — siz {side} bilan o'ynaysiz"]
    if g.history:
        tail = g.history[-6:]
        start = len(g.history) - len(tail)
        moves = []
        for i, mv in enumerate(tail, start):
            moves.append((f"{i // 2 + 1}. " if i % 2 == 0 else "") + mv)
        lines.append("Yurishlar: " + " ".join(moves))
    if g.result:
        if g.result.startswith("mat-"):
            user_won = (g.result == "mat-oq") == g.user_white
            lines.append("🏆 <b>Mat! Siz yutdingiz!</b>" if user_won else "😈 <b>Mat. Genty yutdi.</b>")
        else:
            lines.append(f"<b>{RESULT_TEXT.get(g.result, g.result)}</b>")
    elif g.thinking:
        lines.append("🤔 <i>Genty o'ylayapti…</i>")
    else:
        check = " ⚠️ Sizga shax!" if g.pos.in_check() else ""
        hint = "katakni tanlang" if g.selected is not None else "donani tanlang"
        lines.append(f"👉 Sizning navbatingiz: {hint}.{check}")
    return "\n".join(lines)


async def render(bot: Bot, g: Game) -> None:
    try:
        await bot.edit_message_text(
            chat_id=g.chat_id, message_id=g.message_id, text=caption(g), reply_markup=keyboard(g),
            parse_mode="HTML",
        )
    except TelegramBadRequest as e:
        if "not modified" not in str(e):
            log.warning("Taxtani yangilab bo'lmadi: %s", e)


async def start(bot: Bot, chat_id: int, user_id: int, user_white: bool = True) -> None:
    g = Game(ce.Position.from_fen(), user_white, chat_id)
    games[user_id] = g
    msg = await bot.send_message(chat_id, caption(g), reply_markup=keyboard(g), parse_mode="HTML")
    g.message_id = msg.message_id
    if not user_white:
        await bot_move(bot, g)


async def bot_move(bot: Bot, g: Game) -> None:
    g.thinking = True
    await render(bot, g)
    move = await asyncio.to_thread(ce.best_move, g.pos, DEPTH)
    g.thinking = False
    if move:
        g.history.append(g.pos.san_hint(move))
        g.pos = g.pos.push(move)
        g.last = move
    g.result = g.pos.outcome()
    await render(bot, g)


async def cmd_chess(message: Message, bot: Bot) -> None:
    if not message.from_user or not allowed(message.from_user.id):
        return
    arg = (message.text or "").split(maxsplit=1)[1:]
    user_white = not (arg and arg[0].lower() in ("black", "qora", "qoralar"))
    await start(bot, message.chat.id, message.from_user.id, user_white)


@router.callback_query(F.data.startswith("ch:"))
async def on_tap(query: CallbackQuery, bot: Bot) -> None:
    user_id = query.from_user.id
    g = games.get(user_id)
    data = query.data[3:]
    if not allowed(user_id):
        await query.answer("Ruxsat yo'q.")
        return
    if data == "new":
        await query.answer("Yangi o'yin!")
        await start(bot, query.message.chat.id, user_id, g.user_white if g else True)
        return
    if g is None or query.message is None or query.message.message_id != g.message_id:
        await query.answer("Bu o'yin tugagan. /chess bilan yangisini boshlang.")
        return
    async with locks[user_id]:
        if g.result:
            await query.answer("O'yin tugagan.")
            return
        if data == "resign":
            g.result = "taslim"
            await query.answer()
            await render(bot, g)
            return
        if g.thinking or g.pos.white != g.user_white:
            await query.answer("Genty o'ylayapti, biroz kuting…")
            return
        s = int(data)
        targets = _targets(g)
        if s in targets:
            move = targets[s]
            g.history.append(g.pos.san_hint(move))
            g.pos = g.pos.push(move)
            g.last, g.selected = move, None
            await query.answer()
            g.result = g.pos.outcome()
            if g.result:
                await render(bot, g)
            else:
                await bot_move(bot, g)
            return
        p = g.pos.board[s]
        if p != "." and ce.is_white(p) == g.user_white and any(m.frm == s for m in g.pos.legal_moves()):
            g.selected = s
            await query.answer()
        else:
            g.selected = None
            await query.answer("Bu donaning yurishi yo'q." if p != "." and ce.is_white(p) == g.user_white else "")
        await render(bot, g)


# --- AI uchun vosita: "shaxmat o'ynaymiz" desa, o'yin boshlanadi ---

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "start_chess_game",
            "description": (
                "Foydalanuvchi bilan shaxmat o'yinini boshlaydi: chatga tugmali shaxmat taxtasi yuboriladi, "
                "foydalanuvchi tugmalarni bosib o'ynaydi, bot o'zi javob yurishini qiladi. "
                "Foydalanuvchi shaxmat o'ynamoqchi bo'lsa chaqir."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "color": {"type": "string", "enum": ["white", "black"], "description": "Foydalanuvchi rangi"}
                },
            },
        },
    }
]


async def run_tool(arguments: str) -> str:
    import channel

    ctx = channel.current.get()
    if ctx is None:
        return json.dumps({"error": "Kontekst yo'q"})
    try:
        args = json.loads(arguments or "{}")
    except json.JSONDecodeError:
        args = {}
    await start(ctx.bot, ctx.chat_id, ctx.user_id, args.get("color") != "black")
    return json.dumps({
        "started": True,
        "note": "Taxta chatga yuborildi. Bir-ikki gap bilan omad tila; qoidalarni tushuntirma.",
    }, ensure_ascii=False)
