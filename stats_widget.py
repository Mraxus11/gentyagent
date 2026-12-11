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


# Telegram hozircha oddiy botlarga widget yuborishni cheklagan (INPUT_MEDIA_WIDGET_NOT_ALLOWED).
# Bir marta shu xato kelsa, qayta urinmaymiz va chiroyli matnli statistikani yuboramiz.
_not_allowed = False

BARS = " ▁▂▃▄▅▆▇█"


def _num(x) -> str:
    if x is None:
        return "—"
    if x >= 1_000_000:
        return f"{x / 1_000_000:.1f}M"
    if x >= 1_000:
        return f"{x / 1_000:.1f}K"
    return str(x)


def stats_markdown(result: dict) -> str:
    """Widget ishlamaganda: rich message uchun Markdown (jadval + matnli grafik)."""
    lines = [f"## 📊 {result.get('title') or 'Kanal'}", ""]
    lines += [
        "| Ko'rsatkich | Qiymat |",
        "|---|---|",
        f"| 👥 Obunachilar | **{_num(result.get('subscribers'))}** |",
        f"| 👁 O'rtacha ko'rish | **{_num(result.get('avg_views'))}** |",
        f"| 📈 Qamrov | **{result.get('avg_reach_percent', '—')}%** |",
        f"| 🔝 Eng ko'p | {_num(result.get('max_views'))} |",
        f"| 🔻 Eng kam | {_num(result.get('min_views'))} |",
    ]
    series = [p["views"] for p in (result.get("series") or [])][-20:]
    if series:
        m = max(series) or 1
        spark = "".join(BARS[max(1, round(v / m * 8))] for v in series)
        dates = [_date(p["date"]) for p in (result.get("series") or [])][-20:]
        lines += ["", f"**So'nggi {len(series)} post ko'rishlari** ({dates[0]} — {dates[-1]}):", f"`{spark}`"]
    top = (result.get("top_posts") or [])[:5]
    if top:
        lines += ["", "**🏆 Top postlar:**"]
        for i, p in enumerate(top, 1):
            title = (p.get("text") or "").replace("\n", " ").strip()[:50] or "post"
            lines.append(f"{i}. [{title}]({p['url']}) — 👁 {_num(p.get('views'))}")
    if result.get("note"):
        lines += ["", f"> {result['note']}"]
    return "\n".join(lines)


async def send(bot: Bot, chat_id: int, result: dict) -> bool:
    """Widgetni yuboradi. Ishlamasa (cheklov, eski ilova), matnli statistika yuboradi va False qaytaradi."""
    global _not_allowed
    if _not_allowed:
        await _send_text(bot, chat_id, result)
        return False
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
        if "NOT_ALLOWED" in str(e):
            _not_allowed = True
        await _send_text(bot, chat_id, result)
        return False


async def _send_text(bot: Bot, chat_id: int, result: dict) -> None:
    import formatting

    await formatting.send_rich(bot, chat_id, stats_markdown(result))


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
