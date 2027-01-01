/**
 * Offline, deterministic unit & integration test suite for apps_script/Code.gs.
 *
 * Covers:
 *  1. Narx qidiruv (price search, brand isolation, synonyms, chitchat, zero supplier leaks)
 *  2. Ustama hisoblash (USD/UZS markup, rounding, display modes, invalid usdRate guard)
 *  3. Telegram Webhook ishlashi (Business DM, Standard Bot, webhook secret, fail-closed admin)
 *  4. Chat holatini saqlash (per-chat pause/resume in PropertiesService & Userbot JSON API)
 *  5. Narx sinxronizatsiyasi & CacheService (FortPro CSV, partial sync preservation, cache hit/invalidation)
 */

const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const CODE_PATH = path.join(__dirname, '../apps_script/Code.gs');
const CODE_SOURCE = fs.readFileSync(CODE_PATH, 'utf8');

function createHarness(options = {}) {
  const sheetsData = {
    Products: [
      ['SKU', 'Mahsulot', 'Brend', 'Model', 'Parametr', 'Narx', 'Valyuta', 'Ostatka', 'Manba', 'Narx turi', 'Sana', 'Manba havolasi', 'Import ID', 'Holat'],
      ['INT-12400F', 'Intel Core i5-12400F LGA1700 Delcom', 'Intel', 'i5-12400F', '6C/12T', 110, 'USD', 'Bor', 'Delcom', 'Opt', '2026-12-20', 'https://t.me/delcomuz/1', 'IMP-0', 'ACTIVE'],
      ['ZOT-5060', 'Zotac GeForce RTX 5060 8GB Twin Edge', 'Zotac', 'RTX5060', 'GDDR7', 380, 'USD', 'Bor', 'Age Computers', 'Opt', '2026-12-20', 'https://t.me/agecomputer/2', 'IMP-0', 'ACTIVE'],
      ['A4-FK10', 'A4. FK10 Klaviatura Black FortPro Янгиюль', 'A4Tech', 'FK10', 'USB', 120000, 'UZS', '12', 'FortPro', "So'm", '2026-12-20', 'Gmail', 'IMP-0', 'ACTIVE'],
      ['RED-M607', 'Redragon M607 Griffin Mouse', 'Redragon', 'M607', 'RGB', 15, 'USD', 'Bor', 'Age Computers', 'Opt', '2026-12-20', '', 'IMP-0', 'ACTIVE'],
      ['ZOT-50600', 'Generic Cable 50600 Model', 'Generic', '50600', '', 5, 'USD', 'Bor', 'Delcom', 'Opt', '2026-12-20', '', 'IMP-0', 'ACTIVE'],
      ['OLD-GPU', 'Discontinued RTX 5060 Old', 'Zotac', 'RTX5060-OLD', '', 100, 'USD', 'Yoq', 'Delcom', 'Opt', '2026-01-01', '', 'IMP-0', 'INACTIVE'],
    ],
    Suppliers: [
      ['Manba', 'Ustuvorlik', 'Kanal'],
      ['Delcom', 1, 'https://t.me/delcomuz'],
      ['Age Computers', 2, 'https://t.me/agecomputer'],
      ['FortPro', 3, 'Gmail'],
    ],
    Import_Log: [
      ['Import ID', 'Manba', 'Fayl', 'Sana', 'Hash', 'Qatorlar', 'Holat', 'Xato'],
    ],
    Settings: [
      ['Sozlama', 'Qiymat'],
      ['Ustama (%)', String(options.markupPercent !== undefined ? options.markupPercent : 10)],
      ['USD kursi (UZS)', String(options.usdRate !== undefined ? options.usdRate : 12900)],
      ["Valyuta ko'rsatish", options.currencyDisplay || 'Ikkalasi'],
      ["Manba ko'rsatish", 'OFF'],
      ['Avto-javob holati', options.autoReply === false ? 'OFF' : 'ON'],
    ],
  };

  let sheetReadCount = 0;
  const propsStore = Object.assign(
    {
      API_SECRET: 'test-api-secret-xyz',
      TELEGRAM_BOT_TOKEN: '123456:TEST_BOT_TOKEN',
    },
    options.props || {}
  );
  const cacheStore = {};
  const sentMessages = [];
  const fetchCalls = [];

  function makeSheet(name) {
    return {
      getLastRow: () => sheetsData[name].length,
      getMaxRows: () => Math.max(sheetsData[name].length, 1000),
      insertRowsAfter: () => {},
      getDataRange: () => ({ getValues: () => sheetsData[name].map((r) => [...r]) }),
      getRange: (row, col, numRows = 1, numCols = 1) => ({
        getValues: () => {
          if (name === 'Products') sheetReadCount++;
          const out = [];
          for (let r = row - 1; r < row - 1 + numRows; r++) {
            const src = sheetsData[name][r] || [];
            const rowOut = [];
            for (let c = col - 1; c < col - 1 + numCols; c++) {
              rowOut.push(src[c] !== undefined ? src[c] : '');
            }
            out.push(rowOut);
          }
          return out;
        },
        clearContent: () => {
          sheetsData[name] = sheetsData[name].slice(0, row - 1);
        },
        setValues: (vals) => {
          for (let i = 0; i < vals.length; i++) {
            sheetsData[name][row - 1 + i] = vals[i];
          }
        },
        setValue: (v) => {
          if (!sheetsData[name][row - 1]) sheetsData[name][row - 1] = [];
          sheetsData[name][row - 1][col - 1] = v;
        },
      }),
      appendRow: (r) => sheetsData[name].push(r),
    };
  }

  const sandbox = {
    console,
    Date,
    Math,
    JSON,
    RegExp,
    Set,
    Array,
    Object,
    String,
    Number,
    Boolean,
    Error,
    parseInt,
    parseFloat,
    isNaN,
    encodeURIComponent,
    SpreadsheetApp: {
      getActiveSpreadsheet: () => ({ getSheetByName: (name) => makeSheet(name) }),
      openById: () => ({ getSheetByName: (name) => makeSheet(name) }),
    },
    PropertiesService: {
      getScriptProperties: () => ({
        getProperty: (k) => (Object.prototype.hasOwnProperty.call(propsStore, k) ? propsStore[k] : null),
        setProperty: (k, v) => { propsStore[k] = String(v); },
      }),
    },
    CacheService: {
      getScriptCache: () => ({
        get: (k) => (Object.prototype.hasOwnProperty.call(cacheStore, k) ? cacheStore[k] : null),
        put: (k, v) => { cacheStore[k] = String(v); },
        remove: (k) => { delete cacheStore[k]; },
        removeAll: (keys) => { keys.forEach((k) => delete cacheStore[k]); },
      }),
    },
    ContentService: {
      MimeType: { JSON: 'application/json' },
      createTextOutput: (s) => ({
        _text: s,
        setMimeType: () => s,
      }),
    },
    Logger: { log: () => {} },
    Utilities: {
      formatDate: (d, tz, fmt) => {
        const iso = d.toISOString();
        if (fmt === 'yyyy-MM-dd') return iso.slice(0, 10);
        if (fmt === 'yyyy-MM-dd HH:mm') return iso.slice(0, 16).replace('T', ' ');
        return iso.replace(/[-:T.Z]/g, '').slice(0, 14);
      },
      getUuid: () => '11111111-2222-3333-4444-555555555555',
    },
    UrlFetchApp: {
      fetch: (url, opts) => {
        fetchCalls.push({ url, opts });
        if (url.includes('/sendMessage')) {
          sentMessages.push(JSON.parse(opts.payload));
        }
        return {
          getResponseCode: () => 200,
          getContentText: () => '{"ok":true}',
        };
      },
    },
    DriveApp: {
      searchFiles: () => ({ hasNext: () => false }),
    },
    GmailApp: {
      search: () => [],
    },
  };

  vm.createContext(sandbox);
  vm.runInContext(CODE_SOURCE, sandbox);

  return {
    sandbox,
    sheetsData,
    propsStore,
    cacheStore,
    sentMessages,
    fetchCalls,
    getSheetReadCount: () => sheetReadCount,
  };
}

let passed = 0;
let failed = 0;

function runTest(name, fn) {
  try {
    fn();
    passed++;
    console.log(`  PASS  ${name}`);
  } catch (err) {
    failed++;
    console.error(`  FAIL  ${name}\n        ${err && err.stack ? err.stack : err}`);
  }
}

console.log('Running Apps Script Offline Test Suite...');

// 1. Price search & supplier privacy
runTest('Price search: finds i5-12400F, applies 10% markup, strips supplier leaks', () => {
  const { sandbox } = createHarness({ markupPercent: 10, usdRate: 12900 });
  const res = sandbox.handlePriceQuery_('i5 12400f narxi qancha');
  assert.strictEqual(res.should_reply, true);
  assert.strictEqual(res.matches_count, 1);
  assert.ok(res.reply.includes('12400F'));
  assert.ok(res.reply.includes('$121'));
  const low = res.reply.toLowerCase();
  for (const leak of ['delcom', 'age computer', 'fortpro', 'янгиюль', 't.me/']) {
    assert.ok(!low.includes(leak), `Supplier leak detected: ${leak}`);
  }
});

runTest('Price search: rejects partial digit match (RTX 5060 must not match 50600 or INACTIVE)', () => {
  const { sandbox } = createHarness();
  const res = sandbox.handlePriceQuery_('RTX 5060 bormi?');
  assert.strictEqual(res.should_reply, true);
  assert.ok(res.reply.includes('RTX 5060'));
  assert.ok(!res.reply.includes('50600'));
  assert.ok(!res.reply.includes('Discontinued'));
});

runTest('Price search: brand enforcement prevents Edifier M60 matching Redragon M607', () => {
  const { sandbox } = createHarness();
  const res = sandbox.handlePriceQuery_('Edifier M60 narxi?');
  assert.strictEqual(res.should_reply, false);
});

runTest('Price search: Uzbek synonym & warehouse leak stripping (A4 FK10 klaviatura)', () => {
  const { sandbox } = createHarness({ markupPercent: 10, usdRate: 12900 });
  const res = sandbox.handlePriceQuery_('A4 FK10 klaviatura necha pul');
  assert.strictEqual(res.should_reply, true);
  assert.ok(res.reply.includes('A4Tech FK10'));
  assert.ok(res.reply.includes("132 000 so'm"));
  assert.ok(!res.reply.toLowerCase().includes('fortpro'));
  assert.ok(!res.reply.toLowerCase().includes('янгиюль'));
});

runTest('Price search: ignores pure greetings and non-hardware chitchat', () => {
  const { sandbox } = createHarness();
  for (const msg of ['Assalomu alaykum', 'Rahmat', 'Ok', 'Ertaga uchrashamizmi?']) {
    const res = sandbox.handlePriceQuery_(msg);
    assert.strictEqual(res.should_reply, false, `Expected no reply for "${msg}"`);
  }
});

// 2. Markup calculation
runTest('Markup calculation: USD < $20 half-dollar ceiling, >= $20 integer ceiling, UZS rounding', () => {
  const { sandbox } = createHarness();
  const settingsBoth = { markupPercent: 10, usdRate: 12900, currencyDisplay: 'Ikkalasi' };
  const settingsUsd = { markupPercent: 15, usdRate: 12900, currencyDisplay: 'USD' };
  const settingsUzs = { markupPercent: 0, usdRate: 12900, currencyDisplay: 'UZS' };

  // 10.1 * 1.10 = 11.11 -> <20 rounds up to nearest 0.5 -> $11.5
  assert.ok(sandbox.formatFinalPrice_(10.1, 'USD', settingsBoth).startsWith('$11.5'));
  // 110 * 1.10 = 121 -> $121 (≈ 1 561 000 so'm)
  assert.strictEqual(sandbox.formatFinalPrice_(110, 'USD', settingsBoth), "$121 (≈ 1 561 000 so'm)");
  // 100 * 1.15 = 115 -> $115
  assert.strictEqual(sandbox.formatFinalPrice_(100, 'USD', settingsUsd), '$115');
  // 100 USD at 0% markup in UZS mode -> 1 290 000 so'm
  assert.strictEqual(sandbox.formatFinalPrice_(100, 'USD', settingsUzs), "1 290 000 so'm");
  // UZS base with invalid usdRate falls back safely without Infinity/NaN
  const safeStr = sandbox.formatFinalPrice_(120000, 'UZS', { markupPercent: 10, usdRate: 0, currencyDisplay: 'Ikkalasi' });
  assert.ok(!safeStr.includes('Infinity') && !safeStr.includes('NaN'));
});

// 3. Telegram Webhooks & Security
runTest('Telegram Business webhook: replies to customer and blocks owner/bot/self-reply loops', () => {
  const { sandbox, sentMessages } = createHarness({
    props: { TELEGRAM_WEBHOOK_SECRET: 'wh-sec-123' },
  });

  // Unauthorized webhook (missing wh_secret) must be rejected
  const unauthRaw = sandbox.doPost({
    parameter: {},
    postData: {
      contents: JSON.stringify({
        business_message: {
          chat: { id: 5001 },
          from: { id: 5001, is_bot: false },
          business_connection_id: 'biz_1',
          text: 'RTX 5060 narxi',
        },
      }),
    },
  });
  assert.strictEqual(JSON.parse(unauthRaw).ok, false);
  assert.strictEqual(sentMessages.length, 0);

  // Authorized customer business message -> sends reply with business_connection_id
  const okRaw = sandbox.doPost({
    parameter: { wh_secret: 'wh-sec-123' },
    postData: {
      contents: JSON.stringify({
        business_message: {
          chat: { id: 5001 },
          from: { id: 5001, is_bot: false },
          business_connection_id: 'biz_1',
          text: 'RTX 5060 narxi',
        },
      }),
    },
  });
  assert.strictEqual(JSON.parse(okRaw).ok, true);
  assert.strictEqual(sentMessages.length, 1);
  assert.strictEqual(sentMessages[0].chat_id, 5001);
  assert.strictEqual(sentMessages[0].business_connection_id, 'biz_1');

  // Outgoing message from owner (from.id !== chat.id) even WITHOUT OWNER_TELEGRAM_ID set -> ignored
  sandbox.doPost({
    parameter: { wh_secret: 'wh-sec-123' },
    postData: {
      contents: JSON.stringify({
        business_message: {
          chat: { id: 5001 },
          from: { id: 999999, is_bot: false },
          business_connection_id: 'biz_1',
          text: 'RTX 5060 narxi',
        },
      }),
    },
  });
  assert.strictEqual(sentMessages.length, 1);

  // Message sent by business bot itself -> ignored
  sandbox.doPost({
    parameter: { wh_secret: 'wh-sec-123' },
    postData: {
      contents: JSON.stringify({
        business_message: {
          chat: { id: 5001 },
          from: { id: 5001, is_bot: false },
          sender_business_bot: { id: 777 },
          business_connection_id: 'biz_1',
          text: 'RTX 5060 narxi',
        },
      }),
    },
  });
  assert.strictEqual(sentMessages.length, 1);
});

runTest('Standard Telegram webhook: fail-closed admin protection when ADMIN_CHAT_ID is unset or wrong', () => {
  // No ADMIN_CHAT_ID configured -> /ustama and /sync MUST be denied
  const h1 = createHarness();
  h1.sandbox.doPost({
    parameter: {},
    postData: {
      contents: JSON.stringify({
        message: { chat: { id: 7777 }, from: { id: 7777 }, text: '/ustama 0' },
      }),
    },
  });
  assert.strictEqual(h1.sandbox.getSettings_().markupPercent, 10);
  assert.ok(h1.sentMessages[0].text.includes('faqat admin'));

  // With ADMIN_CHAT_ID configured -> valid range accepted, out-of-range rejected
  const h2 = createHarness({ props: { ADMIN_CHAT_ID: '8888' } });
  h2.sandbox.doPost({
    parameter: {},
    postData: {
      contents: JSON.stringify({
        message: { chat: { id: 8888 }, from: { id: 8888 }, text: '/ustama 999' },
      }),
    },
  });
  assert.strictEqual(h2.sandbox.getSettings_().markupPercent, 10);
  assert.ok(h2.sentMessages[0].text.includes('0 dan 300'));

  h2.sandbox.doPost({
    parameter: {},
    postData: {
      contents: JSON.stringify({
        message: { chat: { id: 8888 }, from: { id: 8888 }, text: '/ustama 15' },
      }),
    },
  });
  assert.strictEqual(h2.sandbox.getSettings_().markupPercent, 15);
});

runTest('doGet status hides markup_percent when unauthenticated and shows it when authenticated', () => {
  const { sandbox } = createHarness({ markupPercent: 12 });
  const pubRes = JSON.parse(sandbox.doGet({ parameter: { action: 'status' } }));
  assert.strictEqual(pubRes.ok, true);
  assert.strictEqual(pubRes.markup_percent, undefined);

  const authRes = JSON.parse(sandbox.doGet({ parameter: { action: 'status', key: 'test-api-secret-xyz' } }));
  assert.strictEqual(authRes.ok, true);
  assert.strictEqual(authRes.markup_percent, 12);
});

// 4. Chat state persistence
runTest('Chat state persistence: disable/enable via Userbot JSON API blocks & restores replies', () => {
  const { sandbox, sentMessages } = createHarness();
  const disableRes = JSON.parse(
    sandbox.doPost({
      parameter: {},
      postData: {
        contents: JSON.stringify({
          api_key: 'test-api-secret-xyz',
          action: 'chat_state',
          mode: 'disable',
          chat_id: 5001,
        }),
      },
    })
  );
  assert.strictEqual(disableRes.ok, true);
  assert.strictEqual(disableRes.is_disabled, true);
  assert.deepStrictEqual(disableRes.disabled_chats, ['5001']);

  // Userbot search with disabled chat_id -> blocked
  const blockedSearch = JSON.parse(
    sandbox.doPost({
      parameter: {},
      postData: {
        contents: JSON.stringify({
          api_key: 'test-api-secret-xyz',
          action: 'search',
          chat_id: 5001,
          text: 'i5 12400f narxi',
        }),
      },
    })
  );
  assert.strictEqual(blockedSearch.should_reply, false);
  assert.strictEqual(blockedSearch.reason, 'chat_disabled');

  // Business webhook for disabled chat -> silent
  sandbox.doPost({
    parameter: {},
    postData: {
      contents: JSON.stringify({
        business_message: {
          chat: { id: 5001 },
          from: { id: 5001, is_bot: false },
          business_connection_id: 'biz_1',
          text: 'i5 12400f narxi',
        },
      }),
    },
  });
  assert.strictEqual(sentMessages.length, 0);

  // Re-enable chat -> replies resume
  const enableRes = JSON.parse(
    sandbox.doPost({
      parameter: {},
      postData: {
        contents: JSON.stringify({
          api_key: 'test-api-secret-xyz',
          action: 'chat_state',
          mode: 'enable',
          chat_id: 5001,
        }),
      },
    })
  );
  assert.strictEqual(enableRes.is_disabled, false);

  const allowedSearch = JSON.parse(
    sandbox.doPost({
      parameter: {},
      postData: {
        contents: JSON.stringify({
          api_key: 'test-api-secret-xyz',
          action: 'search',
          chat_id: 5001,
          text: 'i5 12400f narxi',
        }),
      },
    })
  );
  assert.strictEqual(allowedSearch.should_reply, true);
});

// 5. Sync preservation, CSV parsing & CacheService
runTest('CacheService: second query hits chunked cache without re-reading Products sheet', () => {
  const { sandbox, getSheetReadCount } = createHarness();
  sandbox.handlePriceQuery_('i5 12400f narxi');
  assert.strictEqual(getSheetReadCount(), 1);
  sandbox.handlePriceQuery_('RTX 5060 narxi');
  assert.strictEqual(getSheetReadCount(), 1); // Served from CacheService!
  sandbox.invalidateProductsCache_();
  sandbox.handlePriceQuery_('RTX 5060 narxi');
  assert.strictEqual(getSheetReadCount(), 2); // Re-read after invalidation
});

runTest('Sync resilience: partial source failure preserves existing rows of failed sources', () => {
  const { sandbox, sheetsData } = createHarness();
  // Simulate Delcom throwing an exception while Age & FortPro succeed with empty items
  sandbox.syncDelcomChannel_ = () => { throw new Error('Telegram rate limit'); };
  sandbox.syncAgeComputers_ = () => ({ items: [], sourceLabel: 'mock' });
  sandbox.syncFortProGmail_ = () => ({ items: [], sourceLabel: 'mock' });

  const syncRes = sandbox.syncAllSources();
  assert.strictEqual(syncRes.ok, true);
  assert.deepStrictEqual(Array.from(syncRes.failed_sources), ['delcom']);
  // Existing Delcom rows from before sync must still exist in Products sheet!
  const remainingDelcom = sheetsData.Products.slice(1).filter((r) => r[8] === 'Delcom');
  assert.ok(remainingDelcom.length >= 1, 'Failed source rows must be preserved on partial sync failure');
});

runTest('FortPro CSV parser: computes stock minus reserve and detects UZS currency', () => {
  const { sandbox } = createHarness();
  const csv = [
    'Наименование;Витрина;Склад;Резерв;Цена',
    'A4Tech Bloody W90 Max;5;3;2;320 000',
    'Out Of Stock Mouse;1;0;2;150 000',
  ].join('\n');
  const rows = sandbox.parseFortProCsv_(csv, '2026-12-30', 'IMP-TEST');
  assert.strictEqual(rows.length, 1);
  assert.strictEqual(rows[0][6], 'UZS');
  assert.strictEqual(rows[0][7], '6'); // 5 + 3 - 2 = 6
  assert.strictEqual(rows[0][5], 320000);
});

runTest('Holiday greetings: replies warmly in UZ/RU/EN without hijacking hardware queries', () => {
  const { sandbox } = createHarness();
  const uz = sandbox.handlePriceQuery_('Kirib kelayotgan Yangi yilingiz bilan!');
  assert.strictEqual(uz.should_reply, true);
  assert.strictEqual(uz.reason, 'holiday_new_year');
  assert.ok(uz.reply.includes('Yangi yil bilan'));

  const ru = sandbox.handlePriceQuery_('С наступающим Новым годом!');
  assert.strictEqual(ru.should_reply, true);
  assert.ok(ru.reply.toLowerCase().includes('с новым годом'));

  const en = sandbox.handlePriceQuery_('Happy New Year!');
  assert.strictEqual(en.should_reply, true);
  assert.ok(en.reply.includes('Happy New Year'));

  const mixed = sandbox.handlePriceQuery_('Yangi yilingiz bilan! RTX 5060 narxi qancha?');
  assert.strictEqual(mixed.should_reply, true);
  assert.ok(mixed.reply.includes('RTX 5060'));

  const longUz = [
    'Assalomu alaykum qadrli do\'stim!',
    'Kirib kelayotgan Yangi 2027-yil muborak bo\'lsin!',
    'Xonadoningizga tinchlik, fayz-baraka va quvonch tilayman.',
    'Oilangiz bilan doimo sog\'-salomat va omadli bo\'ling!',
  ].join('\n');
  const longRes = sandbox.handlePriceQuery_(longUz);
  assert.strictEqual(longRes.should_reply, true);
  assert.ok(longRes.reply.length > uz.reply.length + 100);
  assert.ok(longRes.reply.includes('samimiy tilaklaringiz'));
});

runTest('Holiday media: reply to captions and plain emojis, ignore sticker metadata', () => {
  const { sandbox, sentMessages } = createHarness();
  sandbox.handleTelegramBusinessMessage_({
    business_connection_id: 'biz_hol',
    chat: { id: 7001, type: 'private' },
    from: { id: 7001, is_bot: false },
    photo: [{ file_id: 'p1' }],
    caption: 'Yangi yilingiz bilan! 🎄',
  });
  sandbox.handleTelegramBusinessMessage_({
    business_connection_id: 'biz_hol',
    chat: { id: 7001, type: 'private' },
    from: { id: 7001, is_bot: false },
    sticker: { emoji: '🎄', set_name: 'S_Novym_Godom_2027' },
  });
  sandbox.handleTelegramStandardMessage_({
    chat: { id: 7002, type: 'private' },
    from: { id: 7002, is_bot: false },
    sticker: { emoji: '👍', set_name: 'PlainThumbs' },
  });
  sandbox.handleTelegramStandardMessage_({
    chat: { id: 7003, type: 'private' },
    from: { id: 7003, is_bot: false },
    text: '🎄🎉',
  });

  assert.strictEqual(sentMessages.length, 2);
  assert.ok(sentMessages[0].text.includes('Yangi yil bilan'));
  assert.ok(sentMessages[1].text.includes('Yangi yil bilan'));
});

runTest('Sticker packs cannot trigger Hayit or March 8 in standard or Business chats', () => {
  const { sandbox, sentMessages } = createHarness();
  for (const sticker of [{ emoji: '🙏', set_name: 'RamazonHayitPack' },
                         { emoji: '🌷', set_name: '8MartPack' }]) {
    const msg = { chat: { id: 7001, type: 'private' }, from: { id: 7001 }, sticker };
    sandbox.handleTelegramStandardMessage_(msg);
    sandbox.handleTelegramBusinessMessage_({ ...msg, business_connection_id: 'biz_hol' });
  }
  assert.strictEqual(sentMessages.length, 0);
  assert.strictEqual(sandbox.matchHolidayStickerOrMedia_({ document: { file_name: '8mart.webp' } }), null);
  assert.strictEqual(sandbox.matchHolidayStickerOrMedia_({ video: { file_name: 'yangi_yil.mp4' } }).key, 'new_year');
});

console.log(`\nApps Script Unit Suite Result: ${passed} passed, ${failed} failed.`);
if (failed > 0) {
  process.exit(1);
}
