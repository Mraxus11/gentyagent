# Genty — shaxsiy AI yordamchi Telegram bot

Python (aiogram 3) + DeepSeek API (`deepseek-flash`). Har bir foydalanuvchi bilan suhbatni eslab qoladi.

## 1. Kerakli kalitlar

1. **Telegram token (@BotFather):**
   1. Telegram'da @BotFather ni oching va `/newbot` yozing.
   2. Botning ko'rinadigan ismini yozing (masalan: `Genty`).
   3. Username yozing, oxiri `bot` bilan tugashi shart (masalan: `genty_shaxsiy_bot`).
   4. BotFather `123456789:AA...` ko'rinishidagi token beradi. Uni hech kimga ko'rsatmang.
   5. Ixtiyoriy: `/setdescription`, `/setuserpic` bilan tavsif va rasm qo'yish mumkin.
2. **DeepSeek API kalit:** https://platform.deepseek.com → API keys → Create new API key (hisobga balans qo'shish kerak).
3. **Telegram ID ingiz:** botni ishga tushirgach `/id` yozing (yoki @userinfobot). Bu ID ni `ALLOWED_USER_IDS` ga qo'ysangiz, bot faqat sizga javob beradi.

## 2. Kompyuterda ishga tushirish

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env              # .env ichiga tokenlarni yozing
python bot.py
```

## 3. Railway'ga joylash (24/7)

1. Kodni GitHub repo'ga yuklang (`.env` faylini YUKLAMANG — u `.gitignore` da).
2. https://railway.com → New Project → Deploy from GitHub repo → repo'ni tanlang.
3. Service → **Variables** bo'limiga qo'shing: `TELEGRAM_BOT_TOKEN`, `DEEPSEEK_API_KEY`, `ALLOWED_USER_IDS`.
4. **Ma'lumotlar bazasi:** loyihada **+ New → Database → PostgreSQL** ni bosing. Keyin bot service'ining Variables bo'limiga `DATABASE_URL` = `${{Postgres.DATABASE_URL}}` qo'shing. Bot jadvalni o'zi yaratadi.
5. Deploy tugagach, **Logs** da `Bot ishga tushdi` yozuvi chiqadi. Botga Telegram'da `/start` yozing.

Domen yoki port kerak emas (bot polling rejimida ishlaydi).

## Buyruqlar

- `/start` — salomlashish
- `/reset` — suhbat xotirasini tozalash
- `/id` — Telegram ID ni ko'rish
- `/help` — yordam

## Sozlamalar (ixtiyoriy env)

| O'zgaruvchi | Standart | Izoh |
|---|---|---|
| `BOT_NAME` | Genty | Bot ismi |
| `AI_MODEL` | deepseek-flash | Kuchliroq: `deepseek-v4-pro` |
| `AI_BASE_URL` | https://api.deepseek.com | OpenAI-mos boshqa xizmatga o'tish uchun |
| `HISTORY_LIMIT` | 20 | Eslab qolinadigan xabarlar soni |
| `RETENTION_DAYS` | 30 | Shundan eski xabarlar o'chadi (0 = o'chirmaslik) |
| `SYSTEM_PROMPT` | — | Bot xarakterini to'liq o'zgartirish |

## Ma'lumot saqlash

- `DATABASE_URL` berilsa, suhbat PostgreSQL'da saqlanadi va bot qayta ishga tushganda ham yo'qolmaydi.
- Har foydalanuvchi uchun faqat oxirgi `HISTORY_LIMIT` ta xabar qoladi, eskilari darhol o'chadi.
- `RETENTION_DAYS` (standart 30) kundan eski xabarlar har 6 soatda avtomatik o'chiriladi.
- `/reset` foydalanuvchining barcha xabarlarini bazadan o'chiradi.
- `DATABASE_URL` bo'lmasa, tarix faqat operativ xotirada turadi (qayta ishga tushsa tozalanadi).

Bazani qo'lda boshqarish shart emas: jadval, tozalash va hajm cheklovi kod ichida avtomatik.
