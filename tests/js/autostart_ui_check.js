"use strict";
// app.js'in "Açılış" bölümünü sahte bir DOM ve sahte fetch ile node'da dener (tarayıcı, ağ ve
// systemctl yok). Kullanım: node autostart_ui_check.js <app.js yolu>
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
    this.textContent = "";
    this.value = "";
    this.className = "";
    this.dataset = {};
    this.children = [];
    this.handlers = {};
    this.classList = { toggle() {}, add() {}, remove() {} };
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
stub("settings-panel").hidden = true;      // gerçek sayfada panel kapalı başlar
stub("autostart-error").hidden = true;
stub("autostart-unavailable").hidden = true;
stub("autostart-toggle").disabled = true;

global.document = {
  getElementById: stub, createElement: (tag) => new Stub(tag), addEventListener() {},
  body: new Stub("body"), documentElement: new Stub("html"), activeElement: null, hidden: false,
};
global.window = { addEventListener() {}, confirm: () => true, devicePixelRatio: 1 };
global.getComputedStyle = () => ({ getPropertyValue: () => "" });

const log = [];                 // { method, url, body, headers }
let autostartStatus = { enabled: false, available: true, message: null };
let postPending = null;         // { resolve, reject }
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
  log.push({ method, url, body: options && options.body, headers: options && options.headers });
  if (url === "api/autostart" && method === "POST") {
    return new Promise((resolve, reject) => { postPending = { resolve, reject }; });
  }
  if (url === "api/autostart") { return reply(200, autostartStatus); }
  if (url === "api/state") { return reply(200, STATE); }
  if (url.startsWith("api/series")) { return reply(200, { now_ms: Date.now(), series: {} }); }
  if (url.startsWith("api/events")) { return reply(200, []); }
  return reply(404, { error: "Bulunamadı." });
};

const flush = () => new Promise((resolve) => setImmediate(resolve));
async function settle() { for (let i = 0; i < 5; i += 1) { await flush(); } }
async function runTimers() {
  const pending = timers.splice(0, timers.length);
  pending.forEach((fn) => fn());
  await settle();
}
const autostartCalls = (method) => log.filter((c) => c.url === "api/autostart" && c.method === method);

require(path.resolve(process.argv[2]));

(async () => {
  const box = stub("autostart-toggle");
  const errorBox = stub("autostart-error");
  const stateText = stub("autostart-state");
  const panel = stub("settings-panel");

  // Sayfa açılışında ve yoklamalarda autostart ucu çağrılmaz.
  await runTimers();
  await runTimers();
  assert.equal(autostartCalls("GET").length, 0, "yoklama autostart durumunu çekmemeli");
  assert.equal(box.disabled, true, "durum gelmeden kutu kapalı");

  // Panel açılınca durum bir kez çekilir.
  stub("settings-btn").fire("click");
  await settle();
  assert.equal(panel.hidden, false);
  assert.equal(autostartCalls("GET").length, 1);
  assert.equal(box.disabled, false);
  assert.equal(box.checked, false);
  assert.equal(stateText.textContent, "Kapalı");
  assert.equal(errorBox.hidden, true);

  // Çift tıklama: ilk istek sürerken ikinci değişiklik yeni istek göndermez; yoklama
  // koruma bayrağını sıfırlamaz.
  box.checked = true;
  box.fire("change");
  box.fire("change");
  box.fire("change");
  await settle();
  assert.equal(autostartCalls("POST").length, 1, "tek istek gitmeli");
  assert.equal(box.disabled, true, "istek sürerken kutu kapalı");
  await runTimers();   // yoklama koşar (durum + seri)
  assert.equal(box.disabled, true, "yoklama kutuyu açmamalı");
  box.fire("change");
  assert.equal(autostartCalls("POST").length, 1, "yoklamadan sonra da tek istek");
  assert.equal(autostartCalls("GET").length, 1, "yoklama autostart durumunu çekmemeli");
  const post = autostartCalls("POST")[0];
  assert.deepEqual(JSON.parse(post.body), { enabled: true });
  assert.equal(post.headers["Content-Type"], "application/json");
  autostartStatus = { enabled: true, available: true, message: null };
  postPending.resolve(reply(200, autostartStatus));
  await settle();
  assert.equal(box.disabled, false);
  assert.equal(box.checked, true);
  assert.equal(stateText.textContent, "Açık");
  assert.equal(errorBox.hidden, true);

  // Sunucu hatası: metin olduğu gibi gösterilir, kutu gerçek duruma döner ve yeniden açılır.
  box.checked = false;
  box.fire("change");
  await settle();
  assert.deepEqual(JSON.parse(autostartCalls("POST")[1].body), { enabled: false });
  postPending.resolve(reply(400, { error: "Servis dosyası yazılamadı." }));
  await settle();
  assert.equal(errorBox.textContent, "Servis dosyası yazılamadı.");
  assert.equal(errorBox.hidden, false);
  assert.equal(box.checked, true, "değişmeyen gerçek durum gösterilir");
  assert.equal(stateText.textContent, "Açık");
  assert.equal(box.disabled, false);

  // Başarılı bir sonraki değişiklik hata kutusunu temizler.
  box.checked = false;
  box.fire("change");
  await settle();
  autostartStatus = { enabled: false, available: true, message: null };
  postPending.resolve(reply(200, autostartStatus));
  await settle();
  assert.equal(errorBox.hidden, true);
  assert.equal(errorBox.textContent, "");
  assert.equal(stateText.textContent, "Kapalı");

  // Sunucuya ulaşılamazsa kutu eski duruma döner ve yeniden kullanılabilir.
  box.checked = true;
  box.fire("change");
  await settle();
  postPending.reject(new TypeError("fetch failed"));
  await settle();
  assert.equal(box.checked, false);
  assert.equal(box.disabled, false);
  assert.equal(stub("offline-banner").hidden, false);

  // Panel kapanıp açılınca durum yeniden çekilir; systemd yoksa kutu kapalı ve not görünür.
  const before = autostartCalls("GET").length;
  stub("settings-btn").fire("click");   // kapat
  await settle();
  assert.equal(autostartCalls("GET").length, before, "kapanırken çekilmez");
  autostartStatus = { enabled: false, available: false,
                      message: "Bu bilgisayarda otomatik başlatma kullanılamıyor (systemd bulunamadı)." };
  stub("settings-btn").fire("click");   // aç
  await settle();
  assert.equal(autostartCalls("GET").length, before + 1);
  assert.equal(box.disabled, true);
  assert.equal(box.checked, false);
  assert.equal(stub("autostart-unavailable").hidden, false);
  assert.equal(stateText.textContent, "");

  // Durum alınırken sunucu hata verirse kutuda gösterilir.
  stub("settings-btn").fire("click");
  autostartStatus = null;
  const realFetch = global.fetch;
  global.fetch = async function (url, options) {
    if (url === "api/autostart") { return reply(400, { error: "Durum okunamadı." }); }
    return realFetch(url, options);
  };
  stub("settings-btn").fire("click");
  await settle();
  assert.equal(errorBox.textContent, "Durum okunamadı.");
  assert.equal(errorBox.hidden, false);

  console.log("otomatik başlatma arayüzü: tamam");
})().catch((error) => { console.error(error); process.exit(1); });
