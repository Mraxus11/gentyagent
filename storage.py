"""Suhbat tarixini saqlash.

DATABASE_URL bo'lsa — PostgreSQL (Railway avtomatik beradi), bo'lmasa — operativ xotira.
Har foydalanuvchi uchun faqat oxirgi `limit` ta xabar qoladi, eskilari o'zi o'chadi.
RETENTION_DAYS kundan eski xabarlar ham avtomatik o'chiriladi.
"""

import asyncio
import logging
from collections import defaultdict, deque

log = logging.getLogger("genty.storage")

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    id         BIGSERIAL PRIMARY KEY,
    user_id    BIGINT      NOT NULL,
    role       TEXT        NOT NULL,
    content    TEXT        NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS messages_user_id_id ON messages (user_id, id DESC);
CREATE INDEX IF NOT EXISTS messages_created_at ON messages (created_at);
CREATE TABLE IF NOT EXISTS custom_emoji (
    alt        TEXT PRIMARY KEY,
    emoji_id   TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""


class MemoryStorage:
    def __init__(self, limit: int):
        self._data: dict[int, deque] = defaultdict(lambda: deque(maxlen=limit))
        self._emoji: dict[str, str] = {}

    async def start(self) -> None:
        log.warning("DATABASE_URL yo'q — tarix faqat xotirada (qayta ishga tushsa o'chadi)")

    async def close(self) -> None:
        pass

    async def get(self, user_id: int) -> list[dict]:
        return list(self._data[user_id])

    async def add(self, user_id: int, role: str, content: str) -> None:
        self._data[user_id].append({"role": role, "content": content})

    async def clear(self, user_id: int) -> None:
        self._data.pop(user_id, None)

    async def emoji_all(self) -> dict[str, str]:
        return dict(self._emoji)

    async def emoji_set(self, alt: str, emoji_id: str) -> None:
        self._emoji[alt] = emoji_id


class PostgresStorage:
    def __init__(self, dsn: str, limit: int, retention_days: int):
        self.dsn = dsn
        self.limit = limit
        self.retention_days = retention_days
        self.pool = None
        self._cleanup_task = None

    async def start(self) -> None:
        import asyncpg

        self.pool = await asyncpg.create_pool(self.dsn, min_size=1, max_size=5)
        async with self.pool.acquire() as conn:
            await conn.execute(SCHEMA)
        if self.retention_days > 0:
            self._cleanup_task = asyncio.create_task(self._cleanup_loop())
        log.info("PostgreSQL ulandi (limit=%s, saqlash muddati=%s kun)", self.limit, self.retention_days)

    async def close(self) -> None:
        if self._cleanup_task:
            self._cleanup_task.cancel()
        if self.pool:
            await self.pool.close()

    async def get(self, user_id: int) -> list[dict]:
        rows = await self.pool.fetch(
            "SELECT role, content FROM messages WHERE user_id = $1 ORDER BY id DESC LIMIT $2",
            user_id,
            self.limit,
        )
        return [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]

    async def add(self, user_id: int, role: str, content: str) -> None:
        async with self.pool.acquire() as conn, conn.transaction():
            await conn.execute(
                "INSERT INTO messages (user_id, role, content) VALUES ($1, $2, $3)",
                user_id, role, content,
            )
            # Oxirgi `limit` tadan eskilarini o'chirish
            await conn.execute(
                """DELETE FROM messages WHERE user_id = $1 AND id < (
                       SELECT min(id) FROM (
                           SELECT id FROM messages WHERE user_id = $1 ORDER BY id DESC LIMIT $2
                       ) t)""",
                user_id, self.limit,
            )

    async def clear(self, user_id: int) -> None:
        await self.pool.execute("DELETE FROM messages WHERE user_id = $1", user_id)

    async def emoji_all(self) -> dict[str, str]:
        rows = await self.pool.fetch("SELECT alt, emoji_id FROM custom_emoji")
        return {r["alt"]: r["emoji_id"] for r in rows}

    async def emoji_set(self, alt: str, emoji_id: str) -> None:
        await self.pool.execute(
            "INSERT INTO custom_emoji (alt, emoji_id) VALUES ($1, $2) "
            "ON CONFLICT (alt) DO UPDATE SET emoji_id = EXCLUDED.emoji_id",
            alt, emoji_id,
        )

    async def cleanup_old(self) -> int:
        result = await self.pool.execute(
            "DELETE FROM messages WHERE created_at < now() - make_interval(days => $1)",
            self.retention_days,
        )
        return int(result.split()[-1])

    async def _cleanup_loop(self) -> None:
        while True:
            try:
                deleted = await self.cleanup_old()
                if deleted:
                    log.info("%s ta eski xabar o'chirildi", deleted)
            except Exception:  # noqa: BLE001
                log.exception("Eski xabarlarni tozalashda xato")
            await asyncio.sleep(6 * 3600)


def make_storage(database_url: str | None, limit: int, retention_days: int):
    if database_url:
        # Ba'zi xizmatlar "postgres://" beradi, asyncpg ikkalasini ham qabul qiladi
        return PostgresStorage(database_url, limit, retention_days)
    return MemoryStorage(limit)
