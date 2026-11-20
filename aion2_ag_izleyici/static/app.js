"use strict";

/*
 * Aion 2 Ağ İzleyici: tarayıcı arayüzü (çerçevesiz düz JavaScript).
 *
 * Kurallar:
 *  - Sunucudan gelen hiçbir metin HTML olarak yorumlanmaz; DOM yalnızca
 *    createElement ve textContent ile kurulur.
 *  - Bütün adresler göreli yazılır (sayfa sunucudan açıldığı için aynı kaynağa gider).
 *  - Değiştiren her istek (POST, DELETE) Content-Type: application/json gönderir.
 *
 * Dosya iki bölümdür: önce DOM ve ağ kullanmayan saf işlevler (node ile denenebilir),
 * sonra arayüz.
 */

/* ===================================================================
 * 1. Saf işlevler
 * =================================================================== */

const MIN_GAME_STALE_S = 30;           // oyun şeridi en az bu kadar sn veri gelmeyince soluklaşır
const GAME_HIDE_AFTER_S = 120;         // bitmiş oyun şeridi en az bu kadar sn sonra ekrandan kalkar
const EVENT_POLL_MS = 10 * 1000;
const REPORT_POLL_MS = 60 * 1000;
const POLL_TIMEOUT_MS = 10 * 1000;
const ACTION_TIMEOUT_MS = 25 * 1000;   // Başlat, bitmekte olan bir turu bekleyebilir
const MAX_EVENT_ROWS = 300;
const CHART_HEIGHT = 92;

const TIER_CLASSES = {
  ok: "tier-ok",
  yellow: "tier-yellow",
  red: "tier-red",
  idle: "tier-idle",
};

const LEVEL_CLASSES = { yellow: "level-yellow", red: "level-red" };

const WARP_INFO = {
  connected: ["WARP: Bağlı", "warp-connected"],
  disconnected: ["WARP: Bağlı değil", "warp-disconnected"],
  connecting: ["WARP: Bağlanıyor", "warp-connecting"],
  unknown: ["WARP: Bilinmiyor", "warp-unknown"],
};

const METRIC_LABELS = {
  latency_ms: "Gecikme",
  loss_pct: "Paket kaybı",
  jitter_ms: "Titreme",
  warp: "WARP",
  connection: "Bağlantı",
};

const METRIC_UNITS = { latency_ms: "ms", jitter_ms: "ms", loss_pct: "%" };

function hasOwn(obj, key) {
  return Object.prototype.hasOwnProperty.call(obj, key);
}

function tierClass(tier) {
  return hasOwn(TIER_CLASSES, tier) ? TIER_CLASSES[tier] : "tier-unknown";
}

function levelClass(level) {
  return hasOwn(LEVEL_CLASSES, level) ? LEVEL_CLASSES[level] : "";
}

function warpInfo(status) {
  return hasOwn(WARP_INFO, status) ? WARP_INFO[status] : WARP_INFO.unknown;
}

function fmtNum(value, digits) {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return "—";
  }
  return String(Number(value.toFixed(digits))).replace(".", ",");
}

// Gecikme ve titreme: 100 ms ve üstü tam sayı, altı tek ondalık.
function fmtMs(value) {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return "—";
  }
  return fmtNum(value, value >= 100 ? 0 : 1);
}

function fmtPct(value) {
  return fmtNum(value, 1);
}

// Olay listesindeki değer ve eşik: ölçüye göre birim.
function fmtEventValue(metric, value) {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return "—";
  }
  const unit = hasOwn(METRIC_UNITS, metric) ? METRIC_UNITS[metric] : "";
  if (unit === "%") {
    return "%" + fmtNum(value, 1);
  }
  return fmtNum(value, 1) + (unit ? " " + unit : "");
}

function metricLabel(metric) {
  return hasOwn(METRIC_LABELS, metric) ? METRIC_LABELS[metric] : String(metric);
}

// "2026-11-19T15:37:02+03:00" -> "2026-11-19 15:37:02"
function eventTimeText(text) {
  if (typeof text !== "string" || text === "") {
    return "";
  }
  return text.replace("T", " ").slice(0, 19);
}

function pad2(n) {
  return n < 10 ? "0" + n : String(n);
}

// Yerel saatte "YYYY-AA-GGTSS:DD" (datetime-local alanının ve API'nin biçimi).
function formatLocalMinute(date) {
  return (
    date.getFullYear() + "-" + pad2(date.getMonth() + 1) + "-" + pad2(date.getDate()) +
    "T" + pad2(date.getHours()) + ":" + pad2(date.getMinutes())
  );
}

function defaultRange(nowMs) {
  return {
    from: formatLocalMinute(new Date(nowMs - 24 * 60 * 60 * 1000)),
    to: formatLocalMinute(new Date(nowMs)),
  };
}

// datetime-local değeri "YYYY-AA-GGTSS:DD" (saniye varsa kesilir); geçersizse "".
function minuteValue(text) {
  const match = /^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2})/.exec(String(text || ""));
  return match ? match[1] : "";
}

function buildQuery(params) {
  const query = new URLSearchParams();
  Object.keys(params).forEach(function (key) {
    if (params[key] !== "" && params[key] !== null && params[key] !== undefined) {
      query.set(key, String(params[key]));
    }
  });
  const text = query.toString();
  return text ? "?" + text : "";
}

// Dizinin tamsayı yazımı ise sayıyı, değilse null döner (sunucu Türkçe hata verir).
// "Filtrele" kararı. custom: kullanıcı kendi aralığını seçti (varsayılan son 24 saat değil);
// liveEnd: Bitiş şu anki dakika ya da boş, yani aralığın sonu canlı kalır (yeni olaylar görünür,
// seçilen Başlangıç korunur). Bitiş geçmişte/gelecekteyse aralık donar.
function rangeState(fromText, toText, nowMs) {
  const standard = defaultRange(nowMs);
  const to = minuteValue(toText);
  const from = minuteValue(fromText);
  const liveEnd = to === "" || to === standard.to;
  const defaultStart = from === "" || from === standard.from;
  return { custom: !(liveEnd && defaultStart), liveEnd: liveEnd };
}

function parseWholeNumber(text) {
  const trimmed = String(text === null || text === undefined ? "" : text).trim();
  return /^\d{1,9}$/.test(trimmed) ? Number(trimmed) : null;
}

// Eşik alanı: sayı değilse null (sunucu "sıfırdan büyük sayı olmalı" der).
function parseThreshold(text) {
  const trimmed = String(text === null || text === undefined ? "" : text).trim().replace(",", ".");
  if (!/^\d+(\.\d+)?$/.test(trimmed)) {
    return null;
  }
  const value = Number(trimmed);
  return Number.isFinite(value) ? value : null;
}

// Şerit sırası: oyun (ana bağlantı en üstte), router, internet referansları,
// Discord, elle eklenenler. Aynı sıradakiler id sırasıyla.
function targetRank(target, mainPort) {
  if (target.kind === "game") {
    return target.port === mainPort ? 0 : 1;
  }
  if (target.source === "manual") {
    return 5;
  }
  if (target.kind === "icmp") {
    return 2;
  }
  if (target.kind === "dns") {
    return 3;
  }
  if (target.kind === "tcp") {
    return 4;
  }
  return 6;
}

function sortTargets(targets, mainPort) {
  return targets.slice().sort(function (a, b) {
    return targetRank(a, mainPort) - targetRank(b, mainPort) || a.id - b.id;
  });
}

// Yeni satırları ekler: yalnızca mevcut son zamandan yeni olanlar (aynı satır iki kez eklenmez).
function mergeRows(existing, incoming) {
  let lastTs = existing.length ? existing[existing.length - 1][0] : -Infinity;
  const added = [];
  for (let i = 0; i < incoming.length; i += 1) {
    if (incoming[i][0] > lastTs) {
      added.push(incoming[i]);
      lastTs = incoming[i][0];
    }
  }
  return added.length ? existing.concat(added) : existing;
}

// Duvar saati geri adımlandıysa artımlı yoklama ("son örnekten yenisi") hiçbir şey getirmez ve
// şeritler donar. Sunucunun şimdisi bizdeki son örnekten geride kalırsa ya da gelen bir seri
// bizdeki son örnekten önce biterse seri baştan çekilmelidir.
function seriesNeedsReload(lastTs, response, existingRows) {
  if (!response || typeof response !== "object" || !(lastTs > 0)) {
    return false;
  }
  if (typeof response.now_ms === "number" && response.now_ms < lastTs) {
    return true;
  }
  const series = response.series && typeof response.series === "object" ? response.series : {};
  return Object.keys(series).some(function (key) {
    const incoming = series[key];
    const existing = existingRows && existingRows.get(Number(key));
    if (!Array.isArray(incoming) || incoming.length === 0 || !existing || existing.length === 0) {
      return false;
    }
    return incoming[incoming.length - 1][0] < existing[existing.length - 1][0];
  });
}

// Sunucunun şimdisinden ileri tarihli satırlar (saat geri adımlamadan önceki çizelge) atılır;
// aksi hâlde "son örnek" geleceğe kayar ve yoklama yeniden donar.
function dropFutureRows(rows, nowMs) {
  if (typeof nowMs !== "number") {
    return rows;
  }
  const kept = rows.filter(function (row) { return row[0] <= nowMs; });
  return kept.length === rows.length ? rows : kept;
}

// minTs'den eski satırları atar.
function trimRows(rows, minTs) {
  let start = 0;
  while (start < rows.length && rows[start][0] < minTs) {
    start += 1;
  }
  return start === 0 ? rows : rows.slice(start);
}

// uPlot verisi: x saniye; başarısız örnekte gecikme ve titreme boşluk (null).
function buildChartData(rows) {
  const xs = [];
  const latency = [];
  const jitter = [];
  rows.forEach(function (row) {
    const ok = row[4] === 1 || row[4] === true;
    xs.push(row[0] / 1000);
    latency.push(ok && row[1] !== null && row[1] !== undefined ? row[1] : null);
    jitter.push(ok && row[2] !== null && row[2] !== undefined ? row[2] : null);
  });
  return [xs, latency, jitter];
}

// Kademesi "red" olan örneklerin zamanları (saniye).
function redTimes(rows) {
  const times = [];
  rows.forEach(function (row) {
    if (row[5] === "red") {
      times.push(row[0] / 1000);
    }
  });
  return times;
}

// Oyun şeridinin soluklaşma eşiği (sn) = max(30, 2 * ölçüm aralığı + 5).
// Brief sabit 30 sn der; bilinçli sapma: sunucu oyun örneğini her turda (= ölçüm
// aralığı) bir kez yazar, aralık 30 sn'yi aşınca sabit eşik her turun arasında
// yanlış "bağlantı yok" üretirdi. Eşik, en az iki tur + pay kadar beklemelidir.
function staleThresholdSeconds(intervalS) {
  const interval = Number.isFinite(intervalS) && intervalS > 0 ? intervalS : 2;
  return Math.max(MIN_GAME_STALE_S, 2 * interval + 5);
}

// Bitmiş oyun şeridinin ekrandan kalkma eşiği (sn) = max(120, 2 * soluklaşma eşiği).
// Böylece şerit önce "bağlantı yok" olarak görünür, ardından pencere süresini beklemeden kalkar.
function hideThresholdSeconds(intervalS) {
  return Math.max(GAME_HIDE_AFTER_S, 2 * staleThresholdSeconds(intervalS));
}

// 24 saatlik yerel saat etiketi (tarayıcının saat dilimi); x ekseni saniye cinsindendir.
function formatClockLabel(tsSeconds, withSeconds) {
  const date = new Date(tsSeconds * 1000);
  const text = pad2(date.getHours()) + ":" + pad2(date.getMinutes());
  return withSeconds ? text + ":" + pad2(date.getSeconds()) : text;
}

// uPlot x ekseni etiketleri: tarih ve am/pm yok; tik aralığı 60 sn'den kısaysa saniye de yazılır.
function xAxisLabels(splits) {
  const points = splits.filter(function (v) { return typeof v === "number"; });
  const withSeconds = points.length >= 2 && points[1] - points[0] < 60;
  return splits.map(function (v) {
    return typeof v === "number" ? formatClockLabel(v, withSeconds) : "";
  });
}

// Bir şeridin görünümü. rows pencereye göre zaten kırpılmıştır.
//  - Veri gelmemiş oyun şeridi gizlenir (pencere dışına çıktı).
//  - Çalışırken staleThresholdSeconds(aralık) sn'dir veri gelmeyen oyun şeridi soluk ve
//    "bağlantı yok" olur (aralık 2 sn iken 30 sn).
//  - Çalışırken hideThresholdSeconds(aralık) sn'dir veri gelmeyen oyun şeridi gizlenir
//    (aralık 2 sn iken 120 sn). Durdurulmuşken gizlenmez; geçmiş incelenebilsin.
//  - Son örnek kademesi "idle" ise şerit gri ve "boşta" etiketli olur.
function stripView(target, rows, nowMs, running, intervalS) {
  if (rows.length === 0) {
    return { visible: target.kind !== "game", last: null, tier: "unknown", stale: false, idle: false };
  }
  const last = rows[rows.length - 1];
  const age = nowMs - last[0];
  const isGame = target.kind === "game";
  const stale = isGame && running && age > staleThresholdSeconds(intervalS) * 1000;
  const gone = isGame && running && age > hideThresholdSeconds(intervalS) * 1000;
  return {
    visible: !gone,
    last: last,
    tier: last[5],
    stale: stale,
    idle: last[5] === "idle" && !stale,
  };
}

function addressText(target) {
  const host = String(target.host);
  const shown = host.indexOf(":") >= 0 ? "[" + host + "]" : host;
  return target.port === null || target.port === undefined ? shown : shown + ":" + target.port;
}

// Olay satırındaki "Bağlantı" hücresi: ad ve (varsa) adres. Hedefsiz olayda (örn. WARP) ya da
// silinmiş hedefte adres boştur; ad yoksa "—" gösterilir.
function eventTargetView(event) {
  const name = event.target_name ? String(event.target_name) : "—";
  const hasAddress = event.host !== null && event.host !== undefined && event.host !== "";
  return {
    name: name,
    address: hasAddress ? addressText({ host: event.host, port: event.port }) : "",
  };
}

function manualSignature(targets) {
  return JSON.stringify(
    targets
      .filter(function (t) { return t.source === "manual"; })
      .map(function (t) { return [t.id, t.name, t.host, t.port]; })
  );
}

// "Açılış" bölümünün görünümü. Sunucu yanıtı bozuksa ya da henüz gelmediyse kutu kapalı kalır;
// systemd yoksa kutu kapalıdır ve açıklama notu görünür; istek sürerken kutu kapalıdır
// (çift tıklama koruması) ama işareti korunur.
function autostartView(status, busy) {
  const unknown = { checked: false, disabled: true, statusText: "", unavailable: false };
  if (!status || typeof status !== "object") {
    return unknown;
  }
  if (status.available === false) {
    return { checked: false, disabled: true, statusText: "", unavailable: true };
  }
  if (status.available !== true || typeof status.enabled !== "boolean") {
    return unknown;
  }
  return {
    checked: status.enabled,
    disabled: busy === true,
    statusText: status.enabled ? "Açık" : "Kapalı",
    unavailable: false,
  };
}

// Sunucunun durum yanıtındaki uyarı metni (örn. systemd zamanında yanıt vermedi); yoksa "".
function autostartNotice(status) {
  if (status && typeof status === "object" && status.available === true &&
      typeof status.message === "string") {
    return status.message;
  }
  return "";
}

// "Son değerlendirme" kutusunun metni. Sunucu yanıtı bozuksa ya da durum bilinmiyorsa "" döner
// (kutu gizlenir). "Bekliyor": rapor açıldı ama henüz hiçbir servisten cevap alınamadı.
function reportBoxText(report) {
  if (!report || typeof report !== "object" || Array.isArray(report)) {
    return "";
  }
  const hour = typeof report.saat === "string" && report.saat ? report.saat : "—";
  switch (report.state) {
    case "tamam":
      return "Son değerlendirme (" + hour + "): " +
        (typeof report.ozet === "string" && report.ozet ? report.ozet : "—");
    case "kapali":
      return "Değerlendirme kapalı — API anahtarı eklenmemiş.";
    case "yok":
      return "Henüz değerlendirme yok.";
    case "bekliyor":
      return "Değerlendirme bekliyor (servislere ulaşılamadı).";
    case "basarisiz":
      return "Değerlendirme yapılamadı (" + hour + ").";
    default:
      return "";
  }
}

// Kutunun renk sınıfı: yalnız tamamlanmış değerlendirmede, bilinen üç genel durumdan biri için.
const REPORT_CLASSES = { iyi: "report-iyi", dikkat: "report-dikkat", kotu: "report-kotu" };

function reportBoxClass(report) {
  if (!report || typeof report !== "object" || report.state !== "tamam") {
    return "";
  }
  return Object.prototype.hasOwnProperty.call(REPORT_CLASSES, report.genel_durum)
    ? REPORT_CLASSES[report.genel_durum]
    : "";
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = {
    tierClass, levelClass, warpInfo, fmtNum, fmtMs, fmtPct, fmtEventValue, metricLabel,
    eventTimeText, formatLocalMinute, defaultRange, minuteValue, buildQuery,
    rangeState, parseWholeNumber, parseThreshold, targetRank, sortTargets, mergeRows, trimRows,
    buildChartData, redTimes, stripView, addressText, eventTargetView, seriesNeedsReload, dropFutureRows, manualSignature, staleThresholdSeconds, hideThresholdSeconds, formatClockLabel, xAxisLabels,
    autostartView, autostartNotice, reportBoxText, reportBoxClass,
  };
}

/* ===================================================================
 * 2. Arayüz (yalnızca tarayıcıda çalışır)
 * =================================================================== */

if (typeof document !== "undefined") {
  (function () {
    const OFFLINE_TEXT = "Uygulamaya ulaşılamıyor. Kapatılmış olabilir.";
    const GAME_NOTE = "Pasif izleme (çekirdek ortalaması, kısa sıçramaları yumuşatabilir)";
    const QUIT_QUESTION = "Ağ İzleyici kapatılsın mı? Ölçüm ve kayıt durur.";
    const DELETE_QUESTION = "Bu hedef ve ölçüm geçmişi silinsin mi?";
    const METRICS = [
      { key: "latency_ms", label: "Gecikme (ms)" },
      { key: "loss_pct", label: "Paket kaybı (%)" },
      { key: "jitter_ms", label: "Titreme (ms)" },
    ];
    const LEVELS = [
      { key: "yellow", label: "Sarı (dikkat)" },
      { key: "red", label: "Kırmızı (kötü)" },
    ];

    const app = {
      state: null,
      settings: null,
      running: false,
      targets: [],
      rows: new Map(),          // hedef kimliği -> satırlar
      lastTs: 0,                // alınan en son örneğin zamanı (ms)
      offsetMs: 0,              // sunucu saati - tarayıcı saati
      strips: new Map(),        // hedef kimliği -> şerit nesnesi
      online: true,
      closed: false,
      polling: false,
      pollAgain: false,         // istek sürerken yeni bir yenileme istendi
      pollTimer: null,
      eventsTimer: null,
      reportTimer: null,
      reportSeq: 0,
      reloadGen: 1,             // artınca seriler baştan çekilir
      loadedGen: 0,
      eventsSeq: 0,
      rangeCustom: false,       // kullanıcı kendi tarih aralığını seçti
      rangeLiveEnd: true,       // seçili aralığın sonu "şimdi"yi izler
      thresholdCells: {},
      thresholdsBuilt: false,
      manualSig: "",
      errorSource: "",
      autostart: null,          // son bilinen otomatik başlatma durumu (yalnızca panel kullanır)
      autostartBusy: false,     // değişiklik isteği sürüyor; yoklama bunu sıfırlamaz
      autostartSeq: 0,          // eski bir durum yanıtının yenisini ezmesini önler
    };

    function $(id) {
      return document.getElementById(id);
    }

    function el(tag, className, text) {
      const node = document.createElement(tag);
      if (className) {
        node.className = className;
      }
      if (text !== undefined) {
        node.textContent = text;
      }
      return node;
    }

    function setText(node, text) {
      if (node.textContent !== text) {
        node.textContent = text;
      }
    }

    function show(node, visible) {
      node.hidden = !visible;
    }

    function serverNow() {
      return Date.now() + app.offsetMs;
    }

    function windowMin() {
      return app.settings ? app.settings.window_min : 15;
    }

    function intervalMs() {
      const seconds = app.settings ? app.settings.interval_s : 2;
      return Math.max(1, seconds) * 1000;
    }

    /* ---------- ağ ---------- */

    class ApiError extends Error {
      constructor(status, message) {
        super(message);
        this.status = status;
      }
    }

    // Başarılıysa çözümlenmiş JSON, sunucu hata döndürdüyse ApiError, sunucuya
    // ulaşılamadıysa (veya süre dolduysa) fetch'in kendi hatası fırlatılır.
    async function api(method, path, body, timeoutMs) {
      const controller = new AbortController();
      const timer = setTimeout(function () { controller.abort(); }, timeoutMs || POLL_TIMEOUT_MS);
      const options = { method: method, cache: "no-store", signal: controller.signal };
      if (method !== "GET") {
        // Sunucu, değiştiren isteklerde (DELETE dahil) bu başlığı zorunlu tutar.
        options.headers = { "Content-Type": "application/json" };
        options.body = JSON.stringify(body === undefined ? {} : body);
      }
      let response;
      let text;
      try {
        response = await fetch(path, options);
        text = await response.text();
      } finally {
        clearTimeout(timer);
      }
      let data = null;
      try {
        data = JSON.parse(text);
      } catch (ignored) {
        data = null;
      }
      if (!response.ok) {
        const message = data && typeof data.error === "string"
          ? data.error
          : "İstek başarısız oldu (kod " + response.status + ").";
        throw new ApiError(response.status, message);
      }
      if (data === null) {
        throw new ApiError(response.status, "Sunucudan beklenmeyen bir yanıt geldi.");
      }
      return data;
    }

    function setOnline(online) {
      if (online && !app.online) {
        app.reloadGen += 1;     // kesinti sırasında kaçan örnekler baştan çekilerek tamamlanır
      }
      app.online = online;
      show($("offline-banner"), !online && !app.closed);
    }

    /* ---------- hata kutuları ---------- */

    function showError(message, source) {
      app.errorSource = source || "action";
      setText($("error-text"), message);
      show($("error-box"), true);
    }

    function clearError(source) {
      if (source && app.errorSource !== source) {
        return;
      }
      app.errorSource = "";
      show($("error-box"), false);
    }

    function showBox(id, message) {
      const box = $(id);
      setText(box, message);
      show(box, message !== "");
    }

    // Bir eylem başarısız olduysa: sunucu hata verdiyse metni kutuda göster,
    // sunucuya ulaşılamadıysa üstteki şerit zaten uyarır.
    function reportFailure(error, showFn) {
      if (error instanceof ApiError) {
        showFn(error.message);
      } else {
        setOnline(false);
      }
    }

    /* ---------- üst çubuk ---------- */

    function updateToggle() {
      const button = $("toggle-btn");
      setText(button, app.running ? "Durdur" : "Başlat");
      button.classList.toggle("primary", !app.running);
    }

    function updateWarp(status) {
      const info = warpInfo(status);
      const badge = $("warp-badge");
      setText(badge, info[0]);
      badge.className = "badge " + info[1];
    }

    function buildWindowOptions(options) {
      const select = $("window-select");
      const current = String(windowMin());
      const signature = options.join(",");
      if (select.dataset.signature !== signature) {
        select.textContent = "";
        options.forEach(function (minutes) {
          const option = el("option", "", minutes + " dk");
          option.value = String(minutes);
          select.appendChild(option);
        });
        select.dataset.signature = signature;
        select.value = current;
      }
    }

    function applyTopbar() {
      updateToggle();
      $("toggle-btn").disabled = false;
      const input = $("interval-input");
      if (document.activeElement !== input) {
        input.value = String(app.settings.interval_s);
      }
      const select = $("window-select");
      if (document.activeElement !== select) {
        select.value = String(app.settings.window_min);
      }
    }

    /* ---------- durum ve seri verisi ---------- */

    function applyState(state) {
      const previousWindow = app.settings ? app.settings.window_min : null;
      app.state = state;
      app.settings = state.settings;
      app.running = !!state.running;
      app.targets = Array.isArray(state.targets) ? state.targets : [];
      if (previousWindow !== null && state.settings.window_min > previousWindow) {
        app.reloadGen += 1;     // pencere büyüdü (başka yerden değişmiş): daha eski veri gerek
      }
      buildWindowOptions(Array.isArray(state.window_options) ? state.window_options : [5, 15, 30, 60]);
      updateWarp(state.warp);
      applyTopbar();
      setText($("db-path"), String(state.db_path || ""));
      let justBuilt = false;
      if (!app.thresholdsBuilt) {
        buildThresholdGrid(state.presets || {});
        justBuilt = true;
      }
      if (justBuilt || $("settings-panel").hidden) {
        fillSettingsForm();
      }
      renderManualTargets(false);
    }

    function applySeries(response, full) {
      if (typeof response.now_ms === "number") {
        app.offsetMs = response.now_ms - Date.now();
      }
      if (full) {
        app.rows = new Map();
      }
      const series = response.series && typeof response.series === "object" ? response.series : {};
      Object.keys(series).forEach(function (key) {
        const id = Number(key);
        if (!Number.isInteger(id) || !Array.isArray(series[key])) {
          return;
        }
        app.rows.set(id, mergeRows(app.rows.get(id) || [],
          dropFutureRows(series[key], response.now_ms)));
      });
      trimAll();
    }

    function trimAll() {
      const minTs = serverNow() - windowMin() * 60 * 1000;
      let lastTs = 0;
      Array.from(app.rows.keys()).forEach(function (id) {
        const rows = trimRows(app.rows.get(id), minTs);
        if (rows.length === 0) {
          app.rows.delete(id);
          return;
        }
        app.rows.set(id, rows);
        lastTs = Math.max(lastTs, rows[rows.length - 1][0]);
      });
      app.lastTs = lastTs;
    }

    function seriesPath(full) {
      const windowStart = Math.floor(serverNow() - windowMin() * 60 * 1000);
      const since = full || app.lastTs === 0 ? windowStart : app.lastTs;
      return "api/series" + buildQuery({ since_ms: since });
    }

    async function pollOnce() {
      const state = await api("GET", "api/state");
      applyState(state);
      let full = app.loadedGen !== app.reloadGen;
      let generation = app.reloadGen;
      let response = await api("GET", seriesPath(full));
      if (!full && seriesNeedsReload(app.lastTs, response, app.rows)) {
        app.reloadGen += 1;     // saat geri adımladı: artımlı yoklama donmasın, baştan çek
        generation = app.reloadGen;
        full = true;
        if (typeof response.now_ms === "number") {
          app.offsetMs = response.now_ms - Date.now();   // pencere başı yeni saate göre hesaplanır
        }
        response = await api("GET", seriesPath(true));
      }
      applySeries(response, full);
      if (full) {
        app.loadedGen = generation;
      }
      renderStrips();
    }

    async function runPoll() {
      app.pollTimer = null;
      if (app.polling || app.closed) {
        return;
      }
      app.polling = true;
      try {
        await pollOnce();
        setOnline(true);
        clearError("poll");
      } catch (error) {
        if (error instanceof ApiError) {
          setOnline(true);
          showError(error.message, "poll");
        } else {
          setOnline(false);
        }
      } finally {
        app.polling = false;
        const again = app.pollAgain;
        app.pollAgain = false;
        schedulePoll(again ? 0 : intervalMs());
      }
    }

    function schedulePoll(delay) {
      if (app.pollTimer !== null) {
        clearTimeout(app.pollTimer);
        app.pollTimer = null;
      }
      if (app.closed) {
        return;
      }
      if (app.polling) {
        app.pollAgain = true;   // süren istek bitince hemen yenilenir
        return;
      }
      app.pollTimer = setTimeout(runPoll, delay);
    }

    /* ---------- şeritler ---------- */

    function chartColors() {
      const style = getComputedStyle(document.documentElement);
      function read(name, fallback) {
        return style.getPropertyValue(name).trim() || fallback;
      }
      return {
        latency: read("--chart-latency", "#1f6feb"),
        jitter: read("--chart-jitter", "#8250df"),
        red: read("--chart-red", "#d1242f"),
        grid: read("--chart-grid", "#e3e7ee"),
        text: read("--chart-text", "#5b6678"),
      };
    }

    function drawRedLines(u, times, color) {
      if (!times.length) {
        return;
      }
      const box = u.bbox;
      const ctx = u.ctx;
      ctx.save();
      ctx.strokeStyle = color;
      ctx.lineWidth = Math.max(1, Math.round(1.5 * (window.devicePixelRatio || 1)));
      ctx.beginPath();
      times.forEach(function (t) {
        if (t < u.scales.x.min || t > u.scales.x.max) {
          return;
        }
        const x = Math.round(u.valToPos(t, "x", true));
        ctx.moveTo(x, box.top);
        ctx.lineTo(x, box.top + box.height);
      });
      ctx.stroke();
      ctx.restore();
    }

    function createPlot(strip) {
      if (typeof uPlot === "undefined") {
        return null;
      }
      const width = Math.floor(strip.chartEl.clientWidth);
      if (width <= 0) {
        return null;
      }
      const colors = chartColors();
      const axis = {
        stroke: colors.text,
        font: "11px system-ui, sans-serif",
        grid: { stroke: colors.grid, width: 1 },
        ticks: { stroke: colors.grid, width: 1 },
      };
      const options = {
        width: width,
        height: CHART_HEIGHT,
        legend: { show: false },
        cursor: { show: false },
        select: { show: false },
        scales: {
          x: { time: true, range: function () { return [strip.xMin, strip.xMax]; } },
          y: {
            range: function (u, min, max) {
              return [0, Math.max(10, (Number.isFinite(max) ? max : 0) * 1.15)];
            },
          },
        },
        axes: [
          Object.assign({
            size: 30,
            values: function (u, splits) { return xAxisLabels(splits); },
          }, axis),
          Object.assign({ size: 44 }, axis),
        ],
        series: [
          {},
          { label: "Gecikme", stroke: colors.latency, width: 2, spanGaps: false, points: { show: false } },
          { label: "Titreme", stroke: colors.jitter, width: 1, dash: [4, 4], spanGaps: false, points: { show: false } },
        ],
        hooks: {
          draw: [function (u) { drawRedLines(u, strip.redTimes, colors.red); }],
        },
      };
      strip.width = width;
      return new uPlot(options, [[], [], []], strip.chartEl);
    }

    function updateChart(strip, rows, nowMs) {
      strip.xMax = nowMs / 1000;
      strip.xMin = strip.xMax - windowMin() * 60;
      strip.redTimes = redTimes(rows);
      if (!strip.plot) {
        strip.plot = createPlot(strip);
      }
      if (strip.plot) {
        strip.plot.setData(buildChartData(rows));
      }
    }

    function createStrip(target) {
      const root = el("div", "strip");
      const info = el("div", "strip-name");
      const title = el("div", "strip-title");
      const nameEl = el("span", "name");
      const tagEl = el("span", "tag");
      title.append(nameEl, tagEl);
      const addrEl = el("div", "strip-addr");
      const noteEl = el("div", "strip-note", GAME_NOTE);
      info.append(title, addrEl, noteEl);

      const numbers = el("div", "strip-numbers");
      const msEl = el("div", "strip-ms");
      const jitterEl = el("div", "strip-sub");
      const lossEl = el("div", "strip-sub");
      numbers.append(msEl, jitterEl, lossEl);

      const chartEl = el("div", "chart");
      root.append(info, numbers, chartEl);

      const strip = {
        id: target.id, root: root, nameEl: nameEl, tagEl: tagEl, addrEl: addrEl, noteEl: noteEl,
        msEl: msEl, jitterEl: jitterEl, lossEl: lossEl, chartEl: chartEl,
        plot: null, width: 0, xMin: 0, xMax: 1, redTimes: [], observer: null,
      };
      if (typeof ResizeObserver !== "undefined") {
        strip.observer = new ResizeObserver(function () { resizeStrip(strip); });
        strip.observer.observe(chartEl);
      }
      return strip;
    }

    function resizeStrip(strip) {
      const width = Math.floor(strip.chartEl.clientWidth);
      if (width <= 0) {
        return;
      }
      if (!strip.plot) {
        const rows = app.rows.get(strip.id) || [];
        updateChart(strip, rows, serverNow());
      } else if (Math.abs(width - strip.width) > 1) {
        strip.width = width;
        strip.plot.setSize({ width: width, height: CHART_HEIGHT });
      }
    }

    function destroyStrip(strip) {
      if (strip.observer) {
        strip.observer.disconnect();
      }
      if (strip.plot) {
        strip.plot.destroy();
        strip.plot = null;
      }
      strip.root.remove();
    }

    function updateStrip(strip, target, rows, view, nowMs) {
      const classes = ["strip", tierClass(view.tier)];
      if (view.stale) {
        classes.push("stale");
      }
      const className = classes.join(" ");
      if (strip.root.className !== className) {
        strip.root.className = className;
      }
      setText(strip.nameEl, String(target.name));
      strip.nameEl.title = String(target.name);
      setText(strip.addrEl, addressText(target));
      show(strip.noteEl, target.kind === "game");

      if (view.stale) {
        setText(strip.tagEl, "bağlantı yok");
      } else if (view.idle) {
        setText(strip.tagEl, "boşta");
      }
      show(strip.tagEl, view.stale || view.idle);

      const last = view.last;
      if (last === null) {
        setText(strip.msEl, "—");
        strip.msEl.className = "strip-ms none";
        setText(strip.jitterEl, "veri bekleniyor");
        setText(strip.lossEl, "");
      } else {
        const ok = last[4] === 1 || last[4] === true;
        if (ok && last[1] !== null) {
          setText(strip.msEl, fmtMs(last[1]) + " ms");
          strip.msEl.className = "strip-ms";
        } else {
          setText(strip.msEl, "yanıt yok");
          strip.msEl.className = "strip-ms none";
        }
        setText(strip.jitterEl, "Titreme: " + (last[2] === null ? "—" : fmtMs(last[2]) + " ms"));
        setText(strip.lossEl, "Kayıp: %" + fmtPct(last[3]));
      }
      updateChart(strip, rows, nowMs);
    }

    function renderStrips() {
      const container = $("strips");
      const nowMs = serverNow();
      const mainPort = app.settings ? app.settings.game_main_port : null;
      const wanted = [];
      sortTargets(app.targets, mainPort).forEach(function (target) {
        const rows = app.rows.get(target.id) || [];
        const view = stripView(target, rows, nowMs, app.running, app.settings ? app.settings.interval_s : 2);
        if (!view.visible) {
          return;
        }
        let strip = app.strips.get(target.id);
        if (!strip) {
          strip = createStrip(target);
          app.strips.set(target.id, strip);
        }
        wanted.push(strip);
        // Çizim, şerit DOM'a yerleştirildikten sonra (aşağıda resizeStrip) oluşur.
        updateStrip(strip, target, rows, view, nowMs);
      });
      const wantedIds = new Set(wanted.map(function (s) { return s.id; }));
      Array.from(app.strips.keys()).forEach(function (id) {
        if (!wantedIds.has(id)) {
          destroyStrip(app.strips.get(id));
          app.strips.delete(id);
        }
      });
      const current = Array.from(container.children);
      const sameOrder = current.length === wanted.length &&
        current.every(function (node, i) { return node === wanted[i].root; });
      if (!sameOrder) {
        wanted.forEach(function (strip) { container.appendChild(strip.root); });
        wanted.forEach(function (strip) { resizeStrip(strip); });
      }
      show($("strips-empty"), wanted.length === 0);
    }

    function resetCharts() {
      app.strips.forEach(function (strip) {
        if (strip.plot) {
          strip.plot.destroy();
          strip.plot = null;
        }
      });
      renderStrips();
    }

    /* ---------- ayarlar paneli ---------- */

    function buildThresholdGrid(presets) {
      const grid = $("threshold-grid");
      grid.textContent = "";
      grid.appendChild(el("span"));
      LEVELS.forEach(function (level) {
        grid.appendChild(el("strong", "", level.label));
      });
      METRICS.forEach(function (metric) {
        grid.appendChild(el("span", "metric", metric.label));
        LEVELS.forEach(function (level) {
          const cell = el("div", "threshold-cell");
          const select = el("select");
          select.setAttribute("aria-label", metric.label + " " + level.label);
          (presets[metric.key] || []).forEach(function (value) {
            const option = el("option", "", String(value).replace(".", ","));
            option.value = String(value);
            select.appendChild(option);
          });
          const custom = el("option", "", "Özel…");
          custom.value = "custom";
          select.appendChild(custom);
          const input = el("input");
          input.type = "text";
          input.inputMode = "decimal";
          input.size = 6;
          input.setAttribute("aria-label", metric.label + " " + level.label + " özel değer");
          input.hidden = true;
          select.addEventListener("change", function () {
            input.hidden = select.value !== "custom";
            if (!input.hidden && input.value === "") {
              input.value = fmtNum(cellFallback(metric.key, level.key), 2);
              input.focus();
            }
          });
          cell.append(select, input);
          grid.appendChild(cell);
          app.thresholdCells[metric.key + "." + level.key] = { select: select, input: input, presets: presets[metric.key] || [] };
        });
      });
      app.thresholdsBuilt = true;
    }

    function cellFallback(metricKey, levelKey) {
      const value = app.settings && app.settings.thresholds
        ? app.settings.thresholds[metricKey][levelKey]
        : 1;
      return value;
    }

    function setCellValue(cell, value) {
      if (cell.presets.indexOf(value) >= 0) {
        cell.select.value = String(value);
        cell.input.hidden = true;
        cell.input.value = "";
      } else {
        cell.select.value = "custom";
        cell.input.hidden = false;
        cell.input.value = fmtNum(value, 4);
      }
    }

    function readCellValue(cell) {
      if (cell.select.value === "custom") {
        return parseThreshold(cell.input.value);
      }
      return Number(cell.select.value);
    }

    function fillSettingsForm() {
      if (!app.settings || !app.thresholdsBuilt) {
        return;
      }
      METRICS.forEach(function (metric) {
        LEVELS.forEach(function (level) {
          const cell = app.thresholdCells[metric.key + "." + level.key];
          setCellValue(cell, app.settings.thresholds[metric.key][level.key]);
        });
      });
      $("retention-measurements").value = String(app.settings.retention_days.measurements);
      $("retention-events").value = String(app.settings.retention_days.events);
    }

    function settingsMessage(error, ok) {
      showBox("settings-error", error);
      showBox("settings-ok", ok);
    }

    function renderManualTargets(force) {
      const signature = manualSignature(app.targets);
      if (!force && signature === app.manualSig) {
        return;
      }
      app.manualSig = signature;
      const list = $("manual-targets");
      list.textContent = "";
      app.targets.filter(function (t) { return t.source === "manual"; }).forEach(function (target) {
        const item = el("li");
        const label = el("span", "label", String(target.name));
        label.title = String(target.name);
        const addr = el("span", "addr", addressText(target));
        const spacer = el("span", "spacer");
        const button = el("button", "small danger", "Sil");
        button.type = "button";
        button.addEventListener("click", function () { deleteTarget(target.id, button); });
        item.append(label, addr, spacer, button);
        list.appendChild(item);
      });
    }

    async function saveSettings() {
      settingsMessage("", "");
      const thresholds = {};
      METRICS.forEach(function (metric) {
        thresholds[metric.key] = {};
        LEVELS.forEach(function (level) {
          thresholds[metric.key][level.key] = readCellValue(app.thresholdCells[metric.key + "." + level.key]);
        });
      });
      const payload = {
        thresholds: thresholds,
        retention_days: {
          measurements: parseWholeNumber($("retention-measurements").value),
          events: parseWholeNumber($("retention-events").value),
        },
      };
      const button = $("settings-save");
      button.disabled = true;
      try {
        app.settings = await api("POST", "api/settings", payload, ACTION_TIMEOUT_MS);
        setOnline(true);
        fillSettingsForm();
        settingsMessage("", "Ayarlar kaydedildi.");
      } catch (error) {
        reportFailure(error, function (message) { settingsMessage(message, ""); });
      } finally {
        button.disabled = false;
      }
    }

    async function addTarget() {
      settingsMessage("", "");
      const kind = $("new-kind").value;
      const payload = {
        kind: kind,
        host: $("new-host").value.trim(),
        port: kind === "tcp" ? parseWholeNumber($("new-port").value) : null,
        name: $("new-name").value.trim(),
      };
      const button = $("target-add");
      button.disabled = true;
      try {
        await api("POST", "api/targets", payload, ACTION_TIMEOUT_MS);
        setOnline(true);
        $("new-host").value = "";
        $("new-port").value = "";
        $("new-name").value = "";
        settingsMessage("", "Hedef eklendi.");
        schedulePoll(0);
      } catch (error) {
        reportFailure(error, function (message) { settingsMessage(message, ""); });
      } finally {
        button.disabled = false;
      }
    }

    async function deleteTarget(id, button) {
      if (!window.confirm(DELETE_QUESTION)) {
        return;
      }
      settingsMessage("", "");
      button.disabled = true;
      try {
        await api("DELETE", "api/targets/" + encodeURIComponent(String(id)), undefined, ACTION_TIMEOUT_MS);
        setOnline(true);
        app.targets = app.targets.filter(function (t) { return t.id !== id; });
        app.rows.delete(id);
        renderManualTargets(true);
        renderStrips();
        schedulePoll(0);
      } catch (error) {
        button.disabled = false;
        reportFailure(error, function (message) { settingsMessage(message, ""); });
      }
    }

    /* ---------- açılışta otomatik başlatma ---------- */

    function renderAutostart() {
      const view = autostartView(app.autostart, app.autostartBusy);
      const box = $("autostart-toggle");
      box.checked = view.checked;
      box.disabled = view.disabled || app.closed;
      setText($("autostart-state"), view.statusText);
      show($("autostart-state-line"), view.statusText !== "");
      show($("autostart-unavailable"), view.unavailable);
    }

    // Yalnızca Ayarlar paneli açılınca çağrılır (systemctl yavaş olabilir; yoklama çağırmaz).
    async function loadAutostart() {
      if (app.autostartBusy) {
        return;
      }
      app.autostartSeq += 1;
      const seq = app.autostartSeq;
      try {
        const status = await api("GET", "api/autostart");
        if (seq !== app.autostartSeq) {
          return;
        }
        setOnline(true);
        app.autostart = status;
        renderAutostart();
        showBox("autostart-error", autostartNotice(status));
      } catch (error) {
        if (seq !== app.autostartSeq) {
          return;
        }
        reportFailure(error, function (message) { showBox("autostart-error", message); });
      }
    }

    async function onAutostartChange() {
      if (app.autostartBusy) {
        return;
      }
      const box = $("autostart-toggle");
      const wanted = box.checked;
      app.autostartBusy = true;
      app.autostartSeq += 1;
      renderAutostart();
      box.checked = wanted;   // istek sürerken seçilen değer görünür
      showBox("autostart-error", "");
      try {
        app.autostart = await api("POST", "api/autostart", { enabled: wanted }, ACTION_TIMEOUT_MS);
        setOnline(true);
        showBox("autostart-error", autostartNotice(app.autostart));
      } catch (error) {
        reportFailure(error, function (message) { showBox("autostart-error", message); });
      } finally {
        app.autostartBusy = false;
        renderAutostart();   // kutu sunucunun bildirdiği gerçek duruma döner
      }
    }

    function updateKindFields() {
      show($("new-port-field"), $("new-kind").value === "tcp");
    }

    function toggleSettingsPanel() {
      const panel = $("settings-panel");
      const opening = panel.hidden;
      show(panel, opening);
      $("settings-btn").setAttribute("aria-expanded", opening ? "true" : "false");
      if (opening) {
        settingsMessage("", "");
        fillSettingsForm();
        renderManualTargets(true);
        loadAutostart();
      }
    }

    /* ---------- üst çubuk eylemleri ---------- */

    async function onToggle() {
      const button = $("toggle-btn");
      const action = app.running ? "stop" : "start";
      button.disabled = true;
      try {
        const result = await api("POST", "api/control", { action: action }, ACTION_TIMEOUT_MS);
        setOnline(true);
        clearError("action");
        app.running = !!result.running;
        updateToggle();
        schedulePoll(0);
      } catch (error) {
        reportFailure(error, function (message) { showError(message, "action"); });
      } finally {
        button.disabled = false;
      }
    }

    async function onIntervalChange() {
      const input = $("interval-input");
      if (!app.settings) {
        return;
      }
      try {
        app.settings = await api("POST", "api/settings", { interval_s: parseWholeNumber(input.value) });
        setOnline(true);
        clearError("action");
        input.value = String(app.settings.interval_s);
        schedulePoll(0);
      } catch (error) {
        reportFailure(error, function (message) { showError(message, "action"); });
        input.value = String(app.settings.interval_s);
      }
    }

    async function onWindowChange() {
      const select = $("window-select");
      if (!app.settings) {
        return;
      }
      try {
        app.settings = await api("POST", "api/settings", { window_min: parseWholeNumber(select.value) });
        setOnline(true);
        clearError("action");
        app.reloadGen += 1;
        trimAll();
        renderStrips();
        schedulePoll(0);
      } catch (error) {
        reportFailure(error, function (message) { showError(message, "action"); });
        select.value = String(app.settings.window_min);
      }
    }

    async function onQuit() {
      if (!window.confirm(QUIT_QUESTION)) {
        return;
      }
      try {
        await api("POST", "api/shutdown", {}, ACTION_TIMEOUT_MS);
      } catch (error) {
        reportFailure(error, function (message) { showError(message, "action"); });
        return;
      }
      app.closed = true;
      if (app.pollTimer !== null) {
        clearTimeout(app.pollTimer);
        app.pollTimer = null;
      }
      if (app.eventsTimer !== null) {
        clearTimeout(app.eventsTimer);
        app.eventsTimer = null;
      }
      show($("offline-banner"), false);
      show($("closed-note"), true);
      ["toggle-btn", "interval-input", "window-select", "settings-btn", "quit-btn",
        "autostart-toggle"].forEach(function (id) {
        $(id).disabled = true;
      });
    }

    /* ---------- olay listesi ---------- */

    function currentRange() {
      const from = $("range-from");
      const to = $("range-to");
      const range = defaultRange(serverNow());
      if (!app.rangeCustom && document.activeElement !== from) {
        from.value = range.from;
      }
      if ((!app.rangeCustom || app.rangeLiveEnd) && document.activeElement !== to) {
        to.value = range.to;
      }
      return { from: minuteValue(from.value), to: minuteValue(to.value) };
    }

    function eventRow(event) {
      const row = el("tr", levelClass(event.level));
      const open = event.end_local === null || event.end_local === undefined;
      const metric = event.metric;
      const target = eventTargetView(event);
      const targetCell = el("td", "", target.name);
      if (target.address !== "") {
        targetCell.appendChild(el("div", "event-addr", target.address));
      }
      const cells = [
        el("td", "nowrap", eventTimeText(event.start_local)),
        el("td", "nowrap", open ? "sürüyor" : eventTimeText(event.end_local)),
        targetCell,
        el("td", "nowrap", metricLabel(metric)),
        el("td", "nowrap", fmtEventValue(metric, event.worst_value)),
        el("td", "nowrap", fmtEventValue(metric, event.threshold)),
        el("td", "detail", event.detail ? String(event.detail) : ""),
      ];
      cells.forEach(function (cell) {
        row.appendChild(cell);
      });
      return row;
    }

    function renderEvents(events) {
      const body = $("events-body");
      body.textContent = "";
      const list = Array.isArray(events) ? events : [];
      list.slice(0, MAX_EVENT_ROWS).forEach(function (event) {
        body.appendChild(eventRow(event));
      });
      show($("events-empty"), list.length === 0);
      const note = $("events-note");
      if (list.length > MAX_EVENT_ROWS) {
        setText(note, "En yeni " + MAX_EVENT_ROWS + " olay gösteriliyor (toplam " + list.length +
          "). Tamamı için CSV indir düğmelerini kullan.");
      }
      show(note, list.length > MAX_EVENT_ROWS);
    }

    async function loadEvents() {
      app.eventsSeq += 1;
      const seq = app.eventsSeq;
      const range = currentRange();
      try {
        const events = await api("GET", "api/events" + buildQuery(range));
        if (seq !== app.eventsSeq) {
          return;
        }
        showBox("events-error", "");
        renderEvents(events);
      } catch (error) {
        if (seq !== app.eventsSeq) {
          return;
        }
        if (error instanceof ApiError) {
          showBox("events-error", error.message);
        }
      }
    }

    async function runEventsPoll() {
      app.eventsTimer = null;
      if (app.closed) {
        return;
      }
      try {
        await loadEvents();
      } finally {
        if (!app.closed) {
          app.eventsTimer = setTimeout(runEventsPoll, EVENT_POLL_MS);
        }
      }
    }

    /* ---------- son değerlendirme kutusu ---------- */

    function renderReportBox(report) {
      const box = $("son-degerlendirme");
      const text = reportBoxText(report);
      setText(box, text);
      box.className = ("report-box " + reportBoxClass(report)).trim();
      show(box, text !== "");
    }

    async function loadReport() {
      app.reportSeq += 1;
      const seq = app.reportSeq;
      try {
        const report = await api("GET", "api/report/latest");
        if (seq === app.reportSeq) {
          renderReportBox(report);
        }
      } catch (ignored) {
        // Ulaşılamazsa son gösterilen metin kalır; çevrimdışı uyarısını yoklama kendisi verir.
      }
    }

    async function runReportPoll() {
      app.reportTimer = null;
      if (app.closed) {
        return;
      }
      try {
        await loadReport();
      } finally {
        if (!app.closed) {
          app.reportTimer = setTimeout(runReportPoll, REPORT_POLL_MS);
        }
      }
    }

    function downloadCsv(path) {
      const range = currentRange();
      const link = document.createElement("a");
      link.href = path + buildQuery(range);
      link.download = "";
      document.body.appendChild(link);
      link.click();
      link.remove();
    }

    function updateRangeHint() {
      show($("events-range-hint"), app.rangeCustom && !app.rangeLiveEnd);
    }

    function markRangeCustom() {
      app.rangeCustom = true;
      app.rangeLiveEnd = false;
      updateRangeHint();
    }

    function onFilter() {
      const state = rangeState($("range-from").value, $("range-to").value, serverNow());
      app.rangeCustom = state.custom;
      app.rangeLiveEnd = state.liveEnd;
      updateRangeHint();
      loadEvents();
    }

    function onBackToLive() {
      app.rangeCustom = false;
      app.rangeLiveEnd = true;
      const range = defaultRange(serverNow());
      $("range-from").value = range.from;
      $("range-to").value = range.to;
      updateRangeHint();
      loadEvents();
    }

    /* ---------- başlangıç ---------- */

    function bindEvents() {
      $("toggle-btn").addEventListener("click", onToggle);
      $("interval-input").addEventListener("change", onIntervalChange);
      $("window-select").addEventListener("change", onWindowChange);
      $("settings-btn").addEventListener("click", toggleSettingsPanel);
      $("quit-btn").addEventListener("click", onQuit);
      $("error-close").addEventListener("click", function () { clearError(); });
      $("settings-save").addEventListener("click", saveSettings);
      $("target-add").addEventListener("click", addTarget);
      $("autostart-toggle").addEventListener("change", onAutostartChange);
      $("new-kind").addEventListener("change", updateKindFields);
      $("range-from").addEventListener("input", markRangeCustom);
      $("range-to").addEventListener("input", markRangeCustom);
      $("range-from").addEventListener("change", markRangeCustom);
      $("range-to").addEventListener("change", markRangeCustom);
      $("events-filter").addEventListener("click", onFilter);
      $("events-live").addEventListener("click", onBackToLive);
      $("events-csv").addEventListener("click", function () { downloadCsv("api/export/events.csv"); });
      $("measurements-csv").addEventListener("click", function () { downloadCsv("api/export/measurements.csv"); });
      window.addEventListener("resize", function () {
        app.strips.forEach(resizeStrip);
      });
      document.addEventListener("visibilitychange", function () {
        if (!document.hidden && !app.closed) {
          schedulePoll(0);
        }
      });
      if (window.matchMedia) {
        const query = window.matchMedia("(prefers-color-scheme: dark)");
        if (query.addEventListener) {
          query.addEventListener("change", resetCharts);
        }
      }
    }

    function start() {
      bindEvents();
      updateKindFields();
      $("toggle-btn").disabled = true;
      currentRange();
      updateRangeHint();
      schedulePoll(0);
      app.eventsTimer = setTimeout(runEventsPoll, 0);
      app.reportTimer = setTimeout(runReportPoll, 0);
    }

    start();
  })();
}
