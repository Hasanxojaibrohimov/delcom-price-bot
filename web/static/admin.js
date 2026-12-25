/* DELCOM PRO — AIDelcom V6 SMART SALES PRO Admin Panel JS */

const st = {
  pin: sessionStorage.getItem("ad_admin_pin") || "",
  tab: "dashboard",
  orderStatus: "",
  orders: [],
  crmOrders: [],
  categories: [],
  prod: { q: "", category: "all", source: "all", stock: "all", page: 1, pages: 1, total: 0, items: [] },
};

const fmtNum = (n) => Math.round(Number(n) || 0).toString().replace(/\B(?=(\d{3})+(?!\d))/g, " ");
const fmtSum = (n) => `${fmtNum(n)} so‘m`;
const esc = (s) => String(s || "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function toast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => el.classList.add("hidden"), 2800);
}

async function api(url, opts = {}) {
  const headers = { ...(opts.headers || {}) };
  if (st.pin) headers["X-Admin-Pin"] = st.pin;
  if (opts.body && !headers["Content-Type"]) headers["Content-Type"] = "application/json";
  const res = await fetch(url, { ...opts, headers });
  if (res.status === 401) {
    document.getElementById("pinOverlay").classList.remove("hidden");
    throw new Error("Unauthorized");
  }
  return res.json();
}

function fileToBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const s = String(reader.result || "");
      resolve(s.includes(",") ? s.split(",")[1] : s);
    };
    reader.onerror = reject;
    reader.readAsDataURL(file);
  });
}

function closeDrawer() {
  document.getElementById("sidebar").classList.remove("open");
  document.getElementById("sidebarBackdrop").classList.add("hidden");
}

function switchTab(tab) {
  st.tab = tab;
  closeDrawer();
  document.querySelectorAll(".panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tab}`));
  document.querySelectorAll(".sb-item").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
  if (tab === "dashboard") loadDashboard();
  if (tab === "products") loadProducts();
  if (tab === "pricelists" || tab === "suppliers") loadPriceMonitor();
  if (tab === "pricing") loadProfitConfig();
  if (tab === "customers") loadCustomers();
  if (tab === "orders") loadOrders();
  if (tab === "tenders") loadTenders();
  if (tab === "cards") loadCards();
  if (tab === "marketing") loadMarketing();
  if (tab === "profit") loadProfitReport();
  if (tab === "demand") loadDemand();
  if (tab === "botcontrol") loadBotControl();
  if (tab === "settings") loadSettings();
}

/* ---------------- 0. DASHBOARD (15 KPIs) ---------------- */
window.loadDashboard = async function () {
  const d = await api("/api/v6/admin/dashboard");
  if (!d.ok) return;
  const h = d.server_health || {};
  document.getElementById("dashKpis").innerHTML = `
    <div class="kpi-card"><div class="kpi-lbl">Bugungi mijozlar</div><div class="kpi-val">${d.today_customers}</div><div class="kpi-sub">Jami CRM: ${d.total_customers}</div></div>
    <div class="kpi-card"><div class="kpi-lbl">Bugungi so‘rovlar</div><div class="kpi-val blue">${d.today_requests}</div><div class="kpi-sub">Tezlik: ${d.avg_latency_ms} ms</div></div>
    <div class="kpi-card"><div class="kpi-lbl">Hisoblangan komplektlar</div><div class="kpi-val">${d.calculated_builds_today}</div><div class="kpi-sub">Mahsulotlar: ${d.total_catalog_products}</div></div>
    <div class="kpi-card"><div class="kpi-lbl">Buyurtmalar</div><div class="kpi-val accent">${d.confirmed_orders_count + d.potential_orders_count}</div><div class="kpi-sub">Tasdiqlangan: ${d.confirmed_orders_count}</div></div>
    <div class="kpi-card"><div class="kpi-lbl">Tasdiqlangan savdo</div><div class="kpi-val green">${fmtSum(d.confirmed_sales_uzs)}</div></div>
    <div class="kpi-card"><div class="kpi-lbl">Potensial savdo</div><div class="kpi-val">${fmtSum(d.potential_sales_uzs)}</div></div>
    <div class="kpi-card"><div class="kpi-lbl">Haqiqiy foyda</div><div class="kpi-val green">${fmtSum(d.real_profit_uzs)}</div><div class="kpi-sub">Potensial: ${fmtSum(d.potential_profit_uzs)}</div></div>
    <div class="kpi-card"><div class="kpi-lbl">AI tokensiz so‘rovlar</div><div class="kpi-val green">${d.zero_token_pct_today}%</div><div class="kpi-sub">${d.zero_token_requests_today} / ${d.today_requests}</div></div>
    <div class="kpi-card"><div class="kpi-lbl">AI token sarfi</div><div class="kpi-val">${fmtNum(d.ai_tokens_today)}</div><div class="kpi-sub">Oy: ${fmtNum(d.ai_tokens_month)}</div></div>
    <div class="kpi-card"><div class="kpi-lbl">API xarajatlari</div><div class="kpi-val">$${d.ai_cost_today_usd}</div><div class="kpi-sub">Oy: $${d.ai_cost_month_usd}</div></div>
    <div class="kpi-card"><div class="kpi-lbl">Tayyor kartochkalar</div><div class="kpi-val accent">${d.ready_cards_count}</div><div class="kpi-sub">Yagona baza: ${d.unified_products_count}</div></div>
    <div class="kpi-card"><div class="kpi-lbl">Server / Bot holati</div><div class="kpi-val ${h.status === "healthy" ? "green" : "red"}">${h.telegram_connected ? "ONLINE ✅" : "WEB MODE"}</div><div class="kpi-sub">RAM: ${h.memory_rss_mb || 0} / 1000 MB</div></div>
  `;

  document.getElementById("dashTopReq").innerHTML = (d.top_requested_products || []).length
    ? d.top_requested_products.map((x) => `<div class="list-row"><span>${esc(x.query)}</span><span class="tag blue">${x.count}×</span></div>`).join("")
    : `<div class="hint">Hozircha ma’lumot yo‘q</div>`;

  document.getElementById("dashTopSold").innerHTML = (d.top_sold_products || []).length
    ? d.top_sold_products.map((x) => `<div class="list-row"><span>${esc(x.name)}</span><span class="tag green">${x.qty} dona</span></div>`).join("")
    : `<div class="hint">Hozircha tasdiqlangan sotuv yo‘q</div>`;

  document.getElementById("dashUploads").innerHTML = (d.updated_pricelists || []).length
    ? d.updated_pricelists.map((u) => `<div class="list-row"><div><b>${esc(u.supplier)}</b> · ${esc(u.filename)}<div class="td-sub">${esc(u.uploaded_at)}</div></div><span class="tag amber">${u.items_total} ta</span></div>`).join("")
    : `<div class="hint">Hozircha yuklangan prays yo‘q</div>`;

  document.getElementById("dashHealth").innerHTML = `
    <div class="list-row"><span>Telegram Bot</span><span class="tag ${h.telegram_connected ? "green" : "amber"}">${h.telegram_connected ? "Ulangan ✅" : "Offline"}</span></div>
    <div class="list-row"><span>SQLite DB tekshiruvi</span><span class="tag ${h.database_ok ? "green" : "red"}">${h.database_ok ? "OK ✅" : "Xato ❌"}</span></div>
    <div class="list-row"><span>RAM sarfi</span><span><b>${h.memory_rss_mb || 0} MB</b> / ${h.memory_limit_mb || 1000} MB</span></div>
    <div class="list-row"><span>Zaxira nusxalar</span><span><b>${h.backups_count || 0} ta</b></span></div>
    <div class="list-row"><span>Smart Voice</span><span class="tag">${(d.voice_status?.backends || ["Tayyor emas"]).join(", ")}</span></div>
  `;
};

/* ---------------- 1. MAHSULOTLAR ---------------- */
async function loadProducts() {
  const ov = await api("/api/admin/overview");
  if (ov.ok) {
    const pk = ov.products_kpi;
    document.getElementById("productsKpi").innerHTML = `
      <div class="kpi-card"><div class="kpi-lbl">Jami mahsulot</div><div class="kpi-val">${pk.total}</div></div>
      <div class="kpi-card"><div class="kpi-lbl">Ko‘rinadiganlari</div><div class="kpi-val green">${pk.visible}</div></div>
      <div class="kpi-card"><div class="kpi-lbl">Qolmagan</div><div class="kpi-val red">${pk.out_of_stock}</div></div>
      <div class="kpi-card"><div class="kpi-lbl">Kategoriyalar</div><div class="kpi-val">${pk.categories}</div></div>
      <div class="kpi-card"><div class="kpi-lbl">Kurs / Ustama</div><div class="kpi-val accent">${fmtNum(pk.usd_rate)} · ${pk.markup_percent}%</div></div>
    `;
  }
  const qs = new URLSearchParams({
    q: st.prod.q, category: st.prod.category, source: st.prod.source, stock: st.prod.stock, page: String(st.prod.page), limit: "40",
  });
  const data = await api(`/api/admin/products?${qs}`);
  if (!data.ok) return;
  st.prod.items = data.items || [];
  st.prod.total = data.total || 0;
  st.prod.pages = data.pages || 1;
  if (data.categories && st.categories.length === 0) {
    st.categories = data.categories;
    const opts = st.categories.map((c) => `<option value="${c.id}">${esc(c.uz)}</option>`).join("");
    document.getElementById("prodCatFilter").innerHTML = `<option value="all">Barcha kategoriyalar</option>` + opts;
    document.getElementById("pmCategory").innerHTML = opts;
  }
  const tb = document.getElementById("productsTbody");
  tb.innerHTML = st.prod.items.length
    ? st.prod.items.map((p) => `
      <tr style="${p.hidden ? "opacity:0.55" : ""}">
        <td><div class="td-name">${p.featured ? "⭐ " : ""}${esc(p.name)}</div><div class="td-sub">${esc(p.brand || "")} ${p.sku ? `· ${esc(p.sku)}` : ""}</div></td>
        <td><span class="tag">${esc(p.category)}</span></td>
        <td><span class="tag amber">${esc(p.source || "")}</span></td>
        <td style="white-space:nowrap">${p.base_currency === "UZS" ? fmtSum(p.base_price) : `$${p.base_price}`}</td>
        <td style="white-space:nowrap"><b>${fmtSum(p.price_uzs)}</b></td>
        <td><button class="icon-btn" type="button" onclick="toggleProdStock('${p.id}', ${!p.in_stock})">${p.in_stock ? "✅ Bor" : "❌ Yo‘q"}</button></td>
        <td>
          <div class="act-row">
            <button class="icon-btn" type="button" onclick="toggleProdFeatured('${p.id}', ${!p.featured})">${p.featured ? "⭐" : "☆"}</button>
            <button class="icon-btn" type="button" onclick="toggleProdHidden('${p.id}', ${!p.hidden})">${p.hidden ? "Ko‘rsat" : "Yashir"}</button>
            <button class="icon-btn" type="button" onclick='openEditProduct(${JSON.stringify(p).replace(/'/g, "&#39;")})'>✏️</button>
          </div>
        </td>
      </tr>`).join("")
    : `<tr><td colspan="7" style="text-align:center;padding:28px;color:var(--muted)">Mahsulot topilmadi</td></tr>`;

  document.getElementById("prodPagination").innerHTML = `
    <span>Sahifa ${st.prod.page} / ${st.prod.pages} (Jami: ${st.prod.total})</span>
    <div class="act-row">
      <button class="btn-outline" type="button" ${st.prod.page <= 1 ? "disabled" : ""} onclick="goProdPage(${st.prod.page - 1})">← Oldingi</button>
      <button class="btn-outline" type="button" ${st.prod.page >= st.prod.pages ? "disabled" : ""} onclick="goProdPage(${st.prod.page + 1})">Keyingi →</button>
    </div>`;
}
window.goProdPage = (p) => { st.prod.page = p; loadProducts(); };
window.toggleProdStock = async (id, in_stock) => { await api(`/api/admin/products/${id}`, { method: "PATCH", body: JSON.stringify({ in_stock }) }); loadProducts(); };
window.toggleProdHidden = async (id, hidden) => { await api(`/api/admin/products/${id}`, { method: "PATCH", body: JSON.stringify({ hidden }) }); loadProducts(); };
window.toggleProdFeatured = async (id, featured) => { await api(`/api/admin/products/${id}`, { method: "PATCH", body: JSON.stringify({ featured }) }); loadProducts(); };

/* ---------------- 2 & 3. PRAYSLAR & YETKAZIB BERUVCHILAR ---------------- */
window.loadPriceMonitor = async function () {
  const d = await api("/api/v6/admin/price-monitor");
  if (!d.ok) return;
  document.getElementById("pmKpis").innerHTML = `
    <div class="kpi-card"><div class="kpi-lbl">Arzonlashgan</div><div class="kpi-val green">${d.price_drops.length}</div></div>
    <div class="kpi-card"><div class="kpi-lbl">Qimmatlashgan</div><div class="kpi-val red">${d.price_increases.length}</div></div>
    <div class="kpi-card"><div class="kpi-lbl">Yangi mahsulotlar</div><div class="kpi-val blue">${d.new_products.length}</div></div>
    <div class="kpi-card"><div class="kpi-lbl">Tugaganlar</div><div class="kpi-val accent">${d.out_of_stock.length}</div></div>
  `;
  const renderHist = (arr, cls) => arr.length
    ? arr.slice(0, 20).map((x) => `<div class="list-row"><div><b>${esc(x.product_name)}</b><div class="td-sub">${esc(x.supplier)} · ${esc(x.recorded_at.slice(0, 16))}</div></div><span class="tag ${cls}">${fmtSum(x.new_cost_uzs)} (${x.delta_pct > 0 ? "+" : ""}${x.delta_pct}%)</span></div>`).join("")
    : `<div class="hint">O‘zgarishlar yo‘q</div>`;

  document.getElementById("pmDrops").innerHTML = renderHist(d.price_drops, "green");
  document.getElementById("pmUps").innerHTML = renderHist(d.price_increases, "red");
  document.getElementById("pmNew").innerHTML = renderHist(d.new_products, "blue");
  document.getElementById("pmOut").innerHTML = renderHist(d.out_of_stock, "amber");

  document.getElementById("supStats").innerHTML = (d.suppliers || []).map((s) => `
    <div class="kpi-card"><div class="kpi-lbl">${esc(s.supplier)}</div><div class="kpi-val">${s.active_offers} ta</div><div class="kpi-sub">Sana: ${esc(s.latest_date || "—")}</div></div>
  `).join("") || `<div class="hint">Yetkazib beruvchilar sinxronlanmagan</div>`;

  document.getElementById("bestBuysTbody").innerHTML = (d.best_buys || []).length
    ? d.best_buys.map((b) => `
      <tr>
        <td><div class="td-name">${esc(b.name)}</div><div class="td-sub">${esc(b.product_id)} · ${esc(b.category)}</div></td>
        <td><span class="tag green">${esc(b.cheapest_supplier)}</span></td>
        <td><b>${fmtSum(b.min_cost_uzs)}</b></td>
        <td><span class="tag amber">−${fmtSum(b.spread_savings_uzs)}</span></td>
        <td><b style="color:var(--green)">+${fmtSum(b.potential_profit_uzs)}</b></td>
      </tr>`).join("")
    : `<tr><td colspan="5" style="text-align:center;padding:24px;color:var(--muted)">Bir nechta yetkazib beruvchida umumiy mahsulotlar hali topilmadi</td></tr>`;
};

window.uploadPricelist = async function () {
  const file = document.getElementById("plFile").files[0];
  if (!file) { toast("Fayl tanlang"); return; }
  const supplier = document.getElementById("plSupplier").value;
  const b64 = await fileToBase64(file);
  const res = await api("/api/v6/admin/upload-pricelist", {
    method: "POST",
    body: JSON.stringify({ supplier, filename: file.name, content_b64: b64 }),
  });
  const msg = document.getElementById("plUploadMsg");
  if (res.duplicate) {
    msg.textContent = "ℹ️ Takroriy fayl aniqlandi (SHA-256 hash bir xil) — qayta ishlanmadi.";
    toast("Takroriy fayl o‘tkazib yuborildi");
  } else if (res.ok) {
    msg.textContent = `✅ ${supplier}: ${res.parsed_count} ta mahsulot yuklandi!`;
    toast("Prays muvaffaqiyatli yuklandi ✅");
    loadPriceMonitor();
  } else {
    msg.textContent = `❌ Xatolik: ${res.error}`;
  }
};

/* ---------------- 4. SMART PROFIT ---------------- */
async function loadProfitConfig() {
  const d = await api("/api/v6/admin/profit");
  if (!d.ok) return;
  const c = d.config || {};
  document.getElementById("pcUsdRate").value = c.usd_rate || 12250;
  document.getElementById("pcMode").value = c.markup_mode || "percent";
  document.getElementById("pcRetailPct").value = c.retail_markup_pct ?? 10;
  document.getElementById("pcWholesalePct").value = c.wholesale_markup_pct ?? 5;
  document.getElementById("pcFixedUzs").value = c.retail_fixed_uzs ?? 250000;
  document.getElementById("pcWholesaleQty").value = c.wholesale_min_qty ?? 5;
  document.getElementById("pcMinPct").value = c.min_profit_pct ?? 4;
  document.getElementById("pcMinUzs").value = c.min_profit_uzs ?? 50000;
  document.getElementById("pcMaxDisc").value = c.max_discount_pct ?? 5;

  document.getElementById("profitRulesTbody").innerHTML = (d.rules || []).length
    ? d.rules.map((r) => `
      <tr>
        <td><span class="tag blue">${esc(r.scope_type)}</span></td>
        <td><b>${esc(r.scope_key)}</b></td>
        <td>${esc(r.markup_mode)}</td>
        <td><b>${r.markup_value}</b></td>
        <td>${r.wholesale_value ?? "—"}</td>
        <td><button class="icon-btn danger" type="button" onclick="deleteProfitRule(${r.id})">🗑</button></td>
      </tr>`).join("")
    : `<tr><td colspan="6" style="text-align:center;padding:20px;color:var(--muted)">Alohida ustama qoidalari yo‘q</td></tr>`;
}

window.deleteProfitRule = async function (id) {
  await api(`/api/v6/admin/profit/rules/${id}`, { method: "DELETE" });
  toast("Qoida o‘chirildi");
  loadProfitConfig();
};

/* ---------------- 5. MINI CRM CUSTOMERS ---------------- */
window.loadCustomers = async function () {
  const q = document.getElementById("crmSearch").value.trim();
  const cat = document.getElementById("crmCatFilter").value;
  const qs = new URLSearchParams({ q, category: cat });
  const d = await api(`/api/v6/admin/crm/customers?${qs}`);
  if (!d.ok) return;
  const cats = ["yangi", "doimiy", "ulgurji", "korporativ", "vip"];
  document.getElementById("customersTbody").innerHTML = (d.customers || []).length
    ? d.customers.map((c) => `
      <tr>
        <td><b>${esc(c.name || "Mijoz")}</b><div class="td-sub">ID: ${esc(c.telegram_id)} ${c.username ? `· @${esc(c.username)}` : ""}</div></td>
        <td>${esc(c.phone || "—")}</td>
        <td>
          <select class="select" onchange="updateCustomerCat('${esc(c.telegram_id)}', this.value)">
            ${cats.map((k) => `<option value="${k}" ${c.category === k ? "selected" : ""}>${k.toUpperCase()}</option>`).join("")}
          </select>
        </td>
        <td>So‘rovlar: <b>${(c.requested_products || []).length}</b> · Buyurtma: <b>${c.orders_count}</b></td>
        <td><b>${fmtSum(c.total_spent_uzs)}</b></td>
        <td><button class="icon-btn danger" type="button" onclick="deleteCustomer('${esc(c.telegram_id)}')">🗑 O‘chirish</button></td>
      </tr>`).join("")
    : `<tr><td colspan="6" style="text-align:center;padding:24px;color:var(--muted)">Hozircha mijozlar yo‘q</td></tr>`;
};

window.updateCustomerCat = async (tid, category) => {
  await api(`/api/v6/admin/crm/customers/${tid}`, { method: "PATCH", body: JSON.stringify({ category }) });
  toast("Mijoz toifasi yangilandi ✅");
};
window.deleteCustomer = async (tid) => {
  if (!confirm("Mijoz ma’lumotlarini butunlay o‘chirasizmi?")) return;
  await api(`/api/v6/admin/crm/customers/${tid}`, { method: "DELETE" });
  toast("Mijoz o‘chirildi");
  loadCustomers();
};

/* ---------------- 6. BUYURTMALAR ---------------- */
async function loadOrders() {
  const [ov, ma, crm] = await Promise.all([
    api("/api/admin/overview"),
    api("/api/admin/orders"),
    api("/api/v6/admin/crm/orders"),
  ]);
  const ok = ov.orders_kpi || {};
  document.getElementById("ordersKpi").innerHTML = `
    <div class="kpi-card"><div class="kpi-lbl">Mini App buyurtmalar</div><div class="kpi-val">${ok.total || 0}</div></div>
    <div class="kpi-card"><div class="kpi-lbl">CRM buyurtmalar</div><div class="kpi-val blue">${(crm.orders || []).length}</div></div>
    <div class="kpi-card"><div class="kpi-lbl">Yangi</div><div class="kpi-val accent">${ok.new || 0}</div></div>
    <div class="kpi-card"><div class="kpi-lbl">Umumiy summa</div><div class="kpi-val green">${fmtSum(ok.total_uzs || 0)}</div></div>
  `;
  const badge = document.getElementById("newOrderBadge");
  badge.textContent = String(ok.new || 0);
  badge.classList.toggle("hidden", !(ok.new > 0));

  const crmStatuses = ["yangi", "narx_hisoblandi", "tasdiqlash_kutilmoqda", "tasdiqlandi", "tayyorlanmoqda", "yetkazildi", "bekor_qilindi"];
  const maStatuses = ["new", "accepted", "delivering", "delivered", "cancelled"];

  const rows = [];
  for (const o of (crm.orders || [])) {
    rows.push(`
      <tr>
        <td><b>#${esc(o.order_no)}</b><div class="td-sub">CRM · ${esc(o.created_at.slice(0, 16))}</div></td>
        <td><b>${esc(o.customer_name)}</b><div class="td-sub">${esc(o.phone || o.telegram_id)}</div></td>
        <td>${(o.items || []).map((i) => `<div>${i.qty || 1}× ${esc(i.name)}</div>`).join("") || "—"}</td>
        <td>${esc(o.note || "—")}</td>
        <td><b>${fmtSum(o.sell_uzs)}</b><div class="td-sub" style="color:var(--green)">Foyda: +${fmtSum(o.profit_uzs)}</div></td>
        <td><select class="select" onchange="updateCrmOrderStatus(${o.id}, this.value)">${crmStatuses.map((s) => `<option value="${s}" ${o.status === s ? "selected" : ""}>${s}</option>`).join("")}</select></td>
        <td></td>
      </tr>`);
  }
  for (const o of (ma.orders || [])) {
    rows.push(`
      <tr>
        <td><b>#${esc(o.order_no)}</b><div class="td-sub">MiniApp · ${esc(o.created_at)}</div></td>
        <td><b>${esc(o.customer_name || "Mehmon")}</b><div class="td-sub">${esc(o.phone)}</div></td>
        <td>${(o.items || []).map((i) => `<div>${i.qty}× ${esc(i.name)}</div>`).join("")}</td>
        <td>${esc(o.address || "")} ${esc(o.note || "")}</td>
        <td><b>${fmtSum(o.total_uzs)}</b></td>
        <td><select class="select" onchange="updateOrderStatus(${o.id}, this.value)">${maStatuses.map((s) => `<option value="${s}" ${o.status === s ? "selected" : ""}>${s}</option>`).join("")}</select></td>
        <td><button class="icon-btn danger" type="button" onclick="deleteOrder(${o.id})">🗑</button></td>
      </tr>`);
  }
  document.getElementById("ordersTbody").innerHTML = rows.length ? rows.join("") : `<tr><td colspan="7" style="text-align:center;padding:24px;color:var(--muted)">Buyurtmalar yo‘q</td></tr>`;
}
window.updateOrderStatus = async (id, status) => { await api(`/api/admin/orders/${id}`, { method: "PATCH", body: JSON.stringify({ status }) }); toast("Saqlandi ✅"); };
window.updateCrmOrderStatus = async (id, status) => { await api(`/api/v6/admin/crm/orders/${id}`, { method: "PATCH", body: JSON.stringify({ status, customer_confirmed: true }) }); toast("CRM holati yangilandi ✅"); };
window.deleteOrder = async (id) => { if (confirm("O‘chirasizmi?")) { await api(`/api/admin/orders/${id}`, { method: "DELETE" }); loadOrders(); } };

/* ---------------- 7. TENDERLAR ---------------- */
async function loadTenders() {
  const d = await api("/api/v6/admin/tenders");
  if (!d.ok) return;
  document.getElementById("tendersTbody").innerHTML = (d.tenders || []).length
    ? d.tenders.map((t) => `
      <tr>
        <td>#${t.id}</td>
        <td><b>${esc(t.title)}</b><div class="td-sub">${esc(t.created_at.slice(0, 16))}</div></td>
        <td>${t.items_count} ta</td>
        <td><span class="tag green">✅ ${t.matched_full}</span> <span class="tag amber">⚠️ ${t.matched_partial}</span> <span class="tag red">❌ ${t.unmatched}</span></td>
        <td><b>${fmtSum(t.total_uzs)}</b></td>
        <td>
          <div class="act-row">
            <button class="icon-btn" type="button" onclick="downloadTender(${t.id}, 'xlsx')">Excel</button>
            <button class="icon-btn" type="button" onclick="downloadTender(${t.id}, 'docx')">Word</button>
            <button class="icon-btn" type="button" onclick="downloadTender(${t.id}, 'pdf')">PDF</button>
          </div>
        </td>
      </tr>`).join("")
    : `<tr><td colspan="6" style="text-align:center;padding:24px;color:var(--muted)">Hozircha tender tahlillari yo‘q</td></tr>`;
}

window.runTenderAnalysis = async function () {
  const title = document.getElementById("tdTitle").value.trim() || "DELCOM Tender";
  const file = document.getElementById("tdFile").files[0];
  const text = document.getElementById("tdText").value.trim();
  const payload = { title };
  if (file) {
    payload.filename = file.name;
    payload.content_b64 = await fileToBase64(file);
  } else if (text) {
    payload.text = text;
  } else {
    toast("Matn kiriting yoki fayl yuklang");
    return;
  }
  const res = await api("/api/v6/admin/tenders", { method: "POST", body: JSON.stringify(payload) });
  if (!res.ok) { toast(res.error || "Xatolik"); return; }
  const t = res.tender;
  const box = document.getElementById("tenderResultBox");
  box.classList.remove("hidden");
  box.innerHTML = `
    <div class="panel-head">
      <h3>Natija: ${esc(t.title)} — <b>${fmtSum(t.total_uzs)}</b></h3>
      <div class="act-row">
        <button class="btn-outline" type="button" onclick="downloadTender(${t.id}, 'xlsx')">⬇ Excel</button>
        <button class="btn-outline" type="button" onclick="downloadTender(${t.id}, 'docx')">⬇ Word</button>
        <button class="btn-outline" type="button" onclick="downloadTender(${t.id}, 'pdf')">⬇ PDF</button>
      </div>
    </div>
    <div class="table-wrap"><table class="data-table">
      <thead><tr><th>№</th><th>So‘ralgan</th><th>Soni</th><th>Taklif modeli</th><th>Moslik</th><th>Jami (so‘m)</th><th>Ostatka</th></tr></thead>
      <tbody>${(t.rows || []).map((r) => `
        <tr>
          <td>${r.no}</td><td>${esc(r.requested_product)}<div class="td-sub">${esc(r.mandatory_params)}</div></td><td>${r.qty}</td>
          <td><b>${esc(r.proposed_model)}</b><div class="td-sub">${esc(r.actual_params)}</div></td>
          <td><span class="tag ${r.compliance_status.includes("To'liq") || r.compliance_status.includes("yuqori") ? "green" : (r.compliance_status === "Mos emas" ? "red" : "amber")}">${esc(r.compliance_status)}</span></td>
          <td><b>${fmtSum(r.line_total_uzs)}</b></td><td>${esc(r.stock_status)}</td>
        </tr>`).join("")}</tbody>
    </table></div>`;
  loadTenders();
  toast("Tender tahlili tayyor ✅");
};

window.downloadTender = async function (id, fmt) {
  const headers = st.pin ? { "X-Admin-Pin": st.pin } : {};
  const res = await fetch(`/api/v6/admin/tenders/${id}/export/${fmt}`, { headers });
  const blob = await res.blob();
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `delcom_tender_${id}.${fmt}`;
  a.click();
};

/* ---------------- 8. MAHSULOT KARTOCHKALARI ---------------- */
async function loadCards() {
  const d = await api("/api/v6/admin/cards");
  if (!d.ok) return;
  document.getElementById("cardsGrid").innerHTML = (d.cards || []).length
    ? d.cards.map((c) => `
      <div class="pcard-item">
        <img src="/api/v6/cards/${esc(c.product_id)}.png" alt="${esc(c.product_name)}" loading="lazy" />
        <div class="pcard-meta">
          <div class="pcard-name">${esc(c.product_name)}</div>
          <div class="pcard-price">${fmtSum(c.price_uzs)}</div>
          <div class="td-sub">${esc(c.product_id)}</div>
        </div>
      </div>`).join("")
    : `<div class="hint">Hozircha tayyor kartochkalar yo‘q — yuqoridagi tugma orqali yarating.</div>`;
}

window.generateCardsBatch = async function () {
  toast("Kartochkalar yaratilmoqda...");
  const d = await api("/api/v6/admin/cards/generate", { method: "POST", body: JSON.stringify({ limit: 12 }) });
  if (d.ok) { toast(`${d.generated} ta kartochka tayyor ✅`); loadCards(); }
};

/* ---------------- 9. REKLAMA (SMART MARKETING) ---------------- */
async function loadMarketing() {
  const d = await api("/api/v6/admin/marketing/drafts");
  if (!d.ok) return;
  document.getElementById("marketingDraftsList").innerHTML = (d.drafts || []).length
    ? d.drafts.map((x) => `
      <div class="card">
        <div class="panel-head" style="margin-bottom:6px">
          <div><b>${esc(x.title)}</b> <span class="tag ${x.status === "published" ? "green" : (x.status === "approved" ? "blue" : "amber")}">${esc(x.status.toUpperCase())}</span></div>
          <div class="act-row">
            ${x.status === "draft" ? `<button class="btn-primary" type="button" onclick="approveDraft(${x.id})">✅ Tasdiqlash</button>` : ""}
            ${x.status === "approved" ? `<button class="btn-primary" type="button" onclick="publishDraft(${x.id})">🚀 Kanalga joylash</button>` : ""}
            ${x.status !== "published" ? `<button class="icon-btn danger" type="button" onclick="rejectDraft(${x.id})">Rad etish</button>` : ""}
          </div>
        </div>
        <pre class="draft-pre">${esc(x.content)}</pre>
      </div>`).join("")
    : `<div class="hint">Hozircha reklama qoralamalari yo‘q</div>`;
}
window.createMarketingDraft = async () => {
  await api("/api/v6/admin/marketing/drafts", { method: "POST", body: JSON.stringify({ kind: document.getElementById("mkKind").value, title: document.getElementById("mkTitle").value }) });
  toast("Qoralama yaratildi (tasdiqlash kutilmoqda)");
  loadMarketing();
};
window.approveDraft = async (id) => { await api(`/api/v6/admin/marketing/drafts/${id}/approve`, { method: "POST" }); toast("Tasdiqlandi ✅"); loadMarketing(); };
window.rejectDraft = async (id) => { await api(`/api/v6/admin/marketing/drafts/${id}/reject`, { method: "POST" }); toast("Rad etildi"); loadMarketing(); };
window.publishDraft = async (id) => {
  const r = await api(`/api/v6/admin/marketing/drafts/${id}/publish`, { method: "POST" });
  toast(r.ok ? "Kanalga joylandi ✅" : (r.error || "Xatolik"));
  loadMarketing();
};
window.downloadMarketingFile = async (kind) => {
  const headers = st.pin ? { "X-Admin-Pin": st.pin } : {};
  const res = await fetch(`/api/v6/admin/marketing/export/${kind}`, { headers });
  const blob = await res.blob();
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = kind === "wholesale_xlsx" ? "delcom_ulgurji_prays.xlsx" : "delcom_rasmli_katalog.xlsx";
  a.click();
};

/* ---------------- 10. FOYDA HISOBOTI ---------------- */
window.loadProfitReport = async function () {
  const d = await api("/api/v6/admin/profit");
  if (!d.ok) return;
  const p = d.profit_today || {};
  const c = d.crm_kpis || {};
  document.getElementById("profitReportKpis").innerHTML = `
    <div class="kpi-card"><div class="kpi-lbl">Haqiqiy tasdiqlangan foyda</div><div class="kpi-val green">${fmtSum(c.real_profit_uzs)}</div><div class="kpi-sub">Savdo: ${fmtSum(c.confirmed_sales_uzs)}</div></div>
    <div class="kpi-card"><div class="kpi-lbl">Bugungi potensial foyda</div><div class="kpi-val accent">${fmtSum(p.profit_uzs)}</div><div class="kpi-sub">${p.quotes_count || 0} ta hisob-kitob</div></div>
    <div class="kpi-card"><div class="kpi-lbl">Bugungi potensial sotuv</div><div class="kpi-val">${fmtSum(p.sell_uzs)}</div><div class="kpi-sub">Tannarx: ${fmtSum(p.cost_uzs)}</div></div>
    <div class="kpi-card"><div class="kpi-lbl">O‘rtacha marja</div><div class="kpi-val blue">${p.avg_margin_pct || 0}%</div></div>
  `;
};

/* ---------------- 11. TALAB MONITORINGI ---------------- */
async function loadDemand() {
  const d = await api("/api/v6/admin/demand");
  if (!d.ok) return;
  document.getElementById("demandTbody").innerHTML = (d.all || []).length
    ? d.all.map((x) => `
      <tr>
        <td><b>${esc(x.display_query)}</b>${x.matched_product_name ? `<div class="td-sub">Topildi: ${esc(x.matched_product_name)}</div>` : ""}</td>
        <td><span class="tag">${esc(x.category)}</span></td>
        <td><b>${x.request_count}×</b></td>
        <td>${x.unique_customers} mijoz</td>
        <td><span class="tag ${x.status === "open" ? "amber" : "green"}">${esc(x.status)}</span></td>
        <td>${x.request_count >= 3 ? "Omborga olib kelish foydali 🔥" : "Kuzatuvda"}</td>
      </tr>`).join("")
    : `<tr><td colspan="6" style="text-align:center;padding:24px;color:var(--muted)">Topilmagan mahsulotlar ro‘yxati bo‘sh</td></tr>`;
}
window.checkDemandRestock = async () => {
  const r = await api("/api/v6/admin/demand/check", { method: "POST" });
  toast(`Tekshirildi: ${(r.matched || []).length} ta mahsulot topildi!`);
  loadDemand();
};

/* ---------------- 12. BOT NAZORATI (SELF-HEALING) ---------------- */
async function loadBotControl() {
  const [sys, bkps, logs] = await Promise.all([
    api("/api/v6/admin/system/health"),
    api("/api/v6/admin/system/backups"),
    api("/api/v6/admin/system/logs?limit=40"),
  ]);
  const h = sys.health || {};
  const a = sys.ai_stats || {};
  const lim = a.limits || {};
  document.getElementById("sysHealthKpis").innerHTML = `
    <div class="kpi-card"><div class="kpi-lbl">Tizim holati</div><div class="kpi-val ${h.status === "healthy" ? "green" : "red"}">${(h.status || "OK").toUpperCase()}</div></div>
    <div class="kpi-card"><div class="kpi-lbl">RAM sarfi</div><div class="kpi-val">${h.memory_rss_mb || 0} MB</div><div class="kpi-sub">Limit: 1000 MB</div></div>
    <div class="kpi-card"><div class="kpi-lbl">Zero-Token ulushi</div><div class="kpi-val green">${a.all_zero_token_pct || 100}%</div><div class="kpi-sub">Jami so‘rov: ${a.all_requests || 0}</div></div>
    <div class="kpi-card"><div class="kpi-lbl">O‘rtacha javob</div><div class="kpi-val blue">${a.all_avg_latency_ms || 0} ms</div></div>
  `;
  document.getElementById("alDayTok").value = lim.daily_token_limit ?? 50000;
  document.getElementById("alMonTok").value = lim.monthly_token_limit ?? 1000000;
  document.getElementById("alDayUsd").value = lim.daily_cost_limit_usd ?? 1.0;
  document.getElementById("alMonUsd").value = lim.monthly_cost_limit_usd ?? 15.0;
  document.getElementById("alEnabled").checked = Boolean(lim.ai_enabled);

  document.getElementById("backupsList").innerHTML = (bkps.backups || []).length
    ? bkps.backups.map((b) => `
      <div class="list-row">
        <div><b>${esc(b.backup_id)}</b><div class="td-sub">${esc(b.note)} · ${Math.round((b.size_bytes || 0) / 1024)} KB · ${esc(b.created_at.slice(0, 16))}</div></div>
        <button class="icon-btn" type="button" onclick="rollbackBackup('${esc(b.backup_id)}')">↩ Rollback</button>
      </div>`).join("")
    : `<div class="hint">Backup mavjud emas</div>`;

  document.getElementById("sysLogsBox").innerHTML = (logs.logs || []).length
    ? logs.logs.map((l) => `<div class="list-row"><div><span class="tag ${l.level === "ERROR" ? "red" : "blue"}">${esc(l.level)}</span> <b>${esc(l.module)}</b>: ${esc(l.message)}</div><span class="td-sub">${esc(l.created_at.slice(11, 19))}</span></div>`).join("")
    : `<div class="hint">Loglar toza ✅</div>`;
}
window.createManualBackup = async () => {
  await api("/api/v6/admin/system/backups", { method: "POST", body: JSON.stringify({ note: "manual_panel" }) });
  toast("Backup yaratildi ✅");
  loadBotControl();
};
window.rollbackBackup = async (bid) => {
  if (!confirm(`${bid} zaxira nusxasiga qaytishni tasdiqlaysizmi?`)) return;
  const r = await api("/api/v6/admin/system/rollback", { method: "POST", body: JSON.stringify({ backup_id: bid }) });
  toast(r.ok ? "Rollback bajarildi ✅" : (r.error || "Xato"));
};

/* ---------------- 13. SETTINGS & PRODUCT MODAL ---------------- */
async function loadSettings() {
  const d = await api("/api/admin/settings");
  if (!d.ok) return;
  const s = d.settings;
  document.getElementById("setUsdRate").value = s.usd_rate || 12250;
  document.getElementById("setMarkup").value = s.markup_percent ?? 10;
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
  document.getElementById("pinStatusNote").textContent = s.admin_pin_set ? "PIN o‘rnatilgan ✅" : "PIN o‘rnatilmagan";
  document.getElementById("botTokenNote").textContent = s.tg_bot_token_set ? "Bot token saqlangan ✅" : "Kiritilmagan";
}

window.openEditProduct = (p) => {
  document.getElementById("pmId").value = p.id;
  document.getElementById("prodModalTitle").textContent = `Tahrirlash: ${p.name.slice(0, 36)}`;
  const isC = Boolean(p.is_custom);
  document.getElementById("pmNameRow").classList.toggle("hidden", !isC);
  document.getElementById("pmBrandRow").classList.toggle("hidden", !isC);
  document.getElementById("pmName").required = isC;
  document.getElementById("pmPriceUsd").required = isC;
  document.getElementById("pmName").value = p.name || "";
  document.getElementById("pmBrand").value = p.brand || "";
  document.getElementById("pmCategory").value = p.category || "other";
  document.getElementById("pmPriceUsd").value = isC ? p.price_usd : "";
  document.getElementById("pmOldUzs").value = p.old_price_uzs || "";
  document.getElementById("pmBadge").value = p.badge || "";
  document.getElementById("pmInStock").checked = Boolean(p.in_stock);
  document.getElementById("pmFeatured").checked = Boolean(p.featured);
  document.getElementById("pmDesc").value = p.description || "";
  document.getElementById("prodModal").classList.remove("hidden");
};
window.closeProdModal = () => document.getElementById("prodModal").classList.add("hidden");

async function triggerSync() {
  toast("Bazalar yangilanmoqda...");
  try {
    const r = await api("/api/admin/sync", { method: "POST" });
    toast(r.ok ? `Baza yangilandi: ${r.counts?.total || 0} ta ✅` : (r.error || "Xato"));
    if (st.tab === "dashboard") loadDashboard();
  } catch (e) { toast("Sinxronlashda xato"); }
}

document.addEventListener("DOMContentLoaded", async () => {
  document.querySelectorAll(".sb-item").forEach((b) => b.addEventListener("click", () => switchTab(b.dataset.tab)));
  document.getElementById("menuToggleBtn").addEventListener("click", () => {
    document.getElementById("sidebar").classList.add("open");
    document.getElementById("sidebarBackdrop").classList.remove("hidden");
  });
  document.getElementById("closeDrawerBtn").addEventListener("click", closeDrawer);
  document.getElementById("sidebarBackdrop").addEventListener("click", closeDrawer);
  document.getElementById("syncBtn").addEventListener("click", triggerSync);
  document.getElementById("mobileSyncBtn").addEventListener("click", triggerSync);
  document.getElementById("refreshOrdersBtn").addEventListener("click", loadOrders);

  document.getElementById("addProductBtn").addEventListener("click", () => {
    document.getElementById("pmId").value = "";
    document.getElementById("prodModalTitle").textContent = "+ Yangi mahsulot";
    document.getElementById("pmNameRow").classList.remove("hidden");
    document.getElementById("pmBrandRow").classList.remove("hidden");
    document.getElementById("pmName").required = true;
    document.getElementById("pmPriceUsd").required = true;
    document.getElementById("prodForm").reset();
    document.getElementById("pmInStock").checked = true;
    document.getElementById("prodModal").classList.remove("hidden");
  });

  document.getElementById("prodForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const id = document.getElementById("pmId").value;
    const payload = {
      name: document.getElementById("pmName").value.trim(),
      brand: document.getElementById("pmBrand").value.trim(),
      category: document.getElementById("pmCategory").value,
      custom_category: document.getElementById("pmCategory").value,
      price_usd: document.getElementById("pmPriceUsd").value ? Number(document.getElementById("pmPriceUsd").value) : null,
      custom_price_usd: document.getElementById("pmPriceUsd").value ? Number(document.getElementById("pmPriceUsd").value) : null,
      old_price_uzs: document.getElementById("pmOldUzs").value ? Number(document.getElementById("pmOldUzs").value) : null,
      badge: document.getElementById("pmBadge").value,
      in_stock: document.getElementById("pmInStock").checked,
      featured: document.getElementById("pmFeatured").checked,
      description: document.getElementById("pmDesc").value.trim(),
    };
    if (id) await api(`/api/admin/products/${id}`, { method: "PATCH", body: JSON.stringify(payload) });
    else await api("/api/admin/products", { method: "POST", body: JSON.stringify(payload) });
    closeProdModal();
    toast("Mahsulot saqlandi ✅");
    loadProducts();
  });

  document.getElementById("profitConfigForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    await api("/api/v6/admin/profit/config", {
      method: "PATCH",
      body: JSON.stringify({
        usd_rate: Number(document.getElementById("pcUsdRate").value),
        markup_mode: document.getElementById("pcMode").value,
        retail_markup_pct: Number(document.getElementById("pcRetailPct").value),
        wholesale_markup_pct: Number(document.getElementById("pcWholesalePct").value),
        retail_fixed_uzs: Number(document.getElementById("pcFixedUzs").value),
        wholesale_min_qty: Number(document.getElementById("pcWholesaleQty").value),
        min_profit_pct: Number(document.getElementById("pcMinPct").value),
        min_profit_uzs: Number(document.getElementById("pcMinUzs").value),
        max_discount_pct: Number(document.getElementById("pcMaxDisc").value),
      }),
    });
    toast("Smart Profit qoidalari saqlandi ✅");
  });

  document.getElementById("profitRuleForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    await api("/api/v6/admin/profit/rules", {
      method: "POST",
      body: JSON.stringify({
        scope_type: document.getElementById("prScopeType").value,
        scope_key: document.getElementById("prScopeKey").value.trim(),
        markup_mode: document.getElementById("prMode").value,
        markup_value: Number(document.getElementById("prVal").value),
        wholesale_value: document.getElementById("prWsVal").value ? Number(document.getElementById("prWsVal").value) : null,
      }),
    });
    document.getElementById("prScopeKey").value = "";
    toast("Qoida qo‘shildi ✅");
    loadProfitConfig();
  });

  document.getElementById("aiLimitsForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    await api("/api/v6/admin/system/ai-limits", {
      method: "PATCH",
      body: JSON.stringify({
        daily_token_limit: Number(document.getElementById("alDayTok").value),
        monthly_token_limit: Number(document.getElementById("alMonTok").value),
        daily_cost_limit_usd: Number(document.getElementById("alDayUsd").value),
        monthly_cost_limit_usd: Number(document.getElementById("alMonUsd").value),
        ai_enabled: document.getElementById("alEnabled").checked,
      }),
    });
    toast("AI limitlari saqlandi ✅");
  });

  document.getElementById("settingsForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    await api("/api/admin/settings", {
      method: "PATCH",
      body: JSON.stringify({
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
        installment_markup_pct: Number(document.getElementById("setInstPct").value || 24),
        admin_pin: document.getElementById("setAdminPin").value.trim() || null,
        tg_bot_token: document.getElementById("setBotToken").value.trim() || null,
        admin_chat_id: document.getElementById("setAdminChatId").value.trim(),
      }),
    });
    document.getElementById("setAdminPin").value = "";
    document.getElementById("setBotToken").value = "";
    toast("Sozlamalar saqlandi ✅");
    loadSettings();
  });

  let timer;
  document.getElementById("prodSearch").addEventListener("input", (e) => {
    clearTimeout(timer);
    timer = setTimeout(() => { st.prod.q = e.target.value.trim(); st.prod.page = 1; loadProducts(); }, 250);
  });
  ["prodCatFilter", "prodSourceFilter", "prodStockFilter"].forEach((id) => {
    document.getElementById(id).addEventListener("change", () => {
      st.prod.category = document.getElementById("prodCatFilter").value;
      st.prod.source = document.getElementById("prodSourceFilter").value;
      st.prod.stock = document.getElementById("prodStockFilter").value;
      st.prod.page = 1;
      loadProducts();
    });
  });
  document.getElementById("crmSearch").addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(loadCustomers, 250); });
  document.getElementById("crmCatFilter").addEventListener("change", loadCustomers);

  document.getElementById("pinForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const entered = document.getElementById("pinInput").value.trim();
    const res = await fetch("/api/admin/login", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ pin: entered }) }).then((r) => r.json());
    if (res.ok) {
      st.pin = entered;
      sessionStorage.setItem("ad_admin_pin", entered);
      document.getElementById("pinOverlay").classList.add("hidden");
      loadDashboard();
    } else {
      const err = document.getElementById("pinErr");
      err.textContent = res.error || "PIN noto‘g‘ri";
      err.classList.remove("hidden");
    }
  });

  // Auth check & boot
  const auth = await fetch("/api/admin/auth-status", { headers: st.pin ? { "X-Admin-Pin": st.pin } : {} }).then((r) => r.json());
  if (auth.pin_required && !auth.authorized) {
    document.getElementById("pinOverlay").classList.remove("hidden");
  } else {
    loadDashboard();
  }
});
