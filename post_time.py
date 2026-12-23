"""Kanal postlari uchun vaqt: Toshkent vaqtini o'qish va o'zbekcha ko'rsatish."""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Tashkent")
FORMAT = "%Y-%m-%d %H:%M"
MAX_AHEAD = timedelta(days=366)
WEEKDAYS = ("dushanba", "seshanba", "chorshanba", "payshanba", "juma", "shanba", "yakshanba")
MONTHS = ("yanvar", "fevral", "mart", "aprel", "may", "iyun", "iyul", "avgust", "sentabr", "oktabr", "noyabr", "dekabr")


def now() -> datetime:
    return datetime.now(timezone.utc)


def stamp(when: datetime) -> str:
    """AI uchun: YYYY-MM-DD HH:MM, Toshkent vaqti."""
    return when.astimezone(TZ).strftime(FORMAT)


def parse(value: str, current: datetime) -> datetime:
    """"YYYY-MM-DD HH:MM" (Toshkent) -> UTC. Xato matni AI ga qaytadi, shuning uchun hozirgi vaqt ham aytiladi."""
    hint = f"Hozir {stamp(current)} (Toshkent)."
    try:
        when = datetime.strptime(str(value).strip().replace("T", " ")[:16], FORMAT).replace(tzinfo=TZ)
    except ValueError:
        raise ValueError(f"Vaqt YYYY-MM-DD HH:MM ko'rinishida bo'lsin. {hint}") from None
    if when <= current:
        raise ValueError(f"Bu vaqt o'tib ketgan. {hint}")
    if when > current + MAX_AHEAD:
        raise ValueError(f"Vaqt bir yildan uzoq bo'lmasin. {hint}")
    return when.astimezone(timezone.utc)


def label(when: datetime, current: datetime) -> str:
    """Odam uchun: "ertaga, 24-dekabr, 09:00"."""
    local = when.astimezone(TZ)
    days = (local.date() - current.astimezone(TZ).date()).days
    day = {0: "bugun", 1: "ertaga"}.get(days, WEEKDAYS[local.weekday()])
    return f"{day}, {local.day}-{MONTHS[local.month - 1]}, {local:%H:%M}"


def presets(current: datetime) -> list[tuple[str, datetime]]:
    """Tugmalar uchun tayyor vaqtlar (faqat kelajakdagilari)."""
    local = current.astimezone(TZ).replace(second=0, microsecond=0)
    times = [local + timedelta(hours=1)]
    for days, hour in ((0, 20), (1, 9), (1, 13), (1, 20), (2, 9)):
        when = (local + timedelta(days=days)).replace(hour=hour, minute=0)
        if when > current + timedelta(minutes=5):
            times.append(when)
    return [(label(t, current), t.astimezone(timezone.utc)) for t in dict.fromkeys(times)]
