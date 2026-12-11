"""Kanal statistikasi uchun HTML widget (Bot API 10.4: sendWidget).

Widget faqat shaxsiy chatda ishlaydi. Ma'lumot chat_data orqali (<=1024 bayt JSON) beriladi,
"Yangilash" tugmasi botga 'refresh' so'rovini yuboradi, bot statistikani qayta hisoblab,
editMessageWidgetData bilan widgetni yangilaydi.
"""

import json
import logging
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from aiogram import Bot, Router
from aiogram.types import WidgetQuery

log = logging.getLogger("genty.widget")

HTML = (Path(__file__).parent / "stats_widget.html").read_text(encoding="utf-8")
TZ = ZoneInfo("Asia/Tashkent")
MAX_DATA = 1024

router = Router()


def _date(iso: str | None) -> str:
    try:
        return datetime.fromisoformat(iso).astimezone(TZ).strftime("%d.%m")
    except (TypeError, ValueError):
        return ""


def build_data(result: dict) -> str:
    """Statistikani widget uchun ixcham JSON ga aylantiradi (1024 baytdan oshmaydi)."""
    series = result.get("series") or []
    top = [
        [p.get("views") or 0, (p.get("text") or "").replace("\n", " ")[:40] or p.get("url", "")]
        for p in (result.get("top_posts") or [])[:5]
    ]
    data = {
        "t": (result.get("title") or "Kanal")[:40],
        "s": result.get("subscribers"),
        "a": result.get("avg_views"),
        "r": result.get("avg_reach_percent"),
        "v": [p["views"] for p in series][-20:],
        "d": [_date(p["date"]) for p in series][-20:],
        "top": top,
        "u": datetime.now(TZ).strftime("%d.%m %H:%M"),
    }
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    # Sig'masa, avval matnlarni, keyin postlar sonini qisqartiramiz
    while len(raw.encode()) > MAX_DATA:
        if any(len(t[1]) > 15 for t in data["top"]):
            data["top"] = [[v, t[:15]] for v, t in data["top"]]
        elif len(data["top"]) > 3:
            data["top"] = data["top"][:3]
        elif len(data["v"]) > 8:
            data["v"], data["d"] = data["v"][2:], data["d"][2:]
        else:
            data["top"], data["d"] = [], []
        raw = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return raw


async def send(bot: Bot, chat_id: int, result: dict) -> bool:
    """Widgetni yuboradi. Ishlamasa (eski ilova, cheklov), False qaytaradi."""
    try:
        await bot.send_widget(
            chat_id=chat_id,
            html=HTML,
            chat_data=build_data(result),
            allow_queries=True,
            caption=f"📊 {result.get('title') or 'Kanal'} statistikasi",
        )
        return True
    except Exception as e:  # noqa: BLE001
        log.warning("Widget yuborilmadi: %s", e)
        return False


@router.widget_query()
async def on_widget_query(query: WidgetQuery, bot: Bot) -> None:
    import channel  # aylanma importdan qochish uchun

    if query.from_user.id not in channel.OWNER_IDS or query.data != "refresh" or not channel.ENABLED:
        await bot.answer_widget_query(widget_query_id=query.id, data="denied")
        return
    try:
        result = await channel.compute_stats(bot)
        await bot.edit_message_widget_data(
            chat_id=query.chat.id, message_id=query.message_id, chat_data=build_data(result)
        )
        await bot.answer_widget_query(widget_query_id=query.id, data="ok")
    except Exception:  # noqa: BLE001
        log.exception("Widget yangilanmadi")
        await bot.answer_widget_query(widget_query_id=query.id, data="error")
