"""Kanal statistikasini chiroyli matn (rich message) ko'rinishida yuborish."""

from datetime import datetime
from zoneinfo import ZoneInfo

from aiogram import Bot

import formatting

TZ = ZoneInfo("Asia/Tashkent")


def _date(iso: str | None) -> str:
    try:
        return datetime.fromisoformat(iso).astimezone(TZ).strftime("%d.%m")
    except (TypeError, ValueError):
        return ""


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
    """Rich message uchun Markdown: jadval, matnli grafik va top postlar."""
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
        scope = result.get("top_posts_scope")
        lines += ["", f"**🏆 Top postlar{f' ({scope})' if scope else ''}:**"]
        for i, p in enumerate(top, 1):
            title = (p.get("text") or "").replace("\n", " ").strip()[:50] or "post"
            lines.append(f"{i}. [{title}]({p['url']}) — 👁 {_num(p.get('views'))}")
    if result.get("note"):
        lines += ["", f"> {result['note']}"]
    return "\n".join(lines)


async def send(bot: Bot, chat_id: int, result: dict) -> None:
    await formatting.send_rich(bot, chat_id, stats_markdown(result))
