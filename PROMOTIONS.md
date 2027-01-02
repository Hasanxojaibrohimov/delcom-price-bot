# AIDelcom — do‘kon yangiliklari

Bu modul faqat @AiDelcom_bot bilan shaxsiy bot chatida ishlaydi. Telegram Business kontaktlaridan yoki shaxsiy akkauntdan mijozlar ro‘yxatini yig‘maydi.

## Ishga tushirish

1. Avval asosiy katalog va narxlar sinxronlashganiga ishonch hosil qiling. Bot API uchun mavjud token aynan @AiDelcom_bot ga tegishli bo‘lishi kerak. Tokenni chatga yoki GitHub’ga yozmang. Bir token uchun faqat bitta getUpdates jarayoni ishlasin. Mavjud webhook bo‘lsa, uni alohida kelishmasdan almashtirmang.
2. Egasi botga Start bosadi. PROMO_OWNER_ID ga egasining tasdiqlangan raqamli Telegram user ID sini serverda kiriting. Bu qiymat bo‘lmasa modul o‘chiq. Yangi kodni deploy qilish va serverni qayta ishga tushirish kerak. Botning o‘z ID si yoki telefon raqamini kiritmang.
3. DATA_DIR saqlanadigan disk bo‘lsin. Obuna, qoralama va yuborish navbati news-BOTID-OWNERID.sqlite ichida saqlanadi. Bazani ommaga bermang. Bitta faol nusxada ishlating. Boshqa serverga ko‘chganda avval jarayonni to‘xtatib, ushbu bazani ham ko‘chiring. Ruxsatlarni avtomatik ko‘chirish yoki birlashtirish yo‘q.
4. Sinov uchun avval faqat o‘zingiz /news orqali obuna bo‘ling. /ads bilan tekshiring. Ishga tushirishdan oldin python3 -m unittest test_promotions buyrug‘ini aiohttp o‘rnatilgan muhitda bajaring.

## iPhone orqali

- Obuna taklifi https://t.me/AiDelcom_bot?start=news . Start va «Obuna bo‘lish» bosilgandagina obuna yaratiladi. Chiqish uchun /unnews yoki reklama ostidagi tugma.
- Birinchi bo‘sh bo‘lmagan katalog boshlang‘ich ro‘yxat. Keyin har 5 daqiqada mavjud, narxi musbat mahsulotlar tekshiriladi. Yangi ID yoki oldingi narxdan pasayish qoralama yaratadi. Manba botning ichki katalogi, Google Sheets yangilanishi mavjud sinxronlashga bog‘liq.
- Toshkent vaqti bilan 10, 15 va 19 soatlarida egaga bittadan qoralama taklif etiladi. 15 da narx pasayishi ustuvor. Qoralama bo‘lmasa xabar yo‘q. /ads navbatdagi qoralamani ochadi. Tahrirlash 250 belgigacha izohni almashtiradi. Narxni katalogda tuzating. Bekor qilish faqat tasdiqlashdan oldin ishlaydi.
- «Yuborish» tasdiqlangan reklamani shu paytdagi obunachilarga navbat bilan tarqatadi. Bir soniyada ko‘pi bilan bitta mijoz. Har bir yuborish oldidan qayta tekshiruv bor. Mavjud buyurtma va parametr tugmalari ishlatiladi. Tasdiqlangan HTTPS rasm bo‘lmasa matn yuboriladi.
- Tarmoq javobi noma’lum bo‘lsa avtomatik takrorlanmaydi. 429 bo‘lsa Telegram tavsiya qilgan pauzadan so‘ng urinish qaytariladi. Yuborilgan xabarlarni qaytarib olish imkoni yo‘q. Xizmat yoki kanal o‘chirilsa navbat saqlanib qoladi.
