/* Aidelcom Admin Panel JS */

const I18N = {
  uz: {
    navOrders: "Buyurtmalar",
    navProducts: "Mahsulotlar",
    navSettings: "Sozlamalar",
    syncBtn: "Bazani yangilash",
    syncing: "Yangilanmoqda...",
    storeLink: "Mijoz ko‘rinishi (Mini App)",
    ordersHeading: "Buyurtmalar",
    productsHeading: "Mahsulotlar",
    settingsHeading: "Sozlamalar",
    addProduct: "+ Yangi mahsulot",
    allStatuses: "Barcha holatlar",
    statuses: { new: "Yangi", accepted: "Qabul qilindi", delivering: "Yetkazilmoqda", delivered: "Yetkazildi", cancelled: "Bekor qilindi" },
    kpiTotalOrders: "Jami buyurtma",
    kpiNewOrders: "Yangi",
    kpiDelivered: "Yetkazilgan",
    kpiRevenue: "Umumiy summa",
    kpiTotalProd: "Jami mahsulot",
    kpiVisibleProd: "Ko‘rinadiganlari",
    kpiOutStock: "Skladda qolmagan",
    kpiCats: "Kategoriyalar",
    kpiRate: "Kurs / Ustama",
    sum: "so‘m",
    noOrders: "Hozircha buyurtmalar yo‘q",
    inStock: "✅ Mavjud",
    outStock: "❌ Qolmagan",
    hide: "Yashirish",
    show: "Ko‘rsatish",
    edit: "Tahrirlash",
    del: "O‘chirish",
    saved: "Saqlandi ✅",
    synced: "Baza yangilandi ✅",
    confirmDelOrder: "Buyurtmani o‘chirishni tasdiqlaysizmi?",
    allCats: "Barcha kategoriyalar",
    pageInfo: (p, ps, tot) => `Sahifa ${p} / ${ps} (Jami: ${tot})`,
    prev: "← Oldingi",
    next: "Keyingi →",
    pinSet: "PIN o‘rnatilgan (o‘chirish uchun __CLEAR__ yozing)",
    pinNotSet: "PIN o‘rnatilmagan (ochiq kirish)",
    botSet: "Bot token saqlangan ✅",
    botNotSet: "Bot token kiritilmagan",
  },
  ru: {
    navOrders: "Заказы",
    navProducts: "Товары",
    navSettings: "Настройки",
    syncBtn: "Обновить базу",
    syncing: "Обновление...",
    storeLink: "Вид клиента (Mini App)",
    ordersHeading: "Заказы",
    productsHeading: "Товары",
    settingsHeading: "Настройки",
    addProduct: "+ Новый товар",
    allStatuses: "Все статусы",
    statuses: { new: "Новый", accepted: "Принят", delivering: "Доставляется", delivered: "Доставлен", cancelled: "Отменён" },
    kpiTotalOrders: "Всего заказов",
    kpiNewOrders: "Новые",
    kpiDelivered: "Доставлены",
    kpiRevenue: "Общая сумма",
    kpiTotalProd: "Всего товаров",
    kpiVisibleProd: "Видимых",
    kpiOutStock: "Нет в наличии",
    kpiCats: "Категорий",
    kpiRate: "Курс / Наценка",
    sum: "сум",
    noOrders: "Заказов пока нет",
    inStock: "✅ В наличии",
    outStock: "❌ Нет",
    hide: "Скрыть",
    show: "Показать",
    edit: "Изменить",
    del: "Удалить",
    saved: "Сохранено ✅",
    synced: "База обновлена ✅",
    confirmDelOrder: "Удалить этот заказ?",
    allCats: "Все категории",
    pageInfo: (p, ps, tot) => `Стр. ${p} / ${ps} (Всего: ${tot})`,
    prev: "← Назад",
    next: "Вперёд →",
    pinSet: "PIN установлен (для сброса введите __CLEAR__)",
    pinNotSet: "PIN не установлен (свободный вход)",
    botSet: "Токен бота сохранён ✅",
    botNotSet: "Токен бота не задан",
  },
};

const st = {
  lang: localStorage.getItem("ad_admin_lang") || "uz",
  pin: sessionStorage.getItem("ad_admin_pin") || "",
  tab: "orders",
  orderStatus: "",
  orders: [],
  overview: null,
  categories: [],
  prod: { q: "", category: "all", source: "all", stock: "all", page: 1, pages: 1, total: 0, items: [] },
  cards: { q: "", status: "all", page: 1, pages: 1, total: 0, items: [], stats: null, worker: null },
};

const t = () => I18N[st.lang] || I18N.uz;
const fmtNum = (n) => Math.round(Number(n) || 0).toString().replace(/\B(?=(\d{3})+(?!\d))/g, " ");
const esc = (s) => String(s || "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function toast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => el.classList.add("hidden"), 2500);
}

async function api(url, opts = {}) {
  const headers = { ...(opts.headers || {}) };
  if (st.pin) headers["X-Admin-Pin"] = st.pin;
  if (opts.body && !(opts.body instanceof FormData) && !headers["Content-Type"]) {
    headers["Content-Type"] = "application/json";
  }
  const res = await fetch(url, { ...opts, headers });
  if (res.status === 401) {
    document.getElementById("pinOverlay").classList.remove("hidden");
    throw new Error("Unauthorized");
  }
  return res.json();
}

function applyLang() {
  const tr = t();
  document.getElementById("navOrders").textContent = tr.navOrders;
  document.getElementById("navProducts").textContent = tr.navProducts;
  const navMon = document.getElementById("navMonitoring");
  if (navMon) navMon.textContent = st.lang === "ru" ? "AI и Токены (V5)" : "AI & Token Monitoring";
  document.getElementById("navSettings").textContent = tr.navSettings;
  document.getElementById("syncBtnTxt").textContent = tr.syncBtn;
  document.getElementById("storeLinkTxt").textContent = tr.storeLink;
  document.getElementById("ordersHeading").textContent = tr.ordersHeading;
  document.getElementById("productsHeading").textContent = tr.productsHeading;
  document.getElementById("settingsHeading").textContent = tr.settingsHeading;
  document.getElementById("addProductBtn").textContent = tr.addProduct;
  document.getElementById("langBtn").textContent = st.lang === "uz" ? "🌐 RU" : "🌐 UZ";
  renderOrderStatusFilters();
  if (st.overview) renderKpis();
  renderOrdersTable();
  renderProductsTable();
}

function switchTab(tab) {
  st.tab = tab;
  document.querySelectorAll(".panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tab}`));
  document.querySelectorAll(".sb-item").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
  if (tab === "orders") loadOrders();
  if (tab === "cards") loadCardsTab();
  if (tab === "products") loadProducts();
  if (tab === "monitoring") loadMonitoring();
  if (tab === "settings") loadSettings();
}

async function loadMonitoring() {
  const data = await api("/api/admin/monitoring");
  if (!data.ok || !data.monitoring) return;
  const m = data.monitoring;
  const g = data.api_guard || {};
  const ru = st.lang === "ru";

  document.getElementById("monitoringKpiTop").innerHTML = `
    <div class="kpi-card">
      <div class="kpi-lbl">${ru ? "Запросов за день" : "Kunlik so‘rovlar"}</div>
      <div class="kpi-val">${fmtNum(m.daily_requests)}</div>
      <div class="td-sub">${ru ? "За месяц" : "Oylik"}: ${fmtNum(m.monthly_requests)}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-lbl">${ru ? "Без AI (Level 0 + Cache)" : "AI’siz bajarilgan (L0 + Cache)"}</div>
      <div class="kpi-val green">${fmtNum(m.non_ai_requests)} (${m.non_ai_pct}%)</div>
      <div class="td-sub">${ru ? "AI вызовов" : "AI chaqiruvlar"}: ${fmtNum(m.ai_calls)} (L1: ${m.level1_calls} | L2: ${m.level2_calls})</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-lbl">${ru ? "Сэкономлено токенов" : "Tejalgan tokenlar"}</div>
      <div class="kpi-val green">${fmtNum(m.saved_tokens)} (${m.token_savings_pct}%)</div>
      <div class="td-sub">${ru ? "Базовый расход" : "Optimizatsiyasiz"}: ${fmtNum(m.baseline_tokens)} tok</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-lbl">${ru ? "Среднее время ответа" : "O‘rtacha javob tezligi"}</div>
      <div class="kpi-val accent">${m.avg_latency_ms} ms</div>
      <div class="td-sub">L0: ${m.level0_avg_latency_ms} ms | AI: ${m.ai_avg_latency_ms} ms</div>
    </div>
  `;

  document.getElementById("monitoringKpiBottom").innerHTML = `
    <div class="kpi-card">
      <div class="kpi-lbl">${ru ? "Input токены" : "Input tokenlar"}</div>
      <div class="kpi-val">${fmtNum(m.input_tokens)}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-lbl">${ru ? "Output токены" : "Output tokenlar"}</div>
      <div class="kpi-val">${fmtNum(m.output_tokens)}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-lbl">${ru ? "Эффективность кэша" : "Cache samaradorligi"}</div>
      <div class="kpi-val accent">${m.cache_hit_rate_pct}%</div>
      <div class="td-sub">${m.cache_hits} hit / ${m.cache_misses} miss</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-lbl">${ru ? "Расход за день" : "Kunlik API xarajat"}</div>
      <div class="kpi-val ${m.daily_cost_usd > m.daily_cost_limit_usd * 0.8 ? "red" : "green"}">$${Number(m.daily_cost_usd).toFixed(4)}</div>
      <div class="td-sub">Limit: $${Number(m.daily_cost_limit_usd).toFixed(2)}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-lbl">${ru ? "Расход за месяц" : "Oylik API xarajat"}</div>
      <div class="kpi-val">$${Number(m.monthly_cost_usd).toFixed(4)}</div>
      <div class="td-sub">Limit: $${Number(m.monthly_cost_limit_usd).toFixed(2)}</div>
    </div>
  `;

  const tbody = document.getElementById("monModelsTbody");
  const models = m.cost_by_model || [];
  if (!models.length) {
    tbody.innerHTML = `<tr><td colspan="5" style="text-align:center;color:var(--muted);padding:20px">${ru ? "Пока нет вызовов за сегодня" : "Bugun hali so‘rovlar qayd etilmagan"}</td></tr>`;
  } else {
    tbody.innerHTML = models.map((row) => `
      <tr>
        <td><b>${esc(row.model)}</b> <span class="tag ${row.level === 0 ? "green" : "amber"}">L${row.level}</span><div class="td-sub">${esc(row.provider)}</div></td>
        <td><b>${fmtNum(row.calls)}</b></td>
        <td>${fmtNum(row.input_tokens)} / ${fmtNum(row.output_tokens)}</td>
        <td><b>$${Number(row.cost_usd).toFixed(5)}</b></td>
        <td>${row.avg_latency_ms} ms</td>
      </tr>
    `).join("");
  }

  const ce = m.cache_entries || {};
  const syncSt = m.sync_state || {};
  const syncHtml = Object.keys(syncSt).map((k) => {
    const s = syncSt[k];
    const d = s.stats || {};
    return `<div><span class="tag amber">${esc(k)}</span> hash: <code>${esc(s.file_hash || "—")}</code> · post_id: <b>${s.last_post_id || 0}</b> · +${d.added || 0}/~${d.updated || 0}/=${d.unchanged || 0}</div>`;
  }).join("") || `<div class="td-sub">—</div>`;

  document.getElementById("monCacheGuardInfo").innerHTML = `
    <div><b>Smart Cache:</b> Query: ${ce.query_cache || 0} · Analog: ${ce.analog_cache || 0} · Specs: ${ce.product_specs_cache || 0}</div>
    <div><b>Versiyalar:</b> Catalog v${ce.catalog_ver || 1} · Price v${ce.price_ver || 1}</div>
    <div><b>API Guard:</b> ${g.user_rpm_limit || 30} req/min · AI ${g.user_daily_ai_limit || 40}/kun · Coalesced: ${g.coalesced_requests || 0} · Fallbacks: ${g.budget_fallbacks || 0}</div>
    <hr style="border:none;border-top:1px solid var(--border);margin:4px 0" />
    <div><b>Delta Sync (Delcom / Age / FortPro / R23):</b></div>
    ${syncHtml}
  `;
}

async function loadOverview() {
  const data = await api("/api/admin/overview");
  if (!data.ok) return;
  st.overview = data;
  const badge = document.getElementById("newOrderBadge");
  const n = data.orders_kpi.new || 0;
  badge.textContent = String(n);
  badge.classList.toggle("hidden", n === 0);
  renderKpis();
}

function renderKpis() {
  if (!st.overview) return;
  const ok = st.overview.orders_kpi;
  const pk = st.overview.products_kpi;
  document.getElementById("ordersKpi").innerHTML = `
    <div class="kpi-card"><div class="kpi-lbl">${t().kpiTotalOrders}</div><div class="kpi-val">${ok.total}</div></div>
    <div class="kpi-card"><div class="kpi-lbl">${t().kpiNewOrders}</div><div class="kpi-val accent">${ok.new}</div></div>
    <div class="kpi-card"><div class="kpi-lbl">${t().kpiDelivered}</div><div class="kpi-val green">${ok.delivered}</div></div>
    <div class="kpi-card"><div class="kpi-lbl">${t().kpiRevenue}</div><div class="kpi-val">${fmtNum(ok.total_uzs)} ${t().sum}</div></div>
  `;
  document.getElementById("productsKpi").innerHTML = `
    <div class="kpi-card"><div class="kpi-lbl">${t().kpiTotalProd}</div><div class="kpi-val">${pk.total}</div></div>
    <div class="kpi-card"><div class="kpi-lbl">${t().kpiVisibleProd}</div><div class="kpi-val green">${pk.visible}</div></div>
    <div class="kpi-card"><div class="kpi-lbl">${t().kpiOutStock}</div><div class="kpi-val red">${pk.out_of_stock}</div></div>
    <div class="kpi-card"><div class="kpi-lbl">${t().kpiCats}</div><div class="kpi-val">${pk.categories}</div></div>
    <div class="kpi-card"><div class="kpi-lbl">${t().kpiRate}</div><div class="kpi-val accent">${fmtNum(pk.usd_rate)} · ${pk.markup_percent}%</div></div>
  `;
}

/* ---------------- Orders ---------------- */
function renderOrderStatusFilters() {
  const keys = ["", "new", "accepted", "delivering", "delivered", "cancelled"];
  document.getElementById("orderStatusFilters").innerHTML = keys.map((k) => {
    const lbl = k ? t().statuses[k] : t().allStatuses;
    return `<button class="pill ${st.orderStatus === k ? "active" : ""}" data-status="${k}" type="button">${esc(lbl)}</button>`;
  }).join("");
  document.querySelectorAll("#orderStatusFilters .pill").forEach((b) => {
    b.addEventListener("click", () => {
      st.orderStatus = b.dataset.status;
      renderOrderStatusFilters();
      loadOrders();
    });
  });
}

async function loadOrders() {
  await loadOverview();
  const qs = st.orderStatus ? `?status=${st.orderStatus}` : "";
  const data = await api(`/api/admin/orders${qs}`);
  if (!data.ok) return;
  st.orders = data.orders || [];
  renderOrdersTable();
}

function renderOrdersTable() {
  const tb = document.getElementById("ordersTbody");
  if (!st.orders.length) {
    tb.innerHTML = `<tr><td colspan="7" style="text-align:center;color:var(--muted);padding:32px">${t().noOrders}</td></tr>`;
    return;
  }
  tb.innerHTML = st.orders.map((o) => {
    const itemsHtml = (o.items || []).map((i) => `<div>${i.qty}× ${esc(i.name)}</div>`).join("");
    const mapLink = o.location_lat != null && o.location_lng != null
      ? `<div><a href="https://maps.google.com/?q=${o.location_lat},${o.location_lng}" target="_blank" style="color:var(--accent);font-weight:700">🗺 Google Maps</a></div>`
      : "";
    const statusOpts = ["new", "accepted", "delivering", "delivered", "cancelled"]
      .map((s) => `<option value="${s}" ${o.status === s ? "selected" : ""}>${esc(t().statuses[s])}</option>`).join("");
    return `
      <tr>
        <td><b>#${esc(o.order_no)}</b><div class="td-sub">${esc(o.created_at)}</div></td>
        <td>
          <b>${esc(o.customer_name || "Mehmon")}</b>
          ${o.tg_username ? `<div class="td-sub">✈️ @${esc(o.tg_username)} · ${esc((o.lang || "uz").toUpperCase())}</div>` : `<div class="td-sub">🌐 ${esc((o.lang || "uz").toUpperCase())}</div>`}
          <div style="margin-top:4px"><a href="tel:${esc(o.phone)}" style="color:var(--accent);font-weight:700;text-decoration:none">${esc(o.phone)}</a></div>
        </td>
        <td style="font-size:12.5px;max-width:290px">
          ${itemsHtml}
          ${o.include_assembly ? `<div style="margin-top:4px"><span class="tag green">🛠 Yig‘ish + Windows</span></div>` : ""}
        </td>
        <td style="font-size:12.5px;max-width:210px">
          ${o.address ? `<div>${esc(o.address)}</div>` : ""}
          ${mapLink}
          ${o.note ? `<div class="td-sub">📝 ${esc(o.note)}</div>` : ""}
        </td>
        <td style="white-space:nowrap">
          <b>${fmtNum(o.total_uzs)} ${t().sum}</b>
          <div class="td-sub">$${o.total_usd} · kurs ${fmtNum(o.usd_rate)}</div>
        </td>
        <td>
          <select class="select" onchange="updateOrderStatus(${o.id}, this.value)">${statusOpts}</select>
        </td>
        <td>
          <button class="icon-btn danger" type="button" onclick="deleteOrder(${o.id})">🗑</button>
        </td>
      </tr>`;
  }).join("");
}

window.updateOrderStatus = async function (id, status) {
  await api(`/api/admin/orders/${id}`, { method: "PATCH", body: JSON.stringify({ status }) });
  toast(t().saved);
  loadOverview();
};

window.deleteOrder = async function (id) {
  if (!confirm(t().confirmDelOrder)) return;
  await api(`/api/admin/orders/${id}`, { method: "DELETE" });
  loadOrders();
};

/* ---------------- Products ---------------- */
async function loadProducts() {
  const qs = new URLSearchParams({
    q: st.prod.q,
    category: st.prod.category,
    source: st.prod.source,
    stock: st.prod.stock,
    page: String(st.prod.page),
    limit: "40",
  });
  const data = await api(`/api/admin/products?${qs}`);
  if (!data.ok) return;
  st.prod.items = data.items || [];
  st.prod.total = data.total || 0;
  st.prod.pages = data.pages || 1;
  if (data.categories && st.categories.length === 0) {
    st.categories = data.categories;
    populateCategorySelects();
  }
  renderProductsTable();
}

function populateCategorySelects() {
  const opts = st.categories.map((c) => `<option value="${c.id}">${esc(st.lang === "ru" ? c.ru : c.uz)}</option>`).join("");
  document.getElementById("prodCatFilter").innerHTML = `<option value="all">${t().allCats}</option>` + opts;
  document.getElementById("pmCategory").innerHTML = opts;
}

function catName(id) {
  const c = st.categories.find((x) => x.id === id);
  return c ? (st.lang === "ru" ? c.ru : c.uz) : id;
}

function renderProductsTable() {
  const tb = document.getElementById("productsTbody");
  if (!st.prod.items.length) {
    tb.innerHTML = `<tr><td colspan="7" style="text-align:center;color:var(--muted);padding:32px">—</td></tr>`;
  } else {
    tb.innerHTML = st.prod.items.map((p) => `
      <tr style="${p.hidden ? "opacity:0.55" : ""}">
        <td>
          <div class="td-name">${p.featured ? "⭐ " : ""}${esc(p.name)}</div>
          <div class="td-sub">${esc(p.brand || "")} ${p.sku ? `· ${esc(p.sku)}` : ""} ${p.badge ? `· <b>${esc(p.badge)}</b>` : ""}</div>
        </td>
        <td><span class="tag">${esc(catName(p.category))}</span></td>
        <td><span class="tag amber">${esc(p.source || "")}</span></td>
        <td style="white-space:nowrap">${p.base_currency === "UZS" ? `${fmtNum(p.base_price)} so‘m` : `$${p.base_price}`}</td>
        <td style="white-space:nowrap">
          <b>${fmtNum(p.price_uzs)} ${t().sum}</b>
          <div class="td-sub">$${p.price_usd}</div>
        </td>
        <td>
          <button class="icon-btn" type="button" onclick="toggleProdStock('${p.id}', ${!p.in_stock})">
            ${p.in_stock ? t().inStock : t().outStock}
          </button>
        </td>
        <td>
          <div class="act-row">
            <button class="icon-btn" type="button" onclick="toggleProdFeatured('${p.id}', ${!p.featured})" title="Featured">${p.featured ? "⭐" : "☆"}</button>
            <button class="icon-btn" type="button" onclick="toggleProdHidden('${p.id}', ${!p.hidden})">${p.hidden ? t().show : t().hide}</button>
            <button class="icon-btn" type="button" onclick='openEditProduct(${JSON.stringify(p).replace(/'/g, "&#39;")})'>✏️</button>
            ${p.is_custom ? `<button class="icon-btn danger" type="button" onclick="deleteProduct('${p.id}')">🗑</button>` : ""}
          </div>
        </td>
      </tr>
    `).join("");
  }

  document.getElementById("prodPagination").innerHTML = `
    <span>${t().pageInfo(st.prod.page, st.prod.pages, st.prod.total)}</span>
    <div class="act-row">
      <button class="btn-outline" type="button" ${st.prod.page <= 1 ? "disabled" : ""} onclick="goProdPage(${st.prod.page - 1})">${t().prev}</button>
      <button class="btn-outline" type="button" ${st.prod.page >= st.prod.pages ? "disabled" : ""} onclick="goProdPage(${st.prod.page + 1})">${t().next}</button>
    </div>
  `;
}

window.goProdPage = function (p) { st.prod.page = p; loadProducts(); };

window.toggleProdStock = async function (id, in_stock) {
  await api(`/api/admin/products/${id}`, { method: "PATCH", body: JSON.stringify({ in_stock }) });
  loadProducts();
  loadOverview();
};
window.toggleProdHidden = async function (id, hidden) {
  await api(`/api/admin/products/${id}`, { method: "PATCH", body: JSON.stringify({ hidden }) });
  loadProducts();
  loadOverview();
};
window.toggleProdFeatured = async function (id, featured) {
  await api(`/api/admin/products/${id}`, { method: "PATCH", body: JSON.stringify({ featured }) });
  loadProducts();
};
window.deleteProduct = async function (id) {
  await api(`/api/admin/products/${id}`, { method: "DELETE" });
  loadProducts();
  loadOverview();
};

function openNewProductModal() {
  document.getElementById("pmId").value = "";
  document.getElementById("prodModalTitle").textContent = t().addProduct;
  document.getElementById("pmNameRow").classList.remove("hidden");
  document.getElementById("pmBrandRow").classList.remove("hidden");
  document.getElementById("pmName").required = true;
  document.getElementById("pmPriceUsd").required = true;
  document.getElementById("prodForm").reset();
  document.getElementById("pmInStock").checked = true;
  document.getElementById("prodModal").classList.remove("hidden");
}

window.openEditProduct = function (p) {
  document.getElementById("pmId").value = p.id;
  document.getElementById("prodModalTitle").textContent = `${t().edit}: ${p.name.slice(0, 42)}`;
  const isCustom = Boolean(p.is_custom);
  document.getElementById("pmNameRow").classList.toggle("hidden", !isCustom);
  document.getElementById("pmBrandRow").classList.toggle("hidden", !isCustom);
  document.getElementById("pmName").required = isCustom;
  document.getElementById("pmPriceUsd").required = isCustom;
  document.getElementById("pmName").value = p.name || "";
  document.getElementById("pmBrand").value = p.brand || "";
  document.getElementById("pmCategory").value = p.category || "other";
  document.getElementById("pmPriceUsd").value = isCustom ? p.price_usd : "";
  document.getElementById("pmOldUzs").value = p.old_price_uzs || "";
  document.getElementById("pmBadge").value = p.badge || "";
  document.getElementById("pmInStock").checked = Boolean(p.in_stock);
  document.getElementById("pmFeatured").checked = Boolean(p.featured);
  document.getElementById("pmDesc").value = p.description || "";
  document.getElementById("prodModal").classList.remove("hidden");
};

window.closeProdModal = function () {
  document.getElementById("prodModal").classList.add("hidden");
};

async function saveProductForm(e) {
  e.preventDefault();
  const id = document.getElementById("pmId").value;
  const priceVal = document.getElementById("pmPriceUsd").value;
  const oldVal = document.getElementById("pmOldUzs").value;
  const payload = {
    name: document.getElementById("pmName").value.trim(),
    brand: document.getElementById("pmBrand").value.trim(),
    category: document.getElementById("pmCategory").value,
    custom_category: document.getElementById("pmCategory").value,
    price_usd: priceVal ? Number(priceVal) : undefined,
    custom_price_usd: priceVal ? Number(priceVal) : null,
    old_price_uzs: oldVal ? Number(oldVal) : null,
    badge: document.getElementById("pmBadge").value,
    in_stock: document.getElementById("pmInStock").checked,
    featured: document.getElementById("pmFeatured").checked,
    description: document.getElementById("pmDesc").value.trim(),
  };
  if (id) {
    await api(`/api/admin/products/${id}`, { method: "PATCH", body: JSON.stringify(payload) });
  } else {
    await api("/api/admin/products", { method: "POST", body: JSON.stringify(payload) });
  }
  closeProdModal();
  toast(t().saved);
  loadProducts();
  loadOverview();
}

/* ---------------- Settings ---------------- */
async function loadSettings() {
  const data = await api("/api/admin/settings");
  if (!data.ok) return;
  const s = data.settings;
  document.getElementById("setUsdRate").value = s.usd_rate;
  document.getElementById("setMarkup").value = s.markup_percent;
  document.getElementById("setCurrDisp").value = s.currency_display || "UZS";
  document.getElementById("setAutoReply").checked = Boolean(s.auto_reply_enabled);
  document.getElementById("setStoreName").value = s.store_name || "";
  document.getElementById("setPhone1").value = s.phone_1 || "";
  document.getElementById("setPhone2").value = s.phone_2 || "";
  document.getElementById("setHoursUz").value = s.work_hours || "";
  document.getElementById("setHoursRu").value = s.work_hours_ru || "";
  document.getElementById("setAddrUz").value = s.store_address_uz || "";
  document.getElementById("setAddrRu").value = s.store_address_ru || "";
  document.getElementById("setTgHandle").value = s.telegram_handle || "";
  document.getElementById("setInstPct").value = s.installment_markup_pct || 24;
  document.getElementById("setAdminChatId").value = s.admin_chat_id || "";
  document.getElementById("setAdminPin").value = "";
  document.getElementById("setBotToken").value = "";
  document.getElementById("pinStatusNote").textContent = s.admin_pin_set ? t().pinSet : t().pinNotSet;
  document.getElementById("botTokenNote").textContent = s.tg_bot_token_set ? t().botSet : t().botNotSet;
}

async function saveSettings(e) {
  e.preventDefault();
  const newPin = document.getElementById("setAdminPin").value.trim();
  const payload = {
    usd_rate: Number(document.getElementById("setUsdRate").value),
    markup_percent: Number(document.getElementById("setMarkup").value),
    currency_display: document.getElementById("setCurrDisp").value,
    auto_reply_enabled: document.getElementById("setAutoReply").checked,
    store_name: document.getElementById("setStoreName").value.trim(),
    phone_1: document.getElementById("setPhone1").value.trim(),
    phone_2: document.getElementById("setPhone2").value.trim(),
    work_hours: document.getElementById("setHoursUz").value.trim(),
    work_hours_ru: document.getElementById("setHoursRu").value.trim(),
    store_address_uz: document.getElementById("setAddrUz").value.trim(),
    store_address_ru: document.getElementById("setAddrRu").value.trim(),
    telegram_handle: document.getElementById("setTgHandle").value.trim(),
    installment_markup_pct: Number(document.getElementById("setInstPct").value || 0),
    admin_chat_id: document.getElementById("setAdminChatId").value.trim(),
  };
  if (newPin) payload.admin_pin = newPin;
  const bt = document.getElementById("setBotToken").value.trim();
  if (bt) payload.tg_bot_token = bt;

  const res = await api("/api/admin/settings", { method: "PATCH", body: JSON.stringify(payload) });
  if (res.ok) {
    if (newPin === "__CLEAR__") { st.pin = ""; sessionStorage.removeItem("ad_admin_pin"); }
    else if (newPin) { st.pin = newPin; sessionStorage.setItem("ad_admin_pin", newPin); }
    toast(t().saved);
    loadSettings();
    loadOverview();
  }
}

/* ---------------- Init ---------------- */
async function init() {
  const auth = await fetch("/api/admin/auth-status", { headers: st.pin ? { "X-Admin-Pin": st.pin } : {} }).then((r) => r.json());
  if (auth.pin_required && !auth.authorized) {
    document.getElementById("pinOverlay").classList.remove("hidden");
    return;
  }
  document.getElementById("pinOverlay").classList.add("hidden");
  applyLang();
  await loadOrders();
}

document.addEventListener("DOMContentLoaded", () => {
  document.getElementById("pinForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const pin = document.getElementById("pinInput").value.trim();
    const res = await fetch("/api/admin/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pin }),
    }).then((r) => r.json());
    if (res.ok) {
      st.pin = pin;
      sessionStorage.setItem("ad_admin_pin", pin);
      document.getElementById("pinErr").classList.add("hidden");
      init();
    } else {
      const err = document.getElementById("pinErr");
      err.textContent = res.error || "PIN noto‘g‘ri";
      err.classList.remove("hidden");
    }
  });

  document.querySelectorAll(".sb-item").forEach((b) => b.addEventListener("click", () => switchTab(b.dataset.tab)));
  document.getElementById("langBtn").addEventListener("click", () => {
    st.lang = st.lang === "uz" ? "ru" : "uz";
    localStorage.setItem("ad_admin_lang", st.lang);
    applyLang();
    if (st.categories.length) populateCategorySelects();
  });
  document.getElementById("refreshOrdersBtn").addEventListener("click", loadOrders);
  const refMonBtn = document.getElementById("refreshMonitoringBtn");
  if (refMonBtn) refMonBtn.addEventListener("click", loadMonitoring);
  document.getElementById("addProductBtn").addEventListener("click", openNewProductModal);
  const uploadR23Btn = document.getElementById("uploadR23Btn");
  const r23Input = document.getElementById("r23FileInput");
  if (uploadR23Btn && r23Input) {
    uploadR23Btn.addEventListener("click", () => r23Input.click());
    r23Input.addEventListener("change", async () => {
      const file = r23Input.files && r23Input.files[0];
      if (!file) return;
      const fd = new FormData();
      fd.append("file", file);
      uploadR23Btn.disabled = true;
      try {
        const headers = {};
        if (st.pin) headers["X-Admin-Pin"] = st.pin;
        const res = await fetch("/api/admin/upload-r23", { method: "POST", headers, body: fd }).then((r) => r.json());
        if (res.ok) {
          const d = res.diff || {};
          toast(`R23 yangilandi ✅ (+${d.added || 0} / ~${d.updated || 0} / jami ${res.r23_count || 0})`);
          loadOverview();
          loadProducts();
        } else {
          toast(res.error || "R23 XLS xatosi");
        }
      } catch (err) {
        toast("Yuklashda xato");
      } finally {
        uploadR23Btn.disabled = false;
        r23Input.value = "";
      }
    });
  }
  document.getElementById("prodForm").addEventListener("submit", saveProductForm);
  document.getElementById("settingsForm").addEventListener("submit", saveSettings);

  document.getElementById("syncBtn").addEventListener("click", async () => {
    const lbl = document.getElementById("syncBtnTxt");
    lbl.textContent = t().syncing;
    try {
      const res = await api("/api/admin/sync", { method: "POST" });
      if (res.ok) { toast(t().synced); loadOverview(); if (st.tab === "products") loadProducts(); }
      else toast(res.error || "Error");
    } finally {
      lbl.textContent = t().syncBtn;
    }
  });

  let timer = null;
  document.getElementById("prodSearch").addEventListener("input", (e) => {
    st.prod.q = e.target.value.trim();
    st.prod.page = 1;
    clearTimeout(timer);
    timer = setTimeout(loadProducts, 250);
  });
  document.getElementById("prodCatFilter").addEventListener("change", (e) => { st.prod.category = e.target.value; st.prod.page = 1; loadProducts(); });
  document.getElementById("prodSourceFilter").addEventListener("change", (e) => { st.prod.source = e.target.value; st.prod.page = 1; loadProducts(); });
  document.getElementById("prodStockFilter").addEventListener("change", (e) => { st.prod.stock = e.target.value; st.prod.page = 1; loadProducts(); });

  // V5 Smart Cards tab listeners
  document.getElementById("refreshCardsBtn").addEventListener("click", loadCardsTab);
  document.getElementById("startCardQueueBtn").addEventListener("click", async () => {
    const res = await api("/api/admin/cards/queue/start", { method: "POST" });
    if (res.ok) {
      toast("⚡ Kartochka navbati ishga tushirildi!");
      loadCardsTab();
    }
  });
  document.querySelectorAll("#cardStatusFilters .pill").forEach((b) => {
    b.addEventListener("click", () => {
      st.cards.status = b.dataset.cstatus;
      st.cards.page = 1;
      document.querySelectorAll("#cardStatusFilters .pill").forEach((x) => x.classList.toggle("active", x === b));
      loadCardsList();
    });
  });
  let cTimer = null;
  document.getElementById("cardSearch").addEventListener("input", (e) => {
    st.cards.q = e.target.value.trim();
    st.cards.page = 1;
    clearTimeout(cTimer);
    cTimer = setTimeout(loadCardsList, 250);
  });
  document.getElementById("cardImgForm").addEventListener("submit", submitCardImgForm);

  init();
});

/* ---------------- V5 Smart Product Cards & Zero-Token Telemetry ---------------- */
async function loadCardsTab() {
  await Promise.all([loadCardsStats(), loadCardsList()]);
}

async function loadCardsStats() {
  const data = await api("/api/admin/cards/stats");
  if (!data.ok) return;
  st.cards.stats = data.stats;
  st.cards.worker = data.worker;
  const s = data.stats;
  const warnBadge = document.getElementById("warnCardBadge");
  if (warnBadge) {
    warnBadge.textContent = String(s.mismatch_warnings || 0);
    warnBadge.classList.toggle("hidden", !(s.mismatch_warnings > 0));
  }
  const el = document.getElementById("v5CardsKpi");
  if (!el) return;
  el.innerHTML = `
    <div class="kpi-card"><div class="kpi-lbl">Bazadagi jami (noyob)</div><div class="kpi-val">${fmtNum(s.total_unique_products)}</div><div class="td-sub">Barcha yetkazib beruvchilar: ${fmtNum((data.catalog_counts || {}).total || 0)}</div></div>
    <div class="kpi-card"><div class="kpi-lbl">Tayyor kartochkalar</div><div class="kpi-val accent">${fmtNum(s.ready_cards)}</div><div class="td-sub">Diskda: ${fmtNum(s.cards_on_disk)} ta</div></div>
    <div class="kpi-card"><div class="kpi-lbl">Tasdiqlangan haqiqiy rasm</div><div class="kpi-val green">${fmtNum(s.verified_real_images)}</div><div class="td-sub">@delcomuz/@agecomputer + rasmiy</div></div>
    <div class="kpi-card"><div class="kpi-lbl">Rasmi topilmagan</div><div class="kpi-val">${fmtNum(s.missing_images)}</div><div class="td-sub">Matnli xavfsiz rejim</div></div>
    <div class="kpi-card"><div class="kpi-lbl">Noto‘g‘ri rasm ogohlantirish</div><div class="kpi-val red">${fmtNum(s.mismatch_warnings)}</div><div class="td-sub">Hash/model nazorati</div></div>
    <div class="kpi-card"><div class="kpi-lbl">Telegram file_id keshi</div><div class="kpi-val accent">${fmtNum(s.telegram_file_id_cached)}</div><div class="td-sub">Kesh hit: ${fmtNum(s.file_id_cache_hits)}</div></div>
    <div class="kpi-card"><div class="kpi-lbl">AI tokensiz so‘rovlar</div><div class="kpi-val green">${fmtNum(s.zero_token_queries)}</div><div class="td-sub">AI token sarfi: ${fmtNum(s.ai_tokens_total)} (${s.zero_token_ratio_pct}%)</div></div>
    <div class="kpi-card"><div class="kpi-lbl">Javob berish tezligi</div><div class="kpi-val">${s.avg_response_ms} ms</div><div class="td-sub">Zero-Token RapidFuzz</div></div>
    <div class="kpi-card"><div class="kpi-lbl">Xotira va trafik</div><div class="kpi-val">${s.cards_disk_mb} MB</div><div class="td-sub">RAM: ${s.server_rss_mb} MB · DB: ${s.db_size_mb} MB · Tejalgan: ${s.traffic_saved_mb} MB</div></div>
  `;
}

async function loadCardsList() {
  const qs = new URLSearchParams({
    q: st.cards.q,
    status: st.cards.status,
    page: String(st.cards.page),
    limit: "24",
  });
  const data = await api(`/api/admin/cards/list?${qs}`);
  if (!data.ok) return;
  st.cards.items = data.items || [];
  st.cards.total = data.total || 0;
  st.cards.pages = data.pages || 1;
  renderCardsGrid();
}

function renderCardsGrid() {
  const grid = document.getElementById("cardsGrid");
  if (!st.cards.items.length) {
    grid.innerHTML = `<div class="card" style="grid-column:1/-1;text-align:center;color:var(--muted);padding:32px">Mahsulot kartochkalari topilmadi</div>`;
  } else {
    grid.innerHTML = st.cards.items.map((c) => {
      const hasImg = Boolean(c.card_url);
      const badge = c.mismatch_warning
        ? `<span class="tag red">⚠️ Ogohlantirish</span>`
        : (c.is_ready_verified ? `<span class="tag green">✅ ${esc(c.image_source || "verified")}</span>` : `<span class="tag">📝 Rasmsiz</span>`);
      const fidTag = (c.telegram_file_id || c.telethon_file_id) ? `<span class="tag amber">⚡ file_id</span>` : "";
      return `
        <div class="v5-card">
          <div class="v5-card-thumb">
            ${hasImg ? `<a href="${esc(c.card_url)}" target="_blank"><img src="${esc(c.card_url)}" loading="lazy" alt="${esc(c.display_name)}" /></a>` : `<div class="v5-card-placeholder">🖼<br/>Haqiqiy rasm hali tasdiqlanmagan<br/><small>(Mijozga rasmsiz matn ketadi)</small></div>`}
          </div>
          <div class="v5-card-body">
            <div class="v5-card-title">${esc(c.display_name)}</div>
            <div class="v5-card-meta">
              ${badge} ${fidTag}
              <span>${esc(c.brand || c.category_label || "")}</span>
            </div>
            <div class="td-sub"><b>${fmtNum(c.price_uzs)} so‘m</b> · ${esc(c.stock_status || "")} · ${(c.suppliers || []).join(", ")}</div>
            ${c.mismatch_warning ? `<div class="v5-card-warn">⚠️ ${esc(c.mismatch_warning)}</div>` : ""}
          </div>
          <div class="v5-card-foot">
            <button class="icon-btn" type="button" onclick='openCardImgModal(${JSON.stringify({ id: c.product_id, name: c.display_name }).replace(/'/g, "&#39;")})'>🖼 Rasmni almashtirish</button>
            ${hasImg ? `<button class="icon-btn danger" type="button" onclick="flagCardImage('${esc(c.product_id)}')" title="Noto'g'ri rasm">⚠️</button>` : ""}
          </div>
        </div>
      `;
    }).join("");
  }

  document.getElementById("cardsPagination").innerHTML = `
    <span>${t().pageInfo(st.cards.page, st.cards.pages, st.cards.total)}</span>
    <div class="act-row">
      <button class="btn-outline" type="button" ${st.cards.page <= 1 ? "disabled" : ""} onclick="goCardsPage(${st.cards.page - 1})">${t().prev}</button>
      <button class="btn-outline" type="button" ${st.cards.page >= st.cards.pages ? "disabled" : ""} onclick="goCardsPage(${st.cards.page + 1})">${t().next}</button>
    </div>
  `;
}

window.goCardsPage = function (p) { st.cards.page = p; loadCardsList(); };

window.openCardImgModal = function (info) {
  document.getElementById("ciProductId").value = info.id;
  document.getElementById("ciProdLabel").textContent = info.name;
  document.getElementById("ciFile").value = "";
  document.getElementById("ciUrl").value = "";
  document.getElementById("cardImgModal").classList.remove("hidden");
};

window.closeCardImgModal = function () {
  document.getElementById("cardImgModal").classList.add("hidden");
};

async function submitCardImgForm(e) {
  e.preventDefault();
  const pid = document.getElementById("ciProductId").value;
  const fileEl = document.getElementById("ciFile");
  const urlVal = document.getElementById("ciUrl").value.trim();
  const btn = document.getElementById("ciSubmitBtn");
  btn.disabled = true;
  btn.textContent = "⏳ Yaratilmoqda...";
  try {
    let res;
    if (fileEl.files && fileEl.files.length > 0) {
      const fd = new FormData();
      fd.append("file", fileEl.files[0]);
      res = await api(`/api/admin/cards/${pid}/image`, { method: "POST", body: fd });
    } else if (urlVal) {
      res = await api(`/api/admin/cards/${pid}/image`, { method: "POST", body: JSON.stringify({ image_url: urlVal }) });
    } else {
      toast("⚠️ Rasm fayli yoki URL kiriting");
      return;
    }
    if (res.ok) {
      closeCardImgModal();
      toast("✅ 1080×1080 DELCOM kartochka yangilandi!");
      loadCardsTab();
    } else {
      toast("❌ " + (res.error || "Xatolik"));
    }
  } finally {
    btn.disabled = false;
    btn.textContent = "🖼 Kartochka yaratish";
  }
}

window.flagCardImage = async function (pid) {
  if (!confirm("Ushbu rasmni noto‘g‘ri deb belgilab, rasmsiz matn rejimiga o‘tkazasizmi?")) return;
  const res = await api(`/api/admin/cards/${pid}/flag`, { method: "POST", body: JSON.stringify({}) });
  if (res.ok) {
    toast("⚠️ Rasm o‘chirildi — endi faqat matnli javob ketadi");
    loadCardsTab();
  }
};

