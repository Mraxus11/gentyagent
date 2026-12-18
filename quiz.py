"""Test (viktorina) yaratish: AI savollarni tuzadi, bot ularni Telegram quiz-so'rovnoma sifatida
birma-bir yuboradi, javoblarni sanaydi va oxirida natijani ko'rsatadi.

Natijadan keyin: "🔁 Qayta ishlash" va (kanal ulangan bo'lsa, egasi uchun) "📤 Kanalga joylash".
Holat xotirada saqlanadi.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import re
import uuid
from dataclasses import dataclass, field

from aiogram import Bot, F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, InputPollOption, PollAnswer

import channel
import formatting

log = logging.getLogger("genty.quiz")
router = Router()

MAX_QUESTIONS = 20


@dataclass
class Quiz:
    id: str
    title: str
    questions: list[dict]
    chat_id: int
    open_period: int | None = None
    idx: int = 0
    answers: dict[int, int] = field(default_factory=dict)  # savol raqami -> tanlangan variant


quizzes: dict[str, Quiz] = {}
active: dict[int, str] = {}  # user_id -> faol test id
last: dict[int, str] = {}  # user_id -> oxirgi boshlangan test id (qayta vaqt bilan boshlash uchun)
polls: dict[str, tuple[int, str, int]] = {}  # poll_id -> (user_id, quiz_id, savol raqami)
# Natija bazaga yozilishi uchun (admin.setup storage.quiz_add ni ulaydi)
result_hook = None
# Saqlash ombori (admin.setup ulaydi): oxirgi test settings jadvalida "last_quiz:<user_id>" kaliti bilan
store = None


def _clip(text: str, n: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1] + "…"


MIN_SECONDS, MAX_SECONDS = 5, 600

# Birlik so'z boshi bo'lsa yetarli ("soniyalik", "sekunddan"); yolg'iz "s" esa faqat alohida ("30s")
_SEC_RE = re.compile(r"(\d{1,4})\s*-?\s*(?:(?:soniya|sekund|sek|секунд|сек|second|sec)|s(?!\w))", re.I)
_MIN_RE = re.compile(r"(\d{1,3})\s*-?\s*(?:daqiqa|minut|мин|minute|min)", re.I)
_AGAIN_RE = re.compile(r"qayta|yana bir|takror|boshqatdan|qaytadan|заново|снова|again", re.I)
_QUIZ_WORDS = re.compile(r"test|viktorina|savol|quiz|тест|викторин", re.I)


def parse_seconds(text: str | None) -> int | None:
    """Foydalanuvchi matnidan har savolga vaqtni topadi: "10 soniyalik", "15 sek", "1 daqiqa"."""
    text = text or ""
    if m := _SEC_RE.search(text):
        sec = int(m.group(1))
    elif m := _MIN_RE.search(text):
        sec = int(m.group(1)) * 60
    else:
        return None
    return max(MIN_SECONDS, min(sec, MAX_SECONDS)) if sec else None


def _to_seconds(value) -> int | None:
    """AI bergan seconds_per_question: son yoki "10" kabi matn bo'lishi mumkin."""
    if isinstance(value, str):
        value = value.strip()
        value = int(value) if value.isdigit() else parse_seconds(value)
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return max(MIN_SECONDS, min(int(value), MAX_SECONDS))
    return None


_TIME_WORDS = re.compile(r"vaqt|soniya|sekund|daqiqa|minut|taymer|timer|секунд|время|таймер", re.I)
DEFAULT_SECONDS = 30


def choose_seconds(ai_value, user_text: str | None) -> int | None:
    """Vaqtni faqat foydalanuvchi joriy xabarida so'ragan bo'lsa qo'yamiz.

    Model vaqtni ba'zan tushirib qoldiradi (unda xabardagi sondan olamiz), ba'zan esa oldingi suhbatdan
    o'zicha qo'shib yuboradi (xabarda vaqt haqida gap bo'lmasa, e'tiborsiz qoldiramiz).
    """
    if (sec := parse_seconds(user_text)) is not None:
        return sec
    if user_text and _TIME_WORDS.search(user_text):  # "vaqtli qilib ber": son aytilmagan
        return _to_seconds(ai_value) or DEFAULT_SECONDS
    return None


def wants_quiz(text: str | None) -> bool:
    """Xabar vaqtli test so'rayaptimi (model vositani chaqirmay "qildim" deb qo'ymasligi uchun)."""
    if not text or not _QUIZ_WORDS.search(text):
        return False
    return parse_seconds(text) is not None or bool(_AGAIN_RE.search(text) or _TIME_WORDS.search(text))


NUDGE = (
    "Foydalanuvchi test so'radi (yoki testni qayta/vaqt bilan yuborishni), lekin sen create_quiz vositasini chaqirmading, "
    "shuning uchun hech qanday test yuborilmadi. Hozir create_quiz ni chaqir: oldingi testni vaqt bilan qayta "
    "boshlash so'ralsa reuse_last=true va seconds_per_question bilan, yangi test bo'lsa savollar bilan. "
    "Vositani chaqirmasdan test tayyor dema."
)


def normalize(raw: list) -> list[dict]:
    """AI bergan savollarni Telegram cheklovlariga moslaydi; yaroqsizlarini tashlab yuboradi."""
    out = []
    for q in raw[:MAX_QUESTIONS]:
        try:
            options = [_clip(o, 100) for o in q["options"] if str(o).strip()][:12]
            correct = int(q["correct"])
        except (KeyError, TypeError, ValueError):
            continue
        if len(options) < 2 or not 0 <= correct < len(options) or len(set(options)) != len(options):
            continue
        expl = _clip(q.get("explanation") or "", 200)
        out.append({"question": _clip(q["question"], 300), "options": options, "correct": correct, "explanation": expl})
    return out


async def send_question(bot: Bot, user_id: int, qz: Quiz) -> None:
    q = qz.questions[qz.idx]
    msg = await bot.send_poll(
        chat_id=qz.chat_id,
        question=_clip(f"{qz.idx + 1}/{len(qz.questions)}. {q['question']}", 300),
        options=[InputPollOption(text=o, text_parse_mode=None) for o in q["options"]],
        type="quiz",
        is_anonymous=False,
        correct_option_ids=[q["correct"]],
        explanation=q["explanation"] or None,
        explanation_parse_mode=None,
        question_parse_mode=None,
        open_period=qz.open_period,
    )
    polls[msg.poll.id] = (user_id, qz.id, qz.idx)
    if qz.open_period:  # vaqt tugasa ham keyingi savolga o'tamiz
        asyncio.create_task(_timeout(bot, user_id, qz, qz.idx, msg.poll.id))


async def _timeout(bot: Bot, user_id: int, qz: Quiz, idx: int, poll_id: str) -> None:
    await asyncio.sleep(qz.open_period + 2)
    if active.get(user_id) == qz.id and qz.idx == idx:
        polls.pop(poll_id, None)
        await _advance(bot, user_id, qz)


async def _advance(bot: Bot, user_id: int, qz: Quiz) -> None:
    qz.idx += 1
    if qz.idx < len(qz.questions):
        await send_question(bot, user_id, qz)
    else:
        await finish(bot, user_id, qz)


def shuffled(questions: list[dict]) -> list[dict]:
    """Variantlarni aralashtiradi: AI to'g'ri javobni ko'pincha bir joyga (1- yoki 2-variant) qo'yadi."""
    out = []
    for q in questions:
        order = list(range(len(q["options"])))
        random.shuffle(order)
        out.append(dict(q, options=[q["options"][i] for i in order], correct=order.index(q["correct"])))
    return out


_COUNT_RE = re.compile(r"\b\d+\s*(?:ta\s*)?(savol|test|question)\w*", re.I)


def fix_title(title: str, count: int) -> str:
    """Sarlavhadagi savol sonini haqiqiysiga moslaydi ("200 savol" -> "20 savol")."""
    return _COUNT_RE.sub(lambda m: f"{count} {m.group(1)}", title)


def stop(user_id: int) -> None:
    """Foydalanuvchining ochiq testini to'xtatadi (keyingi savollar va vaqt hisoblagichi ishlamaydi)."""
    active.pop(user_id, None)


async def start(bot: Bot, chat_id: int, user_id: int, title: str, questions: list[dict],
                open_period: int | None = None, note: str = "") -> Quiz:
    questions = shuffled(questions)  # har safar (qayta ishlashda ham) yangi tartib
    qz = Quiz(uuid.uuid4().hex[:10], _clip(fix_title(title or "Test", len(questions)), 80), questions, chat_id,
              open_period)
    quizzes[qz.id] = qz
    active[user_id] = qz.id
    last[user_id] = qz.id
    if store is not None:
        try:
            await store.setting_set(f"last_quiz:{user_id}", json.dumps(
                {"title": qz.title, "questions": questions, "open_period": open_period}, ensure_ascii=False))
        except Exception:  # noqa: BLE001 — saqlanmasa ham test davom etsin
            log.exception("Oxirgi testni saqlab bo'lmadi")
    timer = f" Har savolga {open_period} soniya." if open_period else ""
    await bot.send_message(chat_id, f"📝 {qz.title}\n{len(questions)} ta savol.{timer}{note} Omad! 🍀")
    await send_question(bot, user_id, qz)
    return qz


def score_of(qz: Quiz) -> int:
    return sum(1 for i, a in qz.answers.items() if a == qz.questions[i]["correct"])


def result_markdown(qz: Quiz) -> str:
    total = len(qz.questions)
    score = score_of(qz)
    pct = round(100 * score / total) if total else 0
    medal = "🏆" if pct >= 90 else "🎉" if pct >= 70 else "👍" if pct >= 50 else "📚"
    lines = [f"## {medal} Natija: {score}/{total} ({pct}%)", "", f"**{qz.title}**", ""]
    wrong = [i for i in range(total) if qz.answers.get(i) != qz.questions[i]["correct"]]
    if wrong:
        lines.append("**Xatolar ustida ishlash:**")
        for i in wrong:
            q = qz.questions[i]
            given = qz.answers.get(i)
            mine = q["options"][given] if given is not None else "javob berilmadi"
            lines.append(f"{i + 1}. {q['question']}\n   ❌ {mine}\n   ✅ **{q['options'][q['correct']]}**")
    else:
        lines.append("Hammasi to'g'ri, zo'r! 💪")
    return "\n".join(lines)


def result_keyboard(qz: Quiz, user_id: int) -> InlineKeyboardMarkup:
    row = [InlineKeyboardButton(text="🔁 Qayta ishlash", callback_data=f"qz:again:{qz.id}")]
    if channel.ENABLED and user_id in channel.OWNER_IDS:
        row.append(InlineKeyboardButton(text="📤 Kanalga joylash", callback_data=f"qz:chan:{qz.id}"))
    return InlineKeyboardMarkup(inline_keyboard=[row])


async def finish(bot: Bot, user_id: int, qz: Quiz) -> None:
    active.pop(user_id, None)
    if result_hook:
        try:
            await result_hook(user_id, qz.title, score_of(qz), len(qz.questions), qz.questions)
        except Exception:  # noqa: BLE001 — natijani saqlash muhim, lekin testni buzmasin
            log.exception("Test natijasini saqlab bo'lmadi")
    await formatting.send_rich(bot, qz.chat_id, result_markdown(qz), reply_markup=result_keyboard(qz, user_id))


@router.poll_answer()
async def on_answer(answer: PollAnswer, bot: Bot) -> None:
    info = polls.pop(answer.poll_id, None)
    if not info or not answer.user or answer.user.id != info[0]:
        return
    user_id, quiz_id, idx = info
    qz = quizzes.get(quiz_id)
    if qz is None or active.get(user_id) != quiz_id or idx != qz.idx:
        return
    if answer.option_ids:
        qz.answers[idx] = answer.option_ids[0]
    await _advance(bot, user_id, qz)


@router.callback_query(F.data.startswith("qz:"))
async def on_button(query: CallbackQuery, bot: Bot) -> None:
    _, action, quiz_id = query.data.split(":", 2)
    qz = quizzes.get(quiz_id)
    user_id = query.from_user.id
    if qz is None:
        await query.answer("Bu test endi mavjud emas (bot qayta ishga tushgan).")
        return
    if action == "again":
        await query.answer("Qaytadan!")
        await start(bot, query.message.chat.id, user_id, qz.title, qz.questions, qz.open_period)
    elif action == "chan":
        if not (channel.ENABLED and user_id in channel.OWNER_IDS):
            await query.answer("Ruxsat yo'q.")
            return
        await query.answer("Kanalga joylanmoqda…")
        await post_to_channel(bot, qz.title, qz.questions)
        await query.message.answer(f"✅ {len(qz.questions)} ta savol {channel.CHANNEL_ID} kanaliga joylandi.")


async def post_to_channel(bot: Bot, title: str, questions: list[dict]) -> None:
    """Testni kanalga anonim quiz-so'rovnomalar sifatida joylaydi (admin paneldan ham chaqiriladi)."""
    await bot.send_message(channel.CHANNEL_ID, f"📝 {title}\nJavobingizni belgilang 👇")
    for i, q in enumerate(shuffled(questions), 1):
        await bot.send_poll(
            chat_id=channel.CHANNEL_ID,
            question=_clip(f"{i}. {q['question']}", 300),
            options=[InputPollOption(text=o, text_parse_mode=None) for o in q["options"]],
            type="quiz",
            is_anonymous=True,  # kanallarda faqat anonim so'rovnoma
            correct_option_ids=[q["correct"]],
            explanation=q.get("explanation") or None,
            explanation_parse_mode=None,
            question_parse_mode=None,
        )
        await asyncio.sleep(0.5)


# --- AI vositasi ---

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "create_quiz",
            "description": (
                "Test (viktorina) yaratadi va foydalanuvchiga Telegram quiz-so'rovnomalari sifatida birma-bir "
                "yuboradi; oxirida natija chiqadi. Foydalanuvchi test, viktorina, savol-javob, bilimini sinash "
                "so'rasa chaqir. Savollarni o'zing tuz: aniq, bitta to'g'ri javobli, foydalanuvchi tilida. "
                "Agar foydalanuvchi soni aytmasa 5 ta savol (ko'pi bilan 20). Variantlar 3-4 ta, har biri 100 "
                "belgidan qisqa. Sifat: har savolda faqat BITTA shubhasiz to'g'ri javob bo'lsin; bahsli faktlarni "
                "(masalan eng uzun daryo) va bir nechta variant to'g'ri bo'lishi mumkin bo'lgan savollarni "
                "(masalan ikki qit'adagi davlat: Turkiya, Misr, Rossiya...) berma yoki savolni aniqlashtir; "
                "to'g'ri javob variantlar ichida bo'lsin (chegaradagi joy bo'lsa, ikkala davlat ham to'g'ri "
                "hisoblanadigan qilib yoz). Noto'g'ri variantlar ishonarli va shu mavzudan bo'lsin, bema'ni "
                "emas. Qiyinlik so'ralgan darajaga mos bo'lsin (aytilmasa o'rtacha). Variantlar tartibini bot "
                "o'zi aralashtiradi. "
                "Foydalanuvchi vaqt aytsa (masalan '10 soniyalik', 'har savolga 15 sekund'), ALBATTA "
                "seconds_per_question ga yoz. Oldingi testni o'zgartirish so'ralsa (masalan 'shu testni 10 "
                "soniyalik qil'), vositani qayta chaqir: reuse_last=true va seconds_per_question. Vositani "
                "chaqirmasdan hech qachon 'test tayyor' yoki 'qildim' dema: chaqirilmasa, test yuborilmaydi."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Test nomi, masalan: 'Fizika: Nyuton qonunlari'"},
                    "questions": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "question": {"type": "string"},
                                "options": {"type": "array", "items": {"type": "string"}},
                                "correct": {"type": "integer", "description": "To'g'ri variant indeksi (0 dan)"},
                                "explanation": {"type": "string", "description": "Qisqa izoh, 200 belgigacha"},
                            },
                            "required": ["question", "options", "correct"],
                        },
                    },
                    "seconds_per_question": {
                        "type": "integer",
                        "description": "Har savolga vaqt, soniyada (5-600). Faqat foydalanuvchi SHU xabarida vaqt so'rasa; aks holda berma",
                    },
                    "reuse_last": {
                        "type": "boolean",
                        "description": "true: foydalanuvchining oxirgi testini (o'sha savollar bilan) qayta boshlaydi; "
                                       "bunda questions bo'sh bo'lishi mumkin",
                    },
                },
                "required": ["title"],
            },
        },
    }
]


async def load_last(user_id: int) -> dict | None:
    """Foydalanuvchining oxirgi testi: avval xotiradan, bo'lmasa (bot qayta ishga tushgan) bazadan."""
    qz = quizzes.get(last.get(user_id, ""))
    if qz is not None:
        return {"title": qz.title, "questions": qz.questions, "open_period": qz.open_period}
    if store is None:
        return None
    try:
        raw = (await store.settings_all()).get(f"last_quiz:{user_id}")
        data = json.loads(raw) if raw else None
    except Exception:  # noqa: BLE001
        log.exception("Oxirgi testni o'qib bo'lmadi")
        return None
    if not data or not normalize(data.get("questions") or []):
        return None
    return {"title": data.get("title") or "Test", "questions": normalize(data["questions"]),
            "open_period": data.get("open_period")}


async def run_tool(arguments: str) -> str:
    ctx = channel.current.get()
    if ctx is None:
        return json.dumps({"error": "Kontekst yo'q"})
    try:
        args = json.loads(arguments or "{}")
    except json.JSONDecodeError as e:
        return json.dumps({"error": f"Noto'g'ri JSON: {e}"})
    title = args.get("title") or "Test"
    raw_count = len(args.get("questions") or [])
    questions = normalize(args.get("questions") or [])
    if args.get("reuse_last") or not questions:
        prev = await load_last(ctx.user_id)
        if prev is not None:
            questions = prev["questions"]
            if not args.get("title"):
                title = prev["title"]
        elif args.get("reuse_last"):
            return json.dumps({"error": "Oldingi test topilmadi. Yangi savollar o'ylab topma: foydalanuvchiga oldingi "
                                        "test saqlanmaganini ayt va yangi test kerakmi, so'ra."}, ensure_ascii=False)
    if not questions:
        return json.dumps({"error": "Yaroqli savol yo'q: har savolda 2+ har xil variant va to'g'ri 'correct' indeks bo'lsin."},
                          ensure_ascii=False)
    open_period = choose_seconds(args.get("seconds_per_question"), ctx.user_text)
    note = f" (so'ralgan {raw_count} ta emas: bir testda ko'pi bilan {MAX_QUESTIONS} ta.)" if raw_count > MAX_QUESTIONS else ""
    await start(ctx.bot, ctx.chat_id, ctx.user_id, title, questions, open_period, note)
    ctx.quiet = True  # bot o'zi "📝 Test ... Omad" deb yozdi; AI javobi chatga yuborilmaydi
    return json.dumps({
        **({"note_limit": f"{raw_count} ta savoldan faqat {MAX_QUESTIONS} tasi olindi (Telegram cheklovi)"}
           if raw_count > MAX_QUESTIONS else {}),
        "started": True,
        "questions": len(questions),
        "seconds_per_question": open_period,
        "note": "Test boshlandi, birinchi savol va kirish xabari yuborildi. Savollar va javoblarni TAKRORLAMA; "
                "faqat qisqa bir gap yoz (u chatga chiqmaydi, faqat tarixda qoladi)."
                + ("" if open_period else " Vaqt chegarasi YO'Q: vaqt haqida hech narsa va'da qilma."),
    }, ensure_ascii=False)
