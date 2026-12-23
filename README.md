# Genty — shaxsiy AI yordamchi Telegram bot

Python (aiogram 3) + DeepSeek API (`deepseek-flash`). Har bir foydalanuvchi bilan suhbatni eslab qoladi kerak bo'lganda faqat ishonchli saytlardan internetda qidiradi rasmlarni tushunadi va ochiq Telegram kanallarini o'qiy oladi.

## 1. Kerakli kalitlar

1. **Telegram token (@BotFather):**
   1. Telegram'da @BotFather ni oching va `/newbot` yozing.
   2. Botning ko'rinadigan ismini yozing (masalan: `Genty`).
   3. Username yozing, oxiri `bot` bilan tugashi shart (masalan: `genty_shaxsiy_bot`).
   4. BotFather `123456789:AA...` ko'rinishidagi token beradi. Uni hech kimga ko'rsatmang.
   5. Ixtiyoriy: `/setdescription`, `/setuserpic` bilan tavsif va rasm qo'yish mumkin.
2. **DeepSeek API kalit:** https://platform.deepseek.com → API keys → Create new API key (hisobga balans qo'shish kerak).
3. **Tavily API kalit (internetda qidirish uchun, ixtiyoriy):** https://tavily.com → Sign up → API key (`tvly-...`). Bepul tarifda oyiga ma'lum miqdorda qidiruv beriladi. Kalit bo'lmasa, bot qidiruvsiz ishlayveradi.
4. **Telegram ID ingiz:** botni ishga tushirgach `/id` yozing (yoki @userinfobot). Bu ID ni `ALLOWED_USER_IDS` ga qo'ysangiz, bot faqat sizga javob beradi.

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
3. Service → **Variables** bo'limiga qo'shing: `TELEGRAM_BOT_TOKEN`, `DEEPSEEK_API_KEY`, `TAVILY_API_KEY`, `ALLOWED_USER_IDS`.
4. **Ma'lumotlar bazasi:** loyihada **+ New → Database → PostgreSQL** ni bosing. Keyin bot service'ining Variables bo'limiga `DATABASE_URL` = `${{Postgres.DATABASE_URL}}` qo'shing. Bot jadvalni o'zi yaratadi.
5. Deploy tugagach, **Logs** da `Bot ishga tushdi` yozuvi chiqadi. Botga Telegram'da `/start` yozing.

Bot polling rejimida ishlaydi. Domen faqat admin panel uchun kerak (pastda).

## Admin panel (veb-dashboard)

Bot bilan bitta xizmatda ishlaydi, alohida server kerak emas.

1. Railway → bot service → **Variables** → `ADMIN_PASSWORD` = kuchli parol (faqat shu yerda turadi, GitHub'da emas).
2. **Settings → Networking → Generate Domain** ni bosing (port so'rasa `8080`). Railway `PORT` ni o'zi beradi.
3. Brauzerda `https://<sizning-domen>.up.railway.app/admin` ni oching va parolni kiriting.

Ichida:
- **Bosh sahifa:** foydalanuvchilar soni, bugun/7 kunda faollar, xabarlar, 14 kunlik grafiklar, bot holati.
- **Foydalanuvchilar:** qidirish, har birining suhbati va test natijalari, bloklash, tarixni tozalash, shaxsiy xabar yuborish.
- **Testlar:** kim qaysi testni ishlagan va natijasi, savollarni ko'rish, testni kanalga joylash.
- **Kanal:** obunachilar, ko'rishlar, top postlar; kanalga post chiqarish (avval o'zingizga ko'rib olish mumkin).
- **Xabar tarqatish:** hamma foydalanuvchilarga xabar (avval "faqat menga" sinov), jarayon va tarix.
- **Sozlamalar:** AI modeli, botga qo'shimcha ko'rsatma, texnik ishlar rejimi. Darhol kuchga kiradi.

Statistika `DATABASE_URL` (PostgreSQL) bo'lsa saqlanib qoladi; bo'lmasa bot qayta ishga tushganda nolga tushadi.
Hisob panel o'rnatilgan kundan boshlanadi (oldingi foydalanuvchilar keyingi xabarida qo'shiladi).

## "Uch ish" web app

Kuniga ko'pi bilan uchta ish rejalaydigan ilova Telegram ichida ochiladi: chat pastidagi **Uch ish** tugmasi yoki `/ishlar`.

- Railway'da domen ochilgan bo'lsa, o'zi yoqiladi (`https://<domen>/app`). Boshqa serverda `WEBAPP_URL` ni yozing (HTTPS shart).
- Kirish: har so'rovda Telegram imzosi (`initData`) tekshiriladi va faqat `ALLOWED_USER_IDS` dagilarga ochiladi. Alohida parol yo'q.
- Ma'lumotlar PostgreSQL'dagi `app_items` jadvalida, har foydalanuvchiniki alohida. `DATABASE_URL` bo'lmasa, bot qayta ishga tushganda o'chadi.
- Internet uzilsa, o'zgarishlar qurilmada turadi va aloqa qaytganda yuboriladi.
- **Chat bilan bitta reja** (`planner.py`): "bugunga hisobotni qo'sh", "sportni qildim", "o'tgan hafta nima qildim?" deb yozsangiz, bot rejani o'zi o'qiydi va o'zgartiradi. Ochiq turgan ilova 30 soniya ichida yangilanadi. Faqat shaxsiy chatda.
- **Eslatmalar** (`reminders.py`, Toshkent vaqti): 08:00 da bugungi reja, 21:00 da kun yakuni (nima bajarildi, nima xalaqit berdi), yakshanba 20:00 da hafta xulosasi. Vaqtni chatda "ertalabki eslatmani 7:30 ga qo'y" deb o'zgartirasiz. Bot o'sha paytda ishlamay turgan bo'lsa, 3 soat ichida yuboradi.
- **Maqsadni bo'lish:** "2 haftada portfolio sayt qilishni kunlarga bo'lib ber" desangiz, bot qoralama yuboradi va faqat "Rejaga qo'shish" bosilgach yozadi.
- **Kubik mashqi** (`cube.py`, `focus.py`): ish oldidan 2 daqiqa qizish, 25/45 daqiqa fokusdan keyin qisqa kubik tanaffusi (vaqt tugaganda bot yozadi), "qiyin" deb belgilangan ish uchun mukofot urinishi va kunma-kun bosqichlar. Kuniga 3 ta ish chegarasiga va seriyaga kirmaydi, ilovada o'chirib qo'yish mumkin.
- Shaxsiy chatdagi har javobda joriy reja AI xizmatiga (DeepSeek) ham yuboriladi.

## Buyruqlar

- `/eslatma` — eslatmalar vaqti, yoqish va o'chirish
- `/hafta` — shu hafta xulosasi
- `/ishlar` — bugungi ishlar, "Bajarildi" tugmalari va "Uch ish" web app'i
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
| `TRUSTED_DOMAINS` | (yuqoridagi ro'yxat) | Qidiriladigan ishonchli saytlar |
| `VISION_MODEL` | deepseek-flash | Rasmlarni tahlil qiluvchi model |
| `CHANNEL_ID` | — | O'z kanalingiz (`@username` yoki `-100...`) |
| `RICH_MESSAGES` | true | Telegram rich message formatini ishlatish |
| `CHESS_DEPTH` | 3 | Shaxmat AI kuchi (2–4) |
| `STREAMING` | true | Javobni yozilish jarayonida jonli ko'rsatish ("O'ylanmoqda…", qidiruv holati, matn oqimi) |
| `TG_CHANNELS_ENABLED` | true | Telegram kanallarini o'qish |
| `CHANNEL_SYNC_MINUTES` | 30 | O'z kanal arxivi necha daqiqada yangilanadi |
| `CHANNEL_ARCHIVE_MAX_PAGES` | 500 | Arxivni yig'ishda ko'pi bilan nechta sahifa (1 sahifa ≈ 20 post) |
| `AI_THINKING` | disabled | DeepSeek thinking rejimi (`enabled` qilish vosita chaqiruvlarini beqaror qilishi mumkin) |
| `MAX_TOOL_STEPS` | 4 | Bitta javob uchun ko'pi bilan nechta qidiruv |
| `RETENTION_DAYS` | 30 | Shundan eski xabarlar o'chadi (0 = o'chirmaslik) |
| `SYSTEM_PROMPT` | — | Bot xarakterini to'liq o'zgartirish |
| `ADMIN_PASSWORD` | — | Admin panel paroli (bo'sh = panel o'chiq) |
| `WEBAPP_URL` | Railway domeni + `/app` | "Uch ish" web app manzili |
| `ADMIN_SESSION_HOURS` | 72 | Panelga kirgandan keyin necha soat eslab qoladi |

## Rasmni tushunish

- Botga rasm yuboring (oddiy foto yoki fayl sifatida: JPEG, PNG, GIF, WebP, 20 MB gacha).
- Rasm ostiga savol yozsangiz (masalan "bu qaysi o'simlik?"), shu savolga javob beradi. Yozmasangiz, rasmda nima borligini tushuntiradi.
- Rasm DeepSeek'ning `deepseek-flash` modeli orqali tahlil qilinadi, alohida kalit kerak emas. Narxi oddiy so'rovdan biroz qimmat: bitta rasm ko'pi bilan ~1024 token deb hisoblanadi.
- Rasmning o'zi bazaga saqlanmaydi, faqat "[rasm yubordi]" belgisi va bot javobi saqlanadi. Shuning uchun keyingi savollarda bot rasm haqidagi o'z javobiga tayanadi.

## Rich messages va premium emojilar

- Bot javoblari Telegram'ning yangi **rich message** formatida keladi (Bot API 10.1+): sarlavhalar, **qalin**/*kursiv*, ro'yxatlar, jadvallar, iqtiboslar, kod bloklari, spoilerlar, havolalar.
- Rich message ishlamasa (masalan, eski Telegram ilova yoki cheklov), bot avtomatik oddiy HTML formatlashga o'tadi, u ham bo'lmasa oddiy matn yuboradi. O'chirish: `RICH_MESSAGES=false`.
- **Jonli javob (Bot API 10.1, `sendRichMessageDraft`):** shaxsiy chatda bot avval "O'ylanmoqda…" blokini, keyin "🔎 Qidirilmoqda…", "📡 Kanal o'qilmoqda…" kabi bosqichlarni ko'rsatadi va javob yozilayotgan paytda matnni jonli chiqaradi. Oxirida to'liq javob oddiy xabar sifatida saqlanadi. `AI_THINKING=enabled` bo'lsa, model fikrining qisqa qismi ham ko'rinadi.
- Javoblarda jadvallar, LaTeX formulalar (`$x^2$`, `$$...$$`), vazifalar ro'yxati (`- [ ]`) va ajratgichlar ishlatiladi.
- Bot xabaridan biror qismni iqtibos qilib (yoki shunchaki javob qilib) savol bersangiz, bot aynan o'sha qism haqida javob beradi va javobni xabaringizga bog'laydi.
- Forward qilingan xabarlarni manbasi bilan, formatlangan xabarlarni esa yashirin havolalari bilan tushunadi.

**Premium emojilar:**
- Telegram qoidasi: bot premium (custom) emojini faqat **bot egasida Telegram Premium** bo'lsa ishlata oladi, va faqat shaxsiy chat, guruh va superguruhlarda. Kanallarda ishlamasligi mumkin, unda oddiy emoji chiqadi.
- Botga premium emojilaringizni yuboring (masalan, 🔥🚀✅ ni premium paketdan). Bot ularni eslab qoladi va keyin javoblarda o'sha oddiy emoji o'rniga premium versiyasini qo'yadi.
- `/emojilar` — saqlangan premium emojilar ro'yxati. Emojilar bazada saqlanadi.

## O'z kanalingizni boshqarish

**Sozlash (bir marta):**
1. Kanalingiz → Administratorlar → Admin qo'shish → botingizni tanlang. "Xabarlarni joylash" (Post Messages) huquqini yoqing.
2. Railway Variables: `CHANNEL_ID=@kanalingiz_username` (yopiq kanal bo'lsa, `-100...` bilan boshlanuvchi raqamli ID).
3. `ALLOWED_USER_IDS` da o'z ID ingiz bo'lishi shart. Kanalni faqat shu odamlar boshqara oladi; bo'sh bo'lsa, bu imkoniyat o'chiq turadi.

**Ishlatish:**
- "Kanalga AI agentlar haqida qisqa post yoz" → bot qoralamani **✅ Kanalga chiqarish / ❌ Bekor qilish** tugmalari bilan ko'rsatadi. Tugmani bosmaguningizcha hech narsa chiqmaydi.
- "Qisqaroq qil" yoki "emoji qo'sh" desangiz, yangi qoralama tayyorlaydi.
- Postlar formatlangan bo'ladi (qalin, kursiv, havola, iqtibos, spoiler, emoji).
- **Rasmli post:** avval rasmni yuboring, keyin "shu rasm bilan kanalga post qil" deng (izoh 1024 belgigacha).
- **Havola tugmalari:** "ostiga 'Saytga o'tish' tugmasi qo'y, havola https://..." desangiz, post ostida tugma bo'ladi.
- **Vaqtida chiqarish:** "Kanalga ... haqida post yoz, ertaga 9:00 da chiqsin" desangiz, qoralama ostida **🕒 ertaga, 9:00 ga qo'yish** tugmasi chiqadi. Vaqt aytmagan bo'lsangiz, **🕒 Vaqtini belgilash** tugmasidan tanlaysiz. Tugma bosilmaguncha post rejaga tushmaydi. Vaqt doim Toshkent bo'yicha.
- `/postlar` — rejadagi postlar: ko'rish, hozir chiqarish, rejadan olish. "Ertangi postni 18:00 ga ko'chir" deb yozsangiz ham bo'ladi.
- Post chiqqach, bot havolasini yuboradi. Chiqmasa, sababi va qayta chiqarish tugmasi keladi. Bot o'chiq bo'lib, post bir soatdan ko'p kechiksa, o'zi chiqarmaydi, avval so'raydi. Reja bazada saqlanadi (`DATABASE_URL` kerak).
- **Barcha postlarni o'qish:** bot kanalning butun tarixini yig'ib saqlaydi (ochiq sahifani orqaga varaqlab, keyin har 30 daqiqada yangilarini) va kanalga chiqqan har yangi postni darhol yozib oladi. "Kanalimda Python haqida nima yozganman?", "eng birinchi postlarim qanday edi?", "kanalimda jami nechta post bor?" kabi savollarga butun arxivdan javob beradi. Doimiy saqlash uchun PostgreSQL (`DATABASE_URL`) kerak, aks holda bot qayta ishga tushganda arxiv qaytadan yig'iladi.
- "Kanal statistikasini ber" → obunachilar soni, so'nggi 20 ta postning ko'rishlari, o'rtacha qamrov va eng ko'p ko'rilgan postlar, hamda tahlil va maslahat.

**Statistika:** "kanal statistikasi" yoki `/stat` desangiz, bot jadval, so'nggi postlar ko'rishlari grafigi (matnli) va top postlar havolalari bilan statistika yuboradi.

**Cheklovlar:** Telegram botlarga to'liq statistikani (o'sish grafigi, obunachi manbalari) bermaydi. Postlar ko'rishlari faqat ochiq (username'li) kanalda olinadi. Qoralamalar operativ xotirada turadi, bot qayta ishga tushsa, eski tugmalar ishlamaydi.

## Telegram kanallarini o'qish

- Botga kanal nomini yoki havolasini yozing: "@kunuzofficial da bugun nima yangilik?", "t.me/durov oxirgi 5 ta postini xulosa qil", "@kanal da 'dollar' haqida nima yozilgan?".
- Faqat **ochiq** kanallar o'qiladi (`t.me/s/kanal` sahifasi orqali). Login, telefon raqam yoki API kalit kerak emas.
- "AI agentlar haqida kanal top" desangiz, bot kanallarni internetdan (t.me, tgstat, telemetr) qidirib topadi va keyin o'qiydi. Buning uchun `TAVILY_API_KEY` kerak.
- Bitta so'rovda ko'pi bilan 30 ta post o'qiladi, bot ularni xulosa qilib, muhim postlarga havola beradi.
- [specialteam/TelegramScraper](https://github.com/specialteam/TelegramScraper) (MIT litsenziya, `telegram-channel-scraper==2.0.0`) kutubxonasidan foydalaniladi.
- O'chirish uchun: `TG_CHANNELS_ENABLED=false`.

## Internetda qidirish

- Bot yangiliklar, kurslar, qonunlar va so'nggi voqealar haqida so'ralganda o'zi qidiradi va javob oxirida manbalarni ko'rsatadi.
- Qidiruv va sahifa o'qish **faqat** `TRUSTED_DOMAINS` ro'yxatidagi saytlar bilan ishlaydi (subdomenlar ham, masalan `uz.wikipedia.org`). Boshqa saytni bot ochmaydi.
- Standart ro'yxat `websearch.py` ichida: wikipedia.org, britannica.com, gov.uz, lex.uz, president.uz, stat.uz, cbu.uz, uza.uz, kun.uz, gazeta.uz, daryo.uz, podrobno.uz, reuters.com, apnews.com, bbc.com, aljazeera.com, who.int, un.org, worldbank.org, imf.org, nature.com, nih.gov, github.com, stackoverflow.com, developer.mozilla.org, python.org.
- O'z ro'yxatingizni berish uchun: `TRUSTED_DOMAINS=wikipedia.org,kun.uz,lex.uz` (vergul bilan). Bu standart ro'yxatni to'liq almashtiradi.

## Ma'lumot saqlash

- `DATABASE_URL` berilsa, suhbat PostgreSQL'da saqlanadi va bot qayta ishga tushganda ham yo'qolmaydi.
- Har foydalanuvchi uchun faqat oxirgi `HISTORY_LIMIT` ta xabar qoladi, eskilari darhol o'chadi.
- `RETENTION_DAYS` (standart 30) kundan eski xabarlar har 6 soatda avtomatik o'chiriladi.
- `/reset` foydalanuvchining barcha xabarlarini bazadan o'chiradi.
- `DATABASE_URL` bo'lmasa, tarix faqat operativ xotirada turadi (qayta ishga tushsa tozalanadi).

Bazani qo'lda boshqarish shart emas: jadval, tozalash va hajm cheklovi kod ichida avtomatik.

## 📝 Testlar

`/test mavzu` (masalan: `/test fizika, 10 ta savol, qiyin`) yoki oddiy "ingliz tili bo'yicha test tuz" deb yozing. Genty savollarni o'zi tuzadi va Telegram quiz-so'rovnomalari sifatida birma-bir yuboradi. Javob berishingiz bilan keyingi savol keladi, oxirida natija (ball, foiz, xatolar va to'g'ri javoblar) chiqadi.

- "Har savolga 30 soniya" desangiz, taymerli test bo'ladi.
- Natija ostida: **🔁 Qayta ishlash** va (kanal ulangan bo'lsa, egasi uchun) **📤 Kanalga joylash** — test kanalga anonim quiz-so'rovnomalar sifatida chiqadi.
- Test holati xotirada saqlanadi: bot qayta ishga tushsa, tugallanmagan test yo'qoladi.

## ♟ Shaxmat

`/chess` (yoki "shaxmat o'ynaymiz" deb yozing) — chatga tugmali shaxmat taxtasi keladi. Donani bosing (ko'k bo'ladi), keyin boradigan katakni bosing: yashil "•" — bo'sh katak, qizil — urish. Genty javob yurishini o'zi qiladi. `/chess qora` — qoralar bilan o'ynash.

- Barcha qoidalar bor: rokirovka, en passant, piyodaning farzinga aylanishi, shax, mat, pat, durang.
- Shaxmat dvigateli (`chess_engine.py`) tashqi kutubxonasiz yozilgan, perft testlari bilan tekshirilgan.
- Kuchi: `CHESS_DEPTH` (standart 3; 2 — osonroq, 4 — kuchliroq, lekin sekinroq).
- O'yin holati xotirada saqlanadi: bot qayta ishga tushsa, joriy o'yin yo'qoladi.

## 📥 Video va rasm yuklab olish

Botga Instagram (reels, post, karusel) yoki Pinterest havolasini tashlang — bot uni
AI'siz to'g'ridan-to'g'ri yuklab, video yoki rasm (albom) qilib qaytaradi. Havola bilan
"yuklab ber" deb yozsangiz ham bo'ladi.

- Video: [yt-dlp](https://github.com/yt-dlp/yt-dlp) (Unlicense).
- Rasm va karusellar: [gallery-dl](https://github.com/mikf/gallery-dl) (GPL-2). Kodini import
  qilmaymiz, alohida dastur sifatida ishga tushiramiz, repo MIT bo'lib qoladi.
- Har bir video `ffmpeg` orqali MP4 (H.264 + AAC) ga o'tkaziladi: VP9/AV1 iPhone va Mac'da ochilmaydi.
  50 MB dan katta bo'lsa, limitga sig'adigan qilib siqiladi.
- Railway'da ffmpeg `railpack.json` orqali o'rnatiladi.

Instagram server IP'sini bloklasa, brauzerdan `cookies.txt` (Netscape format)
eksport qilib, mazmunini (yoki base64) `DL_COOKIES` o'zgaruvchisiga qo'ying.

Sozlamalar: `DOWNLOADER=false` (o'chirish), `DL_MAX_MB=49`, `DL_MAX_MINUTES=30`, `DL_PARALLEL=2`, `DL_TIMEOUT=300`, `DL_PHOTO_AS_FILE=true` (rasmlar siqilmasdan fayl bo'lib keladi).

## Litsenziya

Loyiha [MIT litsenziyasi](LICENSE) ostida tarqatiladi: kodni bepul ishlatish, o'zgartirish va tarqatish mumkin, faqat mualliflik va litsenziya matni saqlanishi kerak.

Uchinchi tomon kutubxonalari o'z litsenziyalari ostida qoladi (masalan, [TelegramScraper](https://github.com/specialteam/TelegramScraper) — MIT).

## Inline va guest rejim

- **Inline:** istalgan chatda `@gentyagent savol` yozing va chiqqan natijani bosing. Chatga "⏳" xabari tushadi, bot javobni yozib, shu xabarni yangilaydi. Instagram/Pinterest havolasi yozilsa, fayl yuklab qo'yiladi (bitta media).
- **Guest:** bot a'zo bo'lmagan guruh yoki shaxsiy chatda xabar ichida `@gentyagent savol` deb yozing (Bot API 10.5). Biror xabarga javob tarzida chaqirsangiz, o'sha xabar ham hisobga olinadi; havolali xabarga javoban chaqirilsa, faylni yuklab beradi.
- Ikkalasi ham ishga tushganda `setMySettings` orqali avtomatik yoqiladi (BotFather'da qo'lda yoqish shart emas). Inline/guest javoblar suhbat tarixiga yozilmaydi; test, shaxmat va kanal vositalari bu rejimlarda o'chiq.

Sozlamalar: `INLINE_MODE=true`, `GUEST_MODE=true`, `INLINE_ACCESS=allowed` (faqat `ALLOWED_USER_IDS`; `all` — hamma), `INLINE_PLACEHOLDER`.

## Guruhlarda

Botni guruhga qo'shing va `@gentyagent savol` deb yozing yoki uning xabariga javob qaytaring. Bot guruhdagi oxirgi xabarlarni eslab boradi, shuning uchun "@gentyagent shu suhbatni qisqacha yoz" kabi so'rovlarga kontekst bilan javob beradi. Boshqa xabarlarga jim turadi.

- Privacy mode ishga tushganda avtomatik o'chiriladi (`GROUP_READ_ALL=true`). Bu bot guruhga **qayta qo'shilganda** kuchga kiradi.
- Faqat `ALLOWED_USER_IDS` dagilar chaqira oladi. Guruh suhbati xotirada saqlanadi (bazaga yozilmaydi): `GROUP_CONTEXT=150` xabar, `GROUP_CONTEXT_CHARS=12000`.
