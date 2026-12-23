"""Kanal postlarini rejalashtirish sinovlari.

Ishga tushirish: python -m pytest tests
TEST_DATABASE_URL berilsa, xotira bilan birga PostgreSQL'da ham sinaydi (jadval tozalanadi, faqat sinov bazasi!).
"""

import asyncio
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

OWNER, STRANGER = 7, 8
os.environ["CHANNEL_ID"] = "@sinov"
os.environ["ALLOWED_USER_IDS"] = str(OWNER)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from aiogram.exceptions import TelegramNetworkError, TelegramRetryAfter  # noqa: E402

import channel  # noqa: E402
import channel_schedule as cs  # noqa: E402
import post_time  # noqa: E402
from storage import make_storage  # noqa: E402

DB = os.getenv("TEST_DATABASE_URL")
NOW = datetime(2026, 12, 23, 16, 0, tzinfo=timezone.utc)  # Toshkentda chorshanba, 21:00


class FakeBot:
    """Telegram o'rniga: yuborilgan xabarlarni yig'adi, `fail` bo'lsa shu chatga xato beradi."""

    def __init__(self):
        self.sent, self.fail = [], {}

    async def _send(self, chat_id, text, markup, photo=None):
        await asyncio.sleep(0)
        if chat_id in self.fail:
            raise self.fail[chat_id]
        self.sent.append(SimpleNamespace(chat_id=chat_id, text=text, markup=markup, photo=photo))
        return SimpleNamespace(message_id=len(self.sent), chat=SimpleNamespace(username=str(chat_id).lstrip("@")))

    async def send_message(self, chat_id, text, reply_markup=None, **_):
        return await self._send(chat_id, text, reply_markup)

    async def send_rich_message(self, chat_id, rich_message, reply_markup=None, **_):
        return await self._send(chat_id, rich_message.markdown, reply_markup)

    async def send_photo(self, chat_id, photo, caption=None, reply_markup=None, **_):
        return await self._send(chat_id, caption, reply_markup, photo)

    def to(self, chat_id):
        return [m for m in self.sent if m.chat_id == chat_id]


class FakeQuery:
    def __init__(self, data, user_id=OWNER):
        self.data, self.from_user = data, SimpleNamespace(id=user_id)
        self.alerts, self.replies, self.markup = [], [], "o'zgarmagan"
        self.message = SimpleNamespace(edit_reply_markup=self._edit, reply=self._reply, chat=SimpleNamespace(id=OWNER))

    async def answer(self, text="", show_alert=False):
        self.alerts.append(text)

    async def _edit(self, reply_markup=None):
        self.markup = reply_markup

    async def _reply(self, text, reply_markup=None):
        self.replies.append((text, reply_markup))


def buttons(markup):
    return {b.text: b.callback_data for row in markup.inline_keyboard for b in row if b.callback_data}


@pytest.fixture(params=["memory", *(["postgres"] if DB else [])])
def run(request, monkeypatch):
    """run(async_fn): toza ombor va soxta bot bilan bitta ssenariyni bajaradi."""
    clock = SimpleNamespace(now=NOW)
    monkeypatch.setattr(post_time, "now", lambda: clock.now)

    def go(scenario):
        async def main():
            storage = make_storage(DB if request.param == "postgres" else None, 20, 0)
            await storage.start()
            try:
                if request.param == "postgres":
                    await storage.pool.execute("TRUNCATE channel_schedule")
                channel.drafts.clear()
                bot = FakeBot()
                cs.setup(bot, storage)
                channel.current.set(channel.TurnContext(bot=bot, chat_id=OWNER, user_id=OWNER))
                await scenario(bot, storage, clock)
            finally:
                await storage.close()

        asyncio.run(main())

    return go


async def planned(minutes=60, text="Salom", photo=None, btns=()):
    return await cs.add(OWNER, {"text": text, "photo": photo, "buttons": list(btns)}, NOW + timedelta(minutes=minutes))


async def status(storage, pid):
    return (await storage.schedule_rows(ids=[pid]))[0]["status"]


# --- Vaqt ---


def test_parse_reads_tashkent_time():
    assert post_time.parse("2026-12-24 09:00", NOW) == datetime(2026, 12, 24, 4, 0, tzinfo=timezone.utc)


@pytest.mark.parametrize("bad", ["2026-12-23 20:59", "2028-01-01 09:00", "ertaga", ""])
def test_parse_rejects_past_far_and_unclear_time(bad):
    with pytest.raises(ValueError):
        post_time.parse(bad, NOW)


def test_label_names_today_tomorrow_and_weekday():
    assert post_time.label(NOW + timedelta(hours=1), NOW) == "bugun, 23-dekabr, 22:00"
    assert post_time.label(NOW + timedelta(hours=12), NOW) == "ertaga, 24-dekabr, 09:00"
    assert post_time.label(NOW + timedelta(days=2), NOW) == "juma, 25-dekabr, 21:00"


def test_presets_are_all_in_the_future():
    for hour in range(24):
        now = NOW + timedelta(hours=hour)
        assert all(when > now for _, when in post_time.presets(now))


# --- Belgilangan vaqtda chiqarish ---


def test_post_waits_until_its_time_then_goes_out_once(run):
    async def scenario(bot, storage, clock):
        btn = {"text": "Sayt", "url": "https://example.com"}
        pid = await planned(60, "**Salom**", "foto1", [btn])
        await cs.tick()
        assert bot.to("@sinov") == []
        clock.now += timedelta(minutes=60)
        await cs.tick()
        await cs.tick()
        [post] = bot.to("@sinov")
        assert (post.text, post.photo) == ("<b>Salom</b>", "foto1")
        assert post.markup.inline_keyboard[0][0].url == "https://example.com"
        assert await status(storage, pid) == "sent"
        [notice] = bot.to(OWNER)
        assert "https://t.me/sinov/1" in notice.text

    run(scenario)


def test_two_running_copies_do_not_post_twice(run):
    async def scenario(bot, storage, clock):
        await planned(0)
        read, together = storage.schedule_rows, asyncio.Barrier(4)

        async def rows(statuses=None, **kw):  # to'rttalasi ham postni bir paytda "pending" holida ko'radi
            result = await read(statuses, **kw)
            await together.wait()
            return result

        storage.schedule_rows = rows
        await asyncio.gather(*(cs.tick() for _ in range(4)))
        assert len(bot.to("@sinov")) == 1
        assert len(bot.to(OWNER)) == 1

    run(scenario)


def test_post_moved_at_the_last_moment_is_not_sent(run):
    async def scenario(bot, storage, clock):
        pid = await planned(0)
        read = storage.schedule_rows

        async def rows(statuses=None, **kw):
            result = await read(statuses, **kw)
            if statuses == ["pending"]:  # ro'yxat o'qilgach, egasi vaqtini ko'chirdi
                await storage.schedule_set(pid, {}, publish_at=clock.now + timedelta(days=1))
            return result

        storage.schedule_rows = rows
        await cs.tick()
        assert bot.to("@sinov") == []

    run(scenario)


def test_post_missed_by_over_an_hour_asks_instead_of_posting(run):
    async def scenario(bot, storage, clock):
        pid = await planned(0)
        clock.now += timedelta(minutes=61)
        await cs.tick()
        assert bot.to("@sinov") == []
        [notice] = bot.to(OWNER)
        q = FakeQuery(buttons(notice.markup)["✅ Hozir chiqarish"])
        await cs.on_button(q)
        assert len(bot.to("@sinov")) == 1
        assert await status(storage, pid) == "sent"

    run(scenario)


def test_failed_post_is_reported_with_retry_button(run):
    async def scenario(bot, storage, clock):
        pid = await planned(0)
        bot.fail["@sinov"] = RuntimeError("bot admin emas")
        await cs.tick()
        await cs.tick()
        assert await status(storage, pid) == "failed"
        [notice] = bot.to(OWNER)
        assert "bot admin emas" in notice.text
        bot.fail.clear()
        await cs.on_button(FakeQuery(buttons(notice.markup)["✅ Hozir chiqarish"]))
        assert len(bot.to("@sinov")) == 1

    run(scenario)


def test_rate_limited_post_is_retried_by_itself(run):
    async def scenario(bot, storage, clock):
        await planned(0)
        bot.fail["@sinov"] = TelegramRetryAfter(method=None, message="sekinroq", retry_after=5)
        await cs.tick()
        assert bot.to(OWNER) == []
        bot.fail.clear()
        await cs.tick()
        assert len(bot.to("@sinov")) == 1

    run(scenario)


def test_notice_is_retried_when_owner_was_unreachable(run):
    async def scenario(bot, storage, clock):
        await planned(0)
        bot.fail = {c: TelegramNetworkError(method=None, message="tarmoq yo'q") for c in ("@sinov", OWNER)}
        await cs.tick()
        bot.fail.clear()
        await cs.tick()
        assert len(bot.to(OWNER)) == 1

    run(scenario)


def test_post_interrupted_by_restart_is_not_resent_blindly(run):
    async def scenario(bot, storage, clock):
        pid = await planned(0)
        await storage.schedule_set(pid, {"status": ["pending"]}, status="sending", claimed_at=clock.now)
        await cs.tick()
        assert await status(storage, pid) == "sending"  # boshqa nusxa hozir yuborayotgan bo'lishi mumkin
        clock.now += timedelta(minutes=6)
        await cs.tick()
        assert bot.to("@sinov") == []
        assert "tekshir" in bot.to(OWNER)[0].text

    run(scenario)


# --- Qoralama va tugmalar ---


def test_draft_with_time_is_planned_only_after_the_button(run):
    async def scenario(bot, storage, clock):
        await channel.run_tool("draft_channel_post", json.dumps({"text": "Yangi", "publish_at": "2026-12-24 09:00"}))
        assert await storage.schedule_rows() == []
        data = buttons(bot.sent[-1].markup)["🕒 ertaga, 24-dekabr, 09:00 ga qo'yish"]
        q = FakeQuery(data)
        await cs.on_button(q)
        await cs.on_button(FakeQuery(data))  # ikki marta bosilsa
        [row] = await storage.schedule_rows()
        assert (row["text"], row["status"]) == ("Yangi", "pending")
        assert row["publish_at"] == datetime(2026, 12, 24, 4, 0, tzinfo=timezone.utc)
        assert q.markup is None and "ertaga, 24-dekabr, 09:00" in q.replies[0][0]

    run(scenario)


def test_draft_with_past_time_is_refused(run):
    async def scenario(bot, storage, clock):
        out = await channel.run_tool("draft_channel_post", json.dumps({"text": "Y", "publish_at": "2026-12-23 09:00"}))
        assert "2026-12-23 21:00" in json.loads(out)["error"]  # AI hozirgi vaqtni bilib tuzatsin
        assert bot.sent == []

    run(scenario)


def test_draft_without_time_offers_time_menu(run):
    async def scenario(bot, storage, clock):
        await channel.run_tool("draft_channel_post", json.dumps({"text": "Yangi"}))
        q = FakeQuery(buttons(bot.sent[-1].markup)["🕒 Vaqtini belgilash"])
        await cs.on_button(q)
        await cs.on_button(FakeQuery(buttons(q.markup)["ertaga, 24-dekabr, 09:00"]))
        assert len(await storage.schedule_rows()) == 1

    run(scenario)


def test_time_button_pressed_too_late_does_not_plan(run):
    async def scenario(bot, storage, clock):
        await channel.run_tool("draft_channel_post", json.dumps({"text": "Y", "publish_at": "2026-12-23 21:30"}))
        clock.now += timedelta(hours=1)
        q = FakeQuery(buttons(bot.sent[-1].markup)["🕒 bugun, 23-dekabr, 21:30 ga qo'yish"])
        await cs.on_button(q)
        assert await storage.schedule_rows() == []
        assert buttons(q.markup)  # yangi vaqtlar taklif qilinadi

    run(scenario)


def test_stranger_cannot_use_buttons(run):
    async def scenario(bot, storage, clock):
        pid = await planned()
        for data in (f"cs:now:{pid}", f"cs:del:{pid}", f"cs:show:{pid}"):
            await cs.on_button(FakeQuery(data, STRANGER))
        assert await status(storage, pid) == "pending"
        assert bot.sent == []

    run(scenario)


# --- Ro'yxat va AI vositasi ---


def test_list_shows_post_and_it_can_be_removed(run):
    async def scenario(bot, storage, clock):
        text, markup = await cs.view()
        assert "yo'q" in text
        pid = await planned(60, "**Birinchi** post")
        await planned(30, "Ertaroq post")
        text, markup = await cs.view()
        assert text.index("Ertaroq post") < text.index("Birinchi post")
        await cs.on_button(FakeQuery(f"cs:show:{pid}"))
        assert bot.sent[-1].text == "**Birinchi** post"
        await cs.on_button(FakeQuery(buttons(bot.sent[-1].markup)["🗑 Rejadan olish"]))
        clock.now += timedelta(hours=1)
        await cs.tick()
        assert [m.text for m in bot.to("@sinov")] == ["Ertaroq post"]

    run(scenario)


def test_ai_can_move_and_cancel(run):
    async def scenario(bot, storage, clock):
        a, b = await planned(30, "A"), await planned(30, "B")
        await cs.run_tool(json.dumps({"action": "move", "id": a, "publish_at": "2026-12-25 10:00"}))
        await cs.run_tool(json.dumps({"action": "cancel", "id": b}))
        clock.now += timedelta(minutes=40)
        await cs.tick()
        assert bot.to("@sinov") == []
        prompt = await cs.prompt()
        assert "2026-12-25 10:00" in prompt and f"[{a}]" in prompt and f"[{b}]" not in prompt

    run(scenario)


def test_ai_can_give_time_to_the_last_draft(run):
    async def scenario(bot, storage, clock):
        await channel.run_tool("draft_channel_post", json.dumps({"text": "Eski"}))
        await channel.run_tool("draft_channel_post", json.dumps({"text": "Oxirgi"}))
        await cs.run_tool(json.dumps({"action": "time_for_draft", "publish_at": "2026-12-24 18:30"}))
        assert await storage.schedule_rows() == []  # baribir tugma kerak
        assert bot.sent[-1].text == "Oxirgi"
        await cs.on_button(FakeQuery(buttons(bot.sent[-1].markup)["🕒 ertaga, 24-dekabr, 18:30 ga qo'yish"]))
        assert (await storage.schedule_rows())[0]["text"] == "Oxirgi"

    run(scenario)


@pytest.mark.parametrize("args", ['{"action": "move", "id": 999, "publish_at": "2026-12-25 10:00"}',
                                  '{"action": "cancel"}', '{"action": "boshqa"}', "[]", "{"])
def test_bad_tool_arguments_return_error(run, args):
    async def scenario(bot, storage, clock):
        assert "error" in json.loads(await cs.run_tool(args))

    run(scenario)


def test_schedule_is_hidden_in_groups(run):
    async def scenario(bot, storage, clock):
        await planned(30, "Maxfiy")
        channel.current.set(channel.TurnContext(bot=bot, chat_id=-100, user_id=OWNER))
        assert "Maxfiy" not in await cs.run_tool('{"action": "list"}')
        assert await cs.prompt() == ""

    run(scenario)
