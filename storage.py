"""Suhbat tarixini saqlash.

DATABASE_URL bo'lsa — PostgreSQL (Railway avtomatik beradi), bo'lmasa — operativ xotira.
Har foydalanuvchi uchun faqat oxirgi `limit` ta xabar qoladi, eskilari o'zi o'chadi.
RETENTION_DAYS kundan eski xabarlar ham avtomatik o'chiriladi.
"""

import asyncio
import json
import logging
from collections import defaultdict, deque
from datetime import date, datetime, timedelta, timezone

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
-- Admin panel uchun
CREATE TABLE IF NOT EXISTS users (
    user_id    BIGINT PRIMARY KEY,
    first_name TEXT,
    username   TEXT,
    first_seen TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen  TIMESTAMPTZ NOT NULL DEFAULT now(),
    messages   BIGINT      NOT NULL DEFAULT 0,
    blocked    BOOLEAN     NOT NULL DEFAULT false,
    bot_blocked BOOLEAN    NOT NULL DEFAULT false
);
CREATE TABLE IF NOT EXISTS activity (
    day      DATE   NOT NULL,
    user_id  BIGINT NOT NULL,
    messages INT    NOT NULL DEFAULT 0,
    PRIMARY KEY (day, user_id)
);
CREATE TABLE IF NOT EXISTS quiz_results (
    id         BIGSERIAL PRIMARY KEY,
    user_id    BIGINT  NOT NULL,
    title      TEXT    NOT NULL,
    score      INT     NOT NULL,
    total      INT     NOT NULL,
    questions  TEXT    NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS quiz_results_created ON quiz_results (created_at DESC);
CREATE TABLE IF NOT EXISTS broadcasts (
    id         BIGSERIAL PRIMARY KEY,
    text       TEXT NOT NULL,
    target     TEXT NOT NULL,
    sent       INT  NOT NULL DEFAULT 0,
    failed     INT  NOT NULL DEFAULT 0,
    status     TEXT NOT NULL DEFAULT 'running',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS channel_posts (
    channel TEXT NOT NULL,
    post_id BIGINT NOT NULL,
    date    TIMESTAMPTZ,
    text    TEXT NOT NULL DEFAULT '',
    views   INTEGER,
    media   TEXT,
    url     TEXT,
    PRIMARY KEY (channel, post_id)
);
-- "Uch ish" web app (webapp.py): har yozuv alohida JSON
CREATE TABLE IF NOT EXISTS app_items (
    user_id    BIGINT NOT NULL,
    item_id    TEXT   NOT NULL,
    data       TEXT   NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, item_id)
);
-- Kanalga belgilangan vaqtda chiqadigan postlar (channel_schedule.py)
CREATE TABLE IF NOT EXISTS channel_schedule (
    id         BIGSERIAL PRIMARY KEY,
    user_id    BIGINT      NOT NULL,
    text       TEXT        NOT NULL,
    photo      TEXT,
    buttons    TEXT        NOT NULL DEFAULT '[]',
    publish_at TIMESTAMPTZ NOT NULL,
    status     TEXT        NOT NULL DEFAULT 'pending',
    claimed_at TIMESTAMPTZ,
    link       TEXT,
    error      TEXT,
    notified   BOOLEAN     NOT NULL DEFAULT false,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS channel_schedule_status ON channel_schedule (status, publish_at);
"""

USER_FIELDS = ("user_id", "first_name", "username", "first_seen", "last_seen", "messages", "blocked", "bot_blocked")


class MemoryStorage:
    def __init__(self, limit: int):
        self._data: dict[int, deque] = defaultdict(lambda: deque(maxlen=limit))
        self._emoji: dict[str, str] = {}
        self._users: dict[int, dict] = {}
        self._activity: dict[tuple[date, int], int] = defaultdict(int)
        self._quizzes: list[dict] = []
        self._broadcasts: list[dict] = []
        self._settings: dict[str, str] = {}
        self._posts: dict[str, dict[int, dict]] = defaultdict(dict)
        self._app_items: dict[int, dict[str, dict]] = defaultdict(dict)
        self._schedule: dict[int, dict] = {}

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

    # --- admin panel ---

    async def touch_user(self, user_id: int, first_name: str | None, username: str | None, day: date) -> bool:
        now = datetime.now(timezone.utc)
        u = self._users.setdefault(user_id, {
            "user_id": user_id, "first_seen": now, "messages": 0, "blocked": False, "bot_blocked": False,
        })
        u.update(first_name=first_name, username=username, last_seen=now, bot_blocked=False)
        u["messages"] += 1
        self._activity[(day, user_id)] += 1
        return u["blocked"]

    async def blocked_ids(self) -> set[int]:
        return {u["user_id"] for u in self._users.values() if u["blocked"]}

    async def set_blocked(self, user_id: int, blocked: bool) -> None:
        if user_id in self._users:
            self._users[user_id]["blocked"] = blocked

    async def set_bot_blocked(self, user_id: int) -> None:
        if user_id in self._users:
            self._users[user_id]["bot_blocked"] = True

    async def user(self, user_id: int) -> dict | None:
        u = self._users.get(user_id)
        return dict(u) if u else None

    async def users(self, query: str = "", limit: int = 100, offset: int = 0) -> tuple[list[dict], int]:
        q = query.lower().lstrip("@")
        rows = [
            dict(u) for u in self._users.values()
            if not q or q in str(u["user_id"]) or q in (u["first_name"] or "").lower() or q in (u["username"] or "").lower()
        ]
        rows.sort(key=lambda u: u["last_seen"], reverse=True)
        return rows[offset : offset + limit], len(rows)

    async def broadcast_targets(self) -> list[int]:
        return [u["user_id"] for u in self._users.values() if not u["blocked"] and not u["bot_blocked"]]

    async def overview(self, today: date, days: int = 14) -> dict:
        week = today - timedelta(days=6)
        series = []
        for i in range(days - 1, -1, -1):
            d = today - timedelta(days=i)
            items = [(uid, n) for (dd, uid), n in self._activity.items() if dd == d]
            series.append({"day": d, "users": len(items), "messages": sum(n for _, n in items)})
        new_today = sum(1 for u in self._users.values() if u["first_seen"].date() == today)
        return {
            "users": len(self._users),
            "blocked": sum(1 for u in self._users.values() if u["blocked"]),
            "new_today": new_today,
            "active_today": series[-1]["users"],
            "active_week": len({uid for (d, uid) in self._activity if d >= week}),
            "messages_today": series[-1]["messages"],
            "messages_total": sum(u["messages"] for u in self._users.values()),
            "quizzes": len(self._quizzes),
            "series": series,
        }

    async def quiz_add(self, user_id: int, title: str, score: int, total: int, questions: list[dict]) -> None:
        self._quizzes.insert(0, {
            "id": len(self._quizzes) + 1, "user_id": user_id, "title": title, "score": score, "total": total,
            "questions": json.dumps(questions, ensure_ascii=False), "created_at": datetime.now(timezone.utc),
        })

    async def quizzes(self, user_id: int | None = None, limit: int = 100) -> list[dict]:
        rows = [dict(q) for q in self._quizzes if user_id is None or q["user_id"] == user_id]
        return rows[:limit]

    async def quiz(self, quiz_id: int) -> dict | None:
        return next((dict(q) for q in self._quizzes if q["id"] == quiz_id), None)

    async def broadcast_add(self, text: str, target: str) -> int:
        b = {"id": len(self._broadcasts) + 1, "text": text, "target": target, "sent": 0, "failed": 0,
             "status": "running", "created_at": datetime.now(timezone.utc)}
        self._broadcasts.insert(0, b)
        return b["id"]

    async def broadcast_update(self, bid: int, sent: int, failed: int, status: str) -> None:
        for b in self._broadcasts:
            if b["id"] == bid:
                b.update(sent=sent, failed=failed, status=status)

    async def broadcasts(self, limit: int = 20) -> list[dict]:
        return [dict(b) for b in self._broadcasts[:limit]]

    async def settings_all(self) -> dict[str, str]:
        return dict(self._settings)

    async def setting_set(self, key: str, value: str) -> None:
        if value:
            self._settings[key] = value
        else:
            self._settings.pop(key, None)

    async def setting_get(self, key: str) -> str | None:
        return self._settings.get(key)

    async def setting_claim(self, key: str, value: str) -> bool:
        if self._settings.get(key) == value:
            return False
        self._settings[key] = value
        return True

    # --- Kanal postlari arxivi ---
    async def channel_posts_upsert(self, channel: str, posts: list[dict]) -> None:
        store = self._posts[channel.lower()]
        for p in posts:
            old = store.get(p["id"], {})
            store[p["id"]] = {
                "id": p["id"],
                "date": p.get("date") or old.get("date"),
                "text": p.get("text") or old.get("text") or "",
                "views": p.get("views") if p.get("views") is not None else old.get("views"),
                "media": p.get("media") or old.get("media"),
                "url": p.get("url") or old.get("url"),
            }

    async def channel_posts_meta(self, channel: str) -> dict:
        store = self._posts.get(channel.lower()) or {}
        dates = [p["date"] for p in store.values() if p["date"]]
        return {
            "count": len(store),
            "max_id": max(store) if store else None,
            "first_date": min(dates).isoformat() if dates else None,
            "last_date": max(dates).isoformat() if dates else None,
        }

    async def channel_posts_query(self, channel: str, query: str | None, limit: int,
                                  before_id: int | None, oldest_first: bool,
                                  by_views: bool = False) -> tuple[list[dict], int]:
        items = list((self._posts.get(channel.lower()) or {}).values())
        if query:
            q = query.lower()
            items = [p for p in items if q in (p["text"] or "").lower()]
        matched = len(items)
        if before_id:
            items = [p for p in items if p["id"] < before_id]
        if by_views:
            items.sort(key=lambda p: (p["views"] is not None, p["views"] or 0, p["id"]), reverse=True)
        else:
            items.sort(key=lambda p: p["id"], reverse=not oldest_first)
        return [_post_out(p) for p in items[:limit]], matched

    # --- "Uch ish" web app ---
    async def app_items(self, user_id: int) -> list[dict]:
        return list(self._app_items[user_id].values())

    async def app_item_set(self, user_id: int, item_id: str, data: dict, max_items: int) -> bool:
        items = self._app_items[user_id]
        if item_id not in items and len(items) >= max_items:
            return False
        items[item_id] = data
        return True

    async def app_item_delete(self, user_id: int, item_id: str) -> None:
        self._app_items[user_id].pop(item_id, None)

    # --- Rejalashtirilgan kanal postlari ---
    async def schedule_add(self, user_id: int, text: str, photo: str | None, buttons: list[dict],
                           publish_at: datetime) -> int:
        pid = len(self._schedule) + 1
        self._schedule[pid] = {
            "id": pid, "user_id": user_id, "text": text, "photo": photo, "buttons": buttons, "publish_at": publish_at,
            "status": "pending", "claimed_at": None, "link": None, "error": None, "notified": False,
        }
        return pid

    async def schedule_rows(self, statuses: list[str] | None = None, ids: list[int] | None = None,
                            notified: bool | None = None) -> list[dict]:
        rows = [
            dict(r) for r in self._schedule.values()
            if (statuses is None or r["status"] in statuses) and (ids is None or r["id"] in ids)
            and (notified is None or r["notified"] == notified)
        ]
        return sorted(rows, key=lambda r: (r["publish_at"], r["id"]))

    async def schedule_set(self, pid: int, where: dict[str, list], **fields) -> dict | None:
        row = self._schedule.get(pid)
        if row is None or any(row[k] not in allowed for k, allowed in where.items()):
            return None
        row.update(fields)
        return dict(row)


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

    # --- admin panel ---

    async def touch_user(self, user_id: int, first_name: str | None, username: str | None, day: date) -> bool:
        async with self.pool.acquire() as conn, conn.transaction():
            blocked = await conn.fetchval(
                """INSERT INTO users (user_id, first_name, username, messages) VALUES ($1, $2, $3, 1)
                   ON CONFLICT (user_id) DO UPDATE SET first_name = EXCLUDED.first_name,
                       username = EXCLUDED.username, last_seen = now(), messages = users.messages + 1,
                       bot_blocked = false
                   RETURNING blocked""",
                user_id, first_name, username,
            )
            await conn.execute(
                """INSERT INTO activity (day, user_id, messages) VALUES ($1, $2, 1)
                   ON CONFLICT (day, user_id) DO UPDATE SET messages = activity.messages + 1""",
                day, user_id,
            )
        return bool(blocked)

    async def blocked_ids(self) -> set[int]:
        return {r["user_id"] for r in await self.pool.fetch("SELECT user_id FROM users WHERE blocked")}

    async def set_blocked(self, user_id: int, blocked: bool) -> None:
        await self.pool.execute("UPDATE users SET blocked = $2 WHERE user_id = $1", user_id, blocked)

    async def set_bot_blocked(self, user_id: int) -> None:
        await self.pool.execute("UPDATE users SET bot_blocked = true WHERE user_id = $1", user_id)

    async def user(self, user_id: int) -> dict | None:
        r = await self.pool.fetchrow("SELECT * FROM users WHERE user_id = $1", user_id)
        return dict(r) if r else None

    async def users(self, query: str = "", limit: int = 100, offset: int = 0) -> tuple[list[dict], int]:
        q = query.strip().lstrip("@")
        where, args = "", []
        if q:
            where = ("WHERE user_id::text LIKE $1 OR first_name ILIKE $1 OR username ILIKE $1")
            args = [f"%{q.replace('%', '').replace('_', '')}%"]
        total = await self.pool.fetchval(f"SELECT count(*) FROM users {where}", *args)
        rows = await self.pool.fetch(
            f"SELECT * FROM users {where} ORDER BY last_seen DESC LIMIT {int(limit)} OFFSET {int(offset)}", *args
        )
        return [dict(r) for r in rows], total

    async def broadcast_targets(self) -> list[int]:
        rows = await self.pool.fetch("SELECT user_id FROM users WHERE NOT blocked AND NOT bot_blocked")
        return [r["user_id"] for r in rows]

    async def overview(self, today: date, days: int = 14) -> dict:
        start = today - timedelta(days=days - 1)
        rows = await self.pool.fetch(
            "SELECT day, count(*) AS users, sum(messages) AS messages FROM activity "
            "WHERE day >= $1 GROUP BY day", start,
        )
        by_day = {r["day"]: r for r in rows}
        series = [
            {"day": d, "users": by_day[d]["users"] if d in by_day else 0,
             "messages": int(by_day[d]["messages"]) if d in by_day else 0}
            for d in (start + timedelta(days=i) for i in range(days))
        ]
        r = await self.pool.fetchrow(
            """SELECT (SELECT count(*) FROM users) AS users,
                      (SELECT count(*) FROM users WHERE blocked) AS blocked,
                      (SELECT count(*) FROM users WHERE (first_seen AT TIME ZONE 'Asia/Tashkent')::date = $1) AS new_today,
                      (SELECT count(DISTINCT user_id) FROM activity WHERE day >= $2) AS active_week,
                      (SELECT coalesce(sum(messages), 0) FROM users) AS messages_total,
                      (SELECT count(*) FROM quiz_results) AS quizzes""",
            today, today - timedelta(days=6),
        )
        return {
            **dict(r),
            "messages_total": int(r["messages_total"]),
            "active_today": series[-1]["users"],
            "messages_today": series[-1]["messages"],
            "series": series,
        }

    async def quiz_add(self, user_id: int, title: str, score: int, total: int, questions: list[dict]) -> None:
        await self.pool.execute(
            "INSERT INTO quiz_results (user_id, title, score, total, questions) VALUES ($1, $2, $3, $4, $5)",
            user_id, title, score, total, json.dumps(questions, ensure_ascii=False),
        )

    async def quizzes(self, user_id: int | None = None, limit: int = 100) -> list[dict]:
        if user_id is None:
            rows = await self.pool.fetch("SELECT * FROM quiz_results ORDER BY id DESC LIMIT $1", limit)
        else:
            rows = await self.pool.fetch(
                "SELECT * FROM quiz_results WHERE user_id = $1 ORDER BY id DESC LIMIT $2", user_id, limit
            )
        return [dict(r) for r in rows]

    async def quiz(self, quiz_id: int) -> dict | None:
        r = await self.pool.fetchrow("SELECT * FROM quiz_results WHERE id = $1", quiz_id)
        return dict(r) if r else None

    async def broadcast_add(self, text: str, target: str) -> int:
        return await self.pool.fetchval(
            "INSERT INTO broadcasts (text, target) VALUES ($1, $2) RETURNING id", text, target
        )

    async def broadcast_update(self, bid: int, sent: int, failed: int, status: str) -> None:
        await self.pool.execute(
            "UPDATE broadcasts SET sent = $2, failed = $3, status = $4 WHERE id = $1", bid, sent, failed, status
        )

    async def broadcasts(self, limit: int = 20) -> list[dict]:
        rows = await self.pool.fetch("SELECT * FROM broadcasts ORDER BY id DESC LIMIT $1", limit)
        return [dict(r) for r in rows]

    async def settings_all(self) -> dict[str, str]:
        return {r["key"]: r["value"] for r in await self.pool.fetch("SELECT key, value FROM settings")}

    async def setting_set(self, key: str, value: str) -> None:
        if value:
            await self.pool.execute(
                "INSERT INTO settings (key, value) VALUES ($1, $2) "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", key, value,
            )
        else:
            await self.pool.execute("DELETE FROM settings WHERE key = $1", key)

    async def setting_get(self, key: str) -> str | None:
        return await self.pool.fetchval("SELECT value FROM settings WHERE key = $1", key)

    async def setting_claim(self, key: str, value: str) -> bool:
        """Qiymatni faqat o'zgargan bo'lsa yozadi. Deploy paytida ikki nusxa ishlasa ham, bittasi True oladi."""
        return await self.pool.fetchval(
            "INSERT INTO settings (key, value) VALUES ($1, $2) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value "
            "WHERE settings.value <> EXCLUDED.value RETURNING true", key, value,
        ) or False

    # --- Kanal postlari arxivi ---
    async def channel_posts_upsert(self, channel: str, posts: list[dict]) -> None:
        await self.pool.executemany(
            "INSERT INTO channel_posts (channel, post_id, date, text, views, media, url) "
            "VALUES ($1, $2, $3, $4, $5, $6, $7) ON CONFLICT (channel, post_id) DO UPDATE SET "
            "date = COALESCE(EXCLUDED.date, channel_posts.date), "
            "text = CASE WHEN EXCLUDED.text <> '' THEN EXCLUDED.text ELSE channel_posts.text END, "
            "views = COALESCE(EXCLUDED.views, channel_posts.views), "
            "media = COALESCE(EXCLUDED.media, channel_posts.media), "
            "url = COALESCE(EXCLUDED.url, channel_posts.url)",
            [(channel.lower(), p["id"], p.get("date"), p.get("text") or "", p.get("views"),
              p.get("media"), p.get("url")) for p in posts],
        )

    async def channel_posts_meta(self, channel: str) -> dict:
        row = await self.pool.fetchrow(
            "SELECT count(*) AS count, max(post_id) AS max_id, min(date) AS first_date, max(date) AS last_date "
            "FROM channel_posts WHERE channel = $1", channel.lower(),
        )
        return {
            "count": row["count"],
            "max_id": row["max_id"],
            "first_date": row["first_date"].isoformat() if row["first_date"] else None,
            "last_date": row["last_date"].isoformat() if row["last_date"] else None,
        }

    async def channel_posts_query(self, channel: str, query: str | None, limit: int,
                                  before_id: int | None, oldest_first: bool,
                                  by_views: bool = False) -> tuple[list[dict], int]:
        where, args = "channel = $1", [channel.lower()]
        if query:
            args.append(f"%{query}%")
            where += f" AND text ILIKE ${len(args)}"
        matched = await self.pool.fetchval(f"SELECT count(*) FROM channel_posts WHERE {where}", *args)
        if before_id:
            args.append(int(before_id))
            where += f" AND post_id < ${len(args)}"
        args.append(int(limit))
        rows = await self.pool.fetch(
            f"SELECT post_id AS id, date, text, views, media, url FROM channel_posts WHERE {where} "
            f"ORDER BY {'views DESC NULLS LAST, post_id DESC' if by_views else 'post_id ' + ('ASC' if oldest_first else 'DESC')} LIMIT ${len(args)}", *args,
        )
        return [_post_out(dict(r)) for r in rows], matched

    # --- "Uch ish" web app ---
    async def app_items(self, user_id: int) -> list[dict]:
        rows = await self.pool.fetch("SELECT data FROM app_items WHERE user_id = $1 ORDER BY item_id", user_id)
        return [json.loads(r["data"]) for r in rows]

    async def app_item_set(self, user_id: int, item_id: str, data: dict, max_items: int) -> bool:
        """Yozadi yoki yangilaydi. Yangi yozuv limitdan oshsa, False."""
        result = await self.pool.execute(
            """INSERT INTO app_items (user_id, item_id, data)
               SELECT $1, $2, $3
               WHERE EXISTS (SELECT 1 FROM app_items WHERE user_id = $1 AND item_id = $2)
                  OR (SELECT count(*) FROM app_items WHERE user_id = $1) < $4
               ON CONFLICT (user_id, item_id) DO UPDATE SET data = EXCLUDED.data, updated_at = now()""",
            user_id, item_id, json.dumps(data, ensure_ascii=False), max_items,
        )
        return result.endswith(" 1")

    async def app_item_delete(self, user_id: int, item_id: str) -> None:
        await self.pool.execute("DELETE FROM app_items WHERE user_id = $1 AND item_id = $2", user_id, item_id)

    # --- Rejalashtirilgan kanal postlari ---
    async def schedule_add(self, user_id: int, text: str, photo: str | None, buttons: list[dict],
                           publish_at: datetime) -> int:
        return await self.pool.fetchval(
            "INSERT INTO channel_schedule (user_id, text, photo, buttons, publish_at) "
            "VALUES ($1, $2, $3, $4, $5) RETURNING id",
            user_id, text, photo, json.dumps(buttons, ensure_ascii=False), publish_at,
        )

    async def schedule_rows(self, statuses: list[str] | None = None, ids: list[int] | None = None,
                            notified: bool | None = None) -> list[dict]:
        rows = await self.pool.fetch(
            """SELECT * FROM channel_schedule
               WHERE ($1::text[] IS NULL OR status = ANY($1)) AND ($2::bigint[] IS NULL OR id = ANY($2))
                 AND ($3::boolean IS NULL OR notified = $3)
               ORDER BY publish_at, id""",
            statuses, ids, notified,
        )
        return [_schedule_out(r) for r in rows]

    async def schedule_set(self, pid: int, where: dict[str, list], **fields) -> dict | None:
        """Shart hali to'g'ri bo'lsagina yangilaydi (bitta so'rovda) va yangi qatorni qaytaradi, aks holda None.
        Ustun nomlari faqat koddan keladi."""
        args = [pid, *fields.values(), *where.values()]
        sets = ", ".join(f"{k} = ${i}" for i, k in enumerate(fields, 2))
        conds = "".join(f" AND {k} = ANY(${i})" for i, k in enumerate(where, 2 + len(fields)))
        row = await self.pool.fetchrow(f"UPDATE channel_schedule SET {sets} WHERE id = $1{conds} RETURNING *", *args)
        return _schedule_out(row) if row else None

    async def cleanup_old(self) -> int:
        result = await self.pool.execute(
            "DELETE FROM messages WHERE created_at < now() - make_interval(days => $1)",
            self.retention_days,
        )
        await self.pool.execute(
            "DELETE FROM channel_schedule WHERE status IN ('sent', 'cancelled') "
            "AND GREATEST(publish_at, created_at) < now() - make_interval(days => $1)",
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


def _schedule_out(row) -> dict:
    return {**dict(row), "buttons": json.loads(row["buttons"])}


def _post_out(p: dict) -> dict:
    d = p.get("date")
    return {**p, "date": d.isoformat() if hasattr(d, "isoformat") else d}


def make_storage(database_url: str | None, limit: int, retention_days: int):
    if database_url:
        # Ba'zi xizmatlar "postgres://" beradi, asyncpg ikkalasini ham qabul qiladi
        return PostgresStorage(database_url, limit, retention_days)
    return MemoryStorage(limit)
