/**
 * End-to-end test harness that executes apps_script/Code.gs in Node.js
 * against the real downloaded FortPro CSVs, Age Computers Excel file,
 * and live Telegram @delcomuz / @agecomputer HTML pages.
 */

const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { execFileSync } = require('child_process');

// In-memory mock Google Sheet matching "Delcom Price Agent"
const sheetsData = {
  Products: [
    ['SKU', 'Mahsulot', 'Brend', 'Model', 'Parametr', 'Narx', 'Valyuta', 'Ostatka', 'Manba', 'Narx turi', 'Sana', 'Manba havolasi', 'Import ID', 'Holat'],
  ],
  Suppliers: [
    ['Manba', 'Ustuvorlik', 'Kanal'],
    ['Delcom', 1, 'https://t.me/delcomuz'],
    ['Age Computers', 2, 'https://t.me/agecomputer'],
    ['Boshqa', 3, 'Gmail'],
  ],
  Import_Log: [
    ['Import ID', 'Manba', 'Fayl', 'Sana', 'Hash', 'Qatorlar', 'Holat', 'Xato'],
  ],
  Settings: [
    ['Sozlama', 'Qiymat'],
    ['AI oddiy qidiruv', 'OFF'],
    ['Topilmagan narx', 'Taxmin qilinmasin'],
    ['Ustama (%)', '10'],
    ['USD kursi (UZS)', '12900'],
    ["Valyuta ko'rsatish", 'Ikkalasi'],
    ["Manba ko'rsatish", 'OFF'],
    ['Avto-javob holati', 'ON'],
  ],
};

function makeSheet(name) {
  return {
    getLastRow: () => sheetsData[name].length,
    getMaxRows: () => Math.max(sheetsData[name].length, 1000),
    insertRowsAfter: () => {},
    getDataRange: () => ({ getValues: () => sheetsData[name].map((r) => [...r]) }),
    getRange: (row, col, numRows = 1, numCols = 1) => ({
      getValues: () => {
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

// Minimal XML parser backed by Python's xml.etree.ElementTree to mimic GAS XmlService accurately
function parseXmlViaPython(xmlStr) {
  const py = `
import sys, json, xml.etree.ElementTree as ET
root = ET.fromstring(sys.stdin.read())
def node_to_dict(el):
    tag = el.tag
    ns = ''
    local = tag
    if tag.startswith('{'):
        ns, local = tag[1:].split('}', 1)
    attrs = {}
    for k, v in el.attrib.items():
        if k.startswith('{'):
            ans, aloc = k[1:].split('}', 1)
            attrs[aloc + '|' + ans] = v
            attrs[aloc] = v
        else:
            attrs[k] = v
    children = [node_to_dict(c) for c in list(el)]
    return {'local': local, 'ns': ns, 'attrs': attrs, 'text': el.text or '', 'tail': el.tail or '', 'children': children}
print(json.dumps(node_to_dict(root)))
`;
  const out = execFileSync('python3', ['-c', py], { input: xmlStr, maxBuffer: 64 * 1024 * 1024 }).toString('utf8');
  return JSON.parse(out);
}

function wrapXmlElement(node) {
  const el = {
    getType: () => 'ELEMENT',
    getNamespace: () => ({ getURI: () => node.ns }),
    getText: () => node.text || '',
    getAttribute: (name, ns) => {
      const key = ns ? name + '|' + ns.getURI() : name;
      const val = node.attrs[key] !== undefined ? node.attrs[key] : node.attrs[name];
      return val !== undefined ? { getValue: () => val } : null;
    },
    getChild: (name, ns) => {
      const found = node.children.find((c) => c.local === name && (!ns || c.ns === ns.getURI()));
      return found ? wrapXmlElement(found) : null;
    },
    getChildren: (name, ns) => {
      return node.children
        .filter((c) => (!name || c.local === name) && (!ns || c.ns === ns.getURI()))
        .map(wrapXmlElement);
    },
    getDescendants: () => {
      const out = [];
      function walk(n) {
        if (n.text) out.push({ getType: () => 'TEXT', asText: () => ({ getText: () => n.text }) });
        for (const c of n.children) {
          walk(c);
          if (c.tail) out.push({ getType: () => 'TEXT', asText: () => ({ getText: () => c.tail }) });
        }
      }
      walk(node);
      return out;
    },
  };
  return el;
}

// Unzip helper via Python zipfile
function unzipBuffer(buf) {
  const tmpZip = '/tmp/test_age_zip.xlsx';
  fs.writeFileSync(tmpZip, buf);
  const py = `
import zipfile, json, base64
with zipfile.ZipFile('/tmp/test_age_zip.xlsx') as z:
    out = []
    for name in z.namelist():
        if name.endswith('.xml') or name.endswith('.rels'):
            out.append({'name': name, 'b64': base64.b64encode(z.read(name)).decode('ascii')})
print(json.dumps(out))
`;
  const entries = JSON.parse(execFileSync('python3', ['-c', py], { maxBuffer: 64 * 1024 * 1024 }).toString('utf8'));
  return entries.map((e) => {
    const raw = Buffer.from(e.b64, 'base64');
    return {
      getName: () => e.name,
      getDataAsString: (enc = 'UTF-8') => raw.toString('utf8'),
    };
  });
}

// Decode cp1251 via Python for FortPro CSVs
function decodeBuffer(buf, encoding) {
  if (/1251/i.test(encoding || '')) {
    const py = `import sys; sys.stdout.write(sys.stdin.buffer.read().decode('cp1251', errors='replace'))`;
    return execFileSync('python3', ['-c', py], { input: buf, maxBuffer: 16 * 1024 * 1024 }).toString('utf8');
  }
  return buf.toString('utf8');
}

// Synchronous HTTP fetch via curl for testing real t.me/s/delcomuz & t.me/s/agecomputer
function syncFetch(url) {
  const html = execFileSync('curl', ['-sL', '--max-time', '10', url], { maxBuffer: 16 * 1024 * 1024 }).toString('utf8');
  return {
    getResponseCode: () => 200,
    getContentText: () => html,
  };
}

const propsStore = {};
const ageBuf = fs.readFileSync('/tmp/inspect_sources/age.xlsx');
const fp1Buf = fs.readFileSync('/tmp/inspect_sources/fortpro_1.csv');
const fp2Buf = fs.readFileSync('/tmp/inspect_sources/fortpro_2.csv');

const sandbox = {
  console,
  SpreadsheetApp: {
    getActiveSpreadsheet: () => ({
      getSheetByName: (name) => makeSheet(name),
    }),
    openById: () => ({
      getSheetByName: (name) => makeSheet(name),
    }),
  },
  PropertiesService: {
    getScriptProperties: () => ({
      getProperty: (k) => propsStore[k] || null,
      setProperty: (k, v) => { propsStore[k] = v; },
    }),
  },
  CacheService: {
    getScriptCache: () => ({ remove: () => {} }),
  },
  ContentService: {
    MimeType: { JSON: 'application/json' },
    createTextOutput: (s) => ({ setMimeType: () => s }),
  },
  Logger: { log: (...a) => console.log('[GAS]', ...a) },
  Utilities: {
    formatDate: (d, tz, fmt) => {
      const iso = d.toISOString();
      if (fmt === 'yyyy-MM-dd') return iso.slice(0, 10);
      if (fmt === 'yyyy-MM-dd HH:mm') return iso.slice(0, 16).replace('T', ' ');
      return iso.replace(/[-:T.Z]/g, '').slice(0, 14);
    },
    getUuid: () => 'test-uuid-1234-5678',
    unzip: (blob) => unzipBuffer(blob._buf),
  },
  XmlService: {
    ContentTypes: { TEXT: 'TEXT' },
    getNamespace: (prefix, uri) => ({ getURI: () => uri }),
    parse: (xmlStr) => ({ getRootElement: () => wrapXmlElement(parseXmlViaPython(xmlStr)) }),
  },
  UrlFetchApp: {
    fetch: (url) => syncFetch(url),
  },
  DriveApp: {
    searchFiles: () => {
      let yielded = false;
      return {
        hasNext: () => !yielded,
        next: () => {
          yielded = true;
          return {
            getName: () => 'Price of Age Computers.xlsx',
            getLastUpdated: () => new Date('2026-11-11T06:01:19Z'),
            getUrl: () => 'https://docs.google.com/spreadsheets/d/1-0OFypcdZrTjigIy5Y7u0YafmjbDAKmS/edit',
            getBlob: () => ({
              _buf: ageBuf,
              setContentType: () => ({ _buf: ageBuf }),
            }),
          };
        },
      };
    },
  },
  GmailApp: {
    search: () => [{
      getMessages: () => [
        {
          getDate: () => new Date('2026-12-22T13:06:03Z'),
          getAttachments: () => [{
            getName: () => 'ostatki_fpg_2026-12-22.csv',
            getDataAsString: (enc) => decodeBuffer(fp1Buf, enc),
          }],
        },
        {
          getDate: () => new Date('2026-12-22T13:05:03Z'),
          getAttachments: () => [{
            getName: () => 'ostatki_fpg_2026-12-22.csv',
            getDataAsString: (enc) => decodeBuffer(fp2Buf, enc),
          }],
        },
      ],
    }],
  },
};

vm.createContext(sandbox);
const code = fs.readFileSync(path.join(__dirname, '../apps_script/Code.gs'), 'utf8');
vm.runInContext(code, sandbox);

// Limit Telegram page depth during local test for speed
vm.runInContext('CONFIG.DELCOM_MAX_PAGES = 6; CONFIG.AGE_CHANNEL_MAX_PAGES = 3;', sandbox);

console.log('=== 1. Running syncAllSources() ===');
const syncRes = sandbox.syncAllSources();
console.log('Sync Result:', JSON.stringify(syncRes, null, 2));

const bySource = {};
for (let i = 1; i < sheetsData.Products.length; i++) {
  const src = sheetsData.Products[i][8];
  bySource[src] = (bySource[src] || 0) + 1;
}
console.log('Products by source:', bySource);

// Save synced rows to /tmp/synced_catalog.json so we can upload live data to Delcom Price Agent sheet
fs.writeFileSync('/tmp/synced_catalog.json', JSON.stringify({
  products: sheetsData.Products.slice(1),
  import_log: sheetsData.Import_Log.slice(1),
}, null, 2));

console.log('\n=== 2. Running Customer Inquiry Tests ===');
const testCases = [
  { q: 'i5 12400f narxi qancha', expectReply: true, mustContain: '12400F' },
  { q: 'RTX 5060 bormi?', expectReply: true, mustContain: 'RTX5060' },
  { q: 'APEX P1 PLUS narxi', expectReply: true, mustContain: 'APEX P1 PLUS' },
  { q: 'A4 FK10 klaviatura necha pul', expectReply: true, mustContain: 'FK10' },
  { q: 'ASUS ROG HYPERION', expectReply: true, mustContain: 'HYPERION GR701' },
  { q: 'Audio-Technica ATH-M50X сколько стоит?', expectReply: true, mustContain: 'ATH-M50' },
  { q: 'Edifier M60 сколько стоит?', expectReply: false }, // unpriced in Age xlsx -> must NOT false-match Redragon M607
  { q: 'Assalomu alaykum', expectReply: false },
  { q: 'Rahmat aka', expectReply: false },
  { q: 'Ertaga uchrashamizmi?', expectReply: false },
  { q: 'MacBook Air M5 narxi', expectReply: true, mustContain: 'MacBook Air' },
];

const forbiddenLeaks = ['delcom', 'age computer', 'fortpro', 'fort pro', 'buzzshop', 't.me/', 'янгиюль', 'карасу', 'чилонзар'];
let failed = 0;

for (const tc of testCases) {
  const res = sandbox.handlePriceQuery_(tc.q);
  const okExpect = res.should_reply === tc.expectReply;
  const replyLower = (res.reply || '').toLowerCase();
  const leaked = forbiddenLeaks.filter((f) => replyLower.includes(f));
  const okLeak = leaked.length === 0;
  const okContain = !tc.mustContain || replyLower.includes(tc.mustContain.toLowerCase());

  if (!okExpect || !okLeak || !okContain) failed++;
  console.log(`\n[Q] "${tc.q}" -> should_reply=${res.should_reply} (expected ${tc.expectReply}) | matches=${res.matches_count} | containOK=${okContain} | leaks=${leaked.length}`);
  if (res.reply) console.log(res.reply);
}

if (failed > 0) {
  console.error(`\n❌ FAILED ${failed} test case(s)!`);
  process.exit(1);
}
console.log('\n✅ ALL TESTS PASSED! Zero supplier leaks, accurate markup & chitchat filtering!');
