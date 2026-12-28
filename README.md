# 🤖 Delcom Price Agent — Telegram Avto-Javob Narx Boti

Kompyuter jihozlari narxini so'ragan mijozlarga **avtomatik javob beruvchi** tizim.  
Baza **Google Sheets (`Delcom Price Agent`) + Google Apps Script** ustida 24/7 bepul ishlaydi va 3 ta manbani har 1 soatda avtomatik yangilab turadi:

1. **Telegram `@delcomuz` kanali** (`https://t.me/s/delcomuz`)
2. **Age Computers** (Google Drive'dagi eng oxirgi `Price of Age Computers.xlsx` + `@agecomputer` Telegram kanali)
3. **FortPro ostatka** (Gmail'dagi `FORT PRO TRADE <buzzshop@list.ru>` — `Остатки FortPro` xatlaridagi USD va UZS CSV fayllar)

> **Maxfiylik:** Mijozlarga yuboriladigan javoblarda yetkazib beruvchilar nomi (`Delcom`, `Age Computers`, `FortPro`, ombor nomlari) **hech qachon ko'rsatilmaydi** — faqat siz belgilagan **ustama (%)** qo'shilgan tayyor sotuv narxi chiqadi.

---

## 📁 Loyiha tuzilmasi

- `apps_script/Code.gs` — Google Apps Script asosiy dvigateli (baza sinxronizatsiyasi, qidiruv, ustama hisoblash, Telegram Business webhook va Userbot JSON API)
- `apps_script/appsscript.json` — Apps Script manifesti (`Asia/Tashkent`)
- `userbot/main.py` — Shaxsiy Telegram akkaunt (oddiy, Premium bo'lmagan) uchun yengil Telethon Userbot ko'prigi
- `userbot/.env.example` — Userbot sozlamalari shabloni
- `userbot/Dockerfile` — 24/7 VPS/Railway ishga tushirish uchun Docker fayl
- `tests/test_apps_script.js` — Real baza bilan avtomatik test skripti

---

## 🚀 1-qadam: Google Apps Script ni ulash (5 daqiqa, 100% bepul)

1. Google Drive'dagi **`Delcom Price Agent`** jadvalini oching.
2. Yuqori menyudan **Extensions → Apps Script** (`Расширения → Apps Script`) ni bosing.
3. Ochilgan `Code.gs` faylining ichini tozalab, `apps_script/Code.gs` kodini to'liq nusxalab qo'ying va **Save (Ctrl+S)** qiling.
4. Yuqoridagi **Deploy → New deployment** tugmasini bosing:
   - Type: **Web app**
   - Execute as: **Me**
   - Who has access: **Anyone**
   - **Deploy** ni bosing va Google ruxsatlarini tasdiqlang.
   - Chiqqan **Web app URL** ni nusxalab oling.
5. `Delcom Price Agent` jadvalini yangilang (F5). Yuqorida **`🤖 Delcom Narx Bot`** menyusi chiqadi:
   - **`🔄 Barcha bazalarni yangilash`** — birinchi sinxronizatsiyani ishga tushirish
   - **`⏰ Avto-yangilashni yoqish (har 1 soat)`** — bazalar har soat avtomatik yangilanib turishi uchun
   - **`🔑 API kalitini ko'rish / yaratish`** — Userbot uchun URL va API kalitni olish

### ⚙️ Narx va ustamani boshqarish (`Settings` varag'i)

Barcha sozlamalarni kodga tegmasdan to'g'ridan-to'g'ri **`Delcom Price Agent → Settings`** varag'idan o'zgartirishingiz mumkin:

| Sozlama | Qiymat (misol) | Vazifasi |
| --- | --- | --- |
| `Ustama (%)` | `10` | Baza narxiga qo'shiladigan foyda foizi |
| `USD kursi (UZS)` | `12900` | Dollar / so'm konvertatsiya kursi |
| `Valyuta ko'rsatish` | `Ikkalasi` | `USD`, `UZS` yoki `Ikkalasi` (`$121 (≈ 1 561 000 so'm)`) |
| `Manba ko'rsatish` | `OFF` | Yetkazib beruvchi nomlarini mijozlardan yashirish |
| `Avto-javob holati` | `ON` | `OFF` qilsangiz, bot darhol to'xtaydi |

---

## 📱 2-qadam: Shaxsiy Telegram akkauntga ulash (2 ta usul)

### A-usul: Telegram Premium bo'lsa — **100% serversiz (Telegram Business)**
Hech qanday server yoki Python ishga tushirish shart emas!
1. Telegramda `@BotFather` orqali yangi bot yarating (`/newbot`) va tokenini oling.
2. `@BotFather` ichida: `/mybots` → botingiz → **Bot Settings → Business Mode → Turn on**.
3. Google Sheets → **`🤖 Delcom Narx Bot` → `🔗 Telegram Webhook ulash`** orqali bot tokenini kiriting.
4. Telefoningizdagi Telegramda: **Settings → Telegram Business → Chatbots** → o'z botingizni ulang.
5. Tayyor! Shaxsiy lichkangizga narx so'rab yozganlarga Google Apps Script 24/7 bepul javob beradi.

### B-usul: Oddiy (Premium bo'lmagan) Telegram akkaunt — **Telethon Userbot**
`userbot/` papkasidagi yengil ko'prik orqali:
1. [my.telegram.org](https://my.telegram.org) → **API development tools** dan `api_id` va `api_hash` oling.
2. `userbot/.env.example` faylidan `.env` nusxa oling va to'ldiring:
   - `TELEGRAM_API_ID`, `TELEGRAM_API_HASH`
   - `APPS_SCRIPT_URL`, `APPS_SCRIPT_API_KEY` (Google Sheets menyusidan olinadi)
3. Ishga tushiring:
   ```bash
   cd userbot
   pip install -r requirements.txt
   python main.py
   ```
4. Birinchi marta telefon raqamingiz va Telegram tasdiqlash kodini kiritasiz (sessiya faylga saqlanadi).

#### Telegram "Избранное" (Saved Messages) buyruqlari:
- `.bot on` — avto-javobni yoqish
- `.bot off` — avto-javobni vaqtincha o'chirish
- `.bot status` — holatni ko'rish
- `.test i5 12400f` — mijozga qanday javob ketishini tekshirish
- `.sync` — Delcom, Age va FortPro bazalarini darhol yangilash

> **Xavfsizlik himoyasi:** Agar biror mijozga o'zingiz qo'lda javob yozsangiz, Userbot o'sha mijoz bilan 10 daqiqa davomida aralashmaydi. Oddiy "Salom / Rahmat / Ok" kabi xabarlarga esa javob yubormaydi.

---

## 🎙 Smart Voice (ovozli xabarlar)

Telegram shaxsiy chat, Business va bot orqali kelgan ovozli xabarlar avtomatik matnga o'giriladi va Smart Search / PC Builder qidiruviga yuboriladi. Narxlar faqat so'mda chiqadi.

- **Asosiy backend:** Groq `whisper-large-v3-turbo` (`https://api.groq.com/openai/v1/audio/transcriptions`). O'zbek, rus va ingliz tillarini qo'llaydi. Bepul limit: 10 so'rov/daqiqa, 100 so'rov/kun, 25 MB gacha fayl.
- **Zaxira backend:** lokal `faster-whisper` (`WHISPER_MODEL`, standart `tiny`, int8). Faqat Groq ishlamaganda va RAM `VOICE_MAX_RAM_MB` (standart 550 MB) dan past bo'lsa ishlaydi; bo'sh turganda model xotiradan tushiriladi.
- **Railway Variables:** `GROQ_API_KEY` ni qo'shing (Groq console'dan olinadi). Kalitni GitHub'ga yoki loglarga yozmang. Qo'shimcha sozlamalar: `WHISPER_MODEL=tiny`, `VOICE_MAX_RAM_MB=550`, `VOICE_LANGUAGE` (bo'sh qoldirsangiz til avtomatik aniqlanadi).
- **Holatni tekshirish:** `GET /health` javobidagi `voice_status` (`ready`, `backends`, `groq_configured`, `local_installed`).
- **Xavfsizlik:** Botda avto-javob o'chirilgan bo'lsa, shaxsiy chatlardagi ovozli xabarlar qayta ishlanmaydi. Vaqtinchalik audio fayllar avtomatik o'chiriladi.

---

## 🔘 Telegram Business inline tugmalar (4 tugma)

Mijozga shaxsiy profil chatidan yuborilgan mahsulot javobida haqiqiy 2×2 inline tugmalar chiqadi: **🛒 Buyurtma berish**, **📋 To‘liq parametrlar**, **🔄 Analoglari**, **📤 Ulashish**. Tugmalar matn va ovozli so'rovda, rasmli yoki rasmsiz javobda, legacy fallback javobida ham (yakka tasdiqlangan mahsulot ID bo'lsa) ishlaydi.

**Talab qilinadigan sozlamalar (Railway va Telegram):**
1. Railway → Variables → `TG_BOT_TOKEN` (yoki `BOT_TOKEN`) bot tokenini qo'shing. Tokenni GitHub'ga yoki loglarga yozmang.
2. Telegramda `@BotFather` → botingiz → **Bot Settings → Business Mode → Turn on**.
3. Telegram → **Settings → Telegram Business → Chatbots** → botni ulang. Bot faqat shu ulanish orqali kelgan va `can_reply=true` bo'lgan chatlarga Business javob yuboradi.
4. `GET /health` dagi `bot_api_status` ni tekshiring: `token_configured`, `active`, `can_connect_to_business`, `business_connections`, `enabled_business_connections`, `single_reply_transport`, `warnings`.

**Muhim:** Business chatda javobni faqat Bot API yuboradi (inline tugmalar uchun); Telethon dublikat javob yubormaydi. Oddiy shaxsiy chatlar avvalgidek Telethon orqali ishlaydi. Botda avto-javob OFF yoki Business ulanishi disabled bo'lsa, xabar ham callback ham qayta ishlanmaydi. Buyurtma: miqdor → telefon → tasdiqlash tugmasi; takror bosish dublikat buyurtma yaratmaydi. `callback_data` har doim 64 baytdan oshmaydi.
