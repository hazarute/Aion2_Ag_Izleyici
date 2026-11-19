"use strict";
// app.js'in olay listesi arayüzünü sahte bir DOM ve sahte fetch ile node'da dener (tarayıcı ve
// ağ yok). Kullanım: node events_ui_check.js <app.js yolu>
const assert = require("node:assert/strict");
const path = require("node:path");

const timers = [];
global.setTimeout = function (fn) { timers.push(fn); return timers.length; };
global.clearTimeout = function () {};

class Stub {
  constructor(tag) {
    this.tag = tag;
    this.hidden = false;
    this.disabled = false;
    this.checked = false;
    this._text = "";
    this.value = "";
    this.className = "";
    this.dataset = {};
    this.children = [];
    this.handlers = {};
    this.classList = { toggle() {}, add() {}, remove() {} };
  }
  get textContent() { return this._text; }
  set textContent(value) {
    this._text = value;
    if (value === "") { this.children = []; }   // gerçek DOM'daki gibi: boş metin çocukları siler
  }
  addEventListener(name, fn) { (this.handlers[name] = this.handlers[name] || []).push(fn); }
  appendChild(node) { this.children.push(node); return node; }
  append(...nodes) { nodes.forEach((n) => this.children.push(n)); }
  remove() {}
  setAttribute() {}
  focus() {}
  click() {}
  fire(name) { (this.handlers[name] || []).forEach((fn) => fn({ target: this })); }
}

const elements = new Map();
function stub(id) {
  if (!elements.has(id)) { elements.set(id, new Stub(id)); }
  return elements.get(id);
}
stub("settings-panel").hidden = true;

global.document = {
  getElementById: stub, createElement: (tag) => new Stub(tag), addEventListener() {},
  body: new Stub("body"), documentElement: new Stub("html"), activeElement: null, hidden: false,
};
global.window = { addEventListener() {}, confirm: () => true, devicePixelRatio: 1 };
global.getComputedStyle = () => ({ getPropertyValue: () => "" });

const log = [];
let eventsReply = [];
let serverNow = Date.now();
let seriesReply = () => ({ now_ms: serverNow, series: {} });
const STATE = {
  running: false, warp: "unknown", db_path: "/x/izleyici.db", targets: [], window_options: [5, 15],
  presets: { latency_ms: [100], loss_pct: [1], jitter_ms: [30] },
  settings: {
    interval_s: 2, window_min: 15, game_main_port: 13328, auto_start: true,
    thresholds: { latency_ms: { yellow: 100, red: 200 }, loss_pct: { yellow: 1, red: 10 },
                  jitter_ms: { yellow: 30, red: 50 } },
    retention_days: { measurements: 7, events: 90 },
  },
};
function reply(status, data) {
  return { ok: status < 400, status, text: async () => JSON.stringify(data) };
}
global.fetch = async function (url, options) {
  const method = (options && options.method) || "GET";
  log.push({ method, url });
  if (url === "api/state") { return reply(200, STATE); }
  if (url.startsWith("api/series")) { return reply(200, seriesReply(url)); }
  if (url.startsWith("api/events")) { return reply(200, eventsReply); }
  return reply(404, { error: "Bulunamadı." });
};

const flush = () => new Promise((resolve) => setImmediate(resolve));
async function settle() { for (let i = 0; i < 5; i += 1) { await flush(); } }
async function runTimers() {
  const pending = timers.splice(0, timers.length);
  pending.forEach((fn) => fn());
  await settle();
}
const eventsCalls = () => log.filter((c) => c.url.startsWith("api/events"));

require(path.resolve(process.argv[2]));

const cellTexts = (row) => row.children.map((cell) => cell.textContent);

(async () => {
  // --- I3: olay satırı bağlantı hücresi ad ve adresi gösterir ---
  eventsReply = [
    { id: 3, target_name: "Oyun bağlantısı", host: "216.107.254.84", port: 443, metric: "jitter_ms",
      level: "red", start_local: "2026-11-19T21:06:47+03:00", end_local: "2026-11-19T21:06:55+03:00",
      worst_value: 168.2, threshold: 50, detail: "" },
    { id: 2, target_name: "Oyun bağlantısı", host: "3.108.113.18", port: 443, metric: "latency_ms",
      level: "red", start_local: "2026-11-19T21:05:00+03:00", end_local: null,
      worst_value: 300, threshold: 200, detail: "" },
    { id: 1, target_name: null, host: null, port: null, metric: "warp", level: "info",
      start_local: "2026-11-19T21:00:00+03:00", end_local: "2026-11-19T21:00:00+03:00",
      worst_value: null, threshold: null, detail: "WARP durumu: Bağlı → Bağlı değil" },
  ];
  await runTimers();
  const rows = stub("events-body").children;
  assert.equal(rows.length, 3);
  const [conn1] = rows[0].children.slice(2, 3);
  assert.equal(conn1.textContent, "Oyun bağlantısı");
  assert.equal(conn1.children.length, 1, "adres ayrı bir öğede, adın altında");
  assert.equal(conn1.children[0].textContent, "216.107.254.84:443");
  // aynı adlı ikinci bağlantı farklı adresle ayırt edilir
  assert.equal(rows[1].children[2].children[0].textContent, "3.108.113.18:443");
  assert.equal(rows[1].children[1].textContent, "sürüyor");
  // hedefsiz olay (WARP): yalnızca "—", adres öğesi yok, çökme yok
  assert.equal(rows[2].children[2].textContent, "—");
  assert.equal(rows[2].children[2].children.length, 0);
  assert.equal(cellTexts(rows[2])[6], "WARP durumu: Bağlı → Bağlı değil");

  // --- F1: duvar saati geri adımlayınca şeritler donmaz, seri baştan çekilir ---
  const T0 = Date.now();
  const sample = (ts) => [ts, 20, 1, 0, 1, "ok"];
  const sinceOf = (url) => Number(new URL("http://x/" + url).searchParams.get("since_ms"));
  const seriesUrls = () => log.filter((c) => c.url.startsWith("api/series")).map((c) => c.url);
  const windowMs = STATE.settings.window_min * 60 * 1000;
  serverNow = T0;
  seriesReply = () => ({ now_ms: serverNow,
    series: { 5: [sample(T0 - 4000), sample(T0 - 2000), sample(T0)] } });
  log.length = 0;
  await runTimers();                                   // ilk yoklama: tam çekim
  assert.equal(seriesUrls().length, 1);
  assert.ok(Math.abs(sinceOf(seriesUrls()[0]) - (T0 - windowMs)) < 5000, "ilk çekim pencere başından");
  await runTimers();                                   // normal artımlı yoklama
  assert.equal(seriesUrls().length, 2);
  assert.equal(sinceOf(seriesUrls()[1]), T0, "artımlı çekim son örnekten");

  // Sunucunun duvar saati 1 saat geri gitti: artımlı yanıt boş ve now_ms son örnekten geride.
  const stepped = T0 - 3600 * 1000 + 2000;
  seriesReply = (url) => {
    serverNow = stepped;
    if (sinceOf(url) === T0) { return { now_ms: stepped, series: {} }; }   // artımlı: hiçbir şey
    return { now_ms: stepped, series: { 5: [sample(stepped - 60000), sample(stepped - 1000),
                                            sample(T0)] } };               // T0: eski çizelge (gelecek)
  };
  log.length = 0;
  await runTimers();
  const urls = seriesUrls();
  assert.equal(urls.length, 2, "artımlı + hemen ardından tam çekim");
  assert.equal(sinceOf(urls[0]), T0);
  assert.ok(Math.abs(sinceOf(urls[1]) - (stepped - windowMs)) < 5000, "ikinci çekim baştan (tam)");
  // Sonraki yoklama yeniden tam çekim yapmaz; son örnek geleceğe ait satır sayılmaz.
  seriesReply = (url) => ({ now_ms: stepped + 2000, series: {} });
  log.length = 0;
  await runTimers();
  assert.equal(seriesUrls().length, 1, "döngü yok: tek artımlı çekim");
  assert.equal(sinceOf(seriesUrls()[0]), stepped - 1000, "gelecekteki eski satır son örnek olmaz");

  console.log("olay listesi arayüzü: tamam");
})().catch((error) => { console.error(error); process.exit(1); });
