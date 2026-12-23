"""Kubik-rubik mashqi: "Uch ish" ichida fokusni ushlab turuvchi vosita, vaqt oluvchi vazifa emas.

Ish oldidan 2 daqiqa qizish, fokusdan keyin qisqa tanaffus, qiyin ish uchun mukofot va kunma-kun bosqichlar.
Kuniga 3 ta ish chegarasiga, seriyaga va bajarilgan ishlar soniga kirmaydi. Hammasi bitta "cube" yozuvida,
shakli static/uch-ish.html dagi bilan bir xil bo'lishi shart:
  {id, kind, log: {kun: {w: qizish, b: tanaffus, p: mukofot, s: bosqich}}, steps: [{id, text, need, n}], focus, off}
"""

from __future__ import annotations

import secrets
import time

ID = "cube"
MAX_STEPS = 60
KEEP_DAYS = 200  # jurnal cheksiz o'smasin
FOCUS_MINUTES = (5, 120)
STEPS = (
    ("c1", "Oq xoch (UF orqali)", 3),
    ("c2", "1 ta burchak formulasini ko'z yumib bajarish", 1),
    ("c3", "1 ta to'liq oq tomonni blindfold yig'ish", 1),
)
ACTIONS = ["cube_warmup", "cube_break", "cube_prize", "cube_step", "cube_add_step", "cube_delete_step",
           "cube_focus", "cube_focus_stop", "cube_on", "cube_off"]


class CubeError(Exception):
    pass


def of(items: dict) -> dict:
    """Saqlangan yozuv yoki hali yozilmagan bo'lsa, boshlang'ich holat."""
    return items.get(ID) or {
        "id": ID, "kind": "cube", "log": {}, "focus": None, "off": False, "created": 0,
        "steps": [{"id": i, "text": text, "need": need, "n": 0} for i, text, need in STEPS],
    }


def step_done(s: dict) -> bool:
    return s.get("n", 0) >= s.get("need", 1)


def current(cube: dict) -> tuple[int, dict] | None:
    """Navbatdagi bosqich: (kun raqami, bosqich)."""
    return next(((i, s) for i, s in enumerate(cube["steps"], 1) if not step_done(s)), None)


def step_text(number: int, s: dict) -> str:
    return f"{number}-kun: {s['text']} ({min(s.get('n', 0), s['need'])}/{s['need']})"


def count(cube: dict, day: str, what: str) -> int:
    return (cube["log"].get(day) or {}).get(what, 0)


def prizes(items: dict, day: str) -> int:
    """Bugun tugagan qiyin ishlar uchun hali ishlatilmagan urinishlar."""
    cube = of(items)
    earned = sum(1 for t in items.values()
                 if t.get("kind") == "task" and t.get("hard") and t.get("done") and t.get("doneDay") == day)
    return 0 if cube.get("off") else max(0, earned - count(cube, day, "p"))


def focus_left(cube: dict, now: float | None = None) -> int:
    """Fokus tugashiga qolgan soniya, fokus bo'lmasa 0."""
    until = (cube.get("focus") or {}).get("until") or 0
    return max(0, round(until / 1000 - (now or time.time())))


def _logged(cube: dict, day: str, what: str) -> dict:
    today = dict(cube["log"].get(day) or {})
    today[what] = 1 if what == "w" else today.get(what, 0) + 1
    log = {**cube["log"], day: today}
    return {**cube, "log": {d: log[d] for d in sorted(log)[-KEEP_DAYS:]}}


def change(items: dict, day: str, action: str, args: dict) -> dict:
    cube = of(items)
    if action in ("cube_on", "cube_off"):
        off = action == "cube_off"
        return {**cube, "off": off, "focus": None if off else cube.get("focus")}
    if cube.get("off"):
        raise CubeError("Kubik mashqi o'chirilgan. Foydalanuvchi xohlasa, cube_on bilan yoqiladi")
    if action == "cube_warmup":
        return _logged(cube, day, "w")
    if action == "cube_break":
        return {**_logged(cube, day, "b"), "focus": None}
    if action == "cube_prize":
        if not prizes(items, day):
            raise CubeError("Mukofot yo'q: avval \"qiyin\" deb belgilangan ish tugashi kerak")
        return _logged(cube, day, "p")
    if action == "cube_focus":
        try:
            minutes = int(args.get("minutes") or 25)
        except (TypeError, ValueError):
            raise CubeError("minutes butun son bo'lsin") from None
        if not FOCUS_MINUTES[0] <= minutes <= FOCUS_MINUTES[1]:
            raise CubeError("minutes 5 dan 120 gacha bo'lsin")
        return {**cube, "focus": {"min": minutes, "until": int((time.time() + minutes * 60) * 1000)}}
    if action == "cube_focus_stop":
        return {**cube, "focus": None}
    if action == "cube_add_step":
        text = " ".join(str(args.get("text") or "").split())[:120]
        if not text:
            raise CubeError("text kerak")
        if len(cube["steps"]) >= MAX_STEPS:
            raise CubeError("Bosqichlar soni chegaraga yetdi")
        try:
            need = min(21, max(1, int(args.get("need") or 1)))
        except (TypeError, ValueError):
            need = 1
        return {**cube, "steps": [*cube["steps"], {"id": "c" + secrets.token_hex(5), "text": text, "need": need, "n": 0}]}

    step_id = args.get("id")
    if action == "cube_step" and not step_id:
        step_id = (current(cube) or (0, {"id": None}))[1]["id"]
    if step_id not in {s["id"] for s in cube["steps"]}:
        raise CubeError("Bunday bosqich yo'q" if step_id else "Hamma bosqich tugagan, yangisini cube_add_step bilan qo'sh")
    if action == "cube_delete_step":
        return {**cube, "steps": [s for s in cube["steps"] if s["id"] != step_id]}
    if action == "cube_step":
        steps = [{**s, "n": min(s["need"], s.get("n", 0) + 1)} if s["id"] == step_id else s for s in cube["steps"]]
        return {**_logged(cube, day, "s"), "steps": steps}
    raise CubeError("Noma'lum amal")


def lines(items: dict, day: str) -> list[str]:
    """AI uchun holat."""
    cube = of(items)
    if cube.get("off"):
        return ["o'chirilgan"]
    left = focus_left(cube)
    out = [
        f"Bugungi qizish: {'qilindi' if count(cube, day, 'w') else 'hali qilinmadi'}",
        f"Bugungi kubik tanaffuslari: {count(cube, day, 'b')}",
        f"Kutayotgan mukofot (blindfold urinish): {prizes(items, day)}",
    ]
    if left:
        out.append(f"Fokus ketmoqda, {max(1, left // 60)} daqiqa qoldi")
    return out + [f"[{s['id']}] {'✅' if step_done(s) else '⬜'} {step_text(i, s)}" for i, s in enumerate(cube["steps"], 1)]


def summary(items: dict, day: str) -> str:
    """Kun yakuni uchun bitta qator; bugun mashq bo'lmagan bo'lsa bo'sh, eslatib koyimaymiz."""
    cube = of(items)
    if cube.get("off") or not cube["log"].get(day):
        return ""
    names = (("w", "qizish"), ("b", "tanaffus"), ("p", "mukofot"), ("s", "bosqich mashqi"))
    return "🧊 Kubik: " + ", ".join(
        name if key == "w" else f"{count(cube, day, key)} ta {name}" for key, name in names if count(cube, day, key))
