/* Aidelcom Telegram Mini App — Storefront & Interactive PC Builder */

const I18N = {
  uz: {
    welcome: "Xush kelibsiz 👋",
    guest: "Mehmon",
    searchHint: "Qism yoki model nomini qidirish",
    builderTitle: "Kompyuter yig‘ish",
    builderHint: "raqamlarga bosing",
    clear: "Tozalash",
    coreSlots: "Asosiy qismlar (8 ta)",
    periphSlots: "Qo‘shimcha periferiya (ixtiyoriy)",
    choose: "Tanlash",
    change: "O‘zgartirish",
    details: "Batafsil →",
    notSelected: "Tanlanmagan",
    compatOk: "✅ Hamma qismlar bir-biriga mos",
    fpsTitle: "Taxminiy o‘yin samaradorligi (1080p)",
    buildTotal: "Yig‘ma narxi",
    installment: (m) => `Bo‘lib to‘lash (${m} oy)`,
    perMonth: "so‘m/oy",
    sum: "so‘m",
    addBuildToCart: "Yig‘mani savatchaga qo‘shish",
    popular: "Eng ko‘p so‘raladigan qismlar",
    allLink: "Barchasi →",
    navHome: "Bosh sahifa",
    navCatalog: "Katalog",
    navCart: "Savatcha",
    navProfile: "Profil",
    allCat: "Hammasi",
    inStockOnly: "Faqat sotuvdagilar",
    sortRec: "Tavsiya etilgan",
    sortAsc: "Avval arzonlari",
    sortDesc: "Avval qimmatlari",
    loadMore: "Ko‘proq yuklash",
    foundCount: (n) => `Topildi: ${n} ta mahsulot`,
    inStockBadge: "✅ Sotuvda bor",
    outStockBadge: "❌ Hozir yo‘q",
    addToCart: "Savatchaga qo‘shish",
    inCart: "Savatchada ✓",
    specsTitle: "Xususiyatlari",
    descTitle: "Tavsif",
    compatOnly: "Faqat moslari",
    cartTitle: "Savatcha",
    cartEmptyTitle: "Savatchangiz bo‘sh",
    cartEmptyDesc: "Kompyuter yig‘ing yoki katalogdan kerakli qismlarni qo‘shing",
    goBuilder: "Konfiguratorga o‘tish",
    goCatalog: "Katalogga o‘tish",
    assemblyTitle: "Yig‘ib, Windows o‘rnatib berish — Bepul",
    assemblySub: "To‘liq test va drayverlar bilan buyurtmaga qo‘shiladi",
    checkoutTitle: "Yetkazib berish ma’lumotlari",
    phoneLabel: "Telefon raqamingiz *",
    phoneErr: "Telefon raqamingizni to‘liq kiriting",
    addressLabel: "Manzil",
    addressPh: "Shahar, tuman, ko‘cha...",
    shareLoc: "📍 Lokatsiyani yuborish",
    locShared: "📍 Lokatsiya biriktirildi",
    locFail: "Lokatsiyani olib bo‘lmadi — manzilni qo‘lda yozing",
    noteLabel: "Izoh (ixtiyoriy)",
    notePh: "Qo‘shimcha istak yoki yetkazib berish vaqti...",
    cartTotal: "Jami to‘lov",
    submitOrder: "Buyurtmani tasdiqlash",
    submitting: "Yuborilmoqda...",
    myOrders: "Mening buyurtmalarim",
    refresh: "Yangilash",
    noOrders: "Hozircha buyurtmalaringiz yo‘q",
    addedBuildToast: (n) => `${n} ta qism savatchaga qo‘shildi`,
    addedItemToast: "Savatchaga qo‘shildi",
    orderSuccessTitle: "Buyurtma qabul qilindi! 🎉",
    orderSuccessBody: (no) => `Buyurtma raqamingiz: <b>${no}</b>.<br/>Menejerimiz tez orada siz bilan bog‘lanadi.`,
    statuses: {
      new: "Yangi",
      accepted: "Qabul qilindi",
      delivering: "Yetkazilmoqda",
      delivered: "Yetkazildi",
      cancelled: "Bekor qilindi",
    },
    services: [
      { id: "delivery", icon: "🚚", label: "Yetkazib berish", title: "Tezkor yetkazib berish", text: "Toshkent bo‘ylab kuryer orqali, viloyatlarga ishonchli pochta/BTS orqali yetkazib beramiz." },
      { id: "assembly", icon: "🛠", label: "Yig‘ib berish", title: "Bepul yig‘ish va test", text: "Barcha qismlarni ehtiyotkorlik bilan yig‘amiz, kabel menejment, Windows va drayverlarni bepul o‘rnatib stress-testdan o‘tkazamiz." },
      { id: "warranty", icon: "🛡", label: "Servis va kafolat", title: "Rasmiy kafolat", text: "Barcha kompyuter qismlariga rasmiy do‘kon kafolati va texnik qo‘llab-quvvatlash taqdim etiladi." },
      { id: "store", icon: "📍", label: "Do‘konda ko‘rish", title: "Do‘konimiz manzili", text: "" },
    ],
    onb: [
      { icon: "🖥️", title: "Kompyuteringizni o‘zingiz yig‘ing", desc: "Korpusdagi raqamlarga bosing va real bazadagi eng yangi qismlardan o‘z kompyuteringizni tanlang." },
      { icon: "⚡", title: "Mos kelmasa — darhol aytamiz", desc: "Soket, DDR4/DDR5 va blok pitaniya quvvatini avtomatik tekshiramiz hamda 1080p o‘yin FPS ni ko‘rsatamiz." },
      { icon: "🎁", title: "Yig‘ish va test — bepul", desc: "Buyurtma bering — kompyuterni yig‘ib, Windows o‘rnatib, to‘liq sinovdan o‘tkazib yetkazib beramiz." },
    ],
    skip: "O‘tkazib yuborish",
    next: "Keyingisi",
    start: "Boshlash",
    specKeys: {
      socket: "Soket",
      ram_type: "Xotira turi",
      form_factor: "Format",
      capacity_gb: "Hajm",
      speed_mhz: "Chastota",
      vram_gb: "Video xotira",
      wattage: "Quvvat",
      efficiency: "Sertifikat",
      storage_type: "Turi",
      cooler_type: "Sovitish turi",
      screen_inch: "Diagonal",
      refresh_hz: "Yangilanish",
      panel: "Matritsa",
    },
    storePhone: "Telefon",
    storeHours: "Ish vaqti",
    storeAddress: "Manzil",
    storeTg: "Telegram",
  },
  ru: {
    welcome: "Добро пожаловать 👋",
    guest: "Гость",
    searchHint: "Поиск комплектующих или модели",
    builderTitle: "Сборка компьютера",
    builderHint: "нажимайте на цифры",
    clear: "Очистить",
    coreSlots: "Основные комплектующие (8)",
    periphSlots: "Периферия (по желанию)",
    choose: "Выбрать",
    change: "Изменить",
    details: "Подробнее →",
    notSelected: "Не выбрано",
    compatOk: "✅ Все комплектующие совместимы",
    fpsTitle: "Примерный FPS в играх (1080p)",
    buildTotal: "Стоимость сборки",
    installment: (m) => `Рассрочка (${m} мес.)`,
    perMonth: "сум/мес",
    sum: "сум",
    addBuildToCart: "Добавить сборку в корзину",
    popular: "Популярные комплектующие",
    allLink: "Все →",
    navHome: "Главная",
    navCatalog: "Каталог",
    navCart: "Корзина",
    navProfile: "Профиль",
    allCat: "Все",
    inStockOnly: "Только в наличии",
    sortRec: "Рекомендуемые",
    sortAsc: "Сначала дешевле",
    sortDesc: "Сначала дороже",
    loadMore: "Показать ещё",
    foundCount: (n) => `Найдено: ${n} товаров`,
    inStockBadge: "✅ В наличии",
    outStockBadge: "❌ Нет в наличии",
    addToCart: "В корзину",
    inCart: "В корзине ✓",
    specsTitle: "Характеристики",
    descTitle: "Описание",
    compatOnly: "Только совместимые",
    cartTitle: "Корзина",
    cartEmptyTitle: "Корзина пуста",
    cartEmptyDesc: "Соберите ПК в конфигураторе или выберите товары в каталоге",
    goBuilder: "В конфигуратор",
    goCatalog: "В каталог",
    assemblyTitle: "Сборка и установка Windows — Бесплатно",
    assemblySub: "Полное тестирование и драйверы входят в заказ",
    checkoutTitle: "Данные для доставки",
    phoneLabel: "Ваш номер телефона *",
    phoneErr: "Введите корректный номер телефона",
    addressLabel: "Адрес",
    addressPh: "Город, район, улица...",
    shareLoc: "📍 Отправить геолокацию",
    locShared: "📍 Геолокация прикреплена",
    locFail: "Не удалось получить геолокацию — укажите адрес вручную",
    noteLabel: "Комментарий (необязательно)",
    notePh: "Пожелания или удобное время доставки...",
    cartTotal: "Итого к оплате",
    submitOrder: "Подтвердить заказ",
    submitting: "Отправка...",
    myOrders: "Мои заказы",
    refresh: "Обновить",
    noOrders: "У вас пока нет заказов",
    addedBuildToast: (n) => `Добавлено в корзину: ${n} шт.`,
    addedItemToast: "Добавлено в корзину",
    orderSuccessTitle: "Заказ принят! 🎉",
    orderSuccessBody: (no) => `Номер вашего заказа: <b>${no}</b>.<br/>Наш менеджер скоро свяжется с вами.`,
    statuses: {
      new: "Новый",
      accepted: "Принят",
      delivering: "Доставляется",
      delivered: "Доставлен",
      cancelled: "Отменён",
    },
    services: [
      { id: "delivery", icon: "🚚", label: "Доставка", title: "Быстрая доставка", text: "Доставка курьером по Ташкенту и надёжной почтой/BTS по всем регионам Узбекистана." },
      { id: "assembly", icon: "🛠", label: "Сборка ПК", title: "Бесплатная сборка и тест", text: "Аккуратная сборка, кабель-менеджмент, установка Windows, драйверов и стресс-тест — бесплатно." },
      { id: "warranty", icon: "🛡", label: "Гарантия", title: "Официальная гарантия", text: "На все комплектующие предоставляется гарантия магазина и техническая поддержка." },
      { id: "store", icon: "📍", label: "Магазин", title: "Наш магазин", text: "" },
    ],
    onb: [
      { icon: "🖥️", title: "Соберите компьютер сами", desc: "Нажимайте на цифры в корпусе и выбирайте комплектующие из актуальной базы магазина." },
      { icon: "⚡", title: "Проверим совместимость сразу", desc: "Автоматически проверим сокет, DDR4/DDR5, мощность БП и покажем ожидаемый FPS в играх." },
      { icon: "🎁", title: "Сборка и тест — бесплатно", desc: "Оформите заказ — мы соберём ПК, установим Windows, проверим под нагрузкой и доставим." },
    ],
    skip: "Пропустить",
    next: "Далее",
    start: "Начать",
    specKeys: {
      socket: "Сокет",
      ram_type: "Тип памяти",
      form_factor: "Формат",
      capacity_gb: "Объём",
      speed_mhz: "Частота",
      vram_gb: "Видеопамять",
      wattage: "Мощность",
      efficiency: "Сертификат",
      storage_type: "Тип",
      cooler_type: "Тип охлаждения",
      screen_inch: "Диагональ",
      refresh_hz: "Частота",
      panel: "Матрица",
    },
    storePhone: "Телефон",
    storeHours: "Время работы",
    storeAddress: "Адрес",
    storeTg: "Telegram",
  },
};

const CORE_SLOTS = ["cpu", "cooler", "ram", "mb", "ssd", "gpu", "psu", "case"];
const PERIPH_SLOTS = ["monitor", "keyboard", "mouse", "headset", "chair"];

const state = {
  lang: localStorage.getItem("ad_lang") || "uz",
  tab: "home",
  settings: {},
  categories: [],
  presets: [],
  builderPool: {},
  popular: [],
  byId: {},
  activePreset: null,
  activeHotspot: "cpu",
  build: {
    cpu: null, cooler: null, ram: null, mb: null, ssd: null, gpu: null, psu: null, case: null,
    monitor: null, keyboard: null, mouse: null, headset: null, chair: null,
  },
  compat: { status: "ok", issues: [], estimated_power_w: 220, fps: [] },
  cart: JSON.parse(localStorage.getItem("ad_cart") || "[]"),
  catalog: { q: "", category: "all", in_stock: true, sort: "recommended", page: 1, pages: 1, total: 0, items: [] },
  tgUser: { id: "", name: "", username: "" },
  clientToken: localStorage.getItem("ad_client_token") || "",
  location: { lat: null, lng: null },
  slotModalSlot: null,
  onbStep: 0,
};

if (!state.clientToken) {
  state.clientToken = "cli_" + Math.random().toString(36).slice(2) + Date.now().toString(36);
  localStorage.setItem("ad_client_token", state.clientToken);
}

const t = () => I18N[state.lang] || I18N.uz;
const fmtNum = (n) => Math.round(Number(n) || 0).toString().replace(/\B(?=(\d{3})+(?!\d))/g, " ");
const fmtUzs = (n) => `${fmtNum(n)} ${t().sum}`;
const fmtUsd = (n) => `$${Number(n || 0) % 1 === 0 ? Math.round(n) : Number(n).toFixed(1)}`;
const esc = (s) => String(s || "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function catLabel(catId) {
  const c = state.categories.find((x) => x.id === catId);
  if (c) return state.lang === "ru" ? c.ru : c.uz;
  return catId;
}

function haptic(type = "light") {
  try { window.Telegram?.WebApp?.HapticFeedback?.impactOccurred(type); } catch (_) {}
}

function showToast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(showToast._t);
  showToast._t = setTimeout(() => el.classList.add("hidden"), 2300);
}

function catSvg(cat) {
  const map = {
    cpu: `<svg width="44" height="44" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><rect x="6" y="6" width="12" height="12" rx="2"/><rect x="9" y="9" width="6" height="6"/><path d="M9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4"/></svg>`,
    gpu: `<svg width="46" height="46" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><rect x="2" y="6" width="20" height="12" rx="2"/><circle cx="8" cy="12" r="2.6"/><circle cx="16" cy="12" r="2.6"/><path d="M5 18v2M9 18v2"/></svg>`,
    mb: `<svg width="44" height="44" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><rect x="3" y="3" width="18" height="18" rx="2"/><rect x="6" y="6" width="6" height="6" rx="1"/><path d="M15 6v6M18 6v6M6 16h12"/></svg>`,
    ram: `<svg width="44" height="44" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><rect x="2" y="8" width="20" height="8" rx="1.5"/><path d="M6 11v2M10 11v2M14 11v2M18 11v2M5 16v2M9 16v2M15 16v2M19 16v2"/></svg>`,
    ssd: `<svg width="44" height="44" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><rect x="3" y="7" width="18" height="10" rx="2"/><path d="M7 12h4M16 12h1"/></svg>`,
    cooler: `<svg width="44" height="44" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="2.2"/><path d="M12 3c2 2 2 5 0 7M21 12c-2 2-5 2-7 0M12 21c-2-2-2-5 0-7M3 12c2-2 5-2 7 0"/></svg>`,
    psu: `<svg width="44" height="44" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><rect x="3" y="5" width="18" height="14" rx="2"/><path d="M13 8l-3 5h4l-2 4"/></svg>`,
    case: `<svg width="44" height="44" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><rect x="5" y="2" width="14" height="20" rx="2"/><circle cx="12" cy="14" r="3.5"/><path d="M9 6h6"/></svg>`,
    monitor: `<svg width="44" height="44" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><rect x="2" y="4" width="20" height="13" rx="2"/><path d="M8 21h8M12 17v4"/></svg>`,
    keyboard: `<svg width="44" height="44" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><rect x="2" y="6" width="20" height="12" rx="2"/><path d="M6 10h1M10 10h1M14 10h1M18 10h1M7 14h10"/></svg>`,
    mouse: `<svg width="44" height="44" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><rect x="6" y="3" width="12" height="18" rx="6"/><path d="M12 7v4"/></svg>`,
    headset: `<svg width="44" height="44" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M4 13a8 8 0 0 1 16 0"/><rect x="3" y="13" width="4" height="7" rx="2"/><rect x="17" y="13" width="4" height="7" rx="2"/></svg>`,
    chair: `<svg width="44" height="44" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M7 4h10l-1 9H8L7 4zM6 13h12v3H6zM12 16v5M8 21h8"/></svg>`,
    laptop: `<svg width="44" height="44" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><rect x="4" y="4" width="16" height="11" rx="1.5"/><path d="M2 18h20"/></svg>`,
  };
  return map[cat] || `<svg width="44" height="44" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><rect x="4" y="4" width="16" height="16" rx="3"/><path d="M9 12h6M12 9v6"/></svg>`;
}

function initTelegram() {
  const tg = window.Telegram?.WebApp;
  if (tg) {
    tg.ready();
    tg.expand();
    const u = tg.initDataUnsafe?.user;
    if (u) {
      state.tgUser = {
        id: String(u.id || ""),
        name: [u.first_name, u.last_name].filter(Boolean).join(" ").trim(),
        username: u.username || "",
      };
      if (!localStorage.getItem("ad_lang") && u.language_code === "ru") {
        state.lang = "ru";
      }
    }
  }
}

function applyStaticTexts() {
  const tr = t();
  document.documentElement.lang = state.lang;
  document.getElementById("greetingSub").textContent = tr.welcome;
  document.getElementById("greetingName").textContent = state.tgUser.name || tr.guest;
  document.getElementById("brandChip").textContent = state.settings.store_name || "Aidelcom";
  document.getElementById("langToggle").textContent = state.lang === "uz" ? "🌐 RU" : "🌐 UZ";
  document.getElementById("onbLangBtn").textContent = state.lang === "uz" ? "🌐 RU" : "🌐 UZ";
  document.getElementById("homeSearchPlaceholder").textContent = tr.searchHint;
  document.getElementById("builderHeading").textContent = tr.builderTitle;
  document.getElementById("builderHint").textContent = tr.builderHint;
  document.getElementById("resetBuildBtn").textContent = tr.clear;
  document.getElementById("coreSlotsTitle").textContent = tr.coreSlots;
  document.getElementById("periphSlotsTitle").textContent = tr.periphSlots;
  document.getElementById("fpsHeading").textContent = tr.fpsTitle;
  document.getElementById("buildTotalLabel").textContent = tr.buildTotal;
  document.getElementById("installmentLabel").textContent = tr.installment(state.settings.installment_months || 12);
  document.getElementById("addBuildToCartBtn").textContent = tr.addBuildToCart;
  document.getElementById("popularHeading").textContent = tr.popular;
  document.getElementById("popularAllBtn").textContent = tr.allLink;
  document.getElementById("navHome").textContent = tr.navHome;
  document.getElementById("navCatalog").textContent = tr.navCatalog;
  document.getElementById("navCart").textContent = tr.navCart;
  document.getElementById("navProfile").textContent = tr.navProfile;
  document.getElementById("catalogSearch").placeholder = tr.searchHint + "...";
  document.getElementById("inStockLabel").textContent = tr.inStockOnly;
  document.getElementById("sortRec").textContent = tr.sortRec;
  document.getElementById("sortAsc").textContent = tr.sortAsc;
  document.getElementById("sortDesc").textContent = tr.sortDesc;
  document.getElementById("catalogLoadMore").textContent = tr.loadMore;
  document.getElementById("slotCompatLabel").textContent = tr.compatOnly;
  document.getElementById("cartHeading").textContent = tr.cartTitle;
  document.getElementById("cartEmptyTitle").textContent = tr.cartEmptyTitle;
  document.getElementById("cartEmptyDesc").textContent = tr.cartEmptyDesc;
  document.getElementById("goBuilderBtn").textContent = tr.goBuilder;
  document.getElementById("goCatalogBtn").textContent = tr.goCatalog;
  document.getElementById("assemblyTitle").textContent = tr.assemblyTitle;
  document.getElementById("assemblySub").textContent = tr.assemblySub;
  document.getElementById("checkoutTitle").textContent = tr.checkoutTitle;
  document.getElementById("phoneLabel").textContent = tr.phoneLabel;
  document.getElementById("addressLabel").textContent = tr.addressLabel;
  document.getElementById("orderAddress").placeholder = tr.addressPh;
  document.getElementById("shareLocationBtn").textContent = tr.shareLoc;
  document.getElementById("noteLabel").textContent = tr.noteLabel;
  document.getElementById("orderNote").placeholder = tr.notePh;
  document.getElementById("cartTotalLabel").textContent = tr.cartTotal;
  document.getElementById("submitOrderBtn").textContent = tr.submitOrder;
  document.getElementById("myOrdersTitle").textContent = tr.myOrders;
  document.getElementById("refreshOrdersBtn").textContent = tr.refresh;
  renderServicePills();
  renderProfileHeader();
  renderOnboardingStep();
}

/* ---------------- Onboarding ---------------- */
function maybeShowOnboarding() {
  if (localStorage.getItem("ad_onb_done") === "1") return;
  document.getElementById("onboarding").classList.remove("hidden");
  renderOnboardingStep();
}
function renderOnboardingStep() {
  const slides = t().onb;
  const s = slides[state.onbStep] || slides[0];
  document.getElementById("onbVisual").textContent = s.icon;
  document.getElementById("onbTitle").textContent = s.title;
  document.getElementById("onbDesc").textContent = s.desc;
  document.getElementById("onbSkipBtn").textContent = t().skip;
  document.getElementById("onbNextBtn").textContent = state.onbStep === slides.length - 1 ? t().start : t().next;
  document.querySelectorAll(".onb-bar").forEach((b, i) => b.classList.toggle("active", i <= state.onbStep));
}
function closeOnboarding() {
  localStorage.setItem("ad_onb_done", "1");
  document.getElementById("onboarding").classList.add("hidden");
}

/* ---------------- Tabs ---------------- */
function switchTab(tab) {
  state.tab = tab;
  document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tab}`));
  document.querySelectorAll(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
  haptic("light");
  if (tab === "catalog" && state.catalog.items.length === 0) loadCatalog(true);
  if (tab === "cart") renderCart();
  if (tab === "profile") loadMyOrders();
  window.scrollTo({ top: 0, behavior: "instant" });
}
window.switchTab = switchTab;

/* ---------------- Bootstrap ---------------- */
async function bootstrap() {
  const res = await fetch("/api/miniapp/bootstrap");
  const data = await res.json();
  if (!data.ok) return;
  state.settings = data.settings || {};
  state.categories = data.categories || [];
  state.presets = data.presets || [];
  state.builderPool = data.builder_pool || {};
  state.popular = data.popular || [];

  // Index all received products
  Object.values(state.builderPool).flat().forEach((p) => { state.byId[p.id] = p; });
  state.popular.forEach((p) => { state.byId[p.id] = p; });

  applyStaticTexts();
  renderPresetPills();
  renderPopularCarousel();
  renderCatalogChips();
  renderCartBadge();

  // Select Gaming Start by default (or first preset)
  const defPreset = state.presets.find((p) => p.id === "gaming_start") || state.presets[0];
  if (defPreset) applyPreset(defPreset.id, false);
  else renderBuilder();
}

/* ---------------- PC Builder ---------------- */
function renderPresetPills() {
  const el = document.getElementById("presetPills");
  el.innerHTML = state.presets.map((pr) => {
    const label = state.lang === "ru" ? pr.ru : pr.uz;
    const active = state.activePreset === pr.id ? "active" : "";
    return `<button class="preset-pill ${active}" data-preset="${pr.id}" type="button">
      <span>${esc(label)}</span>
      <span class="price">${fmtUzs(pr.total_uzs)}</span>
    </button>`;
  }).join("");
  el.querySelectorAll(".preset-pill").forEach((btn) => {
    btn.addEventListener("click", () => applyPreset(btn.dataset.preset, true));
  });
}

function applyPreset(presetId, vibrate = true) {
  const pr = state.presets.find((p) => p.id === presetId);
  if (!pr) return;
  state.activePreset = presetId;
  CORE_SLOTS.forEach((s) => { state.build[s] = pr.parts?.[s] || null; });
  if (pr.compatibility) state.compat = pr.compatibility;
  if (vibrate) haptic("medium");
  renderPresetPills();
  renderBuilder();
}

function resetBuild() {
  state.activePreset = null;
  Object.keys(state.build).forEach((k) => { state.build[k] = null; });
  renderPresetPills();
  recomputeCompatibility();
  renderBuilder();
}

function computeLocalCompatibility() {
  const issues = [];
  const cpu = state.build.cpu, mb = state.build.mb, ram = state.build.ram, gpu = state.build.gpu, psu = state.build.psu;
  const cs = cpu?.specs || {}, ms = mb?.specs || {}, rs = ram?.specs || {}, gs = gpu?.specs || {}, ps = psu?.specs || {};
  if (cpu && mb && cs.socket && ms.socket && cs.socket !== ms.socket) {
    issues.push({
      severity: "error",
      uz: `Protsessor ${cs.socket}, ona plata ${ms.socket} — soket mos emas`,
      ru: `Процессор ${cs.socket}, материнская плата ${ms.socket} — сокет не совпадает`,
    });
  }
  if (ram && mb && rs.ram_type && ms.ram_type && rs.ram_type !== ms.ram_type) {
    issues.push({
      severity: "error",
      uz: `Operativ xotira ${rs.ram_type}, ona plata ${ms.ram_type} — xotira turi mos emas`,
      ru: `Оперативная память ${rs.ram_type}, материнская плата ${ms.ram_type} — тип памяти не совпадает`,
    });
  }
  const estPower = (cs.tdp_w || (cpu ? 65 : 0)) + (gs.tdp_w || (gpu ? 150 : 0)) + 90;
  const recPsu = Math.ceil((estPower * 1.35) / 50) * 50;
  if (psu && ps.wattage) {
    if (ps.wattage < estPower + 50) {
      issues.push({
        severity: "error",
        uz: `Blok pitaniya quvvati (${ps.wattage}W) kam — kamida ${recPsu}W tavsiya etiladi`,
        ru: `Мощность блока питания (${ps.wattage}W) мала — рекомендуется от ${recPsu}W`,
      });
    } else if (ps.wattage < recPsu) {
      issues.push({
        severity: "warning",
        uz: `Blok pitaniya (${ps.wattage}W) chegara holatida — zaxira uchun ${recPsu}W ma'qul`,
        ru: `Блок питания (${ps.wattage}W) впритык — для запаса лучше ${recPsu}W`,
      });
    }
  }
  if (cpu && !gpu && cs.has_igpu === false) {
    issues.push({
      severity: "warning",
      uz: "Bu protsessorda ichki grafika yo'q — videokarta tanlash tavsiya etiladi",
      ru: "У этого процессора нет встроенной графики — нужно добавить видеокарту",
    });
  }
  const cpuSc = cs.cpu_score || 55;
  const gpuSc = gpu ? (gs.gpu_score || 55) : 0;
  const cs2 = gpu ? Math.round(75 + cpuSc * 1.65 + gpuSc * 1.95) : Math.round(45 + cpuSc * 0.65);
  const dota = gpu ? Math.round(65 + cpuSc * 1.15 + gpuSc * 1.35) : Math.round(40 + cpuSc * 0.55);
  const cp = gpu ? Math.round(Math.max(22, (gpuSc * 0.72 + cpuSc * 0.28 - 18) * 1.65)) : Math.round(14 + cpuSc * 0.18);
  const hasErr = issues.some((x) => x.severity === "error");
  const hasWarn = issues.some((x) => x.severity === "warning");
  return {
    status: hasErr ? "error" : (hasWarn ? "warning" : "ok"),
    compatible: !hasErr,
    issues,
    estimated_power_w: estPower,
    recommended_psu_w: recPsu,
    fps: [
      { game: "CS2", fps: Math.min(420, cs2), pct: Math.min(100, Math.round(cs2 / 3.6)) },
      { game: "Dota 2", fps: Math.min(280, dota), pct: Math.min(100, Math.round(dota / 2.4)) },
      { game: "Cyberpunk 2077", fps: Math.min(180, cp), pct: Math.min(100, Math.round(cp / 1.45)) },
    ],
  };
}

async function recomputeCompatibility() {
  state.compat = computeLocalCompatibility();
  renderCompatAndFps();
  const slots = {};
  CORE_SLOTS.forEach((s) => { if (state.build[s]) slots[s] = state.build[s].id; });
  try {
    const res = await fetch("/api/miniapp/compatibility", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ slots }),
    });
    if (res.ok) {
      const data = await res.json();
      if (data.ok) {
        state.compat = data;
        renderCompatAndFps();
      }
    }
  } catch (_) {}
}

function renderBuilder() {
  // Update hotspot visual states
  document.querySelectorAll(".hotspot").forEach((btn) => {
    const s = btn.dataset.slot;
    btn.classList.toggle("active", s === state.activeHotspot);
    btn.classList.toggle("empty", !state.build[s]);
  });

  // Selected hotspot quick bar
  const s = state.activeHotspot;
  const prod = state.build[s];
  const bar = document.getElementById("selectedHotspotBar");
  const idx = CORE_SLOTS.indexOf(s) + 1;
  bar.innerHTML = `
    <div class="hb-left">
      <div class="hb-slot">#${idx} · ${esc(catLabel(s))}</div>
      <div class="hb-name">${prod ? esc(prod.name) : esc(t().notSelected)}</div>
      <div class="hb-price">${prod ? `${fmtUzs(prod.price_uzs)} · ${fmtUsd(prod.price_usd)}` : "—"}</div>
    </div>
    <div class="hb-actions">
      <button class="hb-btn primary" type="button" onclick="openSlotModal('${s}')">${prod ? t().change : t().choose}</button>
      ${prod ? `<button class="hb-btn" type="button" onclick="openProductModal('${prod.id}')">${t().details}</button>` : ""}
    </div>
  `;

  // Core 8 slot rows
  document.getElementById("coreSlotsList").innerHTML = CORE_SLOTS.map((slot, i) => renderSlotRow(slot, i + 1)).join("");
  // Optional 5 peripheral rows
  document.getElementById("periphSlotsList").innerHTML = PERIPH_SLOTS.map((slot) => renderSlotRow(slot, null)).join("");

  // Totals & installment
  const chosen = Object.values(state.build).filter(Boolean);
  const totalUzs = chosen.reduce((a, p) => a + (p.price_uzs || 0), 0);
  const totalUsd = chosen.reduce((a, p) => a + (p.price_usd || 0), 0);
  const months = Number(state.settings.installment_months || 12);
  const instMarkup = 1 + Number(state.settings.installment_markup_pct || 24) / 100;
  const perMonth = Math.round((totalUzs * instMarkup) / months / 1000) * 1000;

  document.getElementById("buildTotalUzs").textContent = fmtUzs(totalUzs);
  document.getElementById("buildTotalSub").textContent = `${fmtUsd(totalUsd)} · ${chosen.length} ${state.lang === "ru" ? "компл." : "ta qism"}`;
  document.getElementById("installmentVal").textContent = `${fmtNum(perMonth)} ${t().perMonth}`;

  renderCompatAndFps();
}

function renderSlotRow(slot, num) {
  const prod = state.build[slot];
  const isSel = slot === state.activeHotspot;
  const miniSpecs = prod ? formatMiniSpecs(prod.specs) : "";
  return `
    <div class="slot-row ${isSel ? "selected" : ""}" onclick="selectSlot('${slot}')">
      <div class="slot-num">${num ?? "+"}</div>
      <div class="slot-info">
        <div class="slot-cat">${esc(catLabel(slot))}</div>
        <div class="slot-prod ${prod ? "" : "muted"}">${prod ? esc(prod.name) : esc(t().notSelected)}</div>
        ${miniSpecs ? `<div class="slot-specs-mini">${miniSpecs}</div>` : ""}
      </div>
      <div class="slot-right">
        ${prod ? `<div class="slot-price">${fmtUzs(prod.price_uzs)}</div>` : ""}
        ${prod ? `<button class="slot-clear" type="button" onclick="event.stopPropagation(); clearSlot('${slot}')" title="Clear">×</button>` : `<span class="slot-chevron">›</span>`}
      </div>
    </div>`;
}

function formatMiniSpecs(specs) {
  if (!specs) return "";
  const tags = [];
  if (specs.socket) tags.push(specs.socket);
  if (specs.ram_type) tags.push(specs.ram_type);
  if (specs.capacity_gb) tags.push(specs.capacity_gb >= 1000 ? `${specs.capacity_gb / 1000}TB` : `${specs.capacity_gb}GB`);
  if (specs.vram_gb) tags.push(`${specs.vram_gb}GB VRAM`);
  if (specs.wattage) tags.push(`${specs.wattage}W`);
  if (specs.efficiency) tags.push(specs.efficiency);
  if (specs.refresh_hz) tags.push(specs.refresh_hz);
  return tags.slice(0, 3).map((x) => `<span class="spec-tag">${esc(x)}</span>`).join("");
}

function renderCompatAndFps() {
  const c = state.compat || { status: "ok", issues: [], estimated_power_w: 200, fps: [] };
  const banner = document.getElementById("compatBanner");
  banner.className = `compat-banner ${c.status || "ok"}`;
  if (!c.issues || c.issues.length === 0) {
    banner.innerHTML = `<div>${t().compatOk}</div>`;
  } else {
    banner.innerHTML = c.issues.map((iss) => {
      const icon = iss.severity === "error" ? "⛔" : "⚠️";
      return `<div>${icon} ${esc(state.lang === "ru" ? iss.ru : iss.uz)}</div>`;
    }).join("");
  }

  document.getElementById("powerBadge").textContent = `~${c.estimated_power_w || 220}W`;
  const fpsEl = document.getElementById("fpsBars");
  const fpsList = c.fps && c.fps.length ? c.fps : [
    { game: "CS2", fps: 120, pct: 35 },
    { game: "Dota 2", fps: 95, pct: 40 },
    { game: "Cyberpunk 2077", fps: 45, pct: 30 },
  ];
  fpsEl.innerHTML = fpsList.map((f) => `
    <div>
      <div class="fps-item-top"><span>${esc(f.game)}</span><span class="fps-num">${f.fps} FPS</span></div>
      <div class="fps-track"><div class="fps-fill" style="width:${Math.max(8, Math.min(100, f.pct))}%"></div></div>
    </div>
  `).join("");
}

window.selectSlot = function (slot) {
  if (CORE_SLOTS.includes(slot)) state.activeHotspot = slot;
  openSlotModal(slot);
};

window.clearSlot = function (slot) {
  state.build[slot] = null;
  state.activePreset = null;
  renderPresetPills();
  recomputeCompatibility();
  renderBuilder();
};

/* ---------------- Slot Picker Modal ---------------- */
window.openSlotModal = function (slot) {
  state.slotModalSlot = slot;
  const pool = state.builderPool[slot] || [];
  document.getElementById("slotModalTitle").textContent = catLabel(slot);
  document.getElementById("slotModalSub").textContent = `${pool.length} ${state.lang === "ru" ? "вариантов" : "ta variant"}`;
  document.getElementById("slotSearch").value = "";
  const compatSupported = ["cpu", "mb", "ram", "psu"].includes(slot);
  document.getElementById("slotCompatWrap").classList.toggle("hidden", !compatSupported);
  document.getElementById("slotCompatOnly").checked = compatSupported;
  renderSlotOptions();
  document.getElementById("slotModal").classList.remove("hidden");
};

function isOptionCompatible(slot, item) {
  const sp = item.specs || {};
  if (slot === "mb" && state.build.cpu?.specs?.socket && sp.socket) {
    return sp.socket === state.build.cpu.specs.socket;
  }
  if (slot === "cpu" && state.build.mb?.specs?.socket && sp.socket) {
    return sp.socket === state.build.mb.specs.socket;
  }
  if (slot === "ram" && state.build.mb?.specs?.ram_type && sp.ram_type) {
    return sp.ram_type === state.build.mb.specs.ram_type;
  }
  if (slot === "psu" && sp.wattage && state.compat?.estimated_power_w) {
    return sp.wattage >= state.compat.estimated_power_w + 50;
  }
  return true;
}

function renderSlotOptions() {
  const slot = state.slotModalSlot;
  if (!slot) return;
  const q = document.getElementById("slotSearch").value.trim().toLowerCase();
  const compatOnly = !document.getElementById("slotCompatWrap").classList.contains("hidden") &&
    document.getElementById("slotCompatOnly").checked;
  let list = state.builderPool[slot] || [];
  if (compatOnly) list = list.filter((x) => isOptionCompatible(slot, x));
  if (q) {
    const toks = q.split(/\s+/).filter(Boolean);
    list = list.filter((x) => toks.every((tk) => `${x.name} ${x.brand}`.toLowerCase().includes(tk)));
  }

  const currentId = state.build[slot]?.id;
  const el = document.getElementById("slotOptionsList");
  if (!list.length) {
    el.innerHTML = `<div class="empty-state"><div class="empty-desc">${state.lang === "ru" ? "Ничего не найдено" : "Mos variant topilmadi"}</div></div>`;
    return;
  }
  el.innerHTML = list.slice(0, 80).map((it) => {
    const active = it.id === currentId ? "active" : "";
    const disabled = !it.in_stock ? "disabled" : "";
    const tags = formatMiniSpecs(it.specs);
    return `
      <div class="slot-opt ${active} ${disabled}" onclick="${it.in_stock ? `chooseSlotItem('${slot}','${it.id}')` : ""}">
        <div style="min-width:0; flex:1">
          <div class="slot-opt-name">${esc(it.name)}</div>
          <div class="slot-specs-mini">${tags}${!it.in_stock ? `<span class="spec-tag">${t().outStockBadge}</span>` : ""}</div>
        </div>
        <div>
          <div class="slot-opt-price" style="${!it.in_stock ? "text-decoration:line-through;color:#9CA3AF" : ""}">${fmtUzs(it.price_uzs)}</div>
          <div class="slot-opt-sub">${fmtUsd(it.price_usd)}</div>
        </div>
      </div>`;
  }).join("");
}

window.chooseSlotItem = function (slot, id) {
  const prod = state.byId[id];
  if (!prod) return;
  state.build[slot] = prod;
  state.activePreset = null;
  if (CORE_SLOTS.includes(slot)) state.activeHotspot = slot;
  haptic("light");
  closeModal("slotModal");
  renderPresetPills();
  renderBuilder();
  recomputeCompatibility();
};

/* ---------------- Service Pills & Popular ---------------- */
function renderServicePills() {
  const el = document.getElementById("servicePills");
  el.innerHTML = t().services.map((s) => `
    <button class="service-pill" type="button" onclick="openServiceInfo('${s.id}')">
      <span>${s.icon}</span>
      <span>${esc(s.label)}</span>
    </button>
  `).join("");
}

window.openServiceInfo = function (id) {
  const svc = t().services.find((x) => x.id === id);
  if (!svc) return;
  document.getElementById("infoModalTitle").textContent = `${svc.icon} ${svc.title}`;
  const st = state.settings;
  const addr = state.lang === "ru" ? (st.store_address_ru || st.store_address_uz) : st.store_address_uz;
  const hrs = state.lang === "ru" ? (st.work_hours_ru || st.work_hours) : st.work_hours;
  const contactHtml = `
    <div style="margin-top:12px; padding-top:10px; border-top:1px solid #E5E7EB;">
      ${addr ? `<div>📍 <b>${esc(addr)}</b></div>` : ""}
      ${st.phone_1 ? `<div>📞 <a href="tel:${esc(st.phone_1)}" style="color:var(--accent);font-weight:700;text-decoration:none">${esc(st.phone_1)}</a></div>` : ""}
      ${st.phone_2 ? `<div>📞 <a href="tel:${esc(st.phone_2)}" style="color:var(--accent);font-weight:700;text-decoration:none">${esc(st.phone_2)}</a></div>` : ""}
      ${hrs ? `<div>🕒 ${esc(hrs)}</div>` : ""}
      ${st.telegram_handle ? `<div>✈️ <a href="https://t.me/${esc(st.telegram_handle.replace(/^@/, ""))}" target="_blank" style="color:var(--accent);font-weight:700;text-decoration:none">${esc(st.telegram_handle)}</a></div>` : ""}
    </div>`;
  document.getElementById("infoModalBody").innerHTML = `${svc.text ? `<p style="margin:0">${esc(svc.text)}</p>` : ""}${contactHtml}`;
  document.getElementById("infoModal").classList.remove("hidden");
};

function renderPopularCarousel() {
  const el = document.getElementById("popularCarousel");
  el.innerHTML = state.popular.map((p) => renderProductCard(p)).join("");
}

function renderProductCard(p) {
  state.byId[p.id] = p;
  const inCart = state.cart.some((c) => c.id === p.id);
  const badgeHtml = !p.in_stock
    ? `<span class="prod-badge out">${state.lang === "ru" ? "Нет" : "Yo‘q"}</span>`
    : (p.badge ? `<span class="prod-badge">${esc(p.badge === "new" ? (state.lang === "ru" ? "Новинка" : "Yangi") : p.badge)}</span>` : "");
  return `
    <article class="prod-card" onclick="openProductModal('${p.id}')">
      <div class="prod-art">
        ${badgeHtml}
        ${catSvg(p.category)}
      </div>
      <div class="prod-cat">${esc(catLabel(p.category))}</div>
      <div class="prod-name">${esc(p.name)}</div>
      <div class="prod-footer">
        <div>
          ${p.old_price_uzs ? `<div class="prod-old">${fmtUzs(p.old_price_uzs)}</div>` : ""}
          <div class="prod-price">${fmtUzs(p.price_uzs)}</div>
          <div class="prod-usd">${fmtUsd(p.price_usd)}</div>
        </div>
        <button class="add-mini-btn ${inCart ? "in-cart" : ""}" type="button" ${!p.in_stock ? "disabled" : ""}
          onclick="event.stopPropagation(); quickAddCart('${p.id}')" aria-label="Add to cart">
          ${inCart ? "✓" : "+"}
        </button>
      </div>
    </article>`;
}

/* ---------------- Catalog ---------------- */
function renderCatalogChips() {
  const el = document.getElementById("catalogCatChips");
  const allChip = `<button class="chip ${state.catalog.category === "all" ? "active" : ""}" data-cat="all" type="button">${esc(t().allCat)}</button>`;
  const catChips = state.categories.map((c) => {
    const lbl = state.lang === "ru" ? c.ru : c.uz;
    return `<button class="chip ${state.catalog.category === c.id ? "active" : ""}" data-cat="${c.id}" type="button">${esc(lbl)} (${c.count})</button>`;
  }).join("");
  el.innerHTML = allChip + catChips;
  el.querySelectorAll(".chip").forEach((b) => {
    b.addEventListener("click", () => {
      state.catalog.category = b.dataset.cat;
      renderCatalogChips();
      loadCatalog(true);
    });
  });
}

async function loadCatalog(reset = true) {
  if (reset) state.catalog.page = 1;
  const params = new URLSearchParams({
    category: state.catalog.category,
    q: state.catalog.q,
    in_stock: state.catalog.in_stock ? "1" : "0",
    sort: state.catalog.sort,
    page: String(state.catalog.page),
    limit: "24",
  });
  const res = await fetch(`/api/miniapp/products?${params}`);
  const data = await res.json();
  if (!data.ok) return;
  state.catalog.total = data.total;
  state.catalog.pages = data.pages;
  if (reset) state.catalog.items = data.items;
  else state.catalog.items = state.catalog.items.concat(data.items);

  document.getElementById("catalogCountLine").textContent = t().foundCount(data.total);
  const grid = document.getElementById("catalogGrid");
  if (!state.catalog.items.length) {
    grid.innerHTML = `<div style="grid-column:1/-1" class="empty-state"><div class="empty-desc">${state.lang === "ru" ? "Товары не найдены" : "Mahsulot topilmadi"}</div></div>`;
  } else {
    grid.innerHTML = state.catalog.items.map((p) => renderProductCard(p)).join("");
  }
  document.getElementById("catalogLoadMore").classList.toggle("hidden", state.catalog.page >= state.catalog.pages);
}

/* ---------------- Product Detail Modal ---------------- */
window.openProductModal = async function (id) {
  let prod = state.byId[id];
  if (!prod) {
    const res = await fetch(`/api/miniapp/products/${id}`);
    const data = await res.json();
    if (!data.ok) return;
    prod = data.product;
    state.byId[prod.id] = prod;
  }
  document.getElementById("prodModalCat").textContent = catLabel(prod.category);
  const sp = prod.specs || {};
  const specRows = Object.entries(sp)
    .filter(([k, v]) => t().specKeys[k] && v !== "" && v !== null && v !== undefined)
    .map(([k, v]) => {
      let val = v;
      if (k === "capacity_gb") val = v >= 1000 ? `${v / 1000} TB` : `${v} GB`;
      if (k === "speed_mhz") val = `${v} MHz`;
      if (k === "vram_gb") val = `${v} GB`;
      if (k === "wattage") val = `${v} W`;
      return `<tr><td>${esc(t().specKeys[k])}</td><td>${esc(val)}</td></tr>`;
    }).join("");

  const inCart = state.cart.some((c) => c.id === prod.id);
  document.getElementById("prodModalBody").innerHTML = `
    <div class="prod-detail-art">${catSvg(prod.category)}</div>
    <h2 class="prod-detail-name">${esc(prod.name)}</h2>
    <span class="stock-pill ${prod.in_stock ? "in" : "out"}">${prod.in_stock ? t().inStockBadge : t().outStockBadge}</span>
    <div style="margin-bottom:14px">
      ${prod.old_price_uzs ? `<div class="prod-old">${fmtUzs(prod.old_price_uzs)}</div>` : ""}
      <div class="summary-price">${fmtUzs(prod.price_uzs)}</div>
      <div class="summary-sub">${fmtUsd(prod.price_usd)}</div>
    </div>
    ${specRows ? `<div class="card-subhead">${t().specsTitle}</div><table class="spec-table">${specRows}</table>` : ""}
    ${prod.description ? `<div class="card-subhead">${t().descTitle}</div><p style="margin:0 0 16px;color:var(--text-muted)">${esc(prod.description)}</p>` : ""}
    <button class="btn-primary full lg" type="button" ${!prod.in_stock ? "disabled" : ""}
      onclick="quickAddCart('${prod.id}'); closeModal('productModal');">
      ${inCart ? t().inCart : t().addToCart}
    </button>
  `;
  document.getElementById("productModal").classList.remove("hidden");
};

window.closeModal = function (id) {
  document.getElementById(id).classList.add("hidden");
};

/* ---------------- Cart & Checkout ---------------- */
function saveCart() {
  localStorage.setItem("ad_cart", JSON.stringify(state.cart));
  renderCartBadge();
}

function renderCartBadge() {
  const count = state.cart.reduce((a, c) => a + c.qty, 0);
  const badge = document.getElementById("cartBadge");
  badge.textContent = String(count);
  badge.classList.toggle("hidden", count === 0);
}

window.quickAddCart = function (id) {
  const prod = state.byId[id];
  if (!prod || !prod.in_stock) return;
  const ex = state.cart.find((c) => c.id === id);
  if (ex) ex.qty += 1;
  else state.cart.push({ id: prod.id, name: prod.name, price_uzs: prod.price_uzs, price_usd: prod.price_usd, qty: 1 });
  saveCart();
  haptic("light");
  showToast(t().addedItemToast);
  renderPopularCarousel();
  if (state.catalog.items.length) document.getElementById("catalogGrid").innerHTML = state.catalog.items.map((p) => renderProductCard(p)).join("");
};

function addBuildToCart() {
  const chosen = Object.values(state.build).filter(Boolean);
  if (!chosen.length) return;
  chosen.forEach((prod) => {
    const ex = state.cart.find((c) => c.id === prod.id);
    if (ex) ex.qty += 1;
    else state.cart.push({ id: prod.id, name: prod.name, price_uzs: prod.price_uzs, price_usd: prod.price_usd, qty: 1 });
  });
  saveCart();
  haptic("medium");
  showToast(t().addedBuildToast(chosen.length));
  renderPopularCarousel();
  switchTab("cart");
}

function renderCart() {
  const empty = state.cart.length === 0;
  document.getElementById("cartEmpty").classList.toggle("hidden", !empty);
  document.getElementById("cartContent").classList.toggle("hidden", empty);
  if (empty) return;

  document.getElementById("cartItemsList").innerHTML = state.cart.map((c, idx) => `
    <div class="cart-item">
      <div class="cart-item-info">
        <div class="cart-item-name">${esc(c.name)}</div>
        <div class="cart-item-price">${fmtUzs(c.price_uzs * c.qty)}</div>
      </div>
      <div class="qty-ctrl">
        <button class="qty-btn" type="button" onclick="changeQty(${idx}, -1)">−</button>
        <span class="qty-val">${c.qty}</span>
        <button class="qty-btn" type="button" onclick="changeQty(${idx}, 1)">+</button>
      </div>
    </div>
  `).join("");

  const totalUzs = state.cart.reduce((a, c) => a + c.price_uzs * c.qty, 0);
  const totalUsd = state.cart.reduce((a, c) => a + c.price_usd * c.qty, 0);
  document.getElementById("cartTotalUzs").textContent = fmtUzs(totalUzs);
  document.getElementById("cartTotalUsd").textContent = fmtUsd(totalUsd);
}

window.changeQty = function (idx, delta) {
  const item = state.cart[idx];
  if (!item) return;
  item.qty += delta;
  if (item.qty <= 0) state.cart.splice(idx, 1);
  saveCart();
  renderCart();
};

function shareLocation() {
  const statusEl = document.getElementById("locationStatus");
  if (!navigator.geolocation) {
    statusEl.textContent = t().locFail;
    statusEl.classList.remove("hidden");
    return;
  }
  navigator.geolocation.getCurrentPosition(
    (pos) => {
      state.location = { lat: Number(pos.coords.latitude.toFixed(6)), lng: Number(pos.coords.longitude.toFixed(6)) };
      statusEl.textContent = `${t().locShared} (${state.location.lat}, ${state.location.lng})`;
      statusEl.classList.remove("hidden");
    },
    () => {
      statusEl.textContent = t().locFail;
      statusEl.classList.remove("hidden");
    },
    { enableHighAccuracy: true, timeout: 8000 }
  );
}

async function submitOrder(e) {
  e.preventDefault();
  const phoneInput = document.getElementById("orderPhone");
  const errEl = document.getElementById("phoneError");
  const phone = phoneInput.value.trim();
  const digits = phone.replace(/\D/g, "");
  if (digits.length < 9) {
    errEl.textContent = t().phoneErr;
    errEl.classList.remove("hidden");
    phoneInput.focus();
    return;
  }
  errEl.classList.add("hidden");

  const btn = document.getElementById("submitOrderBtn");
  btn.disabled = true;
  btn.textContent = t().submitting;

  try {
    const res = await fetch("/api/miniapp/orders", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        phone,
        address: document.getElementById("orderAddress").value.trim(),
        location_lat: state.location.lat,
        location_lng: state.location.lng,
        note: document.getElementById("orderNote").value.trim(),
        include_assembly: document.getElementById("includeAssembly").checked,
        customer_name: state.tgUser.name || t().guest,
        tg_user_id: state.tgUser.id,
        tg_username: state.tgUser.username,
        client_token: state.clientToken,
        lang: state.lang,
        items: state.cart.map((c) => ({ id: c.id, qty: c.qty })),
      }),
    });
    const data = await res.json();
    if (!data.ok) {
      errEl.textContent = data.error || "Xatolik";
      errEl.classList.remove("hidden");
      return;
    }
    state.cart = [];
    saveCart();
    renderCart();
    document.getElementById("checkoutForm").reset();
    state.location = { lat: null, lng: null };
    document.getElementById("locationStatus").classList.add("hidden");

    document.getElementById("infoModalTitle").textContent = t().orderSuccessTitle;
    document.getElementById("infoModalBody").innerHTML = `
      <p style="margin:0 0 14px">${t().orderSuccessBody(esc(data.order.order_no))}</p>
      <button class="btn-primary full" type="button" onclick="closeModal('infoModal'); switchTab('profile');">
        ${t().myOrders}
      </button>`;
    document.getElementById("infoModal").classList.remove("hidden");
    haptic("heavy");
  } finally {
    btn.disabled = false;
    btn.textContent = t().submitOrder;
  }
}

/* ---------------- Profile & Order History ---------------- */
function renderProfileHeader() {
  const name = state.tgUser.name || t().guest;
  document.getElementById("profileAvatar").textContent = name.charAt(0).toUpperCase();
  document.getElementById("profileName").textContent = name;
  document.getElementById("profileSub").textContent = state.tgUser.username ? `@${state.tgUser.username}` : "Aidelcom Mini App";

  const st = state.settings;
  const addr = state.lang === "ru" ? (st.store_address_ru || st.store_address_uz) : st.store_address_uz;
  const hrs = state.lang === "ru" ? (st.work_hours_ru || st.work_hours) : st.work_hours;
  document.getElementById("storeInfoCard").innerHTML = `
    <div style="font-weight:800;font-size:15px;margin-bottom:6px">${esc(st.store_name || "Aidelcom")}</div>
    ${st.phone_1 ? `<div class="store-info-row"><span>${t().storePhone}</span><a href="tel:${esc(st.phone_1)}">${esc(st.phone_1)}</a></div>` : ""}
    ${st.phone_2 ? `<div class="store-info-row"><span>${t().storePhone} 2</span><a href="tel:${esc(st.phone_2)}">${esc(st.phone_2)}</a></div>` : ""}
    ${hrs ? `<div class="store-info-row"><span>${t().storeHours}</span><span>${esc(hrs)}</span></div>` : ""}
    ${addr ? `<div class="store-info-row"><span>${t().storeAddress}</span><span>${esc(addr)}</span></div>` : ""}
    ${st.telegram_handle ? `<div class="store-info-row"><span>${t().storeTg}</span><a href="https://t.me/${esc(st.telegram_handle.replace(/^@/, ""))}" target="_blank">${esc(st.telegram_handle)}</a></div>` : ""}
  `;
}

async function loadMyOrders() {
  const qs = new URLSearchParams({ tg_user_id: state.tgUser.id, client_token: state.clientToken });
  const res = await fetch(`/api/miniapp/orders?${qs}`);
  const data = await res.json();
  const el = document.getElementById("myOrdersList");
  if (!data.ok || !data.orders.length) {
    el.innerHTML = `<div class="empty-desc" style="padding:12px 0">${t().noOrders}</div>`;
    return;
  }
  el.innerHTML = data.orders.map((o) => `
    <div class="order-card">
      <div class="order-top">
        <span class="order-no">#${esc(o.order_no)}</span>
        <span class="status-badge status-${esc(o.status)}">${esc(t().statuses[o.status] || o.status)}</span>
      </div>
      <div class="order-items-mini">${o.items.map((i) => `${i.qty}× ${esc(i.name)}`).join(", ")}</div>
      <div class="order-foot">
        <span style="color:var(--text-muted);font-weight:500">${esc(o.created_at)}</span>
        <span>${fmtUzs(o.total_uzs)}</span>
      </div>
    </div>
  `).join("");
}

/* ---------------- Event Listeners ---------------- */
function toggleLang() {
  state.lang = state.lang === "uz" ? "ru" : "uz";
  localStorage.setItem("ad_lang", state.lang);
  applyStaticTexts();
  renderPresetPills();
  renderBuilder();
  renderPopularCarousel();
  renderCatalogChips();
  if (state.catalog.items.length) {
    document.getElementById("catalogCountLine").textContent = t().foundCount(state.catalog.total);
    document.getElementById("catalogGrid").innerHTML = state.catalog.items.map((p) => renderProductCard(p)).join("");
  }
  renderCart();
  if (state.tab === "profile") loadMyOrders();
}

document.addEventListener("DOMContentLoaded", () => {
  initTelegram();
  maybeShowOnboarding();

  document.getElementById("langToggle").addEventListener("click", toggleLang);
  document.getElementById("onbLangBtn").addEventListener("click", toggleLang);
  document.getElementById("onbSkipBtn").addEventListener("click", closeOnboarding);
  document.getElementById("onbNextBtn").addEventListener("click", () => {
    if (state.onbStep < 2) { state.onbStep += 1; renderOnboardingStep(); }
    else closeOnboarding();
  });

  document.querySelectorAll(".nav-item").forEach((b) => b.addEventListener("click", () => switchTab(b.dataset.tab)));
  document.querySelectorAll(".hotspot").forEach((b) => {
    b.addEventListener("click", () => {
      state.activeHotspot = b.dataset.slot;
      haptic("light");
      renderBuilder();
    });
  });

  document.getElementById("homeSearchTrigger").addEventListener("click", () => {
    switchTab("catalog");
    setTimeout(() => document.getElementById("catalogSearch").focus(), 60);
  });
  document.getElementById("popularAllBtn").addEventListener("click", () => switchTab("catalog"));
  document.getElementById("resetBuildBtn").addEventListener("click", resetBuild);
  document.getElementById("addBuildToCartBtn").addEventListener("click", addBuildToCart);

  // Catalog search & filters
  let searchTimer = null;
  const searchInput = document.getElementById("catalogSearch");
  const clearBtn = document.getElementById("catalogSearchClear");
  searchInput.addEventListener("input", () => {
    state.catalog.q = searchInput.value.trim();
    clearBtn.classList.toggle("hidden", !state.catalog.q);
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => loadCatalog(true), 240);
  });
  clearBtn.addEventListener("click", () => {
    searchInput.value = "";
    state.catalog.q = "";
    clearBtn.classList.add("hidden");
    loadCatalog(true);
  });
  document.getElementById("catalogInStock").addEventListener("change", (e) => {
    state.catalog.in_stock = e.target.checked;
    loadCatalog(true);
  });
  document.getElementById("catalogSort").addEventListener("change", (e) => {
    state.catalog.sort = e.target.value;
    loadCatalog(true);
  });
  document.getElementById("catalogLoadMore").addEventListener("click", () => {
    state.catalog.page += 1;
    loadCatalog(false);
  });

  // Slot modal search & compat toggle
  document.getElementById("slotSearch").addEventListener("input", renderSlotOptions);
  document.getElementById("slotCompatOnly").addEventListener("change", renderSlotOptions);

  // Cart & Profile
  document.getElementById("shareLocationBtn").addEventListener("click", shareLocation);
  document.getElementById("checkoutForm").addEventListener("submit", submitOrder);
  document.getElementById("refreshOrdersBtn").addEventListener("click", loadMyOrders);

  bootstrap();
});
