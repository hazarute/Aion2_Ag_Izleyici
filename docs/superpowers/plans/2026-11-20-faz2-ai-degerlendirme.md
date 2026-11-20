# Aion 2 Ağ İzleyici — Faz 2 Uygulama Planı (genişletilmiş ölçüm, yol takibi, paket kaydı, yapay zekâ değerlendirmesi)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Uygulamaya oyun bağlantısı veri akışı, ağ kartı, bilgisayar yükü, yol takibi ve paket başlığı kaydı ölçümlerini; katman başına sarı/kırmızı uyarıları; ve bunların saatlik özetini sırayla birden çok ücretsiz yapay zekâ servisine değerlendirtip raporu veritabanına yazan bir sistem eklemek.

**Architecture:** Faz 1 süreci aynı kalır (tek Python süreci, ölçüm iş parçacığı + `127.0.0.1` HTTP sunucusu). Ölçüm turu yeni pasif verileri (oyun soketi bayt sayaçları, `/proc/pressure`, `/sys/class/net`, `nvidia-smi`) toplar ve yeni `AlertTracker`'a katman eşikleriyle besler. Üç yeni arka plan iş parçacığı eklenir: yol takibi (yetkisiz ICMP, 5 dk), raporlayıcı (saatte bir özet → servis zinciri → `ai_reports`), paket anlık görüntüsü (ayrı, `sudo` ile kurulan `tcpdump` sistem servisinin dönen dosyalarından kırmızı anları saklar ve çözümler). Faz 1 olay/arayüz davranışı değişmez; yeni uyarılar ayrı tabloda tutulur.

**Tech Stack:** Python 3.14 standart kütüphanesi (`sqlite3`, `urllib.request`, `ssl`, `socket`, `struct`, `json`, `threading`, `unittest`); sistem araçları yalnız okuma için `nvidia-smi`, paket kaydı için ayrı sistem servisinde `tcpdump` 4.99.7.

**Spec:** `docs/superpowers/specs/2026-11-20-ai-degerlendirme-design.md` (önce onu oku). Faz 1 planı/tasarımı: `docs/superpowers/plans/2026-11-19-ag-izleyici.md`, `docs/superpowers/specs/2026-11-19-ag-izleyici-design.md`. Tartışma notları: `docs/genisletme-onerileri.md`.

## Devir notu (uygulamayı başlatacak oturum için)

- Tasarım 2026-11-20'de kullanıcı tarafından onaylandı. Bu plan henüz uygulanmadı.
- Kullanıcı kod okumuyor; Türkçe, teknik ayrıntısız, sonuç odaklı konuş (global CLAUDE.md).
- **Kullanıcının sert kuralı:** oyun açıkken WARP/rota/DNS/ağ ayarına dokunma; oyun kapalıyken bile önce sor. Oyun sunucularına (oyun süreci soketlerinin karşı adresleri) ASLA aktif ölçüm yok. Oyun açık mı kontrolü: `ps -eo args | grep -c '[W]in64/AION2.exe'` (`pgrep -f` kendi kabuğunu yakalar).
- Gerçek veritabanı `~/.local/share/aion2-ag-izleyici/izleyici.db` (şema v2). Ona yalnız `sqlite3 -readonly` ile bak. Çalışan uygulama (systemd kullanıcı servisi, otomatik başlatma açık) kullanıcıya sormadan durdurulmaz.
- **Durma noktaları:** Görev 1 Adım 1 (kullanıcı oyunu açmalı), Görev 7 Adım 7 (kullanıcı API anahtarlarını almalı), Görev 12 Adım 6 (kullanıcı `sudo` ile paket kaydını kurmalı, oyun kapalıyken), Görev 13 (gerçek makinede doğrulama, uygulamanın yeniden başlatılması için kullanıcı onayı).

## Global Constraints

- Çalışma zamanında yalnız Python standart kütüphanesi; yeni dış paket yok.
- Testler: `python3 -W error -m unittest discover -s tests` (pytest yok). Faz 1'in 547 testi geçmeye devam etmeli.
- Testler gerçek internete, gerçek HOME'a, gerçek veritabanına, `systemctl`'e, `sudo`'ya, `nvidia-smi`'ye, `tcpdump`'a dokunmaz; okuyucular/çalıştırıcılar/`urlopen` enjekte edilir, geçici klasör kullanılır.
- Oyun soketlerinin karşı adreslerine (ve `Monitor._game_ips` kümesine) hiçbir aktif paket (TCP/UDP/ICMP, TTL sınırlı dahil) gönderilmez. Yol takibi hedefi bu kümede ise o tur atlanır.
- Uygulama süreci ağ ayarını değiştirmez, `sudo` çağırmaz, `/etc` altına yazmaz. Yalnız Görev 12'nin kullanıcı tarafından `sudo` ile çalıştırılan iki betiği `/etc/systemd/system/` altına yazar.
- API anahtarları yalnız `${XDG_CONFIG_HOME:-~/.config}/aion2-ag-izleyici/ai.json` içinde (izin 600). Veritabanına, CSV'ye, günlüğe, rapora, yapay zekâ içeriğine, hata mesajına yazılmaz.
- Yapay zekâya giden içerikte hiçbir IPv4/IPv6 adresi, ana makine adı, kullanıcı adı veya klasör yolu bulunmaz (maskeleme + son tarama).
- Yapay zekâ cevabı yalnız veri olarak saklanır; hiçbir ayara uygulanmaz, çalıştırılmaz.
- Gönderilen içerik tahmini ≤ 6000 token (`len(json.dumps(payload, ensure_ascii=False)) // 3` ile tahmin; Türkçe karakterler için temkinli bölen).
- Saatte en fazla 1 rapor; bir saat için tek rapor satırı (`UNIQUE(hour_start_ms)`). Bekleyen rapor 24 saatten eskiyse `failed` olur.
- Yol takibi: periyot 300 sn; kırmızı uyarı ile ek takip, iki takip arası en az 60 sn; durak başına 3 deneme, deneme zaman aşımı 1 sn, en çok 20 durak.
- Paket kaydı: yalnız başlık (`-s 96`), dönen arabellek 20 × 10 MB, saklanan anlık görüntüler toplam ≤ 300 MB ve 7 gün; toplam disk ≤ 1 GB.
- Şema değişiklikleri yalnız ekleme; v2 → v3 göçü öncesi `.v2-yedek` yedeği (Faz 1 göç düzeniyle aynı).
- Arayüzde ve komut çıktısında görünen her metin Türkçe; kod adları İngilizce.
- Faz 1 `events` tablosu, olay listesi, CSV ve şerit renkleri DEĞİŞMEZ.

## Review Focus

1. Hiç API anahtarı yok, `ai.json` yok ya da bozuk JSON: uygulama normal çalışır, rapor satırları `disabled` durumunda birikmez (yalnız "değerlendirme kapalı" gösterilir), günlüğe bir kez Türkçe uyarı yazılır (test: Görev 7 `test_missing_or_broken_config_yields_no_providers`, Görev 9 `test_no_providers_creates_no_pending_reports`).
2. Uygulama saatlerce kapalı kaldı / bilgisayar uykudan uyandı / saat geri alındı: aynı saat için ikinci rapor oluşmaz, yalnız son 24 saatin verisi olan saatleri için rapor açılır, 24 saatten eski bekleyenler `failed` olur (test: Görev 9 `test_catch_up_after_downtime_and_no_duplicates`, `test_pending_older_than_24h_fails`).
3. Servis cevabı ```json çitli, ek metinli, alan eksik ya da izin verilmeyen değerli: çit temizlenir; doğrulanamazsa `invalid` sayılıp sıradaki servise geçilir (test: Görev 7 `test_parse_report_response_variants`, `test_chain_falls_through_on_invalid`).
4. Serbest metinlerde gerçek adres sızıntısı: `main_reconnect` özetindeki "193.202.112.94:13328 → …", olay ayrıntıları, kanıt JSON'ları, durak adresleri; içerik son taramada IPv4/IPv6 kalıbı içermemeli (test: Görev 8 `test_payload_contains_no_ip_addresses`).
5. Paket kaydı servisi kurulu değil, dönen dosya yarım yazılmış ya da arabellek kopyalanmadan döndü: uygulama hatasız çalışır, rapor "paket kaydı yok"/"kısmi" der, yarım son kayıt atlanır (test: Görev 11 `test_truncated_last_record_is_ignored`, `test_snapshotter_unavailable_without_ring_files`).

---

## Dosya yapısı

```
aion2_ag_izleyici/
  ss_parser.py          (değişir) oyun soketi bayt sayaçları, lastsnd, minrtt, delivery_rate, pid
  system_readers.py     (değişir) varsayılan rota arayüz adı
  host_readers.py       (yeni) PSI, ağ kartı sayaçları, süreç CPU, nvidia-smi; HostSampler
  thresholds.py         (yeni) katman eşik tablosu, AlertTracker
  db.py                 (değişir) şema v3, yeni tablolar ve yöntemler
  monitor.py            (değişir) akış/host/uyarı beslemesi, kırmızı uyarı kancaları
  route_trace.py        (yeni) yetkisiz ICMP yol takibi, RouteTracer iş parçacığı
  ai_client.py          (yeni) servis yapılandırması, HTTP çağrısı, cevap doğrulama, zincir
  report_payload.py     (yeni) maskeleme, saatlik içerik kurma, sığdırma
  reporter.py           (yeni) saatlik rapor zamanlayıcısı
  pcap_reader.py        (yeni) pcap okuma ve pencere çözümlemesi
  pcap_snapshot.py      (yeni) dönen dosyalardan kırmızı an anlık görüntüsü
  paths.py              (değişir) config_dir, pcap_ring_dir, pcap_saved_dir
  __main__.py           (değişir) iş parçacıklarını başlat/durdur; `rapor` komutu
  web.py                (değişir) /api/report/latest
  static/index.html, app.js, style.css (değişir) "Son değerlendirme" kutusu
scripts/paket-kaydi-kur.sh, scripts/paket-kaydi-kaldir.sh (yeni, kullanıcı sudo ile çalıştırır)
docs/veritabani.md, README.md (değişir)
tests/test_host_readers.py, test_thresholds.py, test_route_trace.py, test_ai_client.py,
tests/test_report_payload.py, test_reporter.py, test_pcap_reader.py, test_pcap_snapshot.py (yeni)
tests/fixtures/ss_tinp_game_sample.txt, tests/fixtures/*.pcap (yeni, testlerde struct ile de üretilebilir)
```

Ortak sabitler: katman adları `"main" | "router" | "internet" | "nic" | "host" | "route"`; uyarı seviyeleri `"yellow" | "red"`; rapor durumları `"pending" | "done" | "quiet" | "failed" | "disabled"`; deneme sonuçları `"ok" | "quota" | "http_error" | "timeout" | "network" | "invalid"`.

---

### Task 1: Oyun soketi alanlarının doğrulanması ve `ss` ayrıştırıcısının genişletilmesi

**Files:**
- Create: `tests/fixtures/ss_tinp_game_sample.txt`
- Modify: `aion2_ag_izleyici/ss_parser.py` (`TcpSocketInfo`, `_build_socket`)
- Test: `tests/test_ss_parser.py`

**Interfaces:**
- Produces: `TcpSocketInfo` yeni alanları (hepsi varsayılanlı, Faz 1 çağrıları bozulmaz): `pids: tuple[int, ...] = ()`, `bytes_received: int | None = None`, `bytes_acked: int | None = None`, `lastsnd_ms: int | None = None`, `minrtt_ms: float | None = None`, `delivery_rate_bps: float | None = None`.

- [ ] **Step 1 (DURMA NOKTASI, controller):** Kullanıcıdan oyunu açıp bir karaktere girmesini iste. Oyun açıkken `ss -tinpH` çıktısının `GameThread` satırlarını (başlık + ayrıntı) al (salt okuma). Kullanıcının IP'si dışındaki adresleri değiştirmeden `tests/fixtures/ss_tinp_game_sample.txt` dosyasına yaz; yerel adresi `192.168.1.100` ile değiştir. Hangi alanların gerçekten bulunduğunu (`bytes_received`, `bytes_acked`, `bytes_sent`, `lastsnd`, `minrtt`, `delivery_rate`) plana not et; bulunmayan alan için alan `None` kalır ve o ölçü raporda "yok" olur.
- [ ] **Step 2: Başarısız testleri yaz** — `test_game_fixture_parses_new_fields` (fixture'daki ana bağlantı için gerçek değerler), `test_delivery_rate_units` (`delivery_rate 1.5Kbps`→1500.0, `12Mbps`→12e6, `1.2Gbps`→1.2e9, `800bps`→800.0; iki belirteçli biçim, iki nokta yok), `test_pids_parsed_from_users` (`users:(("GameThread",pid=4242,fd=88))` → `(4242,)`), `test_missing_new_fields_are_none`.
- [ ] **Step 3: Çalıştır, FAIL gör** — `python3 -m unittest tests.test_ss_parser -v`
- [ ] **Step 4: Uygula** — `pid=(\d+)` kalıbı; `delivery_rate` ve sayısal+birim ikinci belirteç için ayrı ayrıştırma; diğerleri `_int_token`/float.
- [ ] **Step 5: Tüm testler PASS** — `python3 -W error -m unittest discover -s tests`
- [ ] **Step 6: Commit** — `git commit -m "feat: oyun soketinden bayt sayaçları, lastsnd, minrtt, teslim hızı ve pid okunur"`

---

### Task 2: Şema v3 ve yeni kayıt yöntemleri

**Files:**
- Modify: `aion2_ag_izleyici/db.py`, `docs/veritabani.md`
- Test: `tests/test_db.py`

**Interfaces:**
- Produces (`db.py`):
  - `SCHEMA_VERSION = 3`; `_backup_target(db_path, from_version: int)` sonek `.v{from_version}-yedek` (mevcut v1 davranışı korunur).
  - Göç: v1 → (v1 yedeği) v2 → (v2 yedeği) v3; v2 → v3 için `.v2-yedek`; başarısızsa v2'de kalır, `self.faz2_enabled = False`, Faz 1 çalışır.
  - Tablolar (`_FAZ2_STATEMENTS`):
    - `game_flow (id, ts_ms, target_id REFERENCES targets(id), bytes_in INTEGER, bytes_out INTEGER, in_bps REAL, out_bps REAL, lastsnd_ms INTEGER, minrtt_ms REAL, delivery_bps REAL)`, indeks `(ts_ms)`.
    - `host_samples (id, ts_ms, iface TEXT, cpu_psi REAL, mem_psi REAL, io_psi REAL, rx_bps REAL, tx_bps REAL, rx_err INTEGER, rx_drop INTEGER, tx_err INTEGER, tx_drop INTEGER, game_cpu_pct REAL, game_state TEXT, gpu_util_pct REAL, gpu_temp_c REAL, gpu_clock_mhz REAL)`, indeks `(ts_ms)`. `rx_err`… değerleri o örnekteki artıştır (delta).
    - `alerts (id, layer TEXT NOT NULL, metric TEXT NOT NULL, key TEXT NOT NULL, level TEXT NOT NULL CHECK(level IN ('yellow','red')), start_ms, end_ms, start_local, end_local, worst_value REAL, threshold REAL, target_id INTEGER, detail TEXT NOT NULL DEFAULT '')`, indeks `(start_ms)`.
    - `route_traces (id, ts_ms, label TEXT, host TEXT, warp TEXT, trigger TEXT CHECK(trigger IN ('periodic','alert')), reached INTEGER)` ve `route_hops (trace_id REFERENCES route_traces(id), hop INTEGER, addr TEXT, rtt_ms REAL, loss_pct REAL)`, indeksler `route_traces(ts_ms)`, `route_hops(trace_id)`.
    - `ai_reports (id, hour_start_ms INTEGER NOT NULL UNIQUE, hour_local TEXT, status TEXT NOT NULL, created_ms, updated_ms, payload TEXT, response TEXT, provider TEXT, model TEXT, overall TEXT, summary TEXT, fail_reason TEXT)`.
    - `ai_attempts (id, report_id REFERENCES ai_reports(id), ts_ms, provider, model, outcome, duration_ms INTEGER, tokens_in INTEGER, tokens_out INTEGER, rate_info TEXT)`.
    - `pcap_snapshots (id, alert_id INTEGER, start_ms, end_ms, path TEXT, status TEXT CHECK(status IN ('full','partial','none')), stats TEXT)`.
    - Görünümler: `v_alerts` (+ `duration_s`), `v_ai_reports` (+ yerel saat), `v_route_hops` (iz + durak birleşik).
  - Yöntemler: `insert_game_flow(rows: Sequence[GameFlowRow])` (`GameFlowRow` frozen dataclass, alanlar tablo sırasıyla, `id` hariç); `insert_host_sample(s: HostSample)` (`HostSample` Görev 4'te `host_readers.py`'de tanımlanır; db yalnız alan adlarını okur); `open_alert(layer, metric, key, level, start_ms, value, threshold, target_id=None, detail="") -> int`; `update_alert(alert_id, *, level=None, worst_value=None, threshold=None)`; `close_alert(alert_id, end_ms)`; `close_dangling_alerts() -> int` (bitiş = başlangıçtan sonraki son ölçüm zamanı, Faz 1 kuralı); `alerts_between(from_ms, to_ms) -> list[dict]`; `insert_route_trace(ts_ms, label, host, warp, trigger, reached: bool, hops: Sequence[RouteHop]) -> int`; `route_traces_between(from_ms, to_ms, label=None) -> list[dict]` (her biri `"hops": list[dict]`); `create_report(hour_start_ms, status, payload: dict | None) -> int | None` (var ise `None`); `pending_reports() -> list[dict]` (eskiden yeniye); `complete_report(report_id, provider, model, response: dict, overall, summary)`; `fail_report(report_id, reason)`; `insert_ai_attempt(report_id, ts_ms, provider, model, outcome, duration_ms, tokens_in, tokens_out, rate_info: dict)`; `latest_report() -> dict | None` (`quiet` hariç en yeni); `reports_between(from_ms, to_ms) -> list[dict]`; `report_hours_since(since_ms) -> set[int]`; `insert_pcap_snapshot(alert_id, start_ms, end_ms, path, status, stats: dict) -> int`; `pcap_snapshots_between(from_ms, to_ms) -> list[dict]`.
  - `purge_old`: dönüş çifti aynı; `game_flow`, `host_samples`, `route_traces`+`route_hops`, `pcap_snapshots` ölçüm süresiyle; `alerts`, `ai_reports`, `ai_attempts` olay süresiyle silinir; yalnız `faz2_enabled` iken.

- [ ] **Step 1: Başarısız testleri yaz** — `test_fresh_db_is_v3_with_all_tables`, `test_v2_db_migrates_with_v2_backup_and_keeps_data`, `test_v1_db_migrates_through_v2_to_v3`, `test_failed_v3_migration_keeps_v2_and_faz1_works`, `test_v4_db_refused`, `test_create_report_unique_per_hour` (ikinci çağrı `None`), `test_alert_open_update_close_and_dangling`, `test_route_trace_roundtrip_with_hops`, `test_purge_covers_faz2_tables_and_keeps_return_pair`.
- [ ] **Step 2: FAIL gör** — `python3 -m unittest tests.test_db -v`
- [ ] **Step 3: Uygula** (Faz 1'in `_in_transaction`, `_make_backup`, `_verify_backup` düzeniyle).
- [ ] **Step 4: `docs/veritabani.md`** — yeni tablolar, sütun anlamları, katman/metrik adları ve şu hazır sorgular: son 24 saatin kırmızı uyarıları; son N raporun `gelistirme_notlari`'nı `json_each` ile listeleme; sebep dağılımı (`anlar[].sebep`); bir saatin servis denemeleri; belirli bir anın yol takibi durakları.
- [ ] **Step 5: Tüm testler PASS**, **Step 6: Commit** — `feat: şema v3 (akış, bilgisayar, uyarı, yol, rapor, paket tabloları; yedekli göç)`

---

### Task 3: Katman eşik tablosu ve uyarı takibi

**Files:**
- Create: `aion2_ag_izleyici/thresholds.py`, `tests/test_thresholds.py`

**Interfaces:**
- Consumes: Görev 2 `open_alert`, `update_alert`, `close_alert`.
- Produces:
  - `LAYER_THRESHOLDS: dict[tuple[str, str], tuple[float, float]]` — (sarı, kırmızı), karşılaştırma `>=`. Değerler spesifikasyondan aynen:
    `("main","latency_ms"): (80, 150)`, `("main","silence_ms"): (1500, 3000)`, `("main","jitter_ms"): (30, 50)`, `("main","loss_pct"): (1, 10)`, `("router","latency_ms"): (5, 20)`, `("router","jitter_ms"): (30, 50)`, `("router","loss_pct"): (1, 10)`, `("internet","latency_ms"): (60, 150)`, `("internet","jitter_ms"): (30, 50)`, `("internet","loss_pct"): (1, 10)`, `("nic","errors_per_min"): (1, 11)` (= dakikada >0 / >10), `("host","cpu_psi"): (20, 50)`, `("host","mem_psi"): (5, 20)`, `("host","io_psi"): (20, 50)`, `("host","gpu_temp_c"): (80, 88)`, `("route","hop_increase_ms"): (30, 80)`, `("route","hop_loss_pct"): (5, 20)`.
  - `PCAP_GAP_MS = (1500, 3000)` (yalnız raporda etiketlemek için).
  - `def layer_tier(layer: str, metric: str, value: float | None) -> str` → `"ok" | "yellow" | "red" | "unknown"`.
  - `class AlertTracker: __init__(self, db, on_red: Callable[[int, int, str], None] | None = None)` (`(alert_id, ts_ms, layer)`; iç durumu bir kilitle korunur — ölçüm ve yol takibi iş parçacıkları aynı nesneyi kullanır); `observe(self, ts_ms: int, layer: str, metric: str, key: str, value: float | None, target_id: int | None = None, detail: str = "") -> None`; `close_all(self, ts_ms: int) -> None`; `CLOSE_AFTER_CLEAR = 2`.
  - Kurallar: eşik aşılınca hemen açılır (tek örnek yeter — 3 sn susma tek örnektir); açıkken daha kötü değer `worst_value`'yu, kırmızıya çıkış `level`'ı günceller (seviye düşmez); `None` değer sayaçları değiştirmez; ardışık 2 temiz örnekle kapanır; `on_red(alert_id, ts_ms, layer)` bir uyarı kırmızıya ilk geçtiğinde bir kez çağrılır, istisnası yutulup günlüğe yazılır. Anahtar: `(layer, metric, key)` başına en çok bir açık satır.

- [ ] **Step 1: Testler** — `test_threshold_values_match_spec` (tablo birebir), `test_opens_on_first_breach_and_escalates_to_red_once`, `test_closes_after_two_clear_samples_not_one`, `test_none_value_neither_opens_nor_clears`, `test_on_red_called_once_and_errors_swallowed`, `test_separate_keys_separate_rows`, `test_close_all`.
- [ ] **Step 2: FAIL**, **Step 3: Uygula**, **Step 4: PASS**, **Step 5: Commit** — `feat: katman eşikleri ve uyarı takibi`

---

### Task 4: Bilgisayar ve ağ kartı okuyucuları

**Files:**
- Create: `aion2_ag_izleyici/host_readers.py`, `tests/test_host_readers.py`
- Modify: `aion2_ag_izleyici/system_readers.py` (`parse_default_route_iface(route_text) -> str | None`, `read_default_route_iface(path=ROUTE_PATH)`), `tests/test_system_readers.py`

**Interfaces:**
- Produces (`host_readers.py`):
  - `parse_psi(text: str) -> float | None` — `some avg10=` değeri.
  - `NicCounters` (frozen: `rx_bytes, tx_bytes, rx_errors, rx_dropped, tx_errors, tx_dropped: int`); `read_nic_counters(iface: str, root: Path = Path("/sys/class/net")) -> NicCounters | None`.
  - `parse_proc_stat(text: str) -> tuple[str, int] | None` — (durum harfi, utime+stime tik); süreç adı boşluk/parantez içerebilir: son `)` sonrasından ayrıştır.
  - `GpuSample` (frozen: `util_pct, temp_c, clock_mhz: float | None`); `parse_nvidia_smi(text) -> GpuSample | None`; `read_gpu(runner=subprocess.run) -> GpuSample | None` — komut tam olarak `["nvidia-smi", "--query-gpu=utilization.gpu,temperature.gpu,clocks.gr", "--format=csv,noheader,nounits"]`, zaman aşımı 3 sn, hata/yok → `None`.
  - `HostSample` (frozen dataclass; alan adları Görev 2 `host_samples` sütunlarıyla aynı, `ts_ms` dahil).
  - `class HostSampler: __init__(self, psi_root=Path("/proc/pressure"), net_root=Path("/sys/class/net"), proc_root=Path("/proc"), gpu=read_gpu, iface=read_default_route_iface, mono=time.monotonic, clk_tck=os.sysconf("SC_CLK_TCK"), ncpu=os.cpu_count())`; `HOST_INTERVAL_S = 10.0`, `GPU_INTERVAL_S = 10.0`; `due(self, mono_s) -> bool`; `sample(self, ts_ms: int, game_pids: Iterable[int]) -> HostSample` — oranlar ve artışlar bir önceki örneğe göre (ilk örnekte `None`/0), sayaç geri giderse (kart sıfırlandı) artış 0; `game_cpu_pct` = tik farkı / (süre × clk_tck) × 100 / ncpu, birden çok pid toplanır; `game_state` ilk pid'in durum harfi, pid yoksa `None`; arayüz adı değişirse oranlar sıfırlanır.

- [ ] **Step 1: Testler** (geçici klasörde sahte `/proc/pressure`, `/sys/class/net/<if>/statistics/*`, `/proc/<pid>/stat` dosyaları) — `test_parse_psi`, `test_proc_stat_with_spaces_and_parens_in_name`, `test_nvidia_smi_parse_and_failure_none`, `test_sampler_rates_and_deltas`, `test_counter_reset_gives_zero_delta`, `test_iface_change_resets_rates`, `test_missing_files_give_none_not_error`, `test_default_route_iface`.
- [ ] **Step 2: FAIL**, **Step 3: Uygula**, **Step 4: PASS**, **Step 5: Commit** — `feat: bilgisayar yükü, ağ kartı ve ekran kartı okuyucuları`

---

### Task 5: Ölçüm turuna akış, bilgisayar ve uyarı beslemesi

**Files:**
- Modify: `aion2_ag_izleyici/monitor.py`
- Test: `tests/test_monitor.py`

**Interfaces:**
- Consumes: Görev 1 alanları, Görev 2 `insert_game_flow`/`insert_host_sample`/`close_dangling_alerts`, Görev 3 `AlertTracker`, Görev 4 `HostSampler`.
- Produces:
  - `Monitor.__init__(..., host_sampler: HostSampler | None = None)`; `db.faz2_enabled` yanlışsa Faz 2 beslemesi tamamen kapalı.
  - `Monitor.add_red_listener(fn: Callable[[int, int, str], None]) -> None` — `(alert_id, ts_ms, layer)`; kırmızı uyarı (ilk geçiş) olduğunda tüm dinleyiciler çağrılır, istisnalar yutulur.
  - `Monitor.game_ips_snapshot() -> set[str]` (kopya; yol takibi ve paket anlık görüntüsü kullanır).
  - `Monitor.game_peers_between(from_ms, to_ms) -> set[tuple[str, int]]` — `game_flow` + `targets` üzerinden o aralıkta görülen oyun karşı adresleri (paket çözümlemesi için).
- Kurallar (her `tick()` sonunda, `_feed_diagnosis`'ten sonra, tek `try/except` içinde, tur asla bozulmaz, Durdur sırasında yazılmaz):
  - Her oyun soketi örneği için `GameFlowRow`: `in_bps`/`out_bps` aynı 4'lünün bir önceki tur bayt sayacına göre (4'lü değişirse `None`); ilk görülüşte `None`.
  - Ana bağlantı (`game_main_port`), geçiş (grace) DIŞINDA: `main/latency_ms`=rtt, `main/jitter_ms`=rttvar, `main/loss_pct`=kayıp (Faz 1'deki `MIN_LOSS_SAMPLES` kuralıyla), `main/silence_ms`=`lastrcv_ms` — `silence_ms` boşta (idle) satırlarda da değerlendirilir; anahtar `"ana"`.
  - Varsayılan ICMP router hedefi → `router/*`; varsayılan DNS hedefleri ve Discord TCP → `internet/*`, anahtar = hedef adı. Elle eklenen hedefler ve yan oyun bağlantıları uyarı üretmez.
  - `host_sampler.due()` ise örnek alınır, yazılır ve `nic/errors_per_min` (dört artışın toplamı, dakikaya ölçeklenmiş), `host/cpu_psi`, `host/mem_psi`, `host/io_psi`, `host/gpu_temp_c` beslenir.
  - `stop()`/`shutdown()` uyarıları `close_all` ile kapatır; `__init__` `close_dangling_alerts()` çağırır.

- [ ] **Step 1: Testler** — `test_game_flow_rows_with_rates`, `test_main_silence_alert_opens_red_at_3000ms_even_when_idle`, `test_grace_samples_do_not_alert`, `test_side_and_manual_targets_do_not_alert`, `test_host_sample_written_every_10s_only`, `test_red_listener_called_once_per_alert_and_errors_swallowed`, `test_faz2_disabled_db_keeps_faz1_behaviour`, `test_feed_error_does_not_break_tick`, `test_stop_closes_open_alerts`, `test_faz1_events_unchanged` (aynı girdiyle `events` satırları Faz 2 öncesiyle aynı).
- [ ] **Step 2: FAIL**, **Step 3: Uygula**, **Step 4: PASS (tüm paket)**, **Step 5: Commit** — `feat: ölçüm turu akış, bilgisayar ve katman uyarılarını kaydeder`

---

### Task 6: Yol takibi

**Files:**
- Create: `aion2_ag_izleyici/route_trace.py`, `tests/test_route_trace.py`

**Interfaces:**
- Consumes: Görev 2 `insert_route_trace`, `route_traces_between`; Görev 3 `AlertTracker` (katman `route`); Görev 5 `game_ips_snapshot`, `add_red_listener`; Faz 1 `Resolver`, `read_warp_status`.
- Produces:
  - `RouteHop` (frozen: `hop: int, addr: str | None, rtt_ms: float | None, loss_pct: float`).
  - `def trace(dest_ip: str, max_hops: int = 20, probes: int = 3, timeout_s: float = 1.0, sock_factory=...) -> tuple[list[RouteHop], bool]` — (duraklar, hedefe ulaşıldı mı). Yöntem: yetkisiz `socket(AF_INET, SOCK_DGRAM, IPPROTO_ICMP)` (Faz 1 `icmp_probe` ile aynı), her durak için `IP_TTL`, `IP_RECVERR` açık; yanıt ya echo reply (hedef) ya da hata kuyruğundan (`recvmsg(..., MSG_ERRQUEUE)`) `sock_extended_err` + gönderen `sockaddr_in` (ICMP time exceeded). Hata kuyruğu ayrıştırma saf bir işlevde: `parse_errqueue(ancdata) -> str | None`.
  - `ROUTE_TARGETS: tuple[tuple[str, str], ...]` — (etiket, ana makine). İki etiket: `"frankfurt"` ve `"turkiye"`. Ana makine adları Adım 1'de seçilir.
  - `ROUTE_INTERVAL_S = 300`, `ROUTE_EXTRA_MIN_GAP_S = 60`.
  - `def analyze_trace(hops, baseline: dict[int, float]) -> dict` → `{"max_increase_ms": float | None, "loss_pct_from_hop": float | None, "first_bad_hop": int | None}`; bir durak ve SONRAKİ TÜM yanıt veren duraklarda kayıp/artış varsa "kötü"; yalnız ara durağın yanıtsızlığı kötü sayılmaz.
  - `class RouteTracer: __init__(self, db, alerts: AlertTracker, game_ips: Callable[[], set[str]], resolver, warp: Callable[[], str], tracer=trace, clock=time.time, mono=time.monotonic)`; `run_forever(self, stop_event: threading.Event) -> None`; `request_extra(self, alert_id: int, ts_ms: int, layer: str) -> None` (kırmızı dinleyici imzası; `route` katmanının kendi uyarıları ek takip tetiklemez); `step(self, mono_s: float) -> None` (test edilebilir). Baseline = aynı etiketin son 24 saatteki takiplerinden durak başına ortanca rtt.

- [ ] **Step 1 (controller, yetkisiz, salt ölçüm):** Hedef seçimi: Frankfurt'ta tek konumlu (anycast olmayan) ve ICMP'ye yanıt veren bir sunucu (aday: Leaseweb/Hetzner/DE-CIX hız testi sunucuları) ve Türkiye içi tarafsız bir sunucu. Her adaya en çok 3 ICMP echo (Faz 1 `icmp_probe`) ve uygulanmış `trace` taslağıyla bir takip; gecikme Frankfurt için Türkiye'den daha yüksek ve tutarlı olmalı; adres oyun adresleri (`targets` içinde `kind='game'`) arasında olmamalı. Seçilen ana makineleri ve gerekçeyi `docs/veritabani.md` yol takibi bölümüne yaz. Yalnız oyun kapalıyken ya da açıkken fark etmez (oyun sunucusuna gitmez), WARP/ağ ayarına dokunulmaz.
- [ ] **Step 2: Testler** (sahte soket fabrikası; gerçek ağ yok) — `test_parse_errqueue_time_exceeded`, `test_trace_stops_when_destination_replies`, `test_trace_loss_and_rtt_per_hop`, `test_analyze_ignores_single_silent_middle_hop`, `test_analyze_detects_loss_from_hop_onward`, `test_game_ip_target_is_skipped` (çözülen adres `game_ips` içindeyse `tracer` hiç çağrılmaz), `test_extra_trace_rate_limited_60s`, `test_periodic_every_300s`, `test_route_alerts_fed_with_increase_and_loss`, `test_tracer_exception_does_not_kill_thread`.
- [ ] **Step 3: FAIL**, **Step 4: Uygula**, **Step 5: PASS**
- [ ] **Step 6 (controller, gerçek makine):** router'a (özel adres, TTL 1) `trace` çağrısı 1 durak döndürmeli; Frankfurt hedefine tam takip dönmeli.
- [ ] **Step 7: Commit** — `feat: yetkisiz yol takibi (5 dk, kırmızı uyarıda ek takip)`

---

### Task 7: Yapay zekâ servis istemcisi ve zincir

**Files:**
- Create: `aion2_ag_izleyici/ai_client.py`, `tests/test_ai_client.py`
- Modify: `aion2_ag_izleyici/paths.py` (`config_dir() -> Path`, `XDG_CONFIG_HOME`), `tests/test_paths.py`

**Interfaces:**
- Produces:
  - `ProviderConfig` (frozen: `name: str, base_url: str, model: str, api_key: str, timeout_s: float = 60.0`; `__repr__` anahtarı göstermez).
  - `DEFAULT_PROVIDERS` (anahtarsız şablon, `ai.json` örneği için): `groq` → `https://api.groq.com/openai/v1`, `openrouter` → `https://openrouter.ai/api/v1`, `gemini` → `https://generativelanguage.googleapis.com/v1beta/openai`. Model adları Adım 1'de güncel belgelerden seçilir (ücretsiz katmanda bulunan, JSON çıktısı destekleyen).
  - `ai.json` biçimi: `{"providers": [{"name": ..., "base_url": ..., "model": ..., "api_key": ..., "timeout_s": 60}]}`; liste sırası = zincir sırası.
  - `load_providers(path: Path) -> list[ProviderConfig]` — dosya yok/bozuk/anahtarsız girdi → o girdi atlanır; hiç yoksa `[]`; izinler 600'den genişse günlüğe Türkçe uyarı (anahtar yazılmadan) ama yüklenir.
  - `AttemptResult` (frozen: `outcome: str, duration_ms: int, text: str | None, tokens_in: int | None, tokens_out: int | None, rate_info: dict`).
  - `call_provider(cfg, system_prompt: str, user_content: str, opener=urllib.request.urlopen) -> AttemptResult` — `POST {base_url}/chat/completions`, başlık `Authorization: Bearer <key>`, gövde `{"model", "messages": [system, user], "temperature": 0.2, "response_format": {"type": "json_object"}}`; 429 → `quota`, diğer HTTP hataları → `http_error`, zaman aşımı → `timeout`, bağlantı hatası → `network`; `rate_info` = adı `ratelimit` içeren cevap başlıkları; hata nesnelerinin metni anahtar içermeyecek biçimde günlüğe yazılır.
  - `SYSTEM_PROMPT: str` — Türkçe; içerir: rolün (ev ağı/oyun bağlantısı tanı uzmanı), sayıların uygulama tarafından hesaplandığı ve yeniden hesaplanmaması, yalnız verilen kanıta dayanılması, emin değilse `belirsiz` ve `dusuk` kullanılması, cevabın YALNIZ aşağıdaki JSON şemasında olması, geliştirme notlarının "eksik ölçüm / yanlış alarm şüphesi / sınır önerisi" olarak yazılması.
  - Cevap şeması (`parse_report_response(text: str) -> dict`, `ValueError` atar): `{"genel_durum": "iyi"|"dikkat"|"kotu", "ozet": str (1–600 karakter), "anlar": [{"an_id": str, "sebep": "ev_agi"|"internet_saglayici"|"warp"|"oyun_sunucusu_yolu"|"bilgisayar"|"belirsiz", "guven": "dusuk"|"orta"|"yuksek", "kanit": str}], "gelistirme_notlari": [{"tur": "eksik_olcum"|"yanlis_alarm"|"sinir_onerisi"|"diger", "metin": str}]}`; baştaki/sondaki ```json çiti ve JSON dışı ön/son metin temizlenir (ilk `{` ile son `}` arası); bilinmeyen ek alanlar atılır; `an_id` gönderilen içerikteki an kimliklerinden biri değilse o an atılır.
  - `run_chain(providers, system_prompt, user_content, valid_ids: set[str], on_attempt: Callable[[ProviderConfig, AttemptResult], None], caller=call_provider) -> tuple[ProviderConfig, dict] | None` — sırayla dener; `ok` ama ayrıştırma başarısızsa `on_attempt`'e `invalid` sonucu bildirilir ve sıradakine geçilir.

- [ ] **Step 1 (uygulayıcı):** `npx ctx7@latest` ile (ya da servislerin resmi belgeleriyle) üç servisin OpenAI uyumlu uç noktasını, `response_format` desteğini, ücretsiz model adlarını ve hız sınırı başlık adlarını doğrula; `DEFAULT_PROVIDERS` ve README örneğini buna göre yaz. Bulunamayan şey uydurulmaz: belgeye "doğrulanamadı" yaz.
- [ ] **Step 2: Testler** (sahte `opener`) — `test_missing_or_broken_config_yields_no_providers`, `test_config_order_is_chain_order_and_keyless_entries_skipped`, `test_wide_permissions_warn_without_leaking_key`, `test_request_shape_and_auth_header`, `test_429_is_quota_and_timeout_is_timeout`, `test_rate_headers_collected`, `test_parse_report_response_variants` (çitli, ön metinli, eksik alan → ValueError, bilinmeyen sebep → ValueError, bilinmeyen `an_id` atılır), `test_chain_falls_through_on_invalid`, `test_chain_returns_none_when_all_fail`, `test_key_never_in_repr_or_logs`.
- [ ] **Step 3: FAIL**, **Step 4: Uygula**, **Step 5: PASS**, **Step 6: Commit** — `feat: yapay zekâ servis istemcisi ve sıralı servis zinciri`
- [ ] **Step 7 (DURMA NOKTASI, controller):** Kullanıcıya Groq ve OpenRouter (isteğe bağlı Gemini) için ücretsiz API anahtarı alma adımlarını sade Türkçe anlat; anahtarları sohbete yapıştırmasını İSTEME. `ai.json` dosyasını anahtar alanları boş şablonla, izin 600 ile sen oluştur; kullanıcı dosyayı metin düzenleyicide açıp anahtarları kendisi yapıştırır. Sonra yalnız "kaç servisin anahtarı dolu" bilgisini (anahtarları göstermeden) doğrula. Anahtarlar gelmeden sonraki görevler sahte servislerle ilerler.

---

### Task 8: Saatlik değerlendirme içeriği ve maskeleme

**Files:**
- Create: `aion2_ag_izleyici/report_payload.py`, `tests/test_report_payload.py`

**Interfaces:**
- Consumes: Görev 2 sorgu yöntemleri (`measurements_between`, `events_between`, `diagnostics_between`, `alerts_between`, `route_traces_between`, `pcap_snapshots_between`, `reports_between`, `list_targets`), Görev 3 `LAYER_THRESHOLDS`, `layer_tier`, `PCAP_GAP_MS`.
- Produces:
  - `class Masker` — `label(ip: str, role: str) -> str` (aynı ip → aynı etiket; roller: `"ana_sunucu"`, `"yan_sunucu"`, `"router"`, `"internet"`, `"durak"`; etiket ör. `"ana_sunucu_A"`, `"durak_3_ev"`), `scrub(text: str) -> str` (metindeki bilinen ipleri etiketle, kalan her IPv4/IPv6 kalıbını `"[adres]"` ile, `/home/...` yollarını `"[yol]"` ile değiştirir), `scrub_obj(obj)` (iç içe sözlük/liste).
  - Durak rolü: özel ağ adresi → `ev`, `100.64.0.0/10` → `saglayici`, diğerleri sıra numarasıyla `durak_<n>`.
  - `IPV4_RE`, `IPV6_RE` (son tarama testleri bunları kullanır).
  - `build_payload(db, hour_start_ms: int, hour_end_ms: int) -> dict` — anahtarlar: `"saat"` (yerel ISO), `"oyun_acik_dk"`, `"warp"` (durum ve değişimler), `"ozet"` (katman → metrik → `{"ortanca", "p95", "en_kotu", "sari_yuzde", "kirmizi_yuzde", "ornek"}`), `"anlar"` (liste; her an `{"an_id": "a<n>", "kaynak": "uyari"|"olay"|"tani", "katman", "metrik", "seviye", "baslangic", "sure_sn", "en_kotu", "pencere": [10 sn dilimler, -60..+60 sn, her dilimde katman başına ortanca değerler], "yol_takibi": en yakın takip özeti|null, "paket": pcap istatistikleri|"yok"}`), `"tek_satir_anlar"` (6. ve sonraki anlar), `"son_24_saat"` (katman ortancaları + önceki raporların `ozet` alanları, en çok 6), `"sinirlar"` (eşik tablosu), `"paket_kaydi"` (`"kurulu"|"yok"`).
  - An sıralaması: kırmızı önce, sonra süre uzunluğu; ilk 5'i pencereli.
  - `estimate_tokens(payload) -> int` = `len(json.dumps(payload, ensure_ascii=False)) // 3`.
  - `fit_payload(payload, limit: int = 6000) -> dict` — sırasıyla: pencereli an sayısını 5→1'e indirir (fazlası tek satıra), sonra pencereyi ±60→±30 sn'ye, sonra `son_24_saat`'i kısaltır; hâlâ büyükse `"kisaltildi": true` ile yalnız özet+tek satırlar.
  - `is_quiet(payload) -> bool` — oyun açık süre 0 ve hiç an yok.

- [ ] **Step 1: Testler** (gerçek geçici `Database` içine kurgulanmış bir saat) — `test_payload_shape_and_stats` (ortanca/p95 hesapları bilinen veriyle), `test_moments_ordering_and_top5_windows`, `test_window_buckets_10s`, `test_payload_contains_no_ip_addresses` (main_reconnect özeti, olay ayrıntısı, kanıt JSON'u, durak adresleri dahil; `IPV4_RE`/`IPV6_RE` ile tarama boş, ayrıca hiçbir `targets.host` değeri metinde geçmiyor), `test_masker_consistent_labels`, `test_fit_payload_under_limit`, `test_quiet_hour`, `test_missing_pcap_says_yok`.
- [ ] **Step 2: FAIL**, **Step 3: Uygula**, **Step 4: PASS**, **Step 5: Commit** — `feat: saatlik değerlendirme içeriği ve adres maskeleme`

---

### Task 9: Raporlayıcı ve iş parçacıklarının bağlanması

**Files:**
- Create: `aion2_ag_izleyici/reporter.py`, `tests/test_reporter.py`
- Modify: `aion2_ag_izleyici/__main__.py` (`_run`: `HostSampler`, `RouteTracer`, `Reporter` başlat/durdur), `tests/test_cli.py`

**Interfaces:**
- Consumes: Görev 7 `load_providers`, `run_chain`, `SYSTEM_PROMPT`; Görev 8 `build_payload`, `fit_payload`, `is_quiet`, `Masker`; Görev 2 rapor yöntemleri; Görev 6 `RouteTracer`; Görev 5 `add_red_listener`.
- Produces:
  - `REPORT_DELAY_S = 120`, `CHECK_EVERY_S = 60`, `PENDING_MAX_AGE_MS = 24 * 3600 * 1000`, `MAX_SENDS_PER_STEP = 3`.
  - `class Reporter: __init__(self, db, providers_loader: Callable[[], list[ProviderConfig]], clock=time.time, chain=run_chain)`; `step(self, now_ms: int) -> None`; `run_forever(self, stop_event) -> None`; `enabled(self) -> bool` (en az bir servis).
  - `step` kuralları: (1) servis yoksa hiçbir rapor satırı oluşturmaz ve `disabled` durumunu bellekte tutar; (2) son 24 saatte biten ve `now - REPORT_DELAY_S` öncesinde kapanmış, ölçüm verisi olan, rapor satırı olmayan her saat için içerik kurulur: sessizse `quiet`, değilse `pending` (içerik `fit_payload` sonrası saklanır); (3) bekleyenler eskiden yeniye en çok `MAX_SENDS_PER_STEP` gönderilir, her deneme `insert_ai_attempt` ile yazılır, başarıda `complete_report`; (4) zincir `None` dönerse satır `pending` kalır; (5) `hour_start_ms` 24 saatten eski bekleyen `failed` olur (`fail_reason="değerlendirilemedi"`). Saat sınırları epoch saatine göre (yerel +03:00 tam saat olduğundan yerel saat başıyla aynı).
  - `__main__._run`: ölçüm başladıktan sonra `ag-izleyici-yol` ve `ag-izleyici-rapor` adlı daemon iş parçacıkları; `app.close()` bunları `stop_event` ile durdurur (en çok 2 sn bekler); `faz2_enabled` yanlışsa başlatılmaz.

- [ ] **Step 1: Testler** (sahte saat, sahte zincir) — `test_no_providers_creates_no_pending_reports`, `test_quiet_hour_not_sent`, `test_pending_sent_and_completed_with_attempts_logged`, `test_all_fail_stays_pending_then_retried_next_step`, `test_pending_older_than_24h_fails`, `test_catch_up_after_downtime_and_no_duplicates` (6 saatlik boşluktan sonra yalnız verisi olan saatler, her saate tek satır; saat geri alınınca yeni satır yok), `test_max_three_sends_per_step`, `test_threads_started_and_stopped_by_run` (`test_cli.py`, sahte bileşenlerle).
- [ ] **Step 2: FAIL**, **Step 3: Uygula**, **Step 4: PASS**, **Step 5: Commit** — `feat: saatlik raporlayıcı ve arka plan iş parçacıkları`

---

### Task 10: `rapor` komutu, arayüz kutusu ve belgeler

**Files:**
- Modify: `aion2_ag_izleyici/__main__.py` (`rapor` alt komutu), `aion2_ag_izleyici/web.py` (`GET /api/report/latest`), `aion2_ag_izleyici/static/index.html`, `app.js`, `style.css`, `README.md`, `docs/veritabani.md`
- Test: `tests/test_cli.py`, `tests/test_web.py`, `tests/test_static.py`, `tests/js/pure_functions_check.js`

**Interfaces:**
- Produces:
  - `bin/ag-izleyici rapor [--son N=5] [--notlar]` — veritabanını salt okunur açar (`file:...?mode=ro`, uygulama açıkken de çalışır); her rapor için düz Türkçe metin: yerel saat, durum, cevap veren servis, genel durum, özet, anlar (`an_id`, katman, sebep, güven, kanıt), geliştirme notları. `--notlar`: yalnız son N raporun geliştirme notları, türe göre gruplu ve tekrar sayılı. Rapor yoksa "Henüz değerlendirme raporu yok." ve çıkış kodu 0.
  - `GET /api/report/latest` → `{"state": "kapali"|"yok"|"tamam"|"bekliyor"|"basarisiz", "saat": str|null, "genel_durum": str|null, "ozet": str|null, "servis": str|null}`; `kapali` = hiç servis yok.
  - Arayüz: üst çubuğun altında `id="son-degerlendirme"` kutusu; renk `iyi`=yeşil, `dikkat`=sarı, `kotu`=kırmızı; 60 sn'de bir yoklanır; metinler: "Son değerlendirme (14:00–15:00): …", "Değerlendirme kapalı — API anahtarı eklenmemiş.", "Henüz değerlendirme yok.", "Değerlendirme bekliyor (servislere ulaşılamadı)." Yeni dış URL yok.
  - README: "Yapay zekâ değerlendirmesi" bölümü (ne yapar, hangi verinin maskelenip gittiği, Groq/OpenRouter/Gemini anahtarı alma adımları, `ai.json` örneği, izin 600, kotalar sık değişir notu, `rapor` komutu) ve "Disk kullanımı" (Faz 1 + Faz 2 tahmini, Görev 2'deki sütunlara göre yeniden hesaplanmış).

- [ ] **Step 1: Testler** — `test_rapor_prints_reports_and_notes`, `test_rapor_empty_db`, `test_rapor_works_while_db_open_elsewhere`, `test_report_latest_states` (beş durum), `test_report_box_present_and_no_external_urls`, JS saf işlev `reportBoxText(state)` kontrolleri.
- [ ] **Step 2: FAIL**, **Step 3: Uygula**, **Step 4: PASS**, **Step 5: Commit** — `feat: rapor komutu, son değerlendirme kutusu ve belgeler`

---

### Task 11: Paket kaydı okuma, çözümleme ve anlık görüntü

**Files:**
- Create: `aion2_ag_izleyici/pcap_reader.py`, `aion2_ag_izleyici/pcap_snapshot.py`, `tests/test_pcap_reader.py`, `tests/test_pcap_snapshot.py`
- Modify: `aion2_ag_izleyici/paths.py` (`pcap_ring_dir() = state_dir()/"pcap"/"ring"`, `pcap_saved_dir() = state_dir()/"pcap"/"saved"`; oluşturma `mkdir` ile, ring klasörünü uygulama oluşturmaz)

**Interfaces:**
- Consumes: Görev 2 `insert_pcap_snapshot`; Görev 5 `add_red_listener`, `game_peers_between`.
- Produces:
  - `Packet` (frozen: `ts_ms: int, src: str, dst: str, proto: str ("tcp"|"udp"), sport: int, dport: int, flags: int, seq: int, ack: int, win: int, payload_len: int`).
  - `read_pcap(path: Path) -> Iterator[Packet]` — klasik pcap (mikro ve nano saniye sihirli sayıları, iki bayt sırası); bağlantı türleri 1 (Ethernet), 101 (RAW), 113 (LINUX_SLL), 276 (LINUX_SLL2); IPv4 ve IPv6; yarım son kayıt sessizce atlanır; tanınmayan bağlantı türü → boş yineleyici + günlük.
  - `analyze_window(packets: Iterable[Packet], game_peers: set[tuple[str, int]], start_ms: int, end_ms: int) -> dict` → `{"paket_gelen", "paket_giden", "en_uzun_gelen_bosluk_ms", "yeniden_gonderim", "yinelenen_onay", "sifir_pencere", "rst", "fin", "oyun_disi_udp_paket", "tunel_udp_paket"}`; yeniden gönderim = aynı akışta daha önce görülmüş `seq` ile yükü olan paket; yinelenen onay = yükü olmayan, aynı `ack`'li ardışık 3. ve sonraki paket; boşluk yalnız oyun karşı adreslerinden gelen paketler arasında.
  - `class PcapSnapshotter: __init__(self, db, ring_dir: Path, saved_dir: Path, game_peers: Callable[[int, int], set], clock=time.time)`; `available(self) -> bool` (ring klasöründe son 120 sn içinde değişmiş dosya); `on_red(self, alert_id: int, ts_ms: int, layer: str) -> None` (hemen: `[ts-60s, şimdi]` ile kesişen dosyaları `saved/<alert_id>/`'a kopyalar; `ts+60s` için ikinci kopya planlar); `step(self, now_ms: int) -> None` (zamanı gelen ikinci kopyayı yapar, pencereyi çözümler, `insert_pcap_snapshot` ile `full` / ilk kopya döngüde ezildiyse `partial` / hiç dosya yoksa `none`); `cleanup(self, now_ms: int) -> None` (7 günden eski ve 300 MB üstündeki en eski `saved/*` silinir). Aynı 2 dk içindeki kırmızı uyarılar tek anlık görüntüyü paylaşır.
  - `__main__._run`: snapshotter `add_red_listener` ile bağlanır; `ag-izleyici-paket` iş parçacığı 15 sn'de bir `step` ve saatte bir `cleanup`.

- [ ] **Step 1: Testler** (pcap dosyaları testte `struct` ile üretilir) — `test_reads_sll2_ipv4_tcp_and_udp`, `test_reads_ethernet_and_nanosecond_pcap`, `test_truncated_last_record_is_ignored`, `test_analyze_gap_retrans_dupack_zero_window`, `test_non_game_udp_counted`, `test_snapshotter_unavailable_without_ring_files`, `test_on_red_copies_and_second_copy_after_60s`, `test_overlapping_alerts_share_snapshot`, `test_cleanup_age_and_size_cap`, `test_partial_when_ring_rotated`.
- [ ] **Step 2: FAIL**, **Step 3: Uygula**, **Step 4: PASS**, **Step 5: Commit** — `feat: paket başlığı kaydından kırmızı an anlık görüntüsü ve çözümlemesi`

---

### Task 12: Paket kaydı sistem servisi (kurulum/kaldırma betikleri)

**Files:**
- Create: `scripts/paket-kaydi-kur.sh`, `scripts/paket-kaydi-kaldir.sh`
- Modify: `README.md` ("Paket kaydı (isteğe bağlı)" bölümü), `tests/test_cli.py` veya yeni `tests/test_pcap_scripts.py` (betik içeriği metin olarak doğrulanır; çalıştırılmaz)

**Interfaces:**
- Betik `paket-kaydi-kur.sh` (kullanıcı `sudo bash scripts/paket-kaydi-kur.sh` ile çalıştırır):
  - Root değilse Türkçe mesajla çıkar; `SUDO_USER` yoksa çıkar.
  - Oyun açıksa (`ps -eo args | grep -c '[W]in64/AION2.exe'` > 0) "Oyun açıkken kurulum yapılmaz" deyip çıkar.
  - `tcpdump` yoksa çıkar (kurmaz).
  - Ring klasörü `/home/$SUDO_USER/.local/state/aion2-ag-izleyici/pcap/ring` (kullanıcının `XDG_STATE_HOME`'u varsa o), sahibi kullanıcı, izin 700.
  - `/etc/systemd/system/aion2-paket-kaydi.service`:
    ```
    [Unit]
    Description=Aion 2 Ağ İzleyici paket başlığı kaydı (yalnız başlık, dönen 20x10 MB)
    After=network-online.target
    [Service]
    ExecStart=/usr/bin/tcpdump -i any -n -p -s 96 -U -Z <kullanıcı> -C 10 -W 20 -w <ring>/kayit.pcap "tcp port 13328 or (udp and not port 53 and not port 443 and not port 123 and not port 5353 and not port 2408)"
    Restart=on-failure
    RestartSec=10
    ProtectSystem=strict
    ReadWritePaths=<ring>
    PrivateTmp=yes
    [Install]
    WantedBy=multi-user.target
    ```
  - `systemctl daemon-reload && systemctl enable --now aion2-paket-kaydi.service`; 5 sn sonra servis aktif ve ring klasöründe dosya varsa "Paket kaydı kuruldu ve çalışıyor." yazar.
  - WARP, rota, DNS, güvenlik duvarına dokunmaz; `tcpdump`'a kalıcı yetki (`setcap`) vermez.
- Betik `paket-kaydi-kaldir.sh`: root kontrolü; `systemctl disable --now`, birim dosyasını sil, `daemon-reload`, ring klasörünü sil, `saved` klasörünü korur ve bunu söyler.
- Neden yalnız `13328` ve oyun-dışı-port UDP: tam trafik 1 Gbit indirmede saniyede onlarca bin paket demek, 200 MB arabellek bir dakikadan kısa sürede döner; ana oyun bağlantısı ve olası oyun UDP'si için süzgeç arabelleği saatlerce tutar. Diğer trafiğin yoğunluğu `host_samples.rx_bps/tx_bps`'ten okunur.

- [ ] **Step 1: Testler** — `test_install_script_refuses_without_root_and_when_game_running` (betik metninde kontroller), `test_unit_has_exact_execstart_and_no_setcap`, `test_uninstall_removes_unit_and_ring_keeps_saved`, `test_scripts_do_not_touch_network_config` (`warp-cli`, `ip route`, `resolvectl`, `nft`, `iptables` geçmez). `bash -n` sözdizimi kontrolü.
- [ ] **Step 2: FAIL**, **Step 3: Yaz**, **Step 4: PASS**, **Step 5: Commit** — `feat: paket kaydı sistem servisi kurma/kaldırma betikleri`
- [ ] **Step 6 (DURMA NOKTASI, controller):** Oyunun kapalı olduğunu doğrula, kullanıcıya ne kurulacağını sade dille anlat, açık onay al; kullanıcı `! sudo bash scripts/paket-kaydi-kur.sh` ile kendisi çalıştırır. Sonra `systemctl is-active aion2-paket-kaydi` ve ring klasöründe dosya oluştuğunu doğrula.

---

### Task 13: Gerçek makinede uçtan uca doğrulama (controller)

- [ ] **Step 1:** Kullanıcıdan onay alarak çalışan uygulamayı yeniden başlat (`bin/ag-izleyici stop` / kullanıcı servisi yeniden başlatma); gerçek veritabanı `.v2-yedek` alınarak v3'e geçti mi (`sqlite3 -readonly ... "PRAGMA user_version"` = 3), eski ölçümler duruyor mu.
- [ ] **Step 2:** Oyun açıkken 10 dk: `game_flow` ve `host_samples` satırları yazılıyor, `route_traces` 5 dk'da bir geliyor ve hiçbir `route_traces.host` çözümü oyun adresi değil (`targets` `kind='game'` ile kesişim sorgusu boş).
- [ ] **Step 3:** İlk saat başından ≥ 2 dk sonra `ai_reports`'ta satır var (`done` ya da `quiet`); `ai_attempts` servis sırasını gösteriyor; `payload` sütununda `IPV4_RE`/`IPV6_RE` taraması boş.
- [ ] **Step 4:** Zincir denemesi: `ai.json`'da ilk servisin anahtarını geçici olarak bozuk bir kopyayla değiştirip (kullanıcı onayıyla) bir sonraki saatte ikinci servisin cevap verdiğini gör; geri al.
- [ ] **Step 5:** Paket kaydı kuruluysa bir kırmızı uyarıdan sonra `pcap_snapshots` satırı ve `saved/<id>/` dosyaları; `du -sh` toplam ≤ 1 GB.
- [ ] **Step 6:** `bin/ag-izleyici rapor` çıktısını kullanıcıya sade dille özetle; ilk inceleme oturumu için `docs/genisletme-onerileri.md` karar notlarına tarih ve sonucu ekle.

---

## Self-Review sonuçları

- **Spesifikasyon kapsamı:** yeni ölçümler (G1, G4, G5), sınır tablosu (G3), yol takibi (G6), paket kaydı (G11, G12), saatlik içerik ve maskeleme (G8), servis zinciri ve cevap şeması (G7), rapor saklama ve zamanlama (G2, G9), inceleme desteği (`rapor` komutu, sorgular, arayüz kutusu — G2, G10), başarı ölçütleri (G13). "Uygulama kendini değiştirmez": hiçbir görev cevabı ayara uygulamaz (Global Constraints).
- **Spesifikasyondan sapma (bilinçli, plan kararı):** Faz 1 global eşikleri ve `events` tablosu olduğu gibi kalır; katman eşikleri ayrı `alerts` tablosunda paralel çalışır (spesifikasyon birleştirmeyi plana bırakmıştı; Faz 1 davranışını bozmamak için ayrı tutuldu). Paket kaydı süzgeci yalnız ana oyun portu ve oyun-dışı-port UDP'yi tutar (gerekçe Görev 12'de); "diğer trafik" ağ kartı bayt hızından okunur.
- **Tip tutarlılığı:** `RouteHop` (G6) ← `insert_route_trace` (G2); `HostSample` (G4) ← `insert_host_sample` (G2); kırmızı dinleyici imzası `(alert_id, ts_ms, layer)` G5/G6/G11'de aynı; `ProviderConfig`/`AttemptResult` G7 → G9.
