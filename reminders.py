"""«Uch ish» eslatmalari: ertalab bugungi reja, kechqurun kun yakuni, yakshanba kuni hafta xulosasi.

Vaqtlar Toshkent bo'yicha, foydalanuvchi ularni chatda yoki /eslatma da o'zgartiradi. Sozlama va "bugun yuborildi"
belgisi bazadagi settings jadvalida, shuning uchun deploydan keyin eslatma takrorlanmaydi va yo'qolmaydi.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import date, datetime, timedelta

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramForbiddenError
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup

import cube
import focus
import planner
import webapp
from planner import REASONS, STATUS, TZ, Plan

log = logging.getLogger("genty.reminders")
router = Router()

DEFAULTS = {"morning": "08:00", "evening": "21:00", "weekly": "20:00"}
LABELS = {"morning": "Ertalabki reja", "evening": "Kun yakuni", "weekly": "Hafta xulosasi (yakshanba)"}
GRACE = timedelta(hours=3)  # bot o'sha daqiqada ishlamay turgan bo'lsa, shu muddat ichida yuboradi
TICK = 20  # soniya
ADVICE = {
    "tired": "Muhim ishni kunning boshiga qo'yib ko'ring.",
    "forgot": "\"Agar\" qismini aniq vaziyatga bog'lang, masalan \"tushlikdan keyin\".",
    "hard": "Birinchi qadamni 2 daqiqalik qilib kichraytiring.",
    "time": "Keyingi hafta kuniga 2 ta ish oling.",
}

_storage = None
_bot: Bot | None = None
_allowed: set[int] = set()
_config: dict[int, dict[str, str]] = {}  # user_id -> {"morning": "07:30" | "off", ...}, faqat o'zgartirilganlari
_task: asyncio.Task | None = None

planner.TOOLS.append({
    "type": "function",
    "function": {
        "name": "planner_reminders",
        "description": (
            "\"Uch ish\" eslatmalari vaqtini ko'radi yoki o'zgartiradi. Qiymat HH:MM (Toshkent vaqti) yoki off. "
            "Argumentsiz chaqirilsa, hozirgi holatni qaytaradi. Bu faqat kunlik reja eslatmalari, "
            "alohida ishga budilnik emas."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "morning": {"type": "string", "description": "Ertalab bugungi reja"},
                "evening": {"type": "string", "description": "Kechqurun kun yakuni"},
                "weekly": {"type": "string", "description": "Yakshanba kungi hafta xulosasi"},
            },
        },
    },
})


def _now() -> datetime:
    return datetime.now(TZ)


def times(user_id: int) -> dict[str, str]:
    return {**DEFAULTS, **_config.get(user_id, {})}


async def setup(storage, bot: Bot, allowed: set[int]) -> None:
    global _storage, _bot, _allowed, _task
    _storage, _bot, _allowed = storage, bot, allowed
    for key, value in (await storage.settings_all()).items():
        if key.startswith("reminders:"):
            _config[int(key.split(":")[1])] = json.loads(value)
    planner.EXTRA["planner_reminders"] = _tool
    _task = asyncio.create_task(_loop())
    log.info("Eslatmalar yoqildi (%s ta foydalanuvchi)", len(_recipients()))


def _recipients() -> set[int]:
    # Bot hammaga ochiq bo'lsa, eslatma faqat uni o'zi sozlaganlarga boradi
    return set(_allowed) or set(_config)


# --- Sozlash ---


async def change(user_id: int, new: dict[str, str]) -> None:
    now = _now()
    for kind, value in new.items():
        if value != "off" and value <= now.strftime("%H:%M"):
            # Bugungi vaqti o'tib ketgan: darhol emas, keyingi safar kelsin
            await _storage.setting_claim(_sent_key(user_id, kind), _stamp(now.date(), value))
    _config[user_id] = {**_config.get(user_id, {}), **new}
    await _storage.setting_set(f"reminders:{user_id}", json.dumps(_config[user_id]))


def _status_text(user_id: int) -> str:
    t = times(user_id)
    return "\n".join(LABELS[k] + ": " + ("o'chiq" if t[k] == "off" else t[k]) for k in DEFAULTS)


async def _tool(user_id: int, args: dict) -> str:
    new = {}
    for kind in DEFAULTS:
        if args.get(kind) in (None, ""):
            continue
        value = str(args[kind]).strip().lower()
        m = re.fullmatch(r"(\d{1,2})[:.](\d{2})", value)
        if m and int(m[1]) < 24 and int(m[2]) < 60:
            value = f"{int(m[1]):02d}:{m[2]}"
        elif value != "off":
            return json.dumps({"error": f"{kind}: HH:MM yoki off bo'lsin"})
        new[kind] = value
    if new:
        await change(user_id, new)
    return ("O'zgartirildi. " if new else "") + "Hozirgi eslatmalar:\n" + _status_text(user_id)


def settings_view(user_id: int) -> tuple[str, InlineKeyboardMarkup]:
    t = times(user_id)
    rows = [
        [InlineKeyboardButton(text=("🔔 Yoqish: " if t[k] == "off" else "🔕 O'chirish: ") + LABELS[k], callback_data=f"rm:{k}")]
        for k in DEFAULTS
    ]
    text = "⏰ Eslatmalar\n\n" + _status_text(user_id) + "\n\nVaqtini o'zgartirish uchun yozing: \"ertalabki eslatmani 7:30 ga qo'y\"."
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data.startswith("rm:"))
async def on_toggle(cb: CallbackQuery) -> None:
    kind = cb.data[3:]
    if not planner.permitted(cb) or kind not in DEFAULTS:
        await cb.answer("Ruxsat yo'q")
        return
    on = times(cb.from_user.id)[kind] == "off"
    await change(cb.from_user.id, {kind: DEFAULTS[kind] if on else "off"})
    await cb.answer("Yoqildi" if on else "O'chirildi")
    await planner.redraw(cb, *settings_view(cb.from_user.id))


# --- Matnlar ---


def morning(plan: Plan) -> tuple[str, InlineKeyboardMarkup]:
    text, markup = planner.view_of(plan)
    head = "☀️ Xayrli tong!"
    goal = plan.items.get("week-" + plan.week)
    if goal:
        head += f"\nHafta maqsadi: {goal.get('text')}"
    lead = next((t for t in plan.today() if not t.get("done")), None)
    if lead and lead.get("then"):
        text += f"\n\nBirinchi qadam: {lead['then']}"
    habits = plan.habits_left()
    if habits:
        text += "\n\nOdatlar: " + ", ".join(str(h.get("name")) for h in habits)
    state = cube.of(plan.items)
    if not state.get("off"):
        step = cube.current(state)
        if not cube.count(state, plan.day, "w"):
            text += "\n\n🧊 Ish oldidan 2 daqiqa kubik bilan qizib oling."
            markup = InlineKeyboardMarkup(inline_keyboard=[[focus.button("🧊 Qizib oldim", "w", plan.day)], *markup.inline_keyboard])
        if step:
            text += f"\n🧊 Kubik bosqichi, {cube.step_text(*step)}"
    return f"{head}\n\n{text}", markup


def _button(text: str, data: str) -> InlineKeyboardButton | None:
    return InlineKeyboardButton(text=text, callback_data=data) if len(data.encode()) <= 64 else None


def evening(plan: Plan) -> tuple[str, InlineKeyboardMarkup] | None:
    """Kun yakuni. Bugun na ish, na odat bo'lsa, None: bo'sh kunda bezovta qilmaymiz."""
    tasks, habits = plan.today(), plan.habits_left()
    if not tasks and not habits:
        return None
    day = plan.day.replace("-", "")
    done = sum(1 for t in tasks if t.get("done"))
    lines, rows = ["🌙 Kun yakuni"], []
    if tasks:
        lines += [f"Bugun {done} / {len(tasks)} bajarildi", ""]
    for t in tasks:
        why = f" ({REASONS.get(t['reason'], t['reason'])})" if t.get("reason") and not t.get("done") else ""
        lines.append(f"{'✅' if t.get('done') else '⬜'} {t.get('what')}{why}")
        if not t.get("done"):
            row = [_button(f"✅ {str(t.get('what'))[:30]}", f"pe:d:{day}:{t['id']}")]
            if not t.get("reason"):
                row.append(_button("Nima xalaqit berdi?", f"pe:w:{day}:{t['id']}"))
            rows.append(row)
    for h in habits:
        rows.append([_button(f"🔁 {str(h.get('name'))[:30]}: qildim", f"pe:h:{day}:{h['id']}")])
    if tasks and done == len(tasks):
        lines += ["", "Hammasi bajarildi, zo'r!"]
    elif done < len(tasks):
        lines += ["", "Qolganlarini ham qildingizmi? Qilmagan bo'lsangiz, hech gap emas, nima xalaqit berganini belgilang."]
    if habits:
        lines += ["", "Odatlar bugun belgilanmagan: " + ", ".join(str(h.get("name")) for h in habits)]
    if cube.summary(plan.items, plan.day):
        lines += ["", cube.summary(plan.items, plan.day)]
    rows = [r for r in ([b for b in row if b] for row in rows) if r]
    if webapp.ENABLED:
        rows += webapp.keyboard().inline_keyboard
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


def weekly_text(plan: Plan) -> str:
    start = date.fromisoformat(plan.week)
    end = start + timedelta(days=6)
    a, b = start.isoformat(), end.isoformat()
    done = plan.done_between(a, b)
    active = {t["doneDay"] for t in done} | {d for h in plan.kind("habit") for d in h.get("days") or [] if a <= d <= b}
    lines = [
        f"📊 Hafta xulosasi, {start.day}-{planner.MONTHS[start.month - 1]} — {end.day}-{planner.MONTHS[end.month - 1]}", "",
        f"Bajarilgan ishlar: {len(done)} ta", f"Faol kunlar: {len(active)} / 7",
    ]
    targets = plan.targets(a)
    if targets:
        lines += ["", "Haftalik vazifalar:"]
        for t in targets:
            n = plan.done_for(t)
            count = f" ({n} / {t['need']} ish)" if t.get("need") else ""
            lines.append(f"- {t.get('text')}: {STATUS.get(plan.status(t), 'belgilanmagan')}{count}")
    why = plan.reason_counts(a, b)
    lines.append("")
    if why:
        lines.append("Nima xalaqit berdi: " + ", ".join(f"{REASONS[r]} ({n} marta)" for r, n in why))
        if why[0][0] in ADVICE:
            lines.append(ADVICE[why[0][0]])
    else:
        lines.append("Nima xalaqit bergani belgilanmagan.")
    habits = plan.kind("habit")
    if habits:
        lines += ["", "Odatlar:"]
        lines += [f"- {h.get('name')}: shu hafta {sum(a <= d <= b for d in h.get('days') or [])} kun" for h in habits]
    state = cube.of(plan.items)
    practiced = sum(1 for d in state["log"] if a <= d <= b)
    if practiced and not state.get("off"):
        steps = state["steps"]
        lines += ["", f"🧊 Kubik: {practiced} kun mashq, bosqichlar {sum(map(cube.step_done, steps))} / {len(steps)}"]
    return "\n".join(lines)


def _weekly(plan: Plan) -> tuple[str, InlineKeyboardMarkup]:
    rows = webapp.keyboard().inline_keyboard if webapp.ENABLED else []
    return (weekly_text(plan) + "\n\nKeyingi haftaning asosiy maqsadi nima? Dushanba kuni yozing, rejaga qo'shaman.",
            InlineKeyboardMarkup(inline_keyboard=rows))


# --- Kun yakuni tugmalari ---


@router.callback_query(F.data.startswith("pe:") | F.data.startswith("pr:"))
async def on_evening(cb: CallbackQuery) -> None:
    """pe:<amal>:<kun>:<id> yoki pr:<sabab>:<kun>:<id>. Kun xabardan olinadi: yarim tundan keyin bosilsa ham to'g'ri."""
    if not planner.permitted(cb):
        await cb.answer("Ruxsat yo'q")
        return
    prefix, what, day_raw, item_id = cb.data.split(":", 3)
    day = datetime.strptime(day_raw, "%Y%m%d").date()
    if not timedelta(0) <= _now().date() - day <= timedelta(days=1):
        await cb.answer("Bu eslatma eskirgan, /ishlar ni oching")
        return
    if prefix == "pe" and what == "w":
        rows = [[_button(label.capitalize(), f"pr:{code}:{day_raw}:{item_id}")] for code, label in REASONS.items()]
        rows.append([_button("⬅️ Orqaga", f"pe:b:{day_raw}:{item_id}")])
        await cb.answer()
        await planner.redraw(cb, None, InlineKeyboardMarkup(inline_keyboard=[r for r in rows if r[0]]))
        return
    action, args = {
        "d": ("done", {}), "h": ("habit_done", {}), "b": (None, {}),
    }.get(what, ("set_reason", {"reason": what}))
    try:
        if action:
            plan = await planner.edit(cb.from_user.id, action, {**args, "id": item_id}, day)
        else:
            plan = await planner.load(cb.from_user.id, day)
        await cb.answer("Belgilandi" if action else None)
    except planner.PlanError:
        plan = await planner.load(cb.from_user.id, day)
        await cb.answer("Bu yozuv rejada yo'q")
    text, markup = evening(plan) or ("🌙 Kun yakuni\n\nHammasi belgilandi.", None)
    await planner.redraw(cb, text, markup)


# --- Jadval ---


def _sent_key(user_id: int, kind: str) -> str:
    return f"reminder_sent:{user_id}:{kind}"


def _stamp(day: date, at: str) -> str:
    return f"{day.isoformat()} {at}"


def due(now: datetime, at: str, kind: str) -> bool:
    if at == "off" or (kind == "weekly" and now.weekday() != 6):
        return False
    start = datetime.combine(now.date(), datetime.strptime(at, "%H:%M").time(), TZ)
    return start <= now < start + GRACE


async def tick(now: datetime) -> None:
    for user_id in _recipients():
        for kind, at in times(user_id).items():
            if not due(now, at, kind):
                continue
            try:
                # Avval band qilamiz: deploy paytida ikki nusxa ishlab tursa ham, eslatma bitta boradi
                if await _storage.setting_claim(_sent_key(user_id, kind), _stamp(now.date(), at)):
                    await _send(user_id, kind)
            except Exception:  # noqa: BLE001 — bitta foydalanuvchi xatosi qolganlarni to'xtatmasin
                log.exception("Eslatma yuborilmadi: %s", kind)


async def _send(user_id: int, kind: str) -> None:
    user = await _storage.user(user_id)
    if user and user["blocked"]:
        return
    plan = await planner.load(user_id)
    message = {"morning": morning, "evening": evening, "weekly": _weekly}[kind](plan)
    if message is None:
        return
    text, markup = message
    for attempt in range(3):
        try:
            await _bot.send_message(user_id, text, reply_markup=markup)
            break
        except TelegramForbiddenError:
            log.warning("Eslatma yuborilmadi: foydalanuvchi botni to'xtatgan")
            return
        except Exception:  # noqa: BLE001 — tarmoq uzilishi
            if attempt == 2:
                raise
            await asyncio.sleep(5)
    # Foydalanuvchi eslatmaga oddiy xabar bilan javob yozsa, AI nima haqida ekanini bilsin
    await _storage.add(user_id, "assistant", text)
    log.info("Eslatma yuborildi: %s", kind)


async def _loop() -> None:
    while True:
        await tick(_now())
        await asyncio.sleep(TICK)
