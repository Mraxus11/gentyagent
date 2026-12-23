"""Admin panel (veb-dashboard): foydalanuvchilar, statistika, testlar, kanal, xabar tarqatish, sozlamalar.

Bot bilan bitta jarayonda ishlaydi (aiohttp, aiogram bilan birga keladi), shuning uchun Railway'da
alohida xizmat kerak emas. Yoqish uchun ADMIN_PASSWORD env o'rnating va Railway'da domen oching.

Xavfsizlik:
  - parol faqat env'da (ADMIN_PASSWORD), repoda emas;
  - sessiya cookie HMAC bilan imzolangan, HttpOnly + SameSite=Strict (+ Secure HTTPS'da);
  - har bir POST formada CSRF token;
  - noto'g'ri parol: IP bo'yicha 10 daqiqada 5 ta urinish;
  - foydalanuvchi yozgan matnlar HTML'da doim escape qilinadi.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import time
from datetime import date, datetime
from html import escape
from zoneinfo import ZoneInfo

from aiogram import BaseMiddleware, Bot
from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import Message
from aiohttp import web

import channel
import formatting
import quiz
import webapp

log = logging.getLogger("genty.admin")

TZ = ZoneInfo("Asia/Tashkent")
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")
ENABLED = bool(ADMIN_PASSWORD)
PORT = int(os.getenv("PORT", "8080"))
SESSION_HOURS = int(os.getenv("ADMIN_SESSION_HOURS", "72"))
COOKIE = "genty_admin"
STARTED = time.time()

# Sozlamalar (bazada saqlanadi, bot darhol ishlatadi)
SETTINGS = {
    "ai_model": "AI modeli (bo'sh = env'dagi AI_MODEL)",
    "extra_prompt": "Bot xarakteriga qo'shimcha ko'rsatma (system prompt oxiriga qo'shiladi)",
    "maintenance": "Texnik ishlar rejimi: yoqilsa, egasidan boshqalarga bot javob bermaydi",
    "maintenance_text": "Texnik ishlar paytidagi xabar",
}
settings: dict[str, str] = {}
blocked: set[int] = set()

_storage = None
_bot: Bot | None = None
# bot.py beradi: joriy holat (model, yoqilgan imkoniyatlar)
bot_info = lambda: {}  # noqa: E731
_secret = b""
_fails: dict[str, list[float]] = {}
_broadcast_task: asyncio.Task | None = None
_broadcast_state: dict = {}


def today() -> date:
    return datetime.now(TZ).date()


# --- Bot tomoni: foydalanuvchini qayd etish va bloklash ---


class TrackMiddleware(BaseMiddleware):
    """Har bir xabarda foydalanuvchini bazaga yozadi; bloklangan bo'lsa, xabarni to'xtatadi."""

    async def __call__(self, handler, event: Message, data):
        user = event.from_user
        if _storage is not None and user is not None and not user.is_bot:
            try:
                is_blocked = await _storage.touch_user(user.id, user.first_name, user.username, today())
            except Exception:  # noqa: BLE001 — statistika botni to'xtatmasin
                log.exception("Foydalanuvchini qayd etib bo'lmadi")
                is_blocked = user.id in blocked
            if is_blocked:
                return None
            if settings.get("maintenance") and user.id not in channel.OWNER_IDS:
                if getattr(event.chat, "type", "private") != "private":
                    return None  # guruhda har xabarga javob yozib, spam qilmaymiz
                await event.answer(settings.get("maintenance_text") or "🛠 Bot vaqtincha texnik ishlarda. Birozdan keyin yozing.")
                return None
        return await handler(event, data)


async def setup(storage, bot: Bot) -> None:
    """Bot ishga tushganda chaqiriladi: sozlamalarni yuklaydi va (yoqilgan bo'lsa) veb-serverni ochadi."""
    global _storage, _bot, _secret
    _storage, _bot = storage, bot
    settings.update(await storage.settings_all())
    blocked.update(await storage.blocked_ids())
    quiz.result_hook = storage.quiz_add
    quiz.store = storage  # oxirgi test bazada saqlanadi (deploydan keyin ham qayta boshlash uchun)
    if not ENABLED:
        log.info("Admin panel o'chiq (ADMIN_PASSWORD o'rnatilmagan)")
        if not webapp.ENABLED:
            return
    secret = os.getenv("ADMIN_SECRET") or (ADMIN_PASSWORD + os.getenv("TELEGRAM_BOT_TOKEN", ""))
    _secret = hashlib.sha256(("genty-admin:" + secret).encode()).digest()
    runner = web.AppRunner(make_app())
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()
    log.info("Veb-server ishga tushdi: port %s (/admin: %s, /app: %s)", PORT, ENABLED, webapp.ENABLED)


# --- Sessiya va xavfsizlik ---


def _sign(payload: str) -> str:
    return hmac.new(_secret, payload.encode(), hashlib.sha256).hexdigest()


def _make_session() -> str:
    exp = str(int(time.time()) + SESSION_HOURS * 3600)
    return f"{exp}.{_sign(exp)}"


def _valid_session(value: str | None) -> bool:
    if not value or "." not in value:
        return False
    exp, sig = value.split(".", 1)
    return hmac.compare_digest(sig, _sign(exp)) and exp.isdigit() and int(exp) > time.time()


def _csrf(request: web.Request) -> str:
    return _sign("csrf:" + (request.cookies.get(COOKIE) or ""))


def _client_ip(request: web.Request) -> str:
    fwd = request.headers.get("X-Forwarded-For", "")
    return fwd.split(",")[-1].strip() if fwd else (request.remote or "?")


def _rate_limited(ip: str) -> bool:
    now = time.time()
    tries = [t for t in _fails.get(ip, []) if now - t < 600]
    _fails[ip] = tries
    return len(tries) >= 5


@web.middleware
async def auth_middleware(request: web.Request, handler):
    if webapp.owns(request.path):  # web app o'z tekshiruvini qiladi (Telegram initData)
        return await handler(request)
    if request.path in ("/health", "/admin/login", "/favicon.ico"):
        return await handler(request)
    if not _valid_session(request.cookies.get(COOKIE)):
        if request.method == "GET":
            raise web.HTTPFound("/admin/login")
        raise web.HTTPUnauthorized(text="Kirish kerak")
    if request.method == "POST":
        form = await request.post()
        if not hmac.compare_digest(str(form.get("csrf", "")), _csrf(request)):
            raise web.HTTPForbidden(text="CSRF token noto'g'ri. Sahifani yangilab, qayta urinib ko'ring.")
    resp = await handler(request)
    return resp


@web.middleware
async def headers_middleware(request: web.Request, handler):
    if webapp.owns(request.path):  # Telegram ichida (iframe) ochiladi, sarlavhalari boshqa
        return await handler(request)
    try:
        resp = await handler(request)
    except web.HTTPException as e:
        resp = e
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "same-origin"
    resp.headers["Content-Security-Policy"] = "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src 'self' data:"
    if isinstance(resp, web.HTTPException) and resp.status >= 300:
        raise resp
    return resp


# --- HTML yordamchilari ---

CSS = """
*{box-sizing:border-box}body{margin:0;font:15px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:#f4f5f7;color:#1d2330}
a{color:#2f6fed;text-decoration:none}a:hover{text-decoration:underline}
.top{background:#141a29;color:#fff;padding:0 20px;display:flex;align-items:center;gap:22px;flex-wrap:wrap}
.top b{font-size:17px;padding:14px 0}.top a{color:#c7d0e4;padding:14px 0;border-bottom:2px solid transparent}
.top a.on{color:#fff;border-color:#5b8cff}.top a:hover{text-decoration:none;color:#fff}
.top form{margin-left:auto}.top button{background:none;border:1px solid #47506a;color:#c7d0e4;padding:5px 12px}
main{max-width:1100px;margin:0 auto;padding:22px 18px 60px}h1{font-size:22px;margin:4px 0 18px}h2{font-size:17px;margin:26px 0 10px}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(170px,1fr));gap:12px}
.card{background:#fff;border-radius:10px;padding:14px 16px;box-shadow:0 1px 2px #0001}
.card .n{font-size:26px;font-weight:650}.card .l{color:#667085;font-size:13px}
.box{background:#fff;border-radius:10px;padding:16px;box-shadow:0 1px 2px #0001;margin-bottom:14px}
table{width:100%;border-collapse:collapse;background:#fff;border-radius:10px;overflow:hidden;box-shadow:0 1px 2px #0001}
th,td{padding:9px 12px;text-align:left;border-bottom:1px solid #eef0f3;vertical-align:top}th{background:#fafbfc;font-weight:600;font-size:13px;color:#475467}
tr:last-child td{border-bottom:0}.muted{color:#667085}.small{font-size:13px}
input[type=text],input[type=password],input[type=search],textarea,select{width:100%;padding:9px 11px;border:1px solid #d0d5dd;border-radius:8px;font:inherit;background:#fff}
textarea{min-height:140px;resize:vertical}label{display:block;font-weight:600;margin:12px 0 5px}
button,.btn{background:#2f6fed;color:#fff;border:0;border-radius:8px;padding:9px 16px;font:inherit;cursor:pointer;display:inline-block}
button.red{background:#d92d20}button.gray{background:#667085}.row{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.tag{display:inline-block;padding:1px 8px;border-radius:20px;font-size:12px;background:#eef0f3}.tag.red{background:#fee4e2;color:#b42318}.tag.green{background:#dcfae6;color:#067647}
.flash{background:#dcfae6;color:#067647;padding:10px 14px;border-radius:8px;margin-bottom:14px}.err{background:#fee4e2;color:#b42318}
.msg{padding:8px 12px;border-radius:10px;margin:6px 0;white-space:pre-wrap;word-break:break-word;max-width:85%}
.msg.user{background:#e8f0ff;margin-left:auto}.msg.assistant{background:#f2f4f7}
.chart{width:100%;height:auto}.login{max-width:340px;margin:12vh auto}
pre{white-space:pre-wrap;background:#f2f4f7;padding:10px;border-radius:8px}
"""

BOT_OFF_TAG = ' <span class="tag">botni o&#39;chirgan</span>'
NAV = [
    ("/admin", "Bosh sahifa"),
    ("/admin/users", "Foydalanuvchilar"),
    ("/admin/quizzes", "Testlar"),
    ("/admin/channel", "Kanal"),
    ("/admin/broadcast", "Xabar tarqatish"),
    ("/admin/settings", "Sozlamalar"),
]


def e(x) -> str:
    return escape("" if x is None else str(x))


def fmt_dt(dt) -> str:
    if not dt:
        return "—"
    return dt.astimezone(TZ).strftime("%d.%m.%Y %H:%M")


def page(request: web.Request, title: str, body: str, flash: str = "") -> web.Response:
    path = request.path
    nav = "".join(
        f'<a href="{href}" class="{"on" if (path == href or (href != "/admin" and path.startswith(href))) else ""}">{label}</a>'
        for href, label in NAV
    )
    note = request.query.get("ok") or flash
    err = request.query.get("err")
    html = f"""<!doctype html><html lang="uz"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{e(title)} — Genty admin</title>
<style>{CSS}</style></head><body>
<div class="top"><b>🤖 Genty admin</b>{nav}
<form method="post" action="/admin/logout">{csrf_input(request)}<button>Chiqish</button></form></div>
<main>{f'<div class="flash">{e(note)}</div>' if note else ''}{f'<div class="flash err">{e(err)}</div>' if err else ''}
<h1>{e(title)}</h1>{body}</main></body></html>"""
    return web.Response(text=html, content_type="text/html")


def csrf_input(request: web.Request) -> str:
    return f'<input type="hidden" name="csrf" value="{_csrf(request)}">'


def user_label(u: dict | None, uid: int | None = None) -> str:
    if not u:
        return e(uid)
    name = e(u.get("first_name") or "—")
    if u.get("username"):
        name += f' <span class="muted">@{e(u["username"])}</span>'
    return f'<a href="/admin/users/{u["user_id"]}">{name}</a>'


def bar_chart(series: list[dict], key: str, color: str) -> str:
    w, h, pad = 700, 170, 24
    n = len(series) or 1
    m = max((p[key] for p in series), default=0) or 1
    bw = (w - pad) / n
    bars = []
    for i, p in enumerate(series):
        bh = (h - 40) * p[key] / m
        x = pad + i * bw + 3
        y = h - 20 - bh
        bars.append(
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{bw - 6:.1f}" height="{bh:.1f}" rx="3" fill="{color}"><title>{p["day"]:%d.%m}: {p[key]}</title></rect>'
            f'<text x="{x + (bw - 6) / 2:.1f}" y="{h - 5}" font-size="10" text-anchor="middle" fill="#667085">{p["day"]:%d.%m}</text>'
        )
        if p[key]:
            bars.append(f'<text x="{x + (bw - 6) / 2:.1f}" y="{y - 4:.1f}" font-size="10" text-anchor="middle" fill="#344054">{p[key]}</text>')
    return f'<svg class="chart" viewBox="0 0 {w} {h}" role="img">{"".join(bars)}</svg>'


def redirect(path: str, ok: str = "", err: str = "") -> web.HTTPFound:
    from urllib.parse import urlencode

    q = urlencode({k: v for k, v in (("ok", ok), ("err", err)) if v})
    return web.HTTPFound(path + (("?" + q) if q else ""))


# --- Sahifalar ---


async def login_page(request: web.Request) -> web.Response:
    error = ""
    if request.method == "POST":
        ip = _client_ip(request)
        if _rate_limited(ip):
            error = "Juda ko'p urinish. 10 daqiqadan keyin qayta urinib ko'ring."
        else:
            form = await request.post()
            if hmac.compare_digest(str(form.get("password", "")).encode(), ADMIN_PASSWORD.encode()):
                resp = web.HTTPFound("/admin")
                resp.set_cookie(
                    COOKIE, _make_session(), max_age=SESSION_HOURS * 3600, httponly=True, samesite="Strict",
                    secure=request.headers.get("X-Forwarded-Proto", request.scheme) == "https", path="/",
                )
                raise resp
            _fails.setdefault(ip, []).append(time.time())
            log.warning("Admin panelga noto'g'ri parol (%s)", ip)
            error = "Parol noto'g'ri."
    html = f"""<!doctype html><html lang="uz"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Kirish — Genty admin</title><style>{CSS}</style></head>
<body><div class="login box"><h1>🤖 Genty admin</h1>{f'<div class="flash err">{e(error)}</div>' if error else ''}
<form method="post"><label>Parol</label><input type="password" name="password" autofocus required>
<p><button>Kirish</button></p></form></div></body></html>"""
    return web.Response(text=html, content_type="text/html")


async def logout(request: web.Request) -> web.Response:
    resp = web.HTTPFound("/admin/login")
    resp.del_cookie(COOKIE, path="/")
    raise resp


async def overview(request: web.Request) -> web.Response:
    o = await _storage.overview(today())
    up = int(time.time() - STARTED)
    cards = [
        ("Foydalanuvchilar", o["users"]),
        ("Bugun yangi", o["new_today"]),
        ("Bugun faol", o["active_today"]),
        ("7 kunda faol", o["active_week"]),
        ("Bugungi xabarlar", o["messages_today"]),
        ("Jami xabarlar", o["messages_total"]),
        ("Ishlangan testlar", o["quizzes"]),
        ("Bloklangan", o["blocked"]),
    ]
    info = bot_info()
    features = [
        ("AI modeli", settings.get("ai_model") or info.get("model")),
        ("Internet qidiruv", "yoqilgan" if info.get("websearch") else "o'chiq"),
        ("Telegram kanallarni o'qish", "yoqilgan" if info.get("tgchannels") else "o'chiq"),
        ("O'z kanal", channel.CHANNEL_ID if channel.ENABLED else "ulanmagan"),
        ("Ma'lumotlar bazasi", "PostgreSQL" if info.get("database") else "xotira (qayta ishga tushsa o'chadi)"),
        ("Ruxsat", f"{info['allowed']} ta ID" if info.get("allowed") else "hamma uchun ochiq"),
        ("Texnik ishlar rejimi", "yoqilgan" if settings.get("maintenance") else "o'chiq"),
        ("Ishlash vaqti", f"{up // 86400} kun {up % 86400 // 3600} soat {up % 3600 // 60} daqiqa"),
        ("Hozir ishlanayotgan testlar", len(quiz.active)),
    ]
    body = (
        '<div class="cards">' + "".join(f'<div class="card"><div class="n">{n}</div><div class="l">{e(l)}</div></div>' for l, n in cards) + "</div>"
        + '<h2>Kunlik xabarlar (14 kun)</h2><div class="box">' + bar_chart(o["series"], "messages", "#5b8cff") + "</div>"
        + '<h2>Kunlik faol foydalanuvchilar</h2><div class="box">' + bar_chart(o["series"], "users", "#12b76a") + "</div>"
        + "<h2>Bot holati</h2><table>" + "".join(f"<tr><td class='muted'>{e(k)}</td><td>{e(v)}</td></tr>" for k, v in features) + "</table>"
    )
    return page(request, "Bosh sahifa", body)


async def users_page(request: web.Request) -> web.Response:
    q = request.query.get("q", "").strip()[:64]
    p = max(1, int(request.query.get("page", "1") or 1)) if request.query.get("page", "1").isdigit() else 1
    per = 50
    rows, total = await _storage.users(q, per, (p - 1) * per)
    trs = "".join(
        f"<tr><td>{user_label(u)}</td><td class='small'>{u['user_id']}</td><td>{u['messages']}</td>"
        f"<td class='small'>{fmt_dt(u['first_seen'])}</td><td class='small'>{fmt_dt(u['last_seen'])}</td><td>"
        + ("<span class='tag red'>bloklangan</span> " if u["blocked"] else "")
        + ("<span class='tag'>botni o'chirgan</span>" if u["bot_blocked"] else "")
        + "</td></tr>"
        for u in rows
    ) or "<tr><td colspan=6 class='muted'>Hali foydalanuvchi yo'q. Kimdir botga yozganda shu yerda chiqadi.</td></tr>"
    pages = (total + per - 1) // per
    pager = " ".join(
        f'<a href="?q={e(q)}&page={i}">{"<b>%d</b>" % i if i == p else i}</a>' for i in range(1, min(pages, 30) + 1)
    ) if pages > 1 else ""
    body = f"""<form class="row" method="get"><input type="search" name="q" value="{e(q)}" placeholder="Ism, @username yoki ID" style="max-width:340px"><button>Qidirish</button>
<span class="muted">Jami: {total}</span></form><br>
<table><tr><th>Foydalanuvchi</th><th>ID</th><th>Xabarlar</th><th>Birinchi kirgan</th><th>Oxirgi faollik</th><th>Holat</th></tr>{trs}</table>
<p>{pager}</p>"""
    return page(request, "Foydalanuvchilar", body)


async def user_page(request: web.Request) -> web.Response:
    uid = int(request.match_info["uid"])
    u = await _storage.user(uid)
    if not u:
        raise web.HTTPNotFound(text="Foydalanuvchi topilmadi")
    history = await _storage.get(uid)
    results = await _storage.quizzes(uid, 20)
    c = csrf_input(request)
    msgs = "".join(
        f'<div class="msg {e(m["role"])}">{e(m["content"] if isinstance(m["content"], str) else "[rasm]")[:3000]}</div>'
        for m in history
    ) or '<p class="muted">Saqlangan suhbat yo\'q.</p>'
    qrows = "".join(
        f"<tr><td><a href='/admin/quizzes/{r['id']}'>{e(r['title'])}</a></td><td>{r['score']}/{r['total']}</td><td class='small'>{fmt_dt(r['created_at'])}</td></tr>"
        for r in results
    ) or "<tr><td colspan=3 class='muted'>Test ishlamagan.</td></tr>"
    block_btn = (
        f'<form method="post" action="/admin/users/{uid}/unblock">{c}<button class="gray">Blokdan chiqarish</button></form>'
        if u["blocked"] else
        f'<form method="post" action="/admin/users/{uid}/block" onsubmit="return confirm(\'Bloklansinmi? Bot unga javob bermaydi.\')">{c}<button class="red">Bloklash</button></form>'
    )
    body = f"""<div class="box"><table>
<tr><td class="muted">Ism</td><td>{e(u['first_name'])}</td></tr>
<tr><td class="muted">Username</td><td>{('@' + e(u['username'])) if u['username'] else '—'}</td></tr>
<tr><td class="muted">Telegram ID</td><td>{uid}</td></tr>
<tr><td class="muted">Xabarlar</td><td>{u['messages']}</td></tr>
<tr><td class="muted">Birinchi / oxirgi</td><td>{fmt_dt(u['first_seen'])} / {fmt_dt(u['last_seen'])}</td></tr>
<tr><td class="muted">Holat</td><td>{'<span class="tag red">bloklangan</span>' if u['blocked'] else '<span class="tag green">faol</span>'}
{BOT_OFF_TAG if u['bot_blocked'] else ''}</td></tr></table><br>
<div class="row">{block_btn}
<form method="post" action="/admin/users/{uid}/clear" onsubmit="return confirm('Suhbat tarixi o\\'chirilsinmi?')">{c}<button class="gray">Suhbat tarixini tozalash</button></form></div></div>
<h2>Shaxsiy xabar yuborish</h2><form class="box" method="post" action="/admin/users/{uid}/message">{c}
<textarea name="text" required placeholder="Markdown ishlaydi: **qalin**, *kursiv*, [havola](https://...)"></textarea><p><button>Yuborish</button></p></form>
<h2>Testlar</h2><table><tr><th>Test</th><th>Natija</th><th>Sana</th></tr>{qrows}</table>
<h2>Oxirgi suhbat</h2><div class="box">{msgs}</div>"""
    return page(request, u["first_name"] or str(uid), body)


async def user_action(request: web.Request) -> web.Response:
    uid = int(request.match_info["uid"])
    action = request.match_info["action"]
    back = f"/admin/users/{uid}"
    if action == "block":
        await _storage.set_blocked(uid, True)
        blocked.add(uid)
        raise redirect(back, "Bloklandi")
    if action == "unblock":
        await _storage.set_blocked(uid, False)
        blocked.discard(uid)
        raise redirect(back, "Blokdan chiqarildi")
    if action == "clear":
        await _storage.clear(uid)
        raise redirect(back, "Suhbat tarixi tozalandi")
    if action == "message":
        text = str((await request.post()).get("text", "")).strip()
        if not text:
            raise redirect(back, err="Matn bo'sh")
        try:
            await formatting.send_rich(_bot, uid, text)
        except TelegramForbiddenError:
            await _storage.set_bot_blocked(uid)
            raise redirect(back, err="Foydalanuvchi botni o'chirgan (bloklagan)")
        except Exception as ex:  # noqa: BLE001
            raise redirect(back, err=f"Yuborib bo'lmadi: {ex}")
        raise redirect(back, "Xabar yuborildi")
    raise web.HTTPNotFound()


async def quizzes_page(request: web.Request) -> web.Response:
    rows = await _storage.quizzes(None, 200)
    users = {}
    for r in rows:
        if r["user_id"] not in users:
            users[r["user_id"]] = await _storage.user(r["user_id"])
    total = len(rows)
    avg = round(sum(100 * r["score"] / r["total"] for r in rows if r["total"]) / total) if total else 0
    trs = "".join(
        f"<tr><td><a href='/admin/quizzes/{r['id']}'>{e(r['title'])}</a></td><td>{user_label(users.get(r['user_id']), r['user_id'])}</td>"
        f"<td>{r['score']}/{r['total']} <span class='muted small'>({round(100 * r['score'] / r['total']) if r['total'] else 0}%)</span></td>"
        f"<td class='small'>{fmt_dt(r['created_at'])}</td></tr>"
        for r in rows
    ) or "<tr><td colspan=4 class='muted'>Hali test ishlanmagan. Botda /test mavzu deb yozib ko'ring.</td></tr>"
    body = f"""<div class="cards"><div class="card"><div class="n">{total}</div><div class="l">Ishlangan testlar (oxirgi 200)</div></div>
<div class="card"><div class="n">{avg}%</div><div class="l">O'rtacha natija</div></div>
<div class="card"><div class="n">{len(quiz.active)}</div><div class="l">Hozir ishlanmoqda</div></div></div><br>
<table><tr><th>Test</th><th>Kim</th><th>Natija</th><th>Sana</th></tr>{trs}</table>"""
    return page(request, "Testlar", body)


async def quiz_page(request: web.Request) -> web.Response:
    r = await _storage.quiz(int(request.match_info["qid"]))
    if not r:
        raise web.HTTPNotFound(text="Test topilmadi")
    questions = json.loads(r["questions"])
    items = "".join(
        f"<div class='box'><b>{i}. {e(q['question'])}</b><ol type='A'>"
        + "".join(f"<li>{'✅ <b>' + e(o) + '</b>' if j == q['correct'] else e(o)}</li>" for j, o in enumerate(q["options"]))
        + "</ol>" + (f"<div class='muted small'>{e(q.get('explanation'))}</div>" if q.get("explanation") else "") + "</div>"
        for i, q in enumerate(questions, 1)
    )
    u = await _storage.user(r["user_id"])
    post = (
        f'<form method="post" action="/admin/quizzes/{r["id"]}/channel" onsubmit="return confirm(\'{len(questions)} ta savol kanalga joylansinmi?\')">'
        f'{csrf_input(request)}<button>📤 {e(channel.CHANNEL_ID)} kanaliga joylash</button></form>'
        if channel.ENABLED else '<p class="muted">Kanal ulanmagan (CHANNEL_ID).</p>'
    )
    body = f"""<p>{user_label(u, r['user_id'])} · natija <b>{r['score']}/{r['total']}</b> · {fmt_dt(r['created_at'])}</p>{post}<br>{items}"""
    return page(request, r["title"], body)


async def quiz_to_channel(request: web.Request) -> web.Response:
    qid = int(request.match_info["qid"])
    r = await _storage.quiz(qid)
    if not r or not channel.ENABLED:
        raise web.HTTPNotFound()
    try:
        await quiz.post_to_channel(_bot, r["title"], json.loads(r["questions"]))
    except Exception as ex:  # noqa: BLE001
        raise redirect(f"/admin/quizzes/{qid}", err=f"Joylab bo'lmadi: {ex}. Bot kanalda admin ekanini tekshiring.")
    raise redirect(f"/admin/quizzes/{qid}", "Test kanalga joylandi")


async def channel_page(request: web.Request) -> web.Response:
    if not channel.ENABLED:
        body = """<div class="box">Kanal ulanmagan. Railway Variables'ga <code>CHANNEL_ID=@kanal_username</code> qo'shing,
botni kanalga admin qiling va <code>ALLOWED_USER_IDS</code> da o'z ID ingiz bo'lsin.</div>"""
        return page(request, "Kanal", body)
    try:
        st = await asyncio.wait_for(channel.compute_stats(_bot), timeout=20)
        cards = [
            ("Obunachilar", st.get("subscribers")),
            ("O'rtacha ko'rish", st.get("avg_views", "—")),
            ("Qamrov", f"{st['avg_reach_percent']}%" if "avg_reach_percent" in st else "—"),
            ("Eng ko'p ko'rish", st.get("max_views", "—")),
        ]
        series = [{"day": datetime.fromisoformat(p["date"]).astimezone(TZ), "views": p["views"]}
                  for p in (st.get("series") or [])[-20:] if p.get("date")]
        top = "".join(
            f"<tr><td><a href='{e(p['url'])}' target='_blank' rel='noopener'>{e((p.get('text') or 'post')[:90])}</a></td><td>{p.get('views') or '—'}</td></tr>"
            for p in st.get("top_posts") or []
        )
        stats_html = (
            f"<p class='muted'>{e(st.get('title'))}</p><div class='cards'>"
            + "".join(f'<div class="card"><div class="n">{e(v)}</div><div class="l">{e(l)}</div></div>' for l, v in cards)
            + "</div>"
            + (f"<h2>So'nggi postlar ko'rishlari</h2><div class='box'>{bar_chart(series, 'views', '#7a5af8')}</div>" if series else "")
            + (f"<h2>Top postlar</h2><table><tr><th>Post</th><th>Ko'rish</th></tr>{top}</table>" if top else "")
            + (f"<p class='muted'>{e(st['note'])}</p>" if st.get("note") else "")
        )
    except Exception as ex:  # noqa: BLE001
        log.exception("Kanal statistikasi")
        stats_html = f'<div class="flash err">Statistikani olib bo\'lmadi: {e(ex)}</div>'
    body = f"""{stats_html}
<h2>Yangi post</h2><form class="box" method="post" action="/admin/channel/post" onsubmit="return confirm('Post kanalga chiqarilsinmi?')">{csrf_input(request)}
<textarea name="text" required placeholder="Markdown: **qalin**, *kursiv*, [havola](https://...), > iqtibos"></textarea>
<p class="row"><button>✅ {e(channel.CHANNEL_ID)} kanaliga chiqarish</button>
<button formaction="/admin/channel/preview" class="gray" onclick="this.form.onsubmit=null">Avval o'zimga ko'rsat</button></p></form>"""
    return page(request, "Kanal", body)


async def channel_post(request: web.Request) -> web.Response:
    if not channel.ENABLED:
        raise web.HTTPNotFound()
    text = str((await request.post()).get("text", "")).strip()
    if not text:
        raise redirect("/admin/channel", err="Post matni bo'sh")
    preview = request.path.endswith("/preview")
    try:
        if preview:
            ok = 0
            for owner in channel.OWNER_IDS:
                try:
                    await formatting.send_rich(_bot, owner, text)
                    ok += 1
                except TelegramForbiddenError:
                    pass  # bu ega botga hali yozmagan
            if not ok:
                raise redirect("/admin/channel", err="Ko'rsatib bo'lmadi: avval botga Telegram'da /start yozing")
            raise redirect("/admin/channel", "Post sizga Telegram'da ko'rsatildi (kanalga chiqmadi)")
        sent = await formatting.send_rich(_bot, channel.CHANNEL_ID, text)
    except web.HTTPException:
        raise
    except Exception as ex:  # noqa: BLE001
        raise redirect("/admin/channel", err=f"Yuborib bo'lmadi: {ex}. Bot kanalda admin ekanini tekshiring.")
    link = f" https://t.me/{sent.chat.username}/{sent.message_id}" if getattr(sent, "chat", None) and sent.chat.username else ""
    raise redirect("/admin/channel", "Kanalga chiqdi." + link)


async def _targets() -> list[int]:
    ids = await _storage.broadcast_targets()
    # ALLOWED_USER_IDS bo'lsa, bot faqat ularga xizmat qiladi — tarqatish ham faqat ularga
    return [i for i in ids if i in channel.OWNER_IDS] if channel.OWNER_IDS else ids


async def _run_broadcast(bid: int, text: str, targets: list[int]) -> None:
    sent = failed = 0
    _broadcast_state.update(id=bid, total=len(targets), sent=0, failed=0, status="running")
    try:
        for uid in targets:
            for _ in range(3):
                try:
                    await formatting.send_rich(_bot, uid, text)
                    sent += 1
                    break
                except TelegramRetryAfter as ex:
                    await asyncio.sleep(ex.retry_after + 1)
                except TelegramForbiddenError:
                    await _storage.set_bot_blocked(uid)
                    failed += 1
                    break
                except Exception:  # noqa: BLE001
                    log.exception("Tarqatish: %s ga yuborilmadi", uid)
                    failed += 1
                    break
            _broadcast_state.update(sent=sent, failed=failed)
            if (sent + failed) % 25 == 0:
                await _storage.broadcast_update(bid, sent, failed, "running")
            await asyncio.sleep(0.05)  # Telegram limiti: ~30 xabar/soniya
        status = "done"
    except asyncio.CancelledError:
        status = "cancelled"
    _broadcast_state.update(status=status)
    await _storage.broadcast_update(bid, sent, failed, status)


async def broadcast_page(request: web.Request) -> web.Response:
    global _broadcast_task
    if request.method == "POST":
        form = await request.post()
        if form.get("cancel"):
            if _broadcast_task and not _broadcast_task.done():
                _broadcast_task.cancel()
            raise redirect("/admin/broadcast", "To'xtatildi")
        text = str(form.get("text", "")).strip()
        test = form.get("who") != "all"
        if not text:
            raise redirect("/admin/broadcast", err="Matn bo'sh")
        if _broadcast_task and not _broadcast_task.done():
            raise redirect("/admin/broadcast", err="Oldingi tarqatish hali tugamagan")
        targets = sorted(channel.OWNER_IDS) if test else await _targets()
        if not targets:
            raise redirect("/admin/broadcast", err="Yuboriladigan foydalanuvchi yo'q" + (" (ALLOWED_USER_IDS bo'sh)" if test else ""))
        bid = await _storage.broadcast_add(text, "test" if test else "all")
        _broadcast_task = asyncio.create_task(_run_broadcast(bid, text, targets))
        raise redirect("/admin/broadcast", f"Yuborish boshlandi: {len(targets)} ta foydalanuvchi")
    n = len(await _targets())
    running = _broadcast_task is not None and not _broadcast_task.done()
    st = _broadcast_state
    progress = (
        f"""<div class="box"><b>Yuborilmoqda:</b> {st['sent'] + st['failed']}/{st['total']} (✅ {st['sent']}, ❌ {st['failed']})
<form method="post" style="display:inline">{csrf_input(request)}<input type="hidden" name="cancel" value="1"> <button class="red">To'xtatish</button></form>
<script>setTimeout(()=>location.reload(),3000)</script></div>""" if running else ""
    )
    hist = await _storage.broadcasts(20)
    trs = "".join(
        f"<tr><td class='small'>{fmt_dt(b['created_at'])}</td><td>{e(b['text'][:120])}</td><td>{'sinov' if b['target'] == 'test' else 'hammaga'}</td>"
        f"<td>✅ {b['sent']} · ❌ {b['failed']}</td><td>{ {'done': 'tugadi', 'running': 'ketmoqda', 'cancelled': 'to‘xtatildi'}.get(b['status'], e(b['status'])) }</td></tr>"
        for b in hist
    ) or "<tr><td colspan=5 class='muted'>Hali tarqatilmagan.</td></tr>"
    body = f"""{progress}<form class="box" method="post" onsubmit="return this.who.value=='test'||confirm('{n} ta foydalanuvchiga yuborilsinmi?')">{csrf_input(request)}
<label>Xabar matni</label><textarea name="text" required placeholder="Markdown ishlaydi: **qalin**, *kursiv*, [havola](https://...)"></textarea>
<label>Kimga</label><select name="who"><option value="test">Faqat menga (sinov)</option><option value="all">Hamma foydalanuvchilarga ({n} ta)</option></select>
<p><button>Yuborish</button></p>
<p class="muted small">Bloklangan va botni o'chirgan foydalanuvchilarga yuborilmaydi. Tezlik: soniyasiga ~20 ta xabar.</p></form>
<h2>Tarix</h2><table><tr><th>Sana</th><th>Matn</th><th>Kimga</th><th>Natija</th><th>Holat</th></tr>{trs}</table>"""
    return page(request, "Xabar tarqatish", body)


async def settings_page(request: web.Request) -> web.Response:
    if request.method == "POST":
        form = await request.post()
        for key in SETTINGS:
            value = str(form.get(key, "")).strip()
            if key == "maintenance":
                value = "1" if value else ""
            value = value[:4000]
            if settings.get(key, "") != value:
                await _storage.setting_set(key, value)
                if value:
                    settings[key] = value
                else:
                    settings.pop(key, None)
        raise redirect("/admin/settings", "Saqlandi. Bot yangi sozlamalarni darhol ishlatadi.")
    default_model = bot_info().get("model", "")
    body = f"""<form class="box" method="post">{csrf_input(request)}
<label>AI modeli</label><input type="text" name="ai_model" value="{e(settings.get('ai_model'))}" placeholder="{e(default_model)} (bo'sh = env'dagi)">
<div class="muted small">Masalan: deepseek-flash yoki deepseek-v4-pro</div>
<label>Qo'shimcha ko'rsatma (bot xarakteri)</label>
<textarea name="extra_prompt" placeholder="Masalan: Har doim samimiy ohangda javob ber. Foydalanuvchiga 'siz' deb murojaat qil.">{e(settings.get('extra_prompt'))}</textarea>
<label><input type="checkbox" name="maintenance" value="1" {'checked' if settings.get('maintenance') else ''}> Texnik ishlar rejimi (egasidan boshqalarga javob bermaydi)</label>
<label>Texnik ishlar xabari</label><input type="text" name="maintenance_text" value="{e(settings.get('maintenance_text'))}" placeholder="🛠 Bot vaqtincha texnik ishlarda. Birozdan keyin yozing.">
<p><button>Saqlash</button></p></form>
<p class="muted small">Tokenlar, API kalitlar va admin paroli faqat Railway → Variables'da turadi, bu yerda ko'rsatilmaydi.</p>"""
    return page(request, "Sozlamalar", body)


async def health(request: web.Request) -> web.Response:
    return web.Response(text="ok")


async def root(request: web.Request) -> web.Response:
    raise web.HTTPFound("/admin")


def make_app() -> web.Application:
    app = web.Application(middlewares=[headers_middleware, auth_middleware], client_max_size=1024 * 1024)
    app.add_routes([web.get("/health", health)])
    if webapp.ENABLED:
        app.add_routes(webapp.routes())
    if not ENABLED:
        return app
    app.add_routes([
        web.get("/", root),
        web.route("*", "/admin/login", login_page),
        web.post("/admin/logout", logout),
        web.get("/admin", overview),
        web.get("/admin/users", users_page),
        web.get(r"/admin/users/{uid:\d+}", user_page),
        web.post(r"/admin/users/{uid:\d+}/{action:block|unblock|clear|message}", user_action),
        web.get("/admin/quizzes", quizzes_page),
        web.get(r"/admin/quizzes/{qid:\d+}", quiz_page),
        web.post(r"/admin/quizzes/{qid:\d+}/channel", quiz_to_channel),
        web.get("/admin/channel", channel_page),
        web.post("/admin/channel/post", channel_post),
        web.post("/admin/channel/preview", channel_post),
        web.route("*", "/admin/broadcast", broadcast_page),
        web.route("*", "/admin/settings", settings_page),
    ])
    return app
