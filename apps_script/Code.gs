/**
 * Delcom Price Agent — Avtomatik Kompyuter Jihozlari Narx Boti
 *
 * Manbalar:
 *   1. Telegram @delcomuz kanali (https://t.me/s/delcomuz)
 *   2. Age Computers (Google Drive: "Price of Age Computers.xlsx" + @agecomputer kanali)
 *   3. FortPro ostatka (Gmail: from:buzzshop@list.ru subject:"Остатки FortPro", USD va UZS CSV)
 *
 * Imkoniyatlar:
 *   - Google Sheets ("Delcom Price Agent") ichida bazani har soat avtomatik yangilaydi
 *   - Mijozlarga FAQAT ustama qo'shilgan tayyor narxni chiqaradi (manba nomlari yashiriladi)
 *   - Telegram Business Bot (Premium akkaunt lichkasi, 100% serversiz) VA
 *     Python Telethon Userbot (oddiy shaxsiy akkaunt uchun Web App API) bilan ishlaydi
 */

const CONFIG = {
  SPREADSHEET_ID: '1-C4jtCe_xbo5fntKAl4PPNY9EaS-4r1cRW1eJDLKHmk',
  SHEET_PRODUCTS: 'Products',
  SHEET_SUPPLIERS: 'Suppliers',
  SHEET_IMPORT_LOG: 'Import_Log',
  SHEET_SETTINGS: 'Settings',
  SHEET_ORDERS: 'Orders',

  DELCOM_CHANNEL: 'delcomuz',
  AGE_CHANNEL: 'agecomputer',
  AGE_DRIVE_QUERY: "title contains 'Price of Age Computers' and trashed = false",
  FORTPRO_GMAIL_QUERY: 'from:buzzshop@list.ru subject:"Остатки FortPro" has:attachment',

  DELCOM_MAX_PAGES: 12,
  AGE_CHANNEL_MAX_PAGES: 6,
  MAX_RESULTS_PER_REPLY: 5,
  CACHE_TTL_SECONDS: 300,
};

// ============================================================================
// 1. GOOGLE SHEETS MENU & SETUP
// ============================================================================

function onOpen() {
  SpreadsheetApp.getUi()
    .createMenu('🤖 Delcom Narx Bot')
    .addItem('🔄 Barcha bazalarni yangilash', 'syncAllSources')
    .addItem('⏰ Avto-yangilashni yoqish (har 1 soat)', 'setupHourlyTrigger')
    .addItem('🔑 API kalitini ko\'rish / yaratish', 'showOrCreateApiSecret')
    .addItem('🧪 Qidiruvni test qilish', 'testSearchDialog')
    .addItem('🔗 Telegram Webhook ulash (Business/Bot)', 'setupTelegramWebhookDialog')
    .addToUi();
}

function getSpreadsheet_() {
  try {
    const active = SpreadsheetApp.getActiveSpreadsheet();
    if (active) return active;
  } catch (e) {}
  const propId = PropertiesService.getScriptProperties().getProperty('SPREADSHEET_ID');
  return SpreadsheetApp.openById((propId || '').trim() || CONFIG.SPREADSHEET_ID);
}

function timingSafeEqual_(a, b) {
  const s1 = String(a || '');
  const s2 = String(b || '');
  const maxLen = Math.max(s1.length, s2.length);
  let diff = s1.length ^ s2.length;
  for (let i = 0; i < maxLen; i++) {
    diff |= (s1.charCodeAt(i) || 0) ^ (s2.charCodeAt(i) || 0);
  }
  return diff === 0 && s1.length > 0;
}

function setupHourlyTrigger() {
  const triggers = ScriptApp.getProjectTriggers();
  triggers.forEach((t) => {
    if (t.getHandlerFunction() === 'syncAllSources') {
      ScriptApp.deleteTrigger(t);
    }
  });
  ScriptApp.newTrigger('syncAllSources').timeBased().everyHours(1).create();
  try {
    SpreadsheetApp.getUi().alert('✅ Tayyor! Bazalar har 1 soatda avtomatik yangilanadi.');
  } catch (e) {
    Logger.log('Hourly trigger installed.');
  }
}

function getOrCreateApiSecret_() {
  const props = PropertiesService.getScriptProperties();
  let secret = props.getProperty('API_SECRET');
  if (!secret) {
    secret = Utilities.getUuid().replace(/-/g, '');
    props.setProperty('API_SECRET', secret);
  }
  return secret;
}

function getOrCreateWebhookSecret_() {
  const props = PropertiesService.getScriptProperties();
  let secret = props.getProperty('TELEGRAM_WEBHOOK_SECRET');
  if (!secret) {
    secret = Utilities.getUuid().replace(/-/g, '');
    props.setProperty('TELEGRAM_WEBHOOK_SECRET', secret);
  }
  return secret;
}

function showOrCreateApiSecret() {
  const secret = getOrCreateApiSecret_();
  const webAppUrl = ScriptApp.getService().getUrl() || '(Avval Deploy -> Web app qiling)';
  SpreadsheetApp.getUi().alert(
    '🔑 Userbot ulash ma\'lumotlari:\n\n' +
    'APPS_SCRIPT_URL:\n' + webAppUrl + '\n\n' +
    'APPS_SCRIPT_API_KEY:\n' + secret + '\n\n' +
    'Shu ikki qiymatni userbot/.env fayliga yozing.'
  );
}

function testSearchDialog() {
  const ui = SpreadsheetApp.getUi();
  const resp = ui.prompt('🧪 Qidiruv testi', 'Mijoz xabarini kiriting (masalan: "i5 12400f narxi qancha"):', ui.ButtonSet.OK_CANCEL);
  if (resp.getSelectedButton() !== ui.Button.OK) return;
  const result = handlePriceQuery_(resp.getResponseText());
  ui.alert(
    'Natija (javob yuboriladimi: ' + (result.should_reply ? 'HA' : 'YO\'Q') + '):\n\n' +
    (result.reply || '(Avto-javob yuborilmaydi — oddiy suhbat deb topildi)')
  );
}

function setupTelegramWebhookDialog() {
  const ui = SpreadsheetApp.getUi();
  const props = PropertiesService.getScriptProperties();
  const webAppUrl = ScriptApp.getService().getUrl();
  if (!webAppUrl) {
    ui.alert('⚠️ Avval yuqoridagi "Deploy -> New deployment -> Web app" orqali deploy qiling!');
    return;
  }
  const resp = ui.prompt('🔗 Telegram Bot Token', '@BotFather dan olingan bot tokenini kiriting:', ui.ButtonSet.OK_CANCEL);
  if (resp.getSelectedButton() !== ui.Button.OK) return;
  const token = resp.getResponseText().trim();
  if (!token) return;

  props.setProperty('TELEGRAM_BOT_TOKEN', token);
  const whSecret = getOrCreateWebhookSecret_();
  const sep = webAppUrl.indexOf('?') === -1 ? '?' : '&';
  const securedWebhookUrl = webAppUrl + sep + 'wh_secret=' + encodeURIComponent(whSecret);
  const url = 'https://api.telegram.org/bot' + token + '/setWebhook';
  const res = UrlFetchApp.fetch(url, {
    method: 'post',
    contentType: 'application/json',
    payload: JSON.stringify({
      url: securedWebhookUrl,
      secret_token: whSecret,
      allowed_updates: ['message', 'business_message', 'edited_business_message'],
    }),
    muteHttpExceptions: true,
  });
  ui.alert('Telegram javobi:\n' + res.getContentText());
}

// ============================================================================
// 2. SETTINGS & SUPPLIERS READER
// ============================================================================

function getSettings_() {
  const defaults = {
    markupPercent: 10,
    usdRate: 12900,
    currencyDisplay: 'Ikkalasi', // USD | UZS | Ikkalasi
    showSource: false,
    autoReplyEnabled: true,
    notFoundBehavior: 'Taxmin qilinmasin',
    minScore: 0.55,
    replyOnNotFound: false, // Userbot uchun false — begona xabarlarga ortiqcha javob bermaydi
  };

  const ss = getSpreadsheet_();
  const sheet = ss.getSheetByName(CONFIG.SHEET_SETTINGS);
  if (!sheet) return defaults;

  const rows = sheet.getDataRange().getValues();
  for (let i = 1; i < rows.length; i++) {
    const key = String(rows[i][0] || '').trim().toLowerCase();
    const val = String(rows[i][1] || '').trim();
    if (!key) continue;

    if (key === 'ustama (%)' || key === 'ustama foizi') {
      const n = parseFloat(val.replace('%', '').replace(',', '.'));
      if (!isNaN(n) && n >= 0 && n <= 300) defaults.markupPercent = n;
    } else if (key === 'usd kursi (uzs)' || key === 'dollar kursi') {
      const n = parseFloat(val.replace(/[^\d.,]/g, '').replace(',', '.'));
      if (!isNaN(n) && n > 1000) defaults.usdRate = n;
    } else if (key === "valyuta ko'rsatish" || key === 'valyuta') {
      if (val) defaults.currencyDisplay = val;
    } else if (key === "manba ko'rsatish") {
      defaults.showSource = /^(on|ha|yes|true|1)$/i.test(val);
    } else if (key === 'avto-javob holati' || key === 'avto-javob') {
      defaults.autoReplyEnabled = !/^(off|yo'q|no|false|0)$/i.test(val);
    } else if (key === 'topilmagan narx') {
      defaults.notFoundBehavior = val;
    } else if (key === 'topilmasa javob berish') {
      defaults.replyOnNotFound = /^(on|ha|yes|true|1)$/i.test(val);
    }
  }
  return defaults;
}

function getSupplierPriorities_() {
  const map = {
    delcom: 1,
    'age computers': 2,
    fortpro: 3,
    boshqa: 3,
  };
  const ss = getSpreadsheet_();
  const sheet = ss.getSheetByName(CONFIG.SHEET_SUPPLIERS);
  if (!sheet) return map;

  const rows = sheet.getDataRange().getValues();
  for (let i = 1; i < rows.length; i++) {
    const name = String(rows[i][0] || '').trim().toLowerCase();
    const prio = parseFloat(rows[i][1]);
    if (name && !isNaN(prio)) {
      map[name] = prio;
    }
  }
  return map;
}

// ============================================================================
// 3. DATA SYNCHRONIZATION (DELCOM + AGE + FORTPRO)
// ============================================================================

function syncAllSources() {
  const ss = getSpreadsheet_();
  const nowStr = Utilities.formatDate(new Date(), 'Asia/Tashkent', 'yyyy-MM-dd HH:mm');
  const importId = 'IMP-' + Utilities.formatDate(new Date(), 'Asia/Tashkent', 'yyyyMMdd-HHmmss');

  const prodSheet = ss.getSheetByName(CONFIG.SHEET_PRODUCTS);
  const existingBySource = {};
  if (prodSheet && prodSheet.getLastRow() > 1) {
    const existingRows = prodSheet.getRange(2, 1, prodSheet.getLastRow() - 1, 14).getValues();
    for (let i = 0; i < existingRows.length; i++) {
      const srcKey = String(existingRows[i][8] || '').trim().toLowerCase();
      if (!srcKey) continue;
      if (!existingBySource[srcKey]) existingBySource[srcKey] = [];
      existingBySource[srcKey].push(existingRows[i]);
    }
  }

  const allProducts = [];
  const logs = [];
  const failedSources = [];

  // 1) Delcom Telegram (@delcomuz)
  try {
    const delcomItems = syncDelcomChannel_(importId);
    allProducts.push.apply(allProducts, delcomItems);
    logs.push([importId, 'Delcom', 'https://t.me/' + CONFIG.DELCOM_CHANNEL, nowStr, '', delcomItems.length, 'OK', '']);
  } catch (e) {
    failedSources.push('delcom');
    const prev = existingBySource['delcom'] || [];
    allProducts.push.apply(allProducts, prev);
    logs.push([importId, 'Delcom', 'https://t.me/' + CONFIG.DELCOM_CHANNEL, nowStr, '', prev.length, 'ERROR', String(e)]);
  }

  // 2) Age Computers (Google Drive Excel + @agecomputer Telegram)
  try {
    const ageRes = syncAgeComputers_(importId);
    allProducts.push.apply(allProducts, ageRes.items);
    logs.push([importId, 'Age Computers', ageRes.sourceLabel, nowStr, '', ageRes.items.length, 'OK', '']);
  } catch (e) {
    failedSources.push('age computers');
    const prev = existingBySource['age computers'] || [];
    allProducts.push.apply(allProducts, prev);
    logs.push([importId, 'Age Computers', 'Price of Age Computers.xlsx', nowStr, '', prev.length, 'ERROR', String(e)]);
  }

  // 3) FortPro Gmail (USD + UZS CSV)
  try {
    const fpRes = syncFortProGmail_(importId);
    allProducts.push.apply(allProducts, fpRes.items);
    logs.push([importId, 'FortPro', fpRes.sourceLabel, nowStr, '', fpRes.items.length, 'OK', '']);
  } catch (e) {
    failedSources.push('fortpro');
    const prev = existingBySource['fortpro'] || [];
    allProducts.push.apply(allProducts, prev);
    logs.push([importId, 'FortPro', 'Gmail: Остатки FortPro', nowStr, '', prev.length, 'ERROR', String(e)]);
  }

  // Write Products sheet (preserving row 1 header and failed sources' prior rows)
  if (prodSheet && allProducts.length > 0) {
    const neededRows = allProducts.length + 1;
    if (prodSheet.getMaxRows() < neededRows) {
      prodSheet.insertRowsAfter(prodSheet.getMaxRows(), neededRows - prodSheet.getMaxRows());
    }
    const lastRow = prodSheet.getLastRow();
    if (lastRow > 1) {
      prodSheet.getRange(2, 1, lastRow - 1, 14).clearContent();
    }
    prodSheet.getRange(2, 1, allProducts.length, 14).setValues(allProducts);
  }

  // Append Import_Log
  const logSheet = ss.getSheetByName(CONFIG.SHEET_IMPORT_LOG);
  if (logSheet && logs.length > 0) {
    const startRow = Math.max(logSheet.getLastRow() + 1, 2);
    logSheet.getRange(startRow, 1, logs.length, 8).setValues(logs);
  }

  // Bust search cache (legacy key + chunked V2 cache)
  invalidateProductsCache_();

  Logger.log('Sync complete: ' + allProducts.length + ' products (failed sources: ' + failedSources.length + ').');
  return { ok: failedSources.length < 3, total: allProducts.length, failed_sources: failedSources, logs: logs };
}

// --- 3A. Delcom Telegram Channel Parser ---
function syncDelcomChannel_(importId) {
  const posts = scrapeTelegramChannel_(CONFIG.DELCOM_CHANNEL, CONFIG.DELCOM_MAX_PAGES);
  const byKey = {};

  posts.forEach((p) => {
    const parsed = parseTelegramPricePost_(p.text);
    if (!parsed) return;

    const cleanName = sanitizeProductTitle_(parsed.title);
    if (!cleanName || cleanName.length < 3) return;

    const key = normalizeKey_(cleanName);
    if (byKey[key]) return; // keep newest post

    const brand = extractBrand_(cleanName);
    byKey[key] = [
      'DEL-' + p.id,                    // SKU
      cleanName,                        // Mahsulot
      brand,                            // Brend
      cleanName,                        // Model
      parsed.params || '',              // Parametr
      parsed.price,                     // Narx
      parsed.currency,                  // Valyuta
      'Bor',                            // Ostatka
      'Delcom',                         // Manba
      parsed.priceType,                 // Narx turi
      p.date || '',                     // Sana
      'https://t.me/' + CONFIG.DELCOM_CHANNEL + '/' + p.id, // Manba havolasi
      importId,                         // Import ID
      'ACTIVE',                         // Holat
    ];
  });

  return Object.keys(byKey).map((k) => byKey[k]);
}

// --- 3B. Age Computers (Drive Excel + @agecomputer Telegram) ---
function syncAgeComputers_(importId) {
  const items = [];
  const seenKeys = {};
  const labels = [];

  // Part 1: Latest "Price of Age Computers.xlsx" from Google Drive
  const files = DriveApp.searchFiles(CONFIG.AGE_DRIVE_QUERY);
  let newestFile = null;
  while (files.hasNext()) {
    const f = files.next();
    if (!newestFile || f.getLastUpdated().getTime() > newestFile.getLastUpdated().getTime()) {
      newestFile = f;
    }
  }

  if (newestFile) {
    const fileDate = Utilities.formatDate(newestFile.getLastUpdated(), 'Asia/Tashkent', 'yyyy-MM-dd');
    labels.push(newestFile.getName() + ' (' + fileDate + ')');
    const excelItems = parseAgeXlsxBlob_(newestFile.getBlob(), fileDate, newestFile.getUrl(), importId);
    excelItems.forEach((row) => {
      const k = normalizeKey_(row[0] + '|' + row[1]);
      if (!seenKeys[k]) {
        seenKeys[k] = true;
        items.push(row);
      }
    });
  }

  // Part 2: Recent posts from @agecomputer Telegram channel
  const tgPosts = scrapeTelegramChannel_(CONFIG.AGE_CHANNEL, CONFIG.AGE_CHANNEL_MAX_PAGES);
  if (tgPosts.length > 0) {
    labels.push('@' + CONFIG.AGE_CHANNEL);
    tgPosts.forEach((p) => {
      const parsed = parseTelegramPricePost_(p.text);
      if (!parsed) return;
      const cleanName = sanitizeProductTitle_(parsed.title);
      if (!cleanName || cleanName.length < 4) return;
      const skuMatch = cleanName.match(/\(([A-Z0-9][A-Z0-9\-\/]{4,})\)/i);
      const sku = skuMatch ? skuMatch[1] : 'AGE-TG-' + p.id;
      const k = normalizeKey_(sku + '|' + cleanName);
      if (seenKeys[k]) return;
      seenKeys[k] = true;
      items.push([
        sku,
        cleanName,
        extractBrand_(cleanName),
        skuMatch ? skuMatch[1] : cleanName,
        '',
        parsed.price,
        parsed.currency,
        'Bor',
        'Age Computers',
        parsed.priceType,
        p.date || '',
        'https://t.me/' + CONFIG.AGE_CHANNEL + '/' + p.id,
        importId,
        'ACTIVE',
      ]);
    });
  }

  return { items: items, sourceLabel: labels.join(' + ') || 'Age Computers' };
}

function parseAgeXlsxBlob_(blob, fileDate, fileUrl, importId) {
  const zipBlob = blob.setContentType('application/zip');
  const entries = Utilities.unzip(zipBlob);
  const byName = {};
  entries.forEach((e) => {
    byName[e.getName()] = e;
  });

  if (!byName['xl/workbook.xml'] || !byName['xl/_rels/workbook.xml.rels']) {
    throw new Error('Invalid xlsx structure in Age Computers file');
  }

  // Parse sharedStrings.xml
  const sharedStrings = [];
  if (byName['xl/sharedStrings.xml']) {
    const ssDoc = XmlService.parse(byName['xl/sharedStrings.xml'].getDataAsString('UTF-8'));
    const root = ssDoc.getRootElement();
    const ns = root.getNamespace();
    const sis = root.getChildren('si', ns);
    for (let i = 0; i < sis.length; i++) {
      sharedStrings.push(extractXmlText_(sis[i]));
    }
  }

  // Parse workbook relationships
  const relsDoc = XmlService.parse(byName['xl/_rels/workbook.xml.rels'].getDataAsString('UTF-8'));
  const relMap = {};
  relsDoc.getRootElement().getChildren().forEach((r) => {
    relMap[r.getAttribute('Id').getValue()] = r.getAttribute('Target').getValue();
  });

  // Map sheet names to xml paths
  const wbDoc = XmlService.parse(byName['xl/workbook.xml'].getDataAsString('UTF-8'));
  const wbRoot = wbDoc.getRootElement();
  const wbNs = wbRoot.getNamespace();
  const rNs = XmlService.getNamespace('r', 'http://schemas.openxmlformats.org/officeDocument/2006/relationships');
  const sheetsEl = wbRoot.getChild('sheets', wbNs);
  const sheetTargets = {};
  sheetsEl.getChildren('sheet', wbNs).forEach((s) => {
    const sName = s.getAttribute('name').getValue();
    const rId = s.getAttribute('id', rNs).getValue();
    let target = relMap[rId] || '';
    if (target.indexOf('xl/') !== 0) target = 'xl/' + target.replace(/^\/+/, '');
    sheetTargets[sName] = target;
  });

  const rowsOut = [];

  // 1) Parse main "Export" sheet (A=Full Name, B=Model/SKU, C=Price USD)
  if (sheetTargets['Export'] && byName[sheetTargets['Export']]) {
    const expRows = readXlsxSheetRows_(byName[sheetTargets['Export']], sharedStrings);
    expRows.forEach((r) => {
      const name = String(r.A || '').trim();
      const model = String(r.B || '').trim();
      const price = parseNumber_(r.C);
      if (!name || !price || price <= 0) return;

      rowsOut.push([
        model || ('AGE-' + rowsOut.length),
        sanitizeProductTitle_(name),
        extractBrand_(name),
        model || name,
        '',
        price,
        'USD',
        'Bor',
        'Age Computers',
        'Opt',
        fileDate,
        fileUrl,
        importId,
        'ACTIVE',
      ]);
    });
  }

  // 2) Parse audio brand sheets not included in Export (Edifier, Audio-technica, Koss, Fenda)
  const extraAudioSheets = ['Edifier', 'Audio-technica', 'Koss', 'Fenda'];
  extraAudioSheets.forEach((brandSheet) => {
    const target = sheetTargets[brandSheet];
    if (!target || !byName[target]) return;
    const sRows = readXlsxSheetRows_(byName[target], sharedStrings);
    sRows.forEach((r) => {
      const category = String(r.A || '').trim();
      const model = String(r.B || '').trim();
      const specs = String(r.D || '').trim();
      const price = parseNumber_(r.E);
      if (!model || !price || price <= 0) return;
      if (/^наименование$/i.test(model)) return;

      const fullName = brandSheet + ' ' + model + (category ? ' (' + category + ')' : '');
      rowsOut.push([
        model,
        sanitizeProductTitle_(fullName),
        brandSheet,
        model,
        specs.slice(0, 180),
        Math.round(price * 100) / 100,
        'USD',
        'Bor',
        'Age Computers',
        'Opt',
        fileDate,
        fileUrl,
        importId,
        'ACTIVE',
      ]);
    });
  });

  return rowsOut;
}

function readXlsxSheetRows_(entryBlob, sharedStrings) {
  const doc = XmlService.parse(entryBlob.getDataAsString('UTF-8'));
  const root = doc.getRootElement();
  const ns = root.getNamespace();
  const sheetData = root.getChild('sheetData', ns);
  if (!sheetData) return [];

  const result = [];
  const rowEls = sheetData.getChildren('row', ns);
  for (let i = 0; i < rowEls.length; i++) {
    const cellEls = rowEls[i].getChildren('c', ns);
    const obj = {};
    let hasVal = false;
    for (let j = 0; j < cellEls.length; j++) {
      const c = cellEls[j];
      const refAttr = c.getAttribute('r');
      if (!refAttr) continue;
      const col = refAttr.getValue().replace(/\d+/g, '');
      const tAttr = c.getAttribute('t');
      const t = tAttr ? tAttr.getValue() : '';
      let val = '';

      if (t === 's') {
        const v = c.getChild('v', ns);
        if (v) {
          const idx = parseInt(v.getText(), 10);
          val = sharedStrings[idx] || '';
        }
      } else if (t === 'inlineStr') {
        const isEl = c.getChild('is', ns);
        if (isEl) val = extractXmlText_(isEl);
      } else {
        const v = c.getChild('v', ns);
        if (v) val = v.getText();
      }

      if (val !== '') {
        obj[col] = val;
        hasVal = true;
      }
    }
    if (hasVal) result.push(obj);
  }
  return result;
}

function extractXmlText_(element) {
  let out = '';
  const descendants = element.getDescendants();
  for (let i = 0; i < descendants.length; i++) {
    const d = descendants[i];
    if (d.getType() === XmlService.ContentTypes.TEXT) {
      out += d.asText().getText();
    }
  }
  return out;
}

// --- 3C. FortPro Gmail CSV Parser ---
function syncFortProGmail_(importId) {
  const threads = GmailApp.search(CONFIG.FORTPRO_GMAIL_QUERY, 0, 5);
  if (!threads || threads.length === 0) {
    return { items: [], sourceLabel: 'Gmail: topilmadi' };
  }

  // Collect recent messages & find latest date
  const messages = [];
  threads.forEach((th) => {
    th.getMessages().forEach((m) => messages.push(m));
  });
  messages.sort((a, b) => b.getDate().getTime() - a.getDate().getTime());

  const latestDay = Utilities.formatDate(messages[0].getDate(), 'Asia/Tashkent', 'yyyy-MM-dd');
  const todayMessages = messages.filter(
    (m) => Utilities.formatDate(m.getDate(), 'Asia/Tashkent', 'yyyy-MM-dd') === latestDay
  );

  const items = [];
  const seenKeys = {};
  const fileNames = [];

  todayMessages.forEach((msg) => {
    const atts = msg.getAttachments();
    atts.forEach((att) => {
      const fname = att.getName() || '';
      if (!/\.csv$/i.test(fname)) return;
      fileNames.push(fname);

      const text = att.getDataAsString('windows-1251');
      const parsed = parseFortProCsv_(text, latestDay, importId);
      parsed.forEach((row) => {
        const k = normalizeKey_(row[1] + '|' + row[6]);
        if (!seenKeys[k]) {
          seenKeys[k] = true;
          items.push(row);
        }
      });
    });
  });

  return {
    items: items,
    sourceLabel: (fileNames.length ? fileNames.join(', ') : 'FortPro CSV') + ' (' + latestDay + ')',
  };
}

function parseFortProCsv_(csvText, fileDate, importId) {
  const lines = csvText.split(/\r?\n/);
  let headerIdx = -1;
  for (let i = 0; i < Math.min(lines.length, 10); i++) {
    if (lines[i].indexOf('Наименование') !== -1 && lines[i].indexOf('Цена') !== -1) {
      headerIdx = i;
      break;
    }
  }
  if (headerIdx === -1) return [];

  const header = parseSemicolonCsvLine_(lines[headerIdx]);
  const headerJoined = header.join(' ');
  const isUzsFile = /Витрина|Янгиюль/i.test(headerJoined);

  const nameIdx = 0;
  const priceIdx = header.length - 1;
  let reserveIdx = -1;
  const stockCols = [];

  for (let c = 1; c < priceIdx; c++) {
    if (/Резерв/i.test(header[c])) {
      reserveIdx = c;
    } else {
      stockCols.push(c);
    }
  }

  const out = [];
  for (let i = headerIdx + 1; i < lines.length; i++) {
    if (!lines[i] || !lines[i].trim()) continue;
    const cols = parseSemicolonCsvLine_(lines[i]);
    if (cols.length <= priceIdx) continue;

    const rawName = (cols[nameIdx] || '').trim();
    const rawPrice = (cols[priceIdx] || '').trim();
    if (!rawName || !rawPrice) continue;

    const price = parseNumber_(rawPrice);
    if (!price || price <= 0) continue;

    let totalStock = 0;
    stockCols.forEach((cIdx) => {
      const q = parseInt((cols[cIdx] || '').replace(/[^\d\-]/g, ''), 10);
      if (!isNaN(q) && q > 0) totalStock += q;
    });
    const reserve = reserveIdx >= 0 ? (parseInt((cols[reserveIdx] || '').replace(/[^\d]/g, ''), 10) || 0) : 0;
    const available = Math.max(0, totalStock - reserve);
    if (available <= 0) continue;

    const currency = isUzsFile || price >= 10000 ? 'UZS' : 'USD';
    const cleanName = sanitizeProductTitle_(rawName);
    if (!cleanName || cleanName.length < 3) continue;

    out.push([
      'FP-' + (out.length + 1),
      cleanName,
      extractBrand_(cleanName),
      cleanName,
      '',
      price,
      currency,
      String(available),
      'FortPro',
      currency === 'UZS' ? 'So\'m' : 'Opt',
      fileDate,
      'Gmail: Остатки FortPro',
      importId,
      'ACTIVE',
    ]);
  }
  return out;
}

function parseSemicolonCsvLine_(line) {
  const result = [];
  let cur = '';
  let inQuotes = false;
  for (let i = 0; i < line.length; i++) {
    const ch = line[i];
    if (ch === '"') {
      if (inQuotes && line[i + 1] === '"') {
        cur += '"';
        i++;
      } else {
        inQuotes = !inQuotes;
      }
    } else if (ch === ';' && !inQuotes) {
      result.push(cur);
      cur = '';
    } else {
      cur += ch;
    }
  }
  result.push(cur);
  return result;
}

// --- 3D. Telegram Public Web Channel Scraper ---
function scrapeTelegramChannel_(username, maxPages) {
  let url = 'https://t.me/s/' + username;
  const posts = [];
  const seen = {};

  for (let page = 0; page < maxPages; page++) {
    const resp = UrlFetchApp.fetch(url, {
      muteHttpExceptions: true,
      headers: { 'User-Agent': 'Mozilla/5.0 (compatible; DelcomPriceBot/1.0)' },
    });
    if (resp.getResponseCode() !== 200) break;
    const html = resp.getContentText('UTF-8');

    const wraps = html.split('tgme_widget_message_wrap');
    for (let i = 1; i < wraps.length; i++) {
      const w = wraps[i];
      const idMatch = w.match(/data-post="[^/]+\/(\d+)"/);
      if (!idMatch) continue;
      const pid = idMatch[1];
      if (seen[pid]) continue;
      seen[pid] = true;

      const txtMatch = w.match(/<div class="tgme_widget_message_text js-message_text"[^>]*>([\s\S]*?)<\/div>/);
      if (!txtMatch) continue;
      const dateMatch = w.match(/<time[^>]+datetime="([^"]+)"/);

      const cleanText = decodeHtmlEntities_(
        txtMatch[1]
          .replace(/<br\s*\/?>/gi, '\n')
          .replace(/<[^>]+>/g, '')
      ).trim();

      posts.push({
        id: pid,
        date: dateMatch ? dateMatch[1].slice(0, 10) : '',
        text: cleanText,
      });
    }

    const prevRegex = new RegExp('href="(/s/' + username + '\\?before=\\d+)"');
    const prevMatch = html.match(prevRegex);
    if (!prevMatch) break;
    url = 'https://t.me' + prevMatch[1];
  }

  // Sort newest post ID first
  posts.sort((a, b) => parseInt(b.id, 10) - parseInt(a.id, 10));
  return posts;
}

function parseTelegramPricePost_(text) {
  if (!text) return null;
  // Skip promo/announcement posts without product prices
  if (/https?:\/\/(www\.)?youtube\.com|pinned a file|pinned Deleted|chegirmalar kanal/i.test(text)) {
    return null;
  }

  let price = null;
  let currency = 'USD';
  let priceType = 'Kanal';

  // Pattern 1: Wholesale price in parentheses e.g. "(150y.e опт)", "(25,5 опт)", "(Опт 10у.е)"
  const optMatch = text.match(/\((\d+(?:[.,]\d+)?)\s*(?:y\.?e\.?|у\.?е\.?|\$|usd)?\s*опт/i)
    || text.match(/\(\s*опт\s*(\d+(?:[.,]\d+)?)\s*(?:y\.?e\.?|у\.?е\.?|\$|usd)?/i);
  if (optMatch) {
    price = parseNumber_(optMatch[1]);
    priceType = 'Opt';
  }

  // Pattern 2: Standard USD / y.e. / у.е. price (Unicode-safe without \b after Cyrillic/dot)
  if (!price) {
    const usdMatch = text.match(/(?:цена|narx|price)?[:\-\s]*(\d+(?:[.,]\d+)?)\s*(?:y\.?e\.?|у\.?е\.?|usd|\$)(?=$|[\s.,;:()!?\n])/i)
      || text.match(/\$\s*(\d+(?:[.,]\d+)?)/);
    if (usdMatch) {
      price = parseNumber_(usdMatch[1]);
      currency = 'USD';
      priceType = 'Kanal';
    }
  }

  // Pattern 3: UZS price
  if (!price) {
    const uzsMatch = text.match(/(\d[\d\s.,]{4,})\s*(?:сум|so'm|so‘m|uzs)(?=$|[\s.,;:()!?\n])/i);
    if (uzsMatch) {
      price = parseNumber_(uzsMatch[1]);
      currency = 'UZS';
      priceType = "So'm";
    }
  }

  if (!price || price <= 0) return null;

  // Extract clean title (skip price-only captions like "Цена: 12у.е")
  const lines = text.split('\n').map((l) => l.trim()).filter((l) => l && !/^❤️|🔥|🔴/.test(l));
  if (lines.length === 0) return null;

  let title = lines[0]
    .replace(/[\-\–—]\s*\d+(?:[.,]\d+)?\s*(?:y\.?e\.?|у\.?е\.?|usd|\$).*$/i, '')
    .replace(/(?:цена|narx|price)\s*[:\-].*$/i, '')
    .trim();

  if (title.length < 3 && lines.length > 1) {
    const alt = lines[1].replace(/\(.*опт.*\)/i, '').replace(/(?:цена|narx|price)\s*[:\-].*$/i, '').trim();
    if (alt.length >= 3 && !/^\d+(?:[.,]\d+)?\s*(?:y\.?e|у\.?е)/i.test(alt)) {
      title = alt;
    }
  }
  if (!title || title.length < 3 || /^\(?\s*опт\b/i.test(title)) return null;

  return {
    title: title,
    price: price,
    currency: currency,
    priceType: priceType,
    params: lines.slice(1, 3).filter((l) => !/цена|опт|y\.?e|у\.?е/i.test(l)).join(' | ').slice(0, 140),
  };
}

// ============================================================================
// 4. SMART CUSTOMER SEARCH & MARKUP PRICING ENGINE
// ============================================================================

function handlePriceQuery_(rawMessage) {
  const settings = getSettings_();
  if (!settings.autoReplyEnabled) {
    return { ok: true, should_reply: false, reason: 'auto_reply_disabled', matches_count: 0, reply: '' };
  }

  const text = String(rawMessage || '').trim();
  if (!text || text.length < 2 || text.length > 4000) {
    return { ok: true, should_reply: false, reason: 'invalid_length', matches_count: 0, reply: '' };
  }

  // Reply warmly to standalone holiday greetings & long wishes (New Year, Eid, Navruz, March 8, Juma, etc.)
  const holiday = matchHolidayGreeting_(text);
  if (holiday) {
    return { ok: true, should_reply: true, reason: 'holiday_' + holiday.key, matches_count: 0, reply: holiday.reply };
  }

  if (text.length > 400) {
    return { ok: true, should_reply: false, reason: 'invalid_length', matches_count: 0, reply: '' };
  }

  // Ignore pure greetings / chitchat
  if (isPureChitchat_(text)) {
    return { ok: true, should_reply: false, reason: 'chitchat', matches_count: 0, reply: '' };
  }

  const hasExplicitPriceIntent = /(narx|necha|qancha|pul|bormi|bor\s*mi|kerak|olmoqchi|цена|сколько|стоит|прайс|есть\s*ли|наличи|price|cost|buy|stock)/i.test(text);
  const cleanedQuery = extractProductQuery_(text);
  const queryTokens = tokenizeQuery_(cleanedQuery);

  if (queryTokens.length === 0) {
    return { ok: true, should_reply: false, reason: 'no_tokens', matches_count: 0, reply: '' };
  }

  // Require either a model/number token or hardware keyword or explicit price intent
  const hasModelLikeToken = queryTokens.some((t) => /\d/.test(t) || isHardwareKeyword_(t));
  if (!hasExplicitPriceIntent && !hasModelLikeToken) {
    return { ok: true, should_reply: false, reason: 'not_hardware_query', matches_count: 0, reply: '' };
  }

  const matches = searchProducts_(cleanedQuery, queryTokens, settings);

  if (matches.length === 0) {
    if (hasExplicitPriceIntent && hasModelLikeToken && settings.replyOnNotFound) {
      return {
        ok: true,
        should_reply: true,
        matches_count: 0,
        reply:
          'Assalomu alaykum! So\'ragan modelingiz bo\'yicha hozircha aniq narx bazada topilmadi.\n' +
          'Tez orada aniqlashtirib sizga javob yozamiz.',
      };
    }
    return { ok: true, should_reply: false, reason: 'no_match', matches_count: 0, reply: '' };
  }

  const reply = formatCustomerReply_(matches, settings);
  return {
    ok: true,
    should_reply: true,
    matches_count: matches.length,
    reply: reply,
  };
}

function searchProducts_(cleanedQuery, queryTokens, settings) {
  const products = loadProducts_();
  const priorities = getSupplierPriorities_();
  const compactQuery = cleanedQuery.toLowerCase().replace(/[^a-z0-9а-яё]/gi, '');

  // Detect any explicitly requested brand(s) in the query
  const requestedBrands = KNOWN_BRANDS
    .map((b) => b.toLowerCase())
    .filter((b) => cleanedQuery.indexOf(b) !== -1 || queryTokens.indexOf(b.replace(/[^a-z0-9]/g, '')) !== -1);

  const compiledMatchers = compileQueryMatchers_(queryTokens);

  const scored = [];
  for (let i = 0; i < products.length; i++) {
    const p = products[i];
    if (p.status && p.status !== 'ACTIVE') continue;
    if (!p.price || p.price <= 0) continue;

    const score = scoreProduct_(p, queryTokens, compactQuery, requestedBrands, compiledMatchers);
    if (score >= settings.minScore) {
      const supPrio = priorities[(p.source || '').toLowerCase()] || 5;
      scored.push({
        product: p,
        score: score,
        priority: supPrio,
      });
    }
  }

  if (scored.length === 0) return [];

  // Sort by highest relevance score, then supplier priority, then lower price
  scored.sort((a, b) => {
    if (Math.abs(b.score - a.score) > 0.05) return b.score - a.score;
    if (a.priority !== b.priority) return a.priority - b.priority;
    return a.product.price - b.product.price;
  });

  // Relative cutoff: if we have strong top matches, drop weak noisy tails
  const topScore = scored[0].score;
  const minKeep = topScore >= 0.85 ? topScore - 0.15 : settings.minScore;

  // Deduplicate near-identical products across suppliers
  const unique = [];
  const seen = {};
  for (let i = 0; i < scored.length && unique.length < CONFIG.MAX_RESULTS_PER_REPLY; i++) {
    if (scored[i].score < minKeep) break;
    const item = scored[i].product;
    const dedupKey = normalizeKey_(item.name).slice(0, 40);
    if (seen[dedupKey]) continue;
    seen[dedupKey] = true;
    unique.push(item);
  }

  return unique;
}

function compileQueryMatchers_(queryTokens) {
  return queryTokens.map((tok) => {
    const hasDigit = /\d/.test(tok);
    const weight = hasDigit ? 2.5 : (tok.length >= 4 ? 1.5 : 1.0);
    if (!hasDigit) {
      return { tok: tok, hasDigit: false, weight: weight, regex: null, compactRegex: null };
    }
    // Prevent partial digit matches like "m60" inside "m607" or "5060" inside "50600"
    const esc = tok.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const prefix = /^\d/.test(tok) ? '(?:^|[^0-9])' : '(?:^|[^a-zа-яё0-9])';
    const suffix = /\d$/.test(tok) ? '(?:$|[^0-9])' : '(?:$|[^a-zа-яё0-9])';
    const regex = new RegExp(prefix + esc + suffix, 'i');
    const cleanTok = tok.replace(/[^a-z0-9а-яё]/gi, '');
    let compactRegex = null;
    if (cleanTok.length >= 4) {
      const escC = cleanTok.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
      const sufC = /\d$/.test(cleanTok) ? '(?:$|[^0-9])' : '';
      compactRegex = new RegExp(escC + sufC, 'i');
    }
    return { tok: tok, hasDigit: true, weight: weight, regex: regex, compactRegex: compactRegex };
  });
}

function matcherMatchesHaystack_(matcher, haystack, compactHay) {
  if (matcher.hasDigit) {
    if (matcher.regex && matcher.regex.test(haystack)) return true;
    if (matcher.compactRegex && matcher.compactRegex.test(compactHay)) return true;
    return false;
  }
  return haystack.indexOf(matcher.tok) !== -1;
}

function tokenMatchesHaystack_(tok, haystack, compactHay) {
  const m = compileQueryMatchers_([tok])[0];
  return matcherMatchesHaystack_(m, haystack, compactHay);
}

function scoreProduct_(product, queryTokens, compactQuery, requestedBrands, compiledMatchers) {
  const haystack = product.searchText;
  const compactHay = product.compactText;

  // Exact SKU or model code match
  if (compactQuery.length >= 4 && product.compactModel && product.compactModel === compactQuery) {
    return 1.0;
  }

  const matchers = compiledMatchers || compileQueryMatchers_(queryTokens);
  let matchedWeight = 0;
  let totalWeight = 0;
  let hasNumericTokens = false;
  let anyNumericMatched = false;

  for (let i = 0; i < matchers.length; i++) {
    const m = matchers[i];
    totalWeight += m.weight;
    if (m.hasDigit) hasNumericTokens = true;

    if (matcherMatchesHaystack_(m, haystack, compactHay)) {
      matchedWeight += m.weight;
      if (m.hasDigit) anyNumericMatched = true;
    } else {
      const syns = HARDWARE_SYNONYMS[m.tok];
      if (syns && syns.some((s) => haystack.indexOf(s) !== -1)) {
        matchedWeight += m.weight * 0.85;
      }
    }
  }

  if (totalWeight === 0) return 0;
  let score = matchedWeight / totalWeight;

  // Bonus if compact query is a direct substring (e.g. "rtx5060" or "i512400f")
  if (compactQuery.length >= 4 && compactHay.indexOf(compactQuery) !== -1) {
    score = Math.min(1.0, score + 0.25);
  }

  // Enforce requested brand consistency (e.g. "Edifier M60" must not match "Redragon M607")
  if (requestedBrands && requestedBrands.length > 0) {
    const brandMatched = requestedBrands.some((b) => haystack.indexOf(b) !== -1);
    if (!brandMatched) {
      score *= 0.25;
    }
  }

  // Penalize if query has numeric model token(s) and NONE of them matched cleanly
  if (hasNumericTokens && !anyNumericMatched) {
    score *= 0.3;
  }

  return score;
}

function formatCustomerReply_(matches, settings) {
  const lines = [];
  if (matches.length === 1) {
    lines.push('Assalomu alaykum! Mana so\'ralgan mahsulot narxi:\n');
  } else {
    lines.push('Assalomu alaykum! Mana mos variantlar va narxlar:\n');
  }

  matches.forEach((item, idx) => {
    const finalPriceStr = formatFinalPrice_(item.price, item.currency, settings);
    const cleanTitle = stripSupplierArtifacts_(item.name);
    const prefix = matches.length > 1 ? (idx + 1) + '. ' : '• ';
    lines.push(prefix + cleanTitle);
    lines.push('   💰 Narxi: ' + finalPriceStr);
    lines.push('   ✅ Mavjud');
  });

  lines.push('\nBuyurtma berish yoki qo\'shimcha ma\'lumot uchun yozishingiz mumkin.');
  return lines.join('\n');
}

function formatFinalPrice_(basePrice, currency, settings) {
  const markup = Number(settings.markupPercent);
  const safeMarkup = isNaN(markup) || markup < 0 ? 0 : Math.min(markup, 300);
  const safeUsdRate = Number(settings.usdRate) > 1000 ? Number(settings.usdRate) : 12900;
  const multiplier = 1 + (safeMarkup / 100);
  const cur = String(currency || 'USD').toUpperCase();
  const mode = String(settings.currencyDisplay || 'Ikkalasi').toLowerCase();

  if (cur === 'UZS') {
    const rawUzs = Math.round(basePrice * multiplier * 1e6) / 1e6;
    const finalUzs = roundToThousand_(rawUzs);
    const approxUsd = Math.ceil(Math.round((finalUzs / safeUsdRate) * 1e6) / 1e6);
    if (mode === 'usd') return '$' + formatInt_(approxUsd);
    if (mode === 'uzs') return formatInt_(finalUzs) + " so'm";
    return formatInt_(finalUzs) + " so'm (≈ $" + formatInt_(approxUsd) + ')';
  }

  // USD base (guard against IEEE-754 drift like 110 * 1.1 === 121.00000000000001)
  const rawUsd = Math.round(basePrice * multiplier * 1e6) / 1e6;
  const finalUsd = rawUsd < 20 ? Math.ceil(Math.round(rawUsd * 2 * 1e6) / 1e6) / 2 : Math.ceil(rawUsd);
  const finalUzs = roundToThousand_(finalUsd * safeUsdRate);

  const usdLabel = '$' + (Number.isInteger(finalUsd) ? formatInt_(finalUsd) : finalUsd.toFixed(1));
  if (mode === 'usd') return usdLabel;
  if (mode === 'uzs') return formatInt_(finalUzs) + " so'm";
  return usdLabel + ' (≈ ' + formatInt_(finalUzs) + " so'm)";
}

const CACHE_KEY_META = 'PRODUCTS_INDEX_V2_META';
const CACHE_KEY_PREFIX = 'PRODUCTS_INDEX_V2_C_';
const CACHE_CHUNK_LIMIT = 85000;

function invalidateProductsCache_() {
  try {
    const cache = CacheService.getScriptCache();
    if (!cache) return;
    const keysToRemove = ['PRODUCTS_INDEX_V1', CACHE_KEY_META];
    if (typeof cache.get === 'function') {
      const metaRaw = cache.get(CACHE_KEY_META);
      if (metaRaw) {
        const meta = JSON.parse(metaRaw);
        const n = Math.min(Number(meta && meta.chunks) || 0, 50);
        for (let i = 0; i < n; i++) {
          keysToRemove.push(CACHE_KEY_PREFIX + i);
        }
      }
    }
    if (typeof cache.removeAll === 'function') {
      cache.removeAll(keysToRemove);
    } else if (typeof cache.remove === 'function') {
      keysToRemove.forEach((k) => cache.remove(k));
    }
  } catch (e) {}
}

function readProductsFromCache_() {
  try {
    const cache = CacheService.getScriptCache();
    if (!cache || typeof cache.get !== 'function') return null;
    const metaRaw = cache.get(CACHE_KEY_META);
    if (!metaRaw) return null;
    const meta = JSON.parse(metaRaw);
    const chunksCount = Number(meta && meta.chunks) || 0;
    if (chunksCount <= 0 || chunksCount > 50) return null;
    const parts = [];
    for (let i = 0; i < chunksCount; i++) {
      const part = cache.get(CACHE_KEY_PREFIX + i);
      if (part === null || part === undefined) return null;
      parts.push(part);
    }
    const parsed = JSON.parse(parts.join(''));
    return Array.isArray(parsed) ? parsed : null;
  } catch (e) {
    return null;
  }
}

function writeProductsToCache_(list) {
  try {
    const cache = CacheService.getScriptCache();
    if (!cache || typeof cache.put !== 'function') return;
    const serialized = JSON.stringify(list);
    const chunks = [];
    for (let offset = 0; offset < serialized.length; offset += CACHE_CHUNK_LIMIT) {
      chunks.push(serialized.slice(offset, offset + CACHE_CHUNK_LIMIT));
    }
    if (chunks.length === 0 || chunks.length > 50) return;
    const ttl = CONFIG.CACHE_TTL_SECONDS || 300;
    for (let i = 0; i < chunks.length; i++) {
      cache.put(CACHE_KEY_PREFIX + i, chunks[i], ttl);
    }
    cache.put(CACHE_KEY_META, JSON.stringify({ chunks: chunks.length, count: list.length }), ttl);
  } catch (e) {}
}

function loadProducts_() {
  const cached = readProductsFromCache_();
  if (cached) return cached;

  const ss = getSpreadsheet_();
  const sheet = ss.getSheetByName(CONFIG.SHEET_PRODUCTS);
  if (!sheet) return [];

  const lastRow = sheet.getLastRow();
  if (lastRow < 2) return [];

  const values = sheet.getRange(2, 1, lastRow - 1, 14).getValues();
  const list = [];
  for (let i = 0; i < values.length; i++) {
    const r = values[i];
    const name = String(r[1] || '').trim();
    const price = parseNumber_(r[5]);
    if (!name || !price || price <= 0) continue;

    const sku = String(r[0] || '').trim();
    const brand = String(r[2] || '').trim();
    const model = String(r[3] || '').trim();
    const params = String(r[4] || '').trim();
    const combined = [sku, name, brand, model, params].join(' ').toLowerCase();

    list.push({
      sku: sku,
      name: name,
      brand: brand,
      model: model,
      params: params,
      price: price,
      currency: String(r[6] || 'USD').trim().toUpperCase(),
      stock: String(r[7] || '').trim(),
      source: String(r[8] || '').trim(),
      status: String(r[13] || 'ACTIVE').trim().toUpperCase(),
      searchText: combined,
      compactText: combined.replace(/[^a-z0-9а-яё]/gi, ''),
      compactModel: (sku || model).toLowerCase().replace(/[^a-z0-9а-яё]/gi, ''),
    });
  }
  writeProductsToCache_(list);
  return list;
}

// ============================================================================
// 5. CHAT STATE & WEB APP ENDPOINTS (USERBOT API + TELEGRAM WEBHOOK)
// ============================================================================

function getDisabledChatsMap_() {
  try {
    const raw = PropertiesService.getScriptProperties().getProperty('DISABLED_CHATS_JSON');
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === 'object' ? parsed : {};
  } catch (e) {
    return {};
  }
}

function isChatDisabled_(chatId) {
  const key = String(chatId || '').trim();
  if (!key) return false;
  const map = getDisabledChatsMap_();
  return Boolean(map[key]);
}

function setChatDisabled_(chatId, disabled) {
  const key = String(chatId || '').trim();
  if (!key) return false;
  const props = PropertiesService.getScriptProperties();
  const map = getDisabledChatsMap_();
  if (disabled) {
    map[key] = new Date().toISOString();
  } else {
    delete map[key];
  }
  props.setProperty('DISABLED_CHATS_JSON', JSON.stringify(map));
  return true;
}

function listDisabledChats_() {
  return Object.keys(getDisabledChatsMap_()).sort();
}

function isAdminChat_(chatId) {
  const adminId = String(PropertiesService.getScriptProperties().getProperty('ADMIN_CHAT_ID') || '').trim();
  if (!adminId) return false; // Fail-closed: require explicit ADMIN_CHAT_ID configuration
  return timingSafeEqual_(String(chatId || '').trim(), adminId);
}

function verifyTelegramWebhookRequest_(e) {
  const expected = String(PropertiesService.getScriptProperties().getProperty('TELEGRAM_WEBHOOK_SECRET') || '').trim();
  if (!expected) return true; // Backward-compatible until webhook is registered via setupTelegramWebhookDialog
  const params = (e && e.parameter) || {};
  const provided = String(params.wh_secret || '').trim();
  return timingSafeEqual_(provided, expected);
}

function doGet(e) {
  const params = (e && e.parameter) || {};
  const action = String(params.action || 'status').toLowerCase();
  const secret = getOrCreateApiSecret_();
  const isAuthenticated = Boolean(params.key) && timingSafeEqual_(params.key, secret);

  if (action === 'status') {
    const settings = getSettings_();
    const ss = getSpreadsheet_();
    const prodSheet = ss.getSheetByName(CONFIG.SHEET_PRODUCTS);
    const count = prodSheet ? Math.max(0, prodSheet.getLastRow() - 1) : 0;
    const statusPayload = {
      ok: true,
      service: 'Delcom Price Agent',
      products_count: count,
      auto_reply_enabled: settings.autoReplyEnabled,
      usd_rate: settings.usdRate,
    };
    if (isAuthenticated) {
      statusPayload.markup_percent = settings.markupPercent;
      statusPayload.disabled_chats_count = listDisabledChats_().length;
    }
    return jsonResponse_(statusPayload);
  }

  if (!isAuthenticated) {
    return jsonResponse_({ ok: false, error: 'Unauthorized' });
  }

  if (action === 'search') {
    const res = handlePriceQuery_(params.q || '');
    return jsonResponse_(res);
  }

  if (action === 'sync') {
    const res = syncAllSources();
    return jsonResponse_(res);
  }

  return jsonResponse_({ ok: false, error: 'Unknown action' });
}

function doPost(e) {
  try {
    const raw = e && e.postData && e.postData.contents ? e.postData.contents : '{}';
    const body = JSON.parse(raw);

    // A) JSON API request from Python Telethon Userbot
    if (body && body.api_key !== undefined) {
      const secret = getOrCreateApiSecret_();
      if (!timingSafeEqual_(body.api_key, secret)) {
        return jsonResponse_({ ok: false, error: 'Unauthorized' });
      }
      const action = String(body.action || 'search').toLowerCase();
      if (action === 'search') {
        if (body.chat_id !== undefined && isChatDisabled_(body.chat_id)) {
          return jsonResponse_({ ok: true, should_reply: false, reason: 'chat_disabled', matches_count: 0, reply: '' });
        }
        return jsonResponse_(handlePriceQuery_(body.text || ''));
      }
      if (action === 'sync') {
        return jsonResponse_(syncAllSources());
      }
      if (action === 'toggle') {
        setSettingValue_('Avto-javob holati', body.enabled ? 'ON' : 'OFF');
        return jsonResponse_({ ok: true, auto_reply_enabled: !!body.enabled });
      }
      if (action === 'chat_state') {
        const mode = String(body.mode || 'list').toLowerCase();
        if (mode === 'disable' && body.chat_id !== undefined) {
          setChatDisabled_(body.chat_id, true);
        } else if (mode === 'enable' && body.chat_id !== undefined) {
          setChatDisabled_(body.chat_id, false);
        }
        return jsonResponse_({
          ok: true,
          disabled_chats: listDisabledChats_(),
          is_disabled: body.chat_id !== undefined ? isChatDisabled_(body.chat_id) : false,
        });
      }
      return jsonResponse_({ ok: false, error: 'Unknown action' });
    }

    // B) Telegram Business Bot Webhook (Personal account DMs on Telegram Premium!)
    if (body && body.business_message) {
      if (!verifyTelegramWebhookRequest_(e)) {
        return jsonResponse_({ ok: false, error: 'Unauthorized webhook' });
      }
      handleTelegramBusinessMessage_(body.business_message);
      return jsonResponse_({ ok: true });
    }

    // C) Standard Telegram Bot Webhook
    if (body && body.message) {
      if (!verifyTelegramWebhookRequest_(e)) {
        return jsonResponse_({ ok: false, error: 'Unauthorized webhook' });
      }
      handleTelegramStandardMessage_(body.message);
      return jsonResponse_({ ok: true });
    }

    return jsonResponse_({ ok: true });
  } catch (err) {
    Logger.log('doPost error: ' + err);
    return jsonResponse_({ ok: false, error: String(err) });
  }
}

function handleTelegramBusinessMessage_(msg) {
  if (!msg || !msg.chat || !msg.business_connection_id) return;
  // Ignore bot messages and messages sent by a business bot or the account owner themselves
  if (msg.sender_business_bot) return;
  if (msg.from && msg.from.is_bot) return;
  const ownerId = PropertiesService.getScriptProperties().getProperty('OWNER_TELEGRAM_ID');
  if (ownerId && msg.from && String(msg.from.id) === String(ownerId)) return;
  // In Telegram Business 1:1 DMs, incoming customer messages have from.id === chat.id;
  // outgoing messages from the account owner have from.id !== chat.id.
  if (msg.from && msg.chat && String(msg.from.id) !== String(msg.chat.id)) return;
  // Respect per-chat pause state
  if (isChatDisabled_(msg.chat.id)) return;

  const incomingText = String(msg.text || msg.caption || '').trim();
  if (incomingText) {
    const result = handlePriceQuery_(incomingText);
    if (result.should_reply && result.reply) {
      sendTelegramMessage_(msg.chat.id, result.reply, msg.business_connection_id);
      return;
    }
  }

  const mediaHoliday = matchHolidayStickerOrMedia_(msg);
  if (mediaHoliday && mediaHoliday.reply) {
    sendTelegramMessage_(msg.chat.id, mediaHoliday.reply, msg.business_connection_id);
  }
}

function handleTelegramStandardMessage_(msg) {
  if (!msg || !msg.chat) return;
  if (msg.from && msg.from.is_bot) return;
  const chatId = msg.chat.id;
  const text = String(msg.text || msg.caption || '').trim();

  if (!text) {
    const mediaHoliday = matchHolidayStickerOrMedia_(msg);
    if (mediaHoliday && mediaHoliday.reply) {
      sendTelegramMessage_(chatId, mediaHoliday.reply);
    }
    return;
  }

  if (text === '/start' || text === '/help') {
    sendTelegramMessage_(
      chatId,
      'Assalomu alaykum! Kompyuter jihozlari narxini bilish uchun mahsulot yoki model nomini yozing.\n\n' +
      'Misollar:\n• i5 12400f\n• RTX 5060\n• ASUS monitor 27\n• A4 FK10 klaviatura'
    );
    return;
  }

  if (text === '/sync') {
    if (!isAdminChat_(chatId)) {
      sendTelegramMessage_(chatId, '⛔ Bu buyruq faqat admin uchun ruxsat etilgan.');
      return;
    }
    sendTelegramMessage_(chatId, '🔄 Bazalar yangilanmoqda...');
    const res = syncAllSources();
    sendTelegramMessage_(chatId, '✅ Yangilandi! Jami mahsulotlar: ' + res.total);
    return;
  }

  const ustamaMatch = text.match(/^\/ustama\s+(\d+(?:[.,]\d+)?)$/);
  if (ustamaMatch) {
    if (!isAdminChat_(chatId)) {
      sendTelegramMessage_(chatId, '⛔ Bu buyruq faqat admin uchun ruxsat etilgan.');
      return;
    }
    const parsedPct = parseFloat(ustamaMatch[1].replace(',', '.'));
    if (isNaN(parsedPct) || parsedPct < 0 || parsedPct > 300) {
      sendTelegramMessage_(chatId, '⚠️ Ustama qiymati 0 dan 300 gacha bo\'lishi kerak.');
      return;
    }
    setSettingValue_('Ustama (%)', String(parsedPct));
    sendTelegramMessage_(chatId, '✅ Yangi ustama saqlandi: ' + parsedPct + '%');
    return;
  }

  const chatToggleMatch = text.match(/^\/(chat_off|chat_on)\s+(-?\d+)$/);
  if (chatToggleMatch) {
    if (!isAdminChat_(chatId)) {
      sendTelegramMessage_(chatId, '⛔ Bu buyruq faqat admin uchun ruxsat etilgan.');
      return;
    }
    const disable = chatToggleMatch[1] === 'chat_off';
    const targetId = chatToggleMatch[2];
    setChatDisabled_(targetId, disable);
    sendTelegramMessage_(
      chatId,
      disable
        ? '⏸️ Chat ' + targetId + ' uchun avto-javob to\'xtatildi.'
        : '✅ Chat ' + targetId + ' uchun avto-javob qayta yoqildi.'
    );
    return;
  }

  const result = handlePriceQuery_(text);
  if (result.should_reply && result.reply) {
    sendTelegramMessage_(chatId, result.reply);
  } else {
    sendTelegramMessage_(
      chatId,
      'Afsuski, bu so\'rov bo\'yicha aniq mahsulot topilmadi. Model nomini aniqroq yozib ko\'ring (masalan: "i5 12400f", "RTX 5060", "Edifier M60").'
    );
  }
}

function sendTelegramMessage_(chatId, text, businessConnectionId) {
  const token = PropertiesService.getScriptProperties().getProperty('TELEGRAM_BOT_TOKEN');
  if (!token) return;

  const payload = {
    chat_id: chatId,
    text: text,
  };
  if (businessConnectionId) {
    payload.business_connection_id = businessConnectionId;
  }

  UrlFetchApp.fetch('https://api.telegram.org/bot' + token + '/sendMessage', {
    method: 'post',
    contentType: 'application/json',
    payload: JSON.stringify(payload),
    muteHttpExceptions: true,
  });
}

function setSettingValue_(settingName, value) {
  const ss = getSpreadsheet_();
  const sheet = ss.getSheetByName(CONFIG.SHEET_SETTINGS);
  if (!sheet) return;
  const rows = sheet.getDataRange().getValues();
  for (let i = 1; i < rows.length; i++) {
    if (String(rows[i][0] || '').trim().toLowerCase() === settingName.toLowerCase()) {
      sheet.getRange(i + 1, 2).setValue(value);
      return;
    }
  }
  sheet.appendRow([settingName, value]);
}

function jsonResponse_(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}

// ============================================================================
// 6. TEXT NORMALIZATION & HELPERS
// ============================================================================

const HARDWARE_SYNONYMS = {
  klaviatura: ['клв', 'клавиатур', 'keyboard', 'key'],
  клавиатура: ['клв', 'клавиатур', 'keyboard', 'key'],
  mishka: ['мышь', 'мышк', 'mouse'],
  мышка: ['мышь', 'мышк', 'mouse'],
  мышь: ['mouse', 'мышь'],
  naushnik: ['наушник', 'headset', 'headphone'],
  наушник: ['наушник', 'headset', 'headphone'],
  наушники: ['наушник', 'headset', 'headphone'],
  korpus: ['корпус', 'case', 'кейс'],
  корпус: ['корпус', 'case', 'кейс'],
  monitor: ['монитор', 'display', 'monitor'],
  монитор: ['монитор', 'display', 'monitor'],
  noutbuk: ['ноутбук', 'notebook', 'laptop', 'macbook'],
  ноутбук: ['ноутбук', 'notebook', 'laptop', 'macbook'],
  kuler: ['кулер', 'cooler', 'fan'],
  кулер: ['кулер', 'cooler', 'fan'],
  blok: ['блок', 'psu', 'power'],
  блок: ['блок', 'psu', 'power'],
  plata: ['mb ', 'motherboard', 'плата', 'материн'],
  материнка: ['mb ', 'motherboard', 'плата'],
  videokarta: ['rtx', 'gtx', 'radeon', 'gpu', 'geforce'],
  видеокарта: ['rtx', 'gtx', 'radeon', 'gpu', 'geforce'],
  protsessor: ['intel', 'ryzen', 'core', 'cpu'],
  процессор: ['intel', 'ryzen', 'core', 'cpu'],
  operativka: ['ddr4', 'ddr5', 'ram', 'dimm'],
  озу: ['ddr4', 'ddr5', 'ram', 'dimm'],
  printer: ['принтер', 'printer', 'mfu'],
  принтер: ['принтер', 'printer', 'mfu'],
  kreslo: ['кресл', 'chair'],
  кресло: ['кресл', 'chair'],
  kalonka: ['акустич', 'speaker', 'edifier', 'fenda'],
  колонка: ['акустич', 'speaker', 'edifier', 'fenda'],
  router: ['роутер', 'router', 'wifi'],
  роутер: ['роутер', 'router', 'wifi'],
  ups: ['ups', 'ибп'],
  ибп: ['ups', 'ибп'],
};

const KNOWN_BRANDS = [
  'ASUS', 'MSI', 'Gigabyte', 'Intel', 'AMD', 'NVIDIA', 'Zotac', 'Palit', 'Deepcool',
  'Lian Li', 'Edifier', 'Audio-Technica', 'Koss', 'Fenda', 'Apple', 'Lenovo', 'HP',
  'HyperX', 'Logitech', 'A4Tech', 'Redragon', 'Aula', 'Defender', 'Genius', 'Gembird',
  'Thermaltake', 'CoolerMaster', 'Montech', 'FSP', 'Jonsbo', 'DXRacer', 'Sharkoon',
  'Gamdias', 'TRYX', 'ID Cooling', 'Maxsun', 'Acer', 'Dell', 'Samsung', 'LG', 'BenQ',
  'Huawei', 'Fujitsu', 'TP-Link', 'MikroTik', 'Cortex', 'APEX', 'Premier', 'Kingston',
  'Crucial', 'WD', 'Seagate', 'Toshiba', 'Epson', 'Canon', 'Xprinter', 'Meetion',
];

function isHardwareKeyword_(tok) {
  if (HARDWARE_SYNONYMS[tok]) return true;
  if (/^(ssd|hdd|nvme|ddr\d|ram|cpu|gpu|psu|ups|rtx|gtx|rx|oled|ips|wifi|usb|hub|case|fan|aio|mac|macbook|iphone|ipad)$/.test(tok)) {
    return true;
  }
  return KNOWN_BRANDS.some((b) => b.toLowerCase().replace(/[^a-z0-9]/g, '') === tok);
}

function isPureChitchat_(text) {
  const t = text.toLowerCase().replace(/[!?.,\s]+/g, ' ').trim();
  return /^(salom|assalom|assalomu alaykum|vaalaykum|alaykum|rahmat|raxmat|ok|okay|xo'p|xop|hop|mayli|ha|yo'q|yoq|qalesiz|qalaysiz|yaxshimisiz|tinchmisiz|привет|здравствуйте|спасибо|ок|да|нет|хорошо|понятно|ладно|hi|hello|thanks|thx)$/.test(t);
}

function matchHolidayEmojiOnly_(rawText, allowSingleParty) {
  const cleaned = String(rawText || '').replace(/[\s\ufe0f\u200d!?.]+/g, '');
  if (!cleaned) return null;
  if (/[0-9a-zA-Zа-яА-ЯёЁўқғҳЎҚҒҲ]/.test(cleaned)) return null;

  const nyEmojis = ['🎄', '🎅', '🤶', '☃', '⛄', '🎆', '🎇', '🥂', '🍾'];
  if (nyEmojis.some((em) => cleaned.indexOf(em) !== -1)) {
    return {
      key: 'new_year',
      reply: 'Rahmat! Sizni ham Yangi yil bilan chin dildan tabriklaymiz! 🎉✨\nYangi yilda mustahkam sog‘lik, oilaviy baxt, fayz-baraka va ishlaringizda ulkan muvaffaqiyatlar tilaymiz!',
    };
  }
  const islamicEmojis = ['🕌', '☪', '🕋'];
  if (islamicEmojis.some((em) => cleaned.indexOf(em) !== -1) || (cleaned.indexOf('🌙') !== -1 && (cleaned.indexOf('✨') !== -1 || cleaned.indexOf('⭐') !== -1 || cleaned.indexOf('🌟') !== -1))) {
    // UTC+5 (Tashkent): Friday (day === 5) -> Juma; other days -> warm neutral blessing (never falsely say Hayit!)
    const uzDay = new Date(Date.now() + 5 * 3600 * 1000).getUTCDay();
    if (uzDay === 5) {
      return {
        key: 'juma',
        reply: 'Rahmat! Sizga ham Juma ayyomi muborak bo‘lsin! 🌙✨\nKuningiz xayrli va barakali o‘tsin!',
      };
    }
    return {
      key: 'muborak_general',
      reply: 'Rahmat! Sizga ham ushbu muborak ayyom xayrli va barakali bo‘lsin! 🌙✨\nXonadoningizga tinchlik, fayz-baraka va mustahkam sog‘lik tilaymiz!',
    };
  }
  const partyEmojis = ['🎉', '🎊', '🥳'];
  const extraEmojis = ['✨', '🎁', '❄', '🌟', '⭐', '🌸', '💐', '🌷', '🌙'];
  let partyHits = 0;
  let extraHits = 0;
  partyEmojis.forEach((em) => { partyHits += cleaned.split(em).length - 1; });
  extraEmojis.forEach((em) => { extraHits += cleaned.split(em).length - 1; });
  if ((allowSingleParty && partyHits >= 1) || (partyHits >= 1 && (partyHits + extraHits) >= 2)) {
    return {
      key: 'holiday_general',
      reply: 'Rahmat! Sizni ham bayramingiz bilan chin dildan tabriklaymiz! 🎉✨\nMustahkam sog‘lik, baxt-saodat va ishlaringizda ulkan omad tilaymiz!',
    };
  }
  return null;
}

function matchHolidayStickerOrMedia_(msg) {
  if (!msg || typeof msg !== 'object') return null;
  const caption = String(msg.caption || '').trim();
  if (caption) {
    if (/(narx|necha|qancha|pul|bormi|bor\s*mi|kerak|olmoqchi|sborka|konfig|цена|сколько|стоит|прайс|есть\s*ли|наличи|price|cost|buy|stock)/i.test(caption)) {
      return null;
    }
    if (/(\b(?:rtx|gtx|rx|ssd|hdd|nvme|ddr[345]|ram|cpu|gpu|psu|ups|ryzen|intel|core|asus|msi|gigabyte|zotac|deepcool|kingston|logitech|a4tech|edifier|tp-?link|mikrotik|macbook|iphone|printer|monitor|noutbuk|kompyuter|klaviatura|mishka|videokarta|protsessor|router|pc|laptop)\b|\bi[3579][-\s]?\d{4,5}[a-z]*\b)/i.test(caption)) {
      return null;
    }
    const capHit = matchHolidayGreeting_(caption);
    if (capHit) return capHit;
  }

  const sticker = msg.sticker && typeof msg.sticker === 'object' ? msg.sticker : null;
  const anim = msg.animation && typeof msg.animation === 'object' ? msg.animation : null;
  const video = msg.video && typeof msg.video === 'object' ? msg.video : null;
  const doc = msg.document && typeof msg.document === 'object' ? msg.document : null;

  const setName = sticker && sticker.set_name ? String(sticker.set_name) : '';
  const fileName = String(
    (anim && anim.file_name) || (video && video.file_name) || (doc && doc.file_name) || ''
  );
  const emoji = sticker && sticker.emoji ? String(sticker.emoji) : '';

  const norm = (setName + ' ' + fileName)
    .replace(/\.(?:webp|tgs|webm|gif|mp4|mov|jpg|jpeg|png)$/i, '')
    .replace(/([a-zа-яё])([A-ZА-ЯЁ])/g, '$1 $2')
    .replace(/([a-zA-Zа-яА-ЯёЁ])(\d)/g, '$1 $2')
    .replace(/(\d)([a-zA-Zа-яА-ЯёЁ])/g, '$1 $2')
    .replace(/[_\-./]+/g, ' ')
    .replace(/\s+/g, ' ')
    .trim();

  const isRu = /(nov[yi]+|nastup|moroz|yolka|elka|rozhdestv|prazdnik|pozdrav|mart[ae]|нов|наступ|праздник|поздрав|рождеств|март)/i.test(norm);

  if (norm) {
    if (/\b(new\s*year|yangi\s*yil|nov[yi]+(?:m|y|j)?\s*god\w*|s\s*novym|s\s*nastup\w*|xmas|christmas|santa|ded\s*moroz|qor\s*bobo|yolka|elka|rozhdestv\w*)\b/i.test(norm)) {
      return {
        key: 'new_year',
        reply: isRu
          ? 'Спасибо большое! От всей души поздравляем Вас с Новым годом! 🎉✨\nЖелаем крепкого здоровья, счастья, благополучия и больших успехов в новом году!'
          : 'Rahmat! Sizni ham Yangi yil bilan chin dildan tabriklaymiz! 🎉✨\nYangi yilda mustahkam sog‘lik, oilaviy baxt, fayz-baraka va ishlaringizda ulkan muvaffaqiyatlar tilaymiz!',
      };
    }
    if (/\b(hayit|ramazon|ramadan|qurbon|kurban|eid|uraza)\b/i.test(norm)) {
      return {
        key: 'eid',
        reply: isRu
          ? 'Спасибо большое! Поздравляем Вас со светлым праздником! 🌙✨\nЖелаем мира, добра, крепкого здоровья и благополучия Вашему дому!'
          : 'Rahmat! Sizni ham muborak Hayit ayyomi bilan chin dildan tabriklaymiz! 🌙✨\nXonadoningizga tinchlik, fayz-baraka va mustahkam sog‘lik tilaymiz!',
      };
    }
    if (/\bjuma\b/i.test(norm)) {
      return {
        key: 'juma',
        reply: 'Rahmat! Sizga ham Juma ayyomi muborak bo‘lsin! 🌙✨\nKuningiz xayrli va barakali o‘tsin!',
      };
    }
    if (/\b(navro['’`]?z|navruz|nowruz)\b/i.test(norm)) {
      return {
        key: 'navroz',
        reply: isRu
          ? 'Спасибо большое! Поздравляем Вас с праздником Навруз! 🌸✨\nЖелаем весеннего настроения, крепкого здоровья и благополучия!'
          : 'Rahmat! Sizni ham Navro‘z ayyomi bilan chin dildan tabriklaymiz! 🌸✨\nBahoriy kayfiyat, mustahkam sog‘lik va fayz-baraka tilaymiz!',
      };
    }
    if (/\b(8\s*mart\w*|march\s*8|8\s*march|womens?\s*day)\b/i.test(norm)) {
      return {
        key: 'march_8',
        reply: isRu
          ? 'Спасибо большое! Поздравляем с праздником 8 Марта! 💐✨\nЖелаем весеннего настроения, счастья, здоровья и улыбок!'
          : 'Rahmat! Sizni ham 8-mart bayrami bilan chin dildan tabriklaymiz! 💐✨\nBahoriy go‘zallik, baxt-saodat va mustahkam sog‘lik tilaymiz!',
      };
    }
    if (/\b(bayram\w*|tabrik\w*|muborak|ayyom\w*|prazdnik\w*|pozdrav\w*|holiday\w*|greeting\w*|congrat\w*)\b/i.test(norm)) {
      return {
        key: 'holiday_general',
        reply: isRu
          ? 'Спасибо большое! От всей души поздравляем Вас с праздником! 🎉✨\nЖелаем крепкого здоровья, счастья и успехов во всех делах!'
          : 'Rahmat! Sizni ham bayramingiz bilan chin dildan tabriklaymiz! 🎉✨\nMustahkam sog‘lik, baxt-saodat va ishlaringizda ulkan omad tilaymiz!',
      };
    }
  }

  if (emoji) {
    return matchHolidayEmojiOnly_(emoji, true);
  }
  return null;
}

function matchHolidayGreeting_(rawText) {
  const text = String(rawText || '').trim();
  if (!text || text.length > 4000 || text.charAt(0) === '.') return null;

  const emojiHit = matchHolidayEmojiOnly_(text, false);
  if (emojiHit) return emojiHit;

  if (text.length < 4) return null;

  // Never hijack hardware/price queries that start with a holiday greeting
  if (/(narx|necha|qancha|pul|bormi|bor\s*mi|kerak|olmoqchi|sborka|konfig|цена|сколько|стоит|прайс|есть\s*ли|наличи|price|cost|buy|stock)/i.test(text)) {
    return null;
  }
  if (/(\b(?:rtx|gtx|rx|ssd|hdd|nvme|ddr[345]|ram|cpu|gpu|psu|ups|ryzen|intel|core|asus|msi|gigabyte|zotac|deepcool|kingston|logitech|a4tech|edifier|tp-?link|mikrotik|macbook|iphone|printer|monitor|noutbuk|kompyuter|klaviatura|mishka|videokarta|protsessor|router|pc|laptop)\b|\bi[3579][-\s]?\d{4,5}[a-z]*\b|(?:процессор|видеокарт|ноутбук|монитор|клавиатур|мышк|роутер|компьютер|принтер))/i.test(text)) {
    return null;
  }

  const isEn = /(happy\s+new\s+year|merry\s+christmas|happy\s+holidays|season'?s\s+greetings|happy\s+women'?s\s+day|happy\s+navruz|wishing\s+you)/i.test(text);
  const isUzCyr = /([ўқғҳ]|янги\s+йил|байрам|муборак|табрик|жума|ҳайит|наврўз|билан|тилайман|соғлик|бахт|барака)/i.test(text);
  const isRu = !isUzCyr && /(с\s+новым|с\s+наступающим|с\s+праздником|поздравля|с\s+8\s+марта|с\s+дн[её]м|с\s+рождеством|благополуч|счастья|здоровья|желаю|пусть)/i.test(text);
  const lang = isEn ? 'en' : (isRu ? 'ru' : 'uz');
  const nonEmptyLines = text.split(/\r?\n/).filter((l) => l.trim().length > 0);
  const isLong = text.length >= 160 || nonEmptyLines.length >= 4;

  const hasWishOpen = /(tabriklay\w*|tilayman|tilaymiz|табриклай\w*|тилайман|тилаймиз|поздравля\w*|желаю|желаем|wishing\s+you)/i.test(text);
  const wishMatches = text.match(/(sog['’`]?lik|salomatlik|baxt|saodat|baraka|tinchlik|xotirjamlik|omad|quvonch|oilaviy|orzu|niyat|xonadon|соғлик|бахт|барака|тинчлик|омад|здоровь\w*|счасть\w*|благополуч\w*|удач\w*|мир\w*|радост\w*|успех\w*|health|happiness|prosperity|peace|joy|success)/gi) || [];
  const isHeartfeltBlessing = hasWishOpen && wishMatches.length >= 2;

  if (/(yangi\s*(?:20\d{2}\s*[-\u2013]?\s*)?yil|янги\s*(?:20\d{2}\s*[-\u2013]?\s*)?йил|20\d{2}\s*[-\u2013]?\s*yil\w*\s*(?:bilan|muborak)|20\d{2}\s*[-\u2013]?\s*йил\w*\s*(?:билан|муборак)|kirib\s+kelayotgan\s+(?:20\d{2}|yangi)|кириб\s+келаётган\s+(?:20\d{2}|янги)|с\s+наступающим(?:\s+новым\s+годом)?|с\s+(?:новым\s+)?20\d{2}\s+годом|с\s+новым\s+годом|happy\s+new\s+year|merry\s+christmas|с\s+рождеством)/i.test(text)) {
    const replies = isLong ? {
      uz: 'Chiroyli va samimiy tilaklaringiz uchun katta rahmat! 🎄✨\n\nSizni va barcha yaqinlaringizni ham Yangi yil bilan chin qalbimizdan tabriklaymiz! 🎉\n\nYangi yil xonadoningizga cheksiz tinchlik, totuvlik, fayz-baraka va quvonch olib kelsin. Mustahkam sog‘lik, oilaviy baxt-saodat, barcha ezgu orzu-niyatlaringizning ro‘yobini hamda ishlaringizda ulkan zafarlar va muvaffaqiyatlar tilaymiz!\n\nYangi yilingiz muborak, har bir kuningiz fayzli va omadli bo‘lsin! ✨🤝',
      ru: 'Огромное спасибо за такие тёплые и искренние пожелания! 🎄✨\n\nОт всей души поздравляем Вас и Ваших близких с Новым годом! 🎉\n\nПусть новый год принесёт в Ваш дом мир, уют, достаток и радость. Желаем крепкого здоровья, семейного счастья, исполнения всех заветных желаний, вдохновения и больших успехов во всех делах и начинаниях!\n\nС праздником! Пусть каждый день нового года будет наполнен добром и удачей! ✨🤝',
      en: 'Thank you so much for your warm and heartfelt wishes! 🎄✨\n\nWishing you and your loved ones a truly wonderful Happy New Year! 🎉\n\nMay the coming year fill your home with peace, joy, and abundance. We wish you strong health, family happiness, the fulfillment of all your dreams, and great achievements in everything you do!\n\nWarmest wishes for a bright and prosperous year ahead! ✨🤝',
    } : {
      uz: 'Rahmat! Sizni ham Yangi yil bilan chin dildan tabriklaymiz! 🎉✨\nYangi yilda mustahkam sog‘lik, oilaviy baxt, fayz-baraka va ishlaringizda ulkan muvaffaqiyatlar tilaymiz!',
      ru: 'Спасибо большое! От всей души поздравляем Вас с Новым годом! 🎉✨\nЖелаем крепкого здоровья, счастья, благополучия и больших успехов в новом году!',
      en: 'Thank you! Wishing you a very Happy New Year! 🎉✨\nMay the new year bring you health, happiness, and great success!',
    };
    return { key: 'new_year', reply: replies[lang] };
  }

  if (/((?:ramazon|qurbon|рамазон|қурбон|курбан|ураза)[-\s]*(?:hayit|ҳайит|байрам|muborak|муборак)|hayit\w*\s+(?:muborak|bilan|ayyom)|ҳайит\w*\s+(?:муборак|билан|айём)|\beid\s+mubarak\b)/i.test(text)) {
    const replies = isLong ? {
      uz: 'Samimiy tilak va ezgu duolaringiz uchun katta rahmat! 🌙✨\n\nSizni va barcha oila a’zolaringizni ham muborak Hayit ayyomi bilan chin qalbimizdan tabriklaymiz!\n\nXonadoningizdan tinchlik, totuvlik, fayz-baraka va shodlik hech qachon arimasin. Mustahkam sog‘lik, qalb xotirjamligi, xayrli amallar va barcha ezgu niyatlaringizning ijobat bo‘lishini tilaymiz!\n\nHayit ayyomingiz muborak bo‘lsin! ✨🤝',
      ru: 'Огромное спасибо за такие тёплые и добрые пожелания! 🌙✨\n\nОт всей души поздравляем Вас и Ваших близких со светлым праздником!\n\nПусть в Вашем доме всегда царят мир, согласие, тепло и благополучие. Желаем крепкого здоровья, душевного спокойствия, светлых дней и исполнения всех добрых надежд!\n\nС праздником! Добра и благодати Вашей семье! ✨🤝',
      en: 'Thank you so much for your kind and heartfelt blessings! 🌙✨\n\nEid Mubarak to you and your entire family!\n\nMay this blessed occasion bring lasting peace, joy, good health, and abundance to your home. Wishing you and your loved ones warmth, harmony, and every success!\n\nWarmest Eid greetings! ✨🤝',
    } : {
      uz: 'Rahmat! Sizni ham muborak Hayit ayyomi bilan chin dildan tabriklaymiz! 🌙✨\nXonadoningizga tinchlik, fayz-baraka va mustahkam sog‘lik tilaymiz!',
      ru: 'Спасибо большое! Поздравляем Вас со светлым праздником! 🌙✨\nЖелаем мира, добра, крепкого здоровья и благополучия Вашему дому!',
      en: 'Thank you! Eid Mubarak to you and your loved ones! 🌙✨\nWishing you peace, health, and prosperity!',
    };
    return { key: 'eid', reply: replies[lang] };
  }

  if (/(\bjum['’`]?a\w*[\s,!-]+(?:mubor[ae]k|mubarak|ayyom\w*|kuni\s*(?:mubor[ae]k|bilan)?|bilan|tabrik\w*)|\bжума\w*[\s,!-]+(?:муборак|айём\w*|куни\s*(?:муборак|билан)?|билан|табрик\w*)|с\s+(?:благословенной\s+)?пятницей)/i.test(text)) {
    return {
      key: 'juma',
      reply: isLong
        ? 'Chiroyli tilak va duolaringiz uchun katta rahmat! 🌙✨\n\nSizga va yaqinlaringizga ham ulug‘ Juma ayyomi muborak bo‘lsin!\n\nUshbu muborak kunda xonadoningizga tinchlik, qalbingizga xotirjamlik, rizqingizga baraka va barcha ezgu ishlaringizda rivoj tilaymiz. Juma ayyomingiz xayrli va barakali o‘tsin! ✨🤝'
        : 'Rahmat! Sizga ham Juma ayyomi muborak bo‘lsin! 🌙✨\nKuningiz xayrli va barakali o‘tsin!',
    };
  }

  if (/(navro['’`]?z\w*\s*(?:muborak|bilan|ayyom|bayram)|наврўз\w*\s*(?:муборак|билан|айём|байрам)|с\s+праздником\s+навруз|happy\s+navruz)/i.test(text)) {
    const replies = isLong ? {
      uz: 'Samimiy va go‘zal tilaklaringiz uchun katta rahmat! 🌸✨\n\nSizni va yaqinlaringizni ham yangilanish va yasharish bayrami — Navro‘z ayyomi bilan chin qalbimizdan tabriklaymiz!\n\nBahoriy iliqlik, mustahkam sog‘lik, xonadoningizga tinchlik, fayz-baraka va har bir kuningizga quvonch tilaymiz. Barcha ezgu rejalaringiz amalga oshsin, ishlaringizda doimo omad yor bo‘lsin!\n\nNavro‘z ayyomingiz muborak bo‘lsin! 🌸🤝',
      ru: 'Огромное спасибо за такие светлые и тёплые поздравления! 🌸✨\n\nОт всей души поздравляем Вас и Ваших близких с весенним праздником Навруз!\n\nПусть весна принесёт обновление, вдохновение, крепкое здоровье, мир и достаток в Ваш дом. Желаем радостных дней, семейного благополучия и больших успехов во всех делах!\n\nС праздником Навруз! 🌸🤝',
      en: 'Thank you so much for your wonderful spring wishes! 🌸✨\n\nWishing you and your family a joyful and blessed Navruz!\n\nMay this season of renewal bring you good health, peace, warmth, and prosperity throughout the year ahead! 🌸🤝',
    } : {
      uz: 'Rahmat! Sizni ham Navro‘z ayyomi bilan chin dildan tabriklaymiz! 🌸✨\nBahoriy kayfiyat, mustahkam sog‘lik va fayz-baraka tilaymiz!',
      ru: 'Спасибо большое! Поздравляем Вас с праздником Навруз! 🌸✨\nЖелаем весеннего настроения, крепкого здоровья и благополучия!',
      en: 'Thank you! Happy Navruz! 🌸✨\nWishing you joy, health, and a wonderful spring season!',
    };
    return { key: 'navroz', reply: replies[lang] };
  }

  if (/(8\s*[-\s]?\s*mart\w*\s*(?:bilan|muborak|bayram)|8\s*[-\s]?\s*март\w*\s*(?:билан|муборак|байрам)|с\s+(?:праздником\s+)?8\s+марта|happy\s+women'?s\s+day)/i.test(text)) {
    const replies = isLong ? {
      uz: 'Chiroyli va samimiy tabrikingiz uchun katta rahmat! 💐✨\n\nSizni va yaqinlaringizni ham 8-mart bayrami bilan chin qalbimizdan muborakbod etamiz!\n\nDoimo bahoriy go‘zallik, cheksiz baxt-saodat, mustahkam sog‘lik, xonadoningizga tinchlik va fayz-baraka tilaymiz. Yuzingizdan tabassum, qalbingizdan esa quvonch hech qachon arimasin!\n\nBayramingiz muborak bo‘lsin! 💐✨',
      ru: 'Огромное спасибо за такие тёплые и красивые поздравления! 💐✨\n\nОт всей души поздравляем с прекрасным весенним праздником 8 Марта!\n\nЖелаем весеннего настроения, крепкого здоровья, гармонии, любви, счастья и исполнения самых светлых желаний. Пусть каждый день дарит радость и улыбки!\n\nС праздником весны! 💐✨',
      en: 'Thank you so much for your lovely and heartfelt wishes! 💐✨\n\nWishing you a truly wonderful International Women\'s Day!\n\nMay every day bring you joy, good health, inspiration, warmth, and success! 💐✨',
    } : {
      uz: 'Rahmat! Sizni ham 8-mart bayrami bilan chin dildan tabriklaymiz! 💐✨\nBahoriy go‘zallik, baxt-saodat va mustahkam sog‘lik tilaymiz!',
      ru: 'Спасибо большое! Поздравляем с праздником 8 Марта! 💐✨\nЖелаем весеннего настроения, счастья, здоровья и улыбок!',
      en: 'Thank you! Happy International Women\'s Day! 💐✨\nWishing you joy, health, and happiness!',
    };
    return { key: 'march_8', reply: replies[lang] };
  }

  if (/(bayram\w*\s*(?:bilan|muborak)|байрам\w*\s*(?:билан|муборак)|mustaqillik\s+(?:kuni|bayram)|vatan\s+himoyachilar\w*\s+(?:kuni|bayram|bilan)|14\s*[-\s]?\s*yanvar\w*\s*(?:bilan|muborak)|ayyom\w*\s*(?:muborak|bilan)|айём\w*\s*(?:муборак|билан)|с\s+праздником|поздравляю\s+с\s+(?:праздником|дн[её]м)|happy\s+holidays)/i.test(text) || isHeartfeltBlessing) {
    const replies = isLong ? {
      uz: 'Chiroyli va samimiy tilaklaringiz uchun katta rahmat! 🎉✨\n\nSizni va barcha yaqinlaringizni ham ushbu quvonchli bayram bilan chin qalbimizdan tabriklaymiz!\n\nXonadoningizga tinchlik, totuvlik, fayz-baraka va cheksiz quvonch tilaymiz. Mustahkam sog‘lik, oilaviy baxt-saodat, barcha ezgu orzu-niyatlaringizning ro‘yobi hamda ishlaringizda ulkan omad va muvaffaqiyatlar doimo hamroh bo‘lsin!\n\nBayramingiz muborak bo‘lsin! ✨🤝',
      ru: 'Огромное спасибо за такие тёплые и искренние пожелания! 🎉✨\n\nОт всей души поздравляем Вас и Ваших близких с праздником!\n\nПусть в Вашем доме всегда царят мир, уют, достаток и радость. Желаем крепкого здоровья, семейного счастья, благополучия, вдохновения и больших успехов во всех делах!\n\nС праздником! Пусть каждый день приносит добрые новости и удачу! ✨🤝',
      en: 'Thank you so much for your kind and heartfelt wishes! 🎉✨\n\nSending our warmest holiday greetings to you and your loved ones!\n\nWishing you strong health, happiness, peace, and prosperity, along with great success in every endeavor ahead! ✨🤝',
    } : {
      uz: 'Rahmat! Sizni ham bayramingiz bilan chin dildan tabriklaymiz! 🎉✨\nMustahkam sog‘lik, baxt-saodat va ishlaringizda ulkan omad tilaymiz!',
      ru: 'Спасибо большое! От всей души поздравляем Вас с праздником! 🎉✨\nЖелаем крепкого здоровья, счастья и успехов во всех делах!',
      en: 'Thank you! Warmest holiday wishes to you as well! 🎉✨\nWishing you health, happiness, and continued success!',
    };
    return { key: 'holiday_general', reply: replies[lang] };
  }

  return null;
}

const FILLER_PHRASES = [
  'assalomu alaykum', 'necha pul', 'bor mi', 'kerak edi', 'olmoqchi edim',
  'aytib yuboring', 'yozib yuboring', 'bilmoqchi edim', 'сколько стоит',
  'есть ли', 'в наличии',
  'kirib kelayotgan yangi yilingiz bilan', 'kirib kelayotgan yangi yil bilan',
  'yangi yilingiz bilan', 'yangi yil bilan', 'yangi yil muborak',
  'bayramingiz bilan', 'bayramingiz muborak', 'bayram muborak',
  'hayit muborak', 'juma muborak', 'navroz muborak',
  'с наступающим новым годом', 'с новым годом', 'с наступающим', 'с праздником',
  'happy new year', 'happy holidays',
];

const FILLER_WORDS = new Set([
  'assalom', 'salom', 'aka', 'uka', 'opa', 'brat', "do'st", 'iltimos',
  'menga', 'manga', 'bizga', 'narxi', 'narxini', 'narx', 'qancha', 'nechpul',
  'pul', 'bormi', 'mavjudmi', 'kerak', 'ayting', 'сколько', 'стоит', 'цена',
  'цену', 'подскажите', 'нужен', 'нужна', 'нужно', 'привет', 'здравствуйте',
  'пожалуйста', 'прайс',
]);

function extractProductQuery_(text) {
  let s = String(text || '').toLowerCase().replace(/[?!,;:"'()\[\]{}]+/g, ' ').replace(/\s+/g, ' ').trim();
  FILLER_PHRASES.forEach((phrase) => {
    s = s.split(phrase).join(' ');
  });
  const parts = s.split(/\s+/).filter((w) => w && !FILLER_WORDS.has(w));
  return parts.join(' ').trim();
}

function tokenizeQuery_(cleaned) {
  if (!cleaned) return [];
  const raw = cleaned.split(/\s+/).filter((w) => w.length >= 2);
  // Join adjacent Intel/GPU pairs like ["i5", "12400f"] -> also keep individual tokens
  const tokens = [];
  for (let i = 0; i < raw.length; i++) {
    const w = raw[i];
    if (/^(va|yoki|bilan|uchun|и|или|на|по|от|до|для|the|for|with|and)$/.test(w)) continue;
    tokens.push(w);
  }
  return tokens;
}

function sanitizeProductTitle_(title) {
  return String(title || '')
    .replace(/^[!\.\s]+/, '')
    .replace(/^A4\.\s*/i, 'A4Tech ')
    .replace(/^A4\s+/i, 'A4Tech ')
    .replace(/\s+/g, ' ')
    .trim();
}

function stripSupplierArtifacts_(title) {
  return sanitizeProductTitle_(title)
    .replace(/https?:\/\/t\.me\/\S+/gi, '')
    .replace(/@?(?:delcomuz|agecomputer)\b/gi, '')
    .replace(/\b(delcom|age\s*computers?|fort\s*pro|fortpro|buzzshop)\b/gi, '')
    .replace(/(?:янгиюль|карасу|чилонзар)/gi, '')
    .replace(/\s+/g, ' ')
    .trim();
}

function extractBrand_(name) {
  const lower = String(name || '').toLowerCase();
  for (let i = 0; i < KNOWN_BRANDS.length; i++) {
    if (lower.indexOf(KNOWN_BRANDS[i].toLowerCase()) !== -1) {
      return KNOWN_BRANDS[i];
    }
  }
  return '';
}

function normalizeKey_(str) {
  return String(str || '').toLowerCase().replace(/[^a-z0-9а-яё]/gi, '');
}

function parseNumber_(val) {
  if (typeof val === 'number') return isNaN(val) ? 0 : val;
  let s = String(val || '').trim();
  if (!s) return 0;
  // Remove spaces & non-breaking spaces used as thousand separators (e.g. "289 200")
  s = s.replace(/[\s\u00A0]+/g, '');
  // Remove trailing comma (e.g. "85,")
  s = s.replace(/,+$/, '');
  // Convert decimal comma to dot (e.g. "25,5" -> "25.5")
  s = s.replace(',', '.');
  s = s.replace(/[^0-9.]/g, '');
  const n = parseFloat(s);
  return isNaN(n) ? 0 : n;
}

function roundToThousand_(n) {
  return Math.round(n / 1000) * 1000;
}

function formatInt_(n) {
  return String(Math.round(n)).replace(/\B(?=(\d{3})+(?!\d))/g, ' ');
}

function decodeHtmlEntities_(str) {
  return String(str || '')
    .replace(/&amp;/g, '&')
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>')
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&nbsp;/g, ' ');
}
