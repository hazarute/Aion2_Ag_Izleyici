"use strict";
// app.js'in saf işlevlerini node ile dener (tarayıcı veya ağ yok).
// Kullanım: node pure_functions_check.js <app.js yolu>
const assert = require("node:assert/strict");
const path = require("node:path");

const app = require(path.resolve(process.argv[2]));

// tier -> sınıf (bilinmeyen değer güvenli sınıfa düşer, sunucu metni sınıfa girmez)
assert.equal(app.tierClass("yellow"), "tier-yellow");
assert.equal(app.tierClass("red"), "tier-red");
assert.equal(app.tierClass("idle"), "tier-idle");
assert.equal(app.tierClass("ok"), "tier-ok");
assert.equal(app.tierClass("unknown"), "tier-unknown");
assert.equal(app.tierClass('"><x'), "tier-unknown");
assert.equal(app.tierClass("constructor"), "tier-unknown");
assert.equal(app.levelClass("red"), "level-red");
assert.equal(app.levelClass("info"), "");
assert.equal(app.levelClass("__proto__"), "");

// WARP göstergesi
assert.deepEqual(app.warpInfo("connected"), ["WARP: Bağlı", "warp-connected"]);
assert.deepEqual(app.warpInfo("disconnected"), ["WARP: Bağlı değil", "warp-disconnected"]);
assert.deepEqual(app.warpInfo("connecting"), ["WARP: Bağlanıyor", "warp-connecting"]);
assert.deepEqual(app.warpInfo("unknown"), ["WARP: Bilinmiyor", "warp-unknown"]);
assert.deepEqual(app.warpInfo("garip"), ["WARP: Bilinmiyor", "warp-unknown"]);

// sayı biçimleri
assert.equal(app.fmtMs(12.34), "12,3");
assert.equal(app.fmtMs(123.6), "124");
assert.equal(app.fmtMs(0), "0");
assert.equal(app.fmtMs(null), "—");
assert.equal(app.fmtPct(0), "0");
assert.equal(app.fmtPct(12.5), "12,5");
assert.equal(app.fmtPct(null), "—");
assert.equal(app.fmtEventValue("latency_ms", 250.04), "250 ms");
assert.equal(app.fmtEventValue("loss_pct", 10), "%10");
assert.equal(app.fmtEventValue("warp", null), "—");
assert.equal(app.metricLabel("latency_ms"), "Gecikme");
assert.equal(app.metricLabel("loss_pct"), "Paket kaybı");
assert.equal(app.metricLabel("jitter_ms"), "Titreme");
assert.equal(app.metricLabel("warp"), "WARP");
assert.equal(app.metricLabel("connection"), "Bağlantı");

// tarih
assert.equal(app.eventTimeText("2026-11-19T15:37:02+03:00"), "2026-11-19 15:37:02");
assert.equal(app.eventTimeText(null), "");
const d = new Date(2026, 10, 19, 5, 7, 59);
assert.equal(app.formatLocalMinute(d), "2026-11-19T05:07");
const range = app.defaultRange(d.getTime());
assert.equal(range.to, "2026-11-19T05:07");
assert.equal(range.from, app.formatLocalMinute(new Date(d.getTime() - 24 * 3600 * 1000)));
assert.equal(app.minuteValue("2026-11-19T05:07:33"), "2026-11-19T05:07");
assert.equal(app.minuteValue(""), "");
assert.equal(app.minuteValue("saçma"), "");

// sorgu ve sayı ayrıştırma
assert.equal(app.buildQuery({ from: "2026-11-19T05:07", to: "" }), "?from=2026-11-19T05%3A07");
assert.equal(app.buildQuery({ a: "", b: null }), "");
assert.equal(app.parseWholeNumber(" 12 "), 12);
assert.equal(app.parseWholeNumber("1.5"), null);
assert.equal(app.parseWholeNumber(""), null);
assert.equal(app.parseWholeNumber("-3"), null);
assert.equal(app.parseThreshold("0,5"), 0.5);
assert.equal(app.parseThreshold("100"), 100);
assert.equal(app.parseThreshold("abc"), null);
assert.equal(app.parseThreshold(""), null);

// şerit sırası: ana bağlantı, diğer oyun, router, internet, Discord, elle eklenen
const targets = [
  { id: 9, kind: "tcp", source: "manual", host: "127.0.0.1", port: 22, name: "Elle" },
  { id: 5, kind: "tcp", source: "default", host: "gateway.discord.gg", port: 443, name: "Discord" },
  { id: 3, kind: "dns", source: "default", host: "8.8.8.8", port: null, name: "Google" },
  { id: 2, kind: "dns", source: "default", host: "1.1.1.1", port: null, name: "Cloudflare" },
  { id: 1, kind: "icmp", source: "default", host: "192.168.1.1", port: null, name: "Router" },
  { id: 12, kind: "game", source: "auto", host: "193.202.112.7", port: 13328, name: "Ana" },
  { id: 11, kind: "game", source: "auto", host: "193.202.112.8", port: 7777, name: "Diğer" },
  { id: 10, kind: "game", source: "auto", host: "193.202.112.9", port: 7778, name: "Diğer 2" },
];
const order = app.sortTargets(targets, 13328).map((t) => t.id);
assert.deepEqual(order, [12, 10, 11, 1, 2, 3, 5, 9]);
assert.equal(targets[0].id, 9, "girdi dizisi değişmemeli");

// satır birleştirme ve pencere kırpma
const a = [[1000, 5, 1, 0, 1, "ok"], [2000, 6, 1, 0, 1, "ok"]];
const merged = app.mergeRows(a, [[2000, 6, 1, 0, 1, "ok"], [3000, 7, 1, 0, 1, "ok"]]);
assert.deepEqual(merged.map((r) => r[0]), [1000, 2000, 3000], "aynı satır iki kez eklenmemeli");
assert.equal(app.mergeRows(a, []), a);
assert.deepEqual(app.mergeRows([], [[5, 1, 1, 0, 1, "ok"]]).map((r) => r[0]), [5]);
assert.deepEqual(app.trimRows(merged, 2000).map((r) => r[0]), [2000, 3000]);
assert.deepEqual(app.trimRows(merged, 9000), []);
assert.equal(app.trimRows(merged, 0), merged);

// grafik verisi: başarısız örnek boşluk olur, kırmızı çizgi zamanları
const rows = [
  [1000, 10, 2, 0, 1, "ok"],
  [2000, null, null, 100, 0, "red"],
  [3000, 250, 60, 0, 1, "red"],
  [4000, 20, null, 0, 1, "yellow"],
];
const [xs, lat, jit] = app.buildChartData(rows);
assert.deepEqual(xs, [1, 2, 3, 4]);
assert.deepEqual(lat, [10, null, 250, 20]);
assert.deepEqual(jit, [2, null, 60, null]);
assert.deepEqual(app.redTimes(rows), [2, 3]);

// şerit görünümü
const game = { id: 12, kind: "game", port: 13328 };
const router = { id: 1, kind: "icmp", port: null };
const now = 1_000_000;
let view = app.stripView(game, [], now, true, 2);
assert.equal(view.visible, false, "verisi olmayan oyun şeridi gizlenir");
view = app.stripView(router, [], now, true, 2);
assert.equal(view.visible, true);
assert.equal(view.last, null);
view = app.stripView(game, [[now - 5000, 10, 1, 0, 1, "yellow"]], now, true, 2);
assert.equal(view.visible, true);
assert.equal(view.tier, "yellow");
assert.equal(view.stale, false);
view = app.stripView(game, [[now - 31000, 10, 1, 0, 1, "ok"]], now, true, 2);
assert.equal(view.stale, true, "30 sn'den eski oyun verisi: bağlantı yok");
view = app.stripView(game, [[now - 31000, 10, 1, 0, 1, "ok"]], now, false, 2);
assert.equal(view.stale, false, "durdurulmuşken bağlantı yok denmez");
view = app.stripView(router, [[now - 600000, 10, 1, 0, 1, "ok"]], now, true, 2);
assert.equal(view.stale, false, "oyun dışı şerit soluklaşmaz");
view = app.stripView(game, [[now - 1000, 10, 1, 0, 1, "idle"]], now, true, 2);
assert.equal(view.idle, true);
assert.equal(view.stale, false);

// 24 saatlik yerel saat etiketi (TZ=Europe/Istanbul ile çalıştırılır)
assert.equal(process.env.TZ, "Europe/Istanbul", "test TZ=Europe/Istanbul ile çalışmalı");
const noon = Date.UTC(2026, 10, 19, 12, 40, 0) / 1000;
assert.equal(app.formatClockLabel(noon, false), "15:40");
assert.equal(app.formatClockLabel(noon + 5, true), "15:40:05");
assert.equal(app.formatClockLabel(Date.UTC(2026, 10, 18, 21, 0, 0) / 1000, false), "00:00");
assert.equal(app.formatClockLabel(Date.UTC(2026, 10, 19, 6, 5, 0) / 1000, false), "09:05");
// x ekseni: aralık 60 sn'den küçükse saniye eklenir, değilse eklenmez; am/pm ve tarih yok
assert.deepEqual(app.xAxisLabels([noon, noon + 300]), ["15:40", "15:45"]);
assert.deepEqual(app.xAxisLabels([noon, noon + 30]), ["15:40:00", "15:40:30"]);
assert.deepEqual(app.xAxisLabels([noon, null, noon + 120]), ["15:40", "", "15:42"]);
assert.deepEqual(app.xAxisLabels([]), []);
assert.deepEqual(app.xAxisLabels([noon]), ["15:40"]);
app.xAxisLabels([noon, noon + 300]).forEach((t) => assert.ok(!/[ap]m|\//i.test(t), t));

// oyun şeridi soluklaşma eşiği ölçüm aralığına göre: max(30, 2 * aralık + 5) sn
assert.equal(app.staleThresholdSeconds(2), 30);
assert.equal(app.staleThresholdSeconds(10), 30);
assert.equal(app.staleThresholdSeconds(13), 31);
assert.equal(app.staleThresholdSeconds(30), 65);
assert.equal(app.staleThresholdSeconds(60), 125);
{
  const g = { id: 12, kind: "game", port: 13328 };
  const t0 = 5_000_000;
  const old = [[t0 - 40000, 10, 1, 0, 1, "ok"]];
  assert.equal(app.stripView(g, old, t0, true, 30).stale, false, "30 sn aralıkta 40 sn eski veri soluk olmamalı");
  assert.equal(app.stripView(g, old, t0, true, 2).stale, true, "2 sn aralıkta 40 sn eski veri soluk olmalı");
  assert.equal(app.stripView(g, [[t0 - 66000, 10, 1, 0, 1, "ok"]], t0, true, 30).stale, true);
}

// bitmiş oyun şeridi ekrandan kalkar: max(120, 2 * soluklaşma eşiği) sn
assert.equal(app.hideThresholdSeconds(2), 120);
assert.equal(app.hideThresholdSeconds(30), 130);
assert.equal(app.hideThresholdSeconds(60), 250);
{
  const g = { id: 12, kind: "game", port: 13328 };
  const r = { id: 1, kind: "icmp", port: null };
  const t0 = 9_000_000;
  let v = app.stripView(g, [[t0 - 119000, 10, 1, 0, 1, "ok"]], t0, true, 2);
  assert.equal(v.visible, true, "119 sn: hâlâ görünür (bağlantı yok)");
  assert.equal(v.stale, true);
  assert.equal(app.stripView(g, [[t0 - 121000, 10, 1, 0, 1, "ok"]], t0, true, 2).visible, false,
    "121 sn veri gelmeyen oyun şeridi gizlenir");
  assert.equal(app.stripView(g, [[t0 - 121000, 10, 1, 0, 1, "idle"]], t0, true, 2).visible, false,
    "boşta kalıp biten şerit de gizlenir");
  assert.equal(app.stripView(g, [[t0 - 600000, 10, 1, 0, 1, "ok"]], t0, false, 2).visible, true,
    "durdurulmuşken gizlenmez");
  assert.equal(app.stripView(r, [[t0 - 600000, 10, 1, 0, 1, "ok"]], t0, true, 2).visible, true,
    "oyun dışı şerit gizlenmez");
  assert.equal(app.stripView(g, [[t0 - 125000, 10, 1, 0, 1, "ok"]], t0, true, 60).visible, true,
    "60 sn aralıkta 125 sn eski veri gizlenmez");
}

// saat geri adımlayınca artımlı yoklama donmasın: baştan çekme kararı
{
  const rows = new Map([[5, [[1000, 1, 1, 0, 1, "ok"], [9000, 1, 1, 0, 1, "ok"]]]]);
  // normal: sunucu şimdisi son örnekten ileride, seri son örnekle aynı ya da yeni
  assert.equal(app.seriesNeedsReload(9000, { now_ms: 11000, series: {} }, rows), false);
  assert.equal(app.seriesNeedsReload(9000, { now_ms: 11000, series: { 5: [[9000, 1, 1, 0, 1, "ok"], [10000, 1, 1, 0, 1, "ok"]] } }, rows), false);
  // henüz hiç satır yok: karar yok
  assert.equal(app.seriesNeedsReload(0, { now_ms: 5, series: {} }, new Map()), false);
  // sunucu şimdisi bizdeki son örnekten geride: saat geri adımladı
  assert.equal(app.seriesNeedsReload(9000, { now_ms: 8999, series: {} }, rows), true);
  // gelen seri bizdeki son örnekten önce bitiyor
  assert.equal(app.seriesNeedsReload(9000, { now_ms: 11000, series: { 5: [[4000, 1, 1, 0, 1, "ok"]] } }, rows), true);
  // boş ya da bilinmeyen kimlikli seri karar vermez; bozuk yanıt çökertmez
  assert.equal(app.seriesNeedsReload(9000, { now_ms: 11000, series: { 5: [], 7: [[1, 1, 1, 0, 1, "ok"]] } }, rows), false);
  assert.equal(app.seriesNeedsReload(9000, { series: null }, rows), false);
  assert.equal(app.seriesNeedsReload(9000, null, rows), false);
  // geleceğe ait satırlar atılır (eski zaman çizelgesinden kalanlar)
  const mixed = [[1000, 1, 1, 0, 1, "ok"], [5000, 1, 1, 0, 1, "ok"], [9000, 1, 1, 0, 1, "ok"]];
  assert.deepEqual(app.dropFutureRows(mixed, 5000), mixed.slice(0, 2));
  assert.equal(app.dropFutureRows(mixed, 9000), mixed);
  assert.equal(app.dropFutureRows(mixed, undefined), mixed);
}

// olay aralığı: canlı mı, kullanıcı seçimi mi ("Filtrele" kararı)
{
  const now = new Date(2026, 10, 19, 5, 7, 59).getTime();
  const def = app.defaultRange(now);
  // hiçbir şey değişmedi ya da boş: varsayılan son 24 saat
  assert.deepEqual(app.rangeState(def.from, def.to, now), { custom: false, liveEnd: true });
  assert.deepEqual(app.rangeState("", "", now), { custom: false, liveEnd: true });
  // Bitiş şu anki dakika: bitiş canlı kalır, ama seçilen Başlangıç korunur
  assert.deepEqual(app.rangeState("2026-11-19T02:00", def.to, now), { custom: true, liveEnd: true });
  assert.deepEqual(app.rangeState("2026-11-19T02:00", "", now), { custom: true, liveEnd: true });
  // Bitiş geçmişte ya da gelecekte: donmuş özel aralık
  assert.deepEqual(app.rangeState(def.from, "2026-11-19T05:00", now), { custom: true, liveEnd: false });
  assert.deepEqual(app.rangeState(def.from, "2026-11-19T06:00", now), { custom: true, liveEnd: false });
  assert.deepEqual(app.rangeState("2026-11-18T00:00", "2026-11-18T12:00", now), { custom: true, liveEnd: false });
  // saniyeli değer aynı dakika sayılır; bozuk metin boş sayılır
  assert.deepEqual(app.rangeState(def.from, "2026-11-19T05:07:33", now), { custom: false, liveEnd: true });
  assert.deepEqual(app.rangeState("saçma", "saçma", now), { custom: false, liveEnd: true });
}

// adres metni
assert.equal(app.addressText({ host: "1.1.1.1", port: null }), "1.1.1.1");
assert.equal(app.addressText({ host: "gateway.discord.gg", port: 443 }), "gateway.discord.gg:443");
assert.equal(app.addressText({ host: "::1", port: 22 }), "[::1]:22");

// olay satırındaki bağlantı hücresi: ad + adres; hedefsiz olayda (WARP) adres boş, çökme yok
assert.deepEqual(app.eventTargetView({ target_name: "Oyun bağlantısı", host: "216.107.254.84", port: 443 }),
  { name: "Oyun bağlantısı", address: "216.107.254.84:443" });
assert.deepEqual(app.eventTargetView({ target_name: "Ev router'ı", host: "192.168.1.1", port: null }),
  { name: "Ev router'ı", address: "192.168.1.1" });
assert.deepEqual(app.eventTargetView({ target_name: "x", host: "2606:4700::1", port: 443 }),
  { name: "x", address: "[2606:4700::1]:443" });
assert.deepEqual(app.eventTargetView({ target_name: null, host: null, port: null }),
  { name: "—", address: "" });
assert.deepEqual(app.eventTargetView({ target_name: null }), { name: "—", address: "" });
assert.deepEqual(app.eventTargetView({}), { name: "—", address: "" });

// elle eklenen hedef imzası yalnızca elle eklenenlere bağlıdır
assert.equal(app.manualSignature(targets), JSON.stringify([[9, "Elle", "127.0.0.1", 22]]));

// otomatik başlatma görünümü
assert.deepEqual(app.autostartView(null, false),
  { checked: false, disabled: true, statusText: "", unavailable: false });
assert.deepEqual(app.autostartView(undefined, false),
  { checked: false, disabled: true, statusText: "", unavailable: false });
assert.deepEqual(app.autostartView({ enabled: true, available: true, message: null }, false),
  { checked: true, disabled: false, statusText: "Açık", unavailable: false });
assert.deepEqual(app.autostartView({ enabled: false, available: true, message: null }, false),
  { checked: false, disabled: false, statusText: "Kapalı", unavailable: false });
assert.deepEqual(app.autostartView({ enabled: false, available: false, message: "x" }, false),
  { checked: false, disabled: true, statusText: "", unavailable: true });
assert.deepEqual(app.autostartView({ enabled: true, available: false, message: "x" }, false),
  { checked: false, disabled: true, statusText: "", unavailable: true });
// istek sürerken kutu kapalıdır ama işaret korunur
assert.deepEqual(app.autostartView({ enabled: true, available: true, message: null }, true),
  { checked: true, disabled: true, statusText: "Açık", unavailable: false });
// bozuk sunucu yanıtı güvenli tarafa düşer: bilinmeyen durum, kutu kapalı
for (const bad of ["x", 5, [], { enabled: "true", available: true }, { available: true },
                   { enabled: 1, available: true }]) {
  assert.deepEqual(app.autostartView(bad, false),
    { checked: false, disabled: true, statusText: "", unavailable: false }, JSON.stringify(bad));
}
assert.equal(app.autostartNotice({ enabled: false, available: true, message: "Yanıt gelmedi." }),
  "Yanıt gelmedi.");
assert.equal(app.autostartNotice({ enabled: false, available: true, message: null }), "");
assert.equal(app.autostartNotice({ enabled: false, available: false, message: "x" }), "");
assert.equal(app.autostartNotice({ enabled: false, available: true, message: 5 }), "");
assert.equal(app.autostartNotice(null), "");

// son değerlendirme kutusu
assert.equal(app.reportBoxText({ state: "tamam", saat: "14:00–15:00", ozet: "Kısa kopma.",
  genel_durum: "dikkat", servis: "groq" }), "Son değerlendirme (14:00–15:00): Kısa kopma.");
assert.equal(app.reportBoxText({ state: "kapali" }),
  "Değerlendirme kapalı — API anahtarı eklenmemiş.");
assert.equal(app.reportBoxText({ state: "yok" }), "Henüz değerlendirme yok.");
assert.equal(app.reportBoxText({ state: "bekliyor", saat: "14:00–15:00" }),
  "Değerlendirme bekliyor (servislere ulaşılamadı).");
assert.equal(app.reportBoxText({ state: "basarisiz", saat: "14:00–15:00" }),
  "Değerlendirme yapılamadı (14:00–15:00).");
assert.equal(app.reportBoxText({ state: "tamam", saat: "14:00–15:00", ozet: null }),
  "Son değerlendirme (14:00–15:00): —");
// bozuk ya da bilinmeyen yanıt: kutu boş kalır (gizlenir)
for (const bad of [null, undefined, "x", 5, [], {}, { state: "garip" }, { state: "constructor" }]) {
  assert.equal(app.reportBoxText(bad), "", JSON.stringify(bad));
  assert.equal(app.reportBoxClass(bad), "", JSON.stringify(bad));
}
assert.equal(app.reportBoxClass({ state: "tamam", genel_durum: "iyi" }), "report-iyi");
assert.equal(app.reportBoxClass({ state: "tamam", genel_durum: "dikkat" }), "report-dikkat");
assert.equal(app.reportBoxClass({ state: "tamam", genel_durum: "kotu" }), "report-kotu");
// sunucu metni sınıfa girmez; tamam dışındaki durumlar renksizdir
assert.equal(app.reportBoxClass({ state: "tamam", genel_durum: '"><x' }), "");
assert.equal(app.reportBoxClass({ state: "tamam", genel_durum: "constructor" }), "");
assert.equal(app.reportBoxClass({ state: "kapali", genel_durum: "kotu" }), "");
assert.equal(app.reportBoxClass({ state: "bekliyor", genel_durum: "iyi" }), "");

console.log("saf işlevler: tamam");
