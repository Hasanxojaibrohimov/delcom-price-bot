# 🤖 Delcom Price Agent — Telegram Avto-Javob Narx Boti

Kompyuter jihozlari narxini so'ragan mijozlarga **avtomatik javob beruvchi** tizim.  
Baza **Google Sheets (`Delcom Price Agent`) + Google Apps Script** ustida 24/7 bepul ishlaydi va 3 ta manbani har 1 soatda avtomatik yangilab turadi:

1. **Telegram `@delcomuz` kanali** (`https://t.me/s/delcomuz`)
2. **Age Computers** (Google Drive'dagi eng oxirgi `Price of Age Computers.xlsx` + `@agecomputer` Telegram kanali)
3. **FortPro ostatka** (Gmail'dagi `FORT PRO TRADE <buzzshop@list.ru>` — `Остатки FortPro` xatlaridagi USD va UZS CSV fayllar)

> **Maxfiylik:** Mijozlarga yuboriladigan javoblarda yetkazib beruvchilar nomi (`Delcom`, `Age Computers`, `FortPro`, ombor nomlari) **hech qachon ko'rsatilmaydi** — faqat siz belgilagan **ustama (%)** qo'shilgan tayyor sotuv narxi chiqadi.

---

## AIDelcom V6 shaxsiy chatlarini boshqarish

Telegram’dagi **Saqlangan xabarlar (Избранное)** bo‘limiga `/chats` yuboring. So‘nggi shaxsiy suhbatlar orasidan kerakli ism yonidagi buyruqni nusxalab, shu bo‘limga yuboring. Suhbatdoshingiz buyruqni ham, tasdiqni ham ko‘rmaydi.

| Buyruq | Natija |
| --- | --- |
| `/stop 123456789` | Ko‘rsatilgan chat uchun avtojavob to‘xtaydi. |
| `/start 123456789` | Shu chatda yangi xabarlarga avtojavob qayta yoqiladi. |
| `.chats` | To‘xtatilgan chatlarning ID raqamlari chiqadi. |

Shaxsiy suhbatning o‘ziga ham `/stop` yoki `/start` yozishingiz mumkin. Bunda suhbatdoshingiz buyruqni ko‘radi. Tasdiq faqat Saqlangan xabarlarga keladi. `.chat off` va `.chat on` ham ishlaydi.

Buyruqlarni faqat ulangan akkaunt egasi boshqaradi. To‘xtatilgan chatda yangi matn, ovozli xabar, rasm va fayllar uchun javob tayyorlanmaydi. Boshqa chatlarning holati o‘zgarmaydi. Umumiy avtojavob o‘chirilgan bo‘lsa, bitta chatni yoqish umumiy sozlamani o‘zgartirmaydi. Chatlar holati `DATA_DIR/state.json` faylida saqlanadi.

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

## 🧠 Google Antigravity SDK AI-Agent integratsiyasi (ixtiyoriy)

Mijozlarning xatoli yozilgan yoki tabiiy tildagi murakkab narx so'rovlarini (`ay5 12400f`, `ertex 5060`) tushunish va real katalog asosida aniq javob qaytarish uchun `antigravity_agent.py` moduli qo'shildi.

- **Vositalar (Tools):** `search_catalog_prices`, `calculate_markup_price`, `check_product_analogs` — barcha narxlar faqat jonli `CatalogStore` dan olinadi (narx to'qilmaydi, yetkazib beruvchi nomlari mijozga chiqarilmaydi).
- **Xavfsizlik:** `V7_LOCAL_ONLY=1` rejimida tashqi AI chaqiruvlari avtomatik bloklanadi; telefon raqami, email va API kalitlar (PII) tashqi modelga yuborilmaydi.
- **Yoqish:**
  ```bash
  pip install -r requirements.txt -r requirements-ai.txt
  export ANTIGRAVITY_AGENT_ENABLED=1
  export V7_LOCAL_ONLY=0
  export GEMINI_API_KEY="your_key"
  ```

---

## 🧪 Avtomatik testlar va GitHub Actions CI

- **Apps Script (offline Node.js testlari):** `node tests/test_apps_script_unit.js`
- **Python (Userbot, Catalog, AI-Agent va regressiya):** `python -m pytest -q tests -k 'not test_excel_deliverables'`
- **CI/CD:** `.github/workflows/pr-quality-gate.yml` har bir Pull Request da kod sifatini (`py_compile`, `ruff`, `Code.gs` sintaksis), Apps Script va Python testlarini ishga tushiradi hamda natijani PR izohida chop etadi.

---

## 🤖 AIDelcom 20-Agent Hub & GitHub AI-Agent Integratsiyasi (MCP / A2A)

AIDelcom (`v6/agent_hub.py`) ichida 20 ta ixtisoslashgan agent ulangan va GitHub’dagi yetakchi AI-agent dasturlari (`n8n`, `Dify`, `Open WebUI`, `LangChain`, `AutoGPT`, `Hermes Agent`, `Claude Code`, `Cursor`, `Google Antigravity`) bilan ochiq protokollar orqali to‘g‘ridan-to‘g‘ri ishlaydi:

- **MCP Server (JSON-RPC 2.0, 20 ta tool):** `POST /mcp` (`initialize`, `tools/list`, `tools/call`)
- **A2A Agent Discovery Card:** `GET /.well-known/agent.json`
- **REST Multi-Agent Hub:** `GET /api/v1/agents`, `POST /api/v1/agents/dispatch`, `POST /api/v1/agents/{agent_id}/run`
- **Telegram Saved Messages buyrug‘i:** `.agents` — barcha 20 ta ulangan agent ro‘yxati va holatini ko‘rish.
