"""Kubik mashqi va fokus taymeri sinovlari (cube.py, focus.py). Ishga tushirish: python -m pytest tests"""

import asyncio
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

OWNER = 7
os.environ.setdefault("CHANNEL_ID", "@sinov")
os.environ.setdefault("ALLOWED_USER_IDS", str(OWNER))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import channel  # noqa: E402
import cube  # noqa: E402
import focus  # noqa: E402
import planner  # noqa: E402
import reminders  # noqa: E402
import webapp  # noqa: E402
from storage import make_storage  # noqa: E402

DAY = "2026-12-24"


class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, reply_markup=None):
        self.sent.append((chat_id, text, reply_markup))


class Query:
    """Bosilgan tugma: matn o'zgarmaydi, faqat tugmalar qayta chiziladi."""

    def __init__(self, data, markup):
        self.data, self.answers, self.drawn = data, [], []
        self.from_user = SimpleNamespace(id=OWNER)
        self.message = SimpleNamespace(reply_markup=markup, edit_reply_markup=self._draw)

    async def _draw(self, reply_markup=None):
        self.drawn.append(reply_markup)

    async def answer(self, text=None):
        self.answers.append(text)


def buttons(markup):
    return [b.callback_data for row in markup.inline_keyboard for b in row if b.callback_data]


@pytest.fixture
def run(monkeypatch):
    """Yangi baza va soxta bot bilan async sinovni ishga tushiradi."""
    monkeypatch.setattr(webapp, "watchers", [])
    monkeypatch.setattr(focus, "_timers", {})

    def go(scenario):
        async def main():
            storage, bot = make_storage(None, 20, 0), FakeBot()
            await storage.start()
            planner.setup(storage, {OWNER})
            await focus.setup(storage, bot, {OWNER})
            channel.current.set(channel.TurnContext(bot=bot, chat_id=OWNER, user_id=OWNER))
            await scenario(storage, bot)
        asyncio.run(main())
    return go


async def edit(**args):
    return await planner.run_tool("planner_edit", json.dumps(args))


def apply(items, action, **args):
    return {**items, cube.ID: cube.change(items, DAY, action, args)}


def test_steps_advance_in_order():
    items = {}
    for _ in range(2):
        items = apply(items, "cube_step")
    assert cube.step_text(*cube.current(cube.of(items))) == "1-kun: Oq xoch (UF orqali) (2/3)"
    items = apply(items, "cube_step")
    assert cube.current(cube.of(items))[0] == 2
    items = apply(apply(items, "cube_step"), "cube_step")
    assert cube.current(cube.of(items)) is None
    with pytest.raises(cube.CubeError):
        apply(items, "cube_step")
    items = apply(items, "cube_add_step", text="Ikkinchi qavat", need=2)
    assert cube.current(cube.of(items))[0] == 4


def test_prize_only_after_hard_task():
    task = {"id": "t1", "kind": "task", "hard": True, "done": False, "doneDay": None}
    with pytest.raises(cube.CubeError):
        apply({"t1": task}, "cube_prize")
    items = {"t1": {**task, "done": True, "doneDay": DAY}}
    assert cube.prizes(items, DAY) == 1
    assert cube.prizes(apply(items, "cube_prize"), DAY) == 0
    assert cube.prizes(apply(items, "cube_off"), DAY) == 0


def test_log_is_trimmed_and_focus_checked():
    log = {f"{2000 + i // 300}-01-{i % 300:03d}": {"w": 1} for i in range(400)}
    items = apply({cube.ID: {**cube.of({}), "log": log}}, "cube_warmup")
    assert len(items[cube.ID]["log"]) == cube.KEEP_DAYS and DAY in items[cube.ID]["log"]
    for minutes in (1, 500, "x"):
        with pytest.raises(cube.CubeError):
            apply({}, "cube_focus", minutes=minutes)


def test_page_defaults_match():
    html = (Path(__file__).parent.parent / "static" / "uch-ish.html").read_text(encoding="utf-8")
    for step_id, text, need in cube.STEPS:
        assert any(f"{{id:'{step_id}',text:{q}{text}{q},need:{need},n:0}}" in html for q in "'\"")


def test_chat_does_not_use_daily_slots(run):
    async def scenario(storage, bot):
        for i in range(3):
            await edit(action="add_task", text=f"ish {i}", hard=i == 0)
        assert "Bajarildi" in await edit(action="cube_warmup")
        plan = await planner.load(OWNER)
        assert len(plan.today()) == 3 and plan.today()[0]["hard"]
        assert "Bugungi qizish: qilindi" in plan.text()
        await edit(action="done", id=plan.today()[0]["id"])
        text, markup = await planner.view(OWNER)
        assert "1 ta blindfold urinish" in text
        data = next(d for d in buttons(markup) if d.startswith("pc:p:"))
        query = Query(data, markup)
        await focus.on_button(query)
        assert query.answers == ["Belgilandi"] and data not in buttons(query.drawn[0])
        assert "blindfold" not in (await planner.view(OWNER))[0]
    run(scenario)


def test_morning_and_evening(run):
    async def scenario(storage, bot):
        text, markup = reminders.morning(await planner.load(OWNER))
        assert "2 daqiqa kubik" in text and "1-kun: Oq xoch" in text and buttons(markup)[0].startswith("pc:w:")
        assert reminders.evening(await planner.load(OWNER)) is None  # kubik uchun bezovta qilmaymiz
        await focus.on_button(Query(buttons(markup)[0], markup))
        await edit(action="add_task", text="ish")
        plan = await planner.load(OWNER)
        assert "2 daqiqa kubik" not in reminders.morning(plan)[0]
        assert "🧊 Kubik: qizish" in reminders.evening(plan)[0]
        await edit(action="cube_off")
        assert "ubik" not in reminders.morning(await planner.load(OWNER))[0]
    run(scenario)


def focused(seconds, **extra):
    return {**cube.of({}), "focus": {"min": 25, "until": int((time.time() + seconds) * 1000), **extra}}


async def save(storage, item):
    await storage.app_item_set(OWNER, cube.ID, item, 100)
    focus.on_item(OWNER, item)


def test_focus_message_sent_once(run):
    async def scenario(storage, bot):
        item = focused(0.1)
        await save(storage, item)
        await save(storage, item)
        await asyncio.sleep(0.25)
        focus._timers.clear()  # deploy: yangi nusxa shu yozuvni qayta o'qiydi
        focus.on_item(OWNER, item)
        await asyncio.sleep(0.05)
        assert len(bot.sent) == 1 and "25 daqiqa fokus tugadi" in bot.sent[0][1]
        await focus.on_button(Query(buttons(bot.sent[0][2])[0], bot.sent[0][2]))
        state = cube.of((await planner.load(OWNER)).items)
        assert state["focus"] is None and cube.count(state, planner.now().date().isoformat(), "b") == 1
    run(scenario)


def test_focus_not_sent_when_stopped_quiet_or_stale(run):
    async def scenario(storage, bot):
        await save(storage, focused(0.1))
        await save(storage, {**cube.of({}), "focus": None})
        await asyncio.sleep(0.2)
        await save(storage, focused(0, quiet=True))
        await save(storage, focused(-3600))
        await asyncio.sleep(0.05)
        assert not bot.sent
    run(scenario)


def test_focus_survives_restart(run):
    async def scenario(storage, bot):
        await storage.app_item_set(OWNER, cube.ID, focused(0.1), 100)
        await focus.setup(storage, bot, {OWNER})
        await asyncio.sleep(0.25)
        assert len(bot.sent) == 1
    run(scenario)
