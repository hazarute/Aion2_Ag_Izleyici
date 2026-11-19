# Aion 2 Ağ İzleyici Uygulama Planı

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Oyunun ve ağın bağlantılarını ayrı şeritlerde canlı grafikle gösteren, eşik aşımlarını olay listesine yazan, her şeyi SQLite'a kaydeden, masaüstü kısayoluyla açılıp kapanan, yalnızca ölçen ve okuyan yerel bir uygulama.

**Architecture:** Tek bir Python süreci: bir ölçüm döngüsü (arka plan iş parçacığı) her aralıkta oyunun açık TCP bağlantılarını `ss -tinpH` çıktısından pasif okur, oyun dışı hedeflere (router, UDP DNS, Discord, elle eklenenler) aktif ölçüm yapar, sonuçları SQLite'a yazar ve eşikleri değerlendirir. Aynı süreçteki standart kütüphane HTTP sunucusu yalnızca `127.0.0.1` üzerinde JSON API ve statik arayüz sunar; arayüz tarayıcıda açılır ve aynı aralıkla API'yi yoklar.

**Tech Stack:** Python 3.14.10 standart kütüphanesi (`sqlite3`, `http.server`, `socket`, `subprocess`, `threading`, `unittest`), SQLite 3.54.1 (WAL kipi), düz HTML/CSS/JS, grafik için projeye gömülü uPlot 1.6.31 (tek JS + tek CSS dosyası, MIT lisansı).

**Spec:** `docs/superpowers/specs/2026-11-19-ag-izleyici-design.md`

## Devir notu (2026-11-19, uygulamayı başlatacak oturum için)

- **Durum:** Tasarım ve bu plan kullanıcı tarafından onaylandı. Henüz hiçbir görev uygulanmadı. Klasör henüz git deposu değil (Görev 1 `git init` yapar).
- **Uygulama yöntemi (kullanıcının seçimi):** Alt ajan destekli (`superpowers:subagent-driven-development`): her görevi ayrı bir uygulayıcı yapar, ayrı bir denetçi kontrol eder, sonda bütün iş bir kez daha incelenir. Uygulayıcı/denetçi alt ajanların hangi modelle çalışacağı kullanıcıya sorulmadı, başlamadan önce sor.
- **Kullanıcı bu klasörden yeni bir oturum açıp "planı uygula" diyecek.** Önce bu planı ve tasarım belgesini oku. Önceki sohbetteki hiçbir şey yeni oturumda yok; bilinmesi gerekenler plan ve tasarım belgesinde.
- **Zorunlu durma noktaları:** Görev 4 (oyun açıkken UDP keşfi, sonucu kullanıcıya sor) ve Görev 12 (otomatik başlatma, kullanıcı onaylamadan kurulmaz).
- **Kullanıcının açık kuralı:** Oyun açıkken WARP'a, rotaya, DNS'e ya da başka bir ağ ayarına dokunmadan önce kullanıcıyı uyar ve onay bekle. Uygulamanın kendisi de yalnızca ölçer ve okur. Daha önce WARP'ın oyun açıkken kapatılıp açılması kullanıcıyı oyundan koparmıştı.
- **Kullanıcıyla iletişim:** Türkçe, kod okumayan biri için: ne yapıldığını ve kullanıcı için ne değiştiğini anlat, teknik ayrıntıyı değil. Kullanıcı Aion 2'yi bu bilgisayarda (Steam/Proton) oynuyor, WARP açık.

## Global Constraints

- Çalışma zamanında yalnızca Python standart kütüphanesi. Tek dış parça uPlot 1.6.31 (`static/vendor/` altına dosya olarak gömülür). Neden: zaman eksenli, hafif (~50 KB), çok şeritte hızlı çizen hazır grafik; elle canvas grafiği yazmaktan daha az hata riski. CDN'den yüklenmez.
- Testler `unittest` ile yazılır ve `python3 -m unittest discover -s tests -v` ile koşar (bu makinede pytest kurulu değil; kurulmaz).
- Uygulama ağı asla değiştirmez: `warp-cli` yalnızca `["warp-cli", "status"]` argümanlarıyla çağrılır; `ip`, `nft`, `iptables`, `resolvectl`, `sudo` çağrısı yoktur; `/etc` altına yazılmaz.
- Soketler arayüze ya da kaynak adrese bağlanmaz (`SO_BINDTODEVICE`, `bind()` yok); bütün aktif ölçümler varsayılan rotadan geçer.
- Oyun bağlantılarına (süreç adı `GameThread` olan soketlerin karşı adresleri) hiçbir aktif ölçüm (TCP, UDP, ICMP) yapılmaz; bu adresler yalnızca `ss -tinpH` ile pasif okunur.
- Özel ağ dışı (internet) hedeflere aktif ölçüm aralığı en az 2 sn'dir (`ACTIVE_MIN_INTERVAL_S = 2.0`); özel ağ hedefi (router) kullanıcı aralığını izler.
- Testler gerçek internet hedeflerine bağlantı açmaz; yalnızca `127.0.0.1` üzerindeki yerel sunucular ve sahte (fake) okuyucular kullanılır.
- HTTP sunucusu yalnızca `127.0.0.1`'e bağlanır, varsayılan port `8765`; `Host` başlığı `127.0.0.1:<port>` veya `localhost:<port>` değilse istek 403 alır.
- Veritabanı: `${XDG_DATA_HOME:-~/.local/share}/aion2-ag-izleyici/izleyici.db` (ortam değişkeni `AG_IZLEYICI_DB` ile değiştirilebilir). Günlük ve PID dosyası: `${XDG_STATE_HOME:-~/.local/state}/aion2-ag-izleyici/`.
- Zaman damgası: tablolarda `ts_ms` (Unix epoch, milisaniye, UTC); yerel saat (`Europe/Istanbul`, +03:00) görünümlerde ve olay tablosunda ISO 8601 metin olarak.
- Ölçüm aralığı = grafik yenileme aralığı: 1-60 sn tam sayı, varsayılan 2. Süre penceresi: 5/15/30/60 dk, varsayılan 15.
- Saklama varsayılanı: ölçümler 7 gün, olaylar 90 gün; arayüzden değiştirilebilir, eski kayıt saatte bir silinir.
- Arayüzde görünen her metin Türkçedir; kod, dosya, fonksiyon adları İngilizcedir.
- Hafiflik: tek süreç, tek ölçüm iş parçacığı + en çok 4 ölçüm işçisi, her turda tek `ss` çağrısı, her turda tek veritabanı işlemi (transaction).
- Veri yalnızca yerelde kalır. Git deposu yereldir; uzak depo eklenmez, push yapılmaz.
- Kalıcı servis (açılışta otomatik başlama) yalnızca Görev 12'dedir ve kullanıcı açıkça onaylamadan kurulmaz.

## Review Focus

1. Oyun kapalıyken ya da oyun kapanınca: `GameThread` soketi yoksa oyun şeritleri "bağlantı yok" olarak soluklaşır, diğer şeritler ölçmeye devam eder, hata oluşmaz (test: Görev 8 `test_tick_without_game_keeps_other_targets`).
2. Trafiği durmuş (boşta) oyun bağlantısı: çekirdek değerleri eskir (bu makinede 216.107.254.84:443 için `rtt:95.224/135.475`, `lastrcv:31593`); bu örnekler eşik değerlendirmesine girmemeli, şerit kalıcı kırmızı olmamalı (test: Görev 8 `test_idle_game_socket_not_evaluated`).
3. Uygulama açık olay varken kapanır ya da çöker: yeniden açılışta kapanmamış olaylar son ölçüm zamanıyla kapatılır, olay listesi "bitmemiş" kayıtla dolmaz (test: Görev 2 `test_close_dangling_events`, Görev 7 `test_close_all`).
4. Kullanıcı oyun sunucusu adresini elle hedef olarak ekler (ör. 193.202.112.94:13328): Türkçe hata mesajıyla reddedilir, o adrese asla aktif ölçüm yapılmaz (test: Görev 8 `test_manual_target_rejects_game_peer`, `test_active_probe_skips_game_peer_ip`).
5. Uygulama zaten açıkken kısayola yeniden tıklanır ya da 8765 portunu başka bir program kullanır: ikinci kopya açılmaz, mevcut arayüz tarayıcıda açılır; port başka programdaysa Türkçe masaüstü bildirimiyle anlatılır (test: Görev 11 `test_start_when_already_running_opens_browser_only`, `test_start_port_taken_by_other`).

---

## Dosya yapısı

```
Aion2_Ag_Izleyici/
  .gitignore
  README.md                       Kullanıcı için kurulum/açma/kapama (Türkçe, sade)
  bin/ag-izleyici                 Kabuk sarmalayıcı: python3 -m aion2_ag_izleyici "$@"
  aion2_ag_izleyici/
    __init__.py                   APP_ID, VERSION
    __main__.py                   Komut satırı: run / start / stop / status
    paths.py                      Veri, durum, veritabanı yolları
    db.py                         Şema, kayıt, sorgu, saklama temizliği
    settings.py                   Varsayılan ayarlar, hazır eşikler, doğrulama
    ss_parser.py                  `ss -tinpH` çıktısını ayrıştırma
    system_readers.py             ss, rota, WARP durumunu salt-okuma
    probes.py                     TCP bağlantı süresi, UDP DNS, ICMP, ad çözümleme
    stats.py                      Titreme, kayıp, kademe hesabı
    events.py                     Eşik olaylarını açma/birleştirme/kapatma
    monitor.py                    Ölçüm döngüsü
    web.py                        HTTP sunucusu, JSON API, CSV dışa aktarma
    static/index.html, app.js, style.css
    static/vendor/uPlot.iife.min.js, uPlot.min.css, LICENSE-uPlot.txt
  scripts/install.sh, uninstall.sh, enable-autostart.sh (Görev 12), disable-autostart.sh (Görev 12)
  tools/udp_kesif.py              Oyunun UDP trafiğini salt-okuyarak keşif
  docs/veritabani.md              Şema belgesi (Claude'un sorgulaması için)
  docs/kesif/udp-kesif.md         UDP keşif bulguları
  tests/fixtures/ss_tinp_sample.txt
  tests/test_*.py
```

Ortak veri tipleri (Görev 2'de `db.py` içinde tanımlanır, diğer görevler bunları kullanır):

- `Target` sözlüğü: `{"id": int, "kind": "game"|"tcp"|"dns"|"icmp", "name": str, "host": str, "port": int|None, "source": "auto"|"default"|"manual", "enabled": bool, "last_seen_ms": int|None}`
- `MeasurementRow` (frozen dataclass): `ts_ms: int, target_id: int, ok: bool, rtt_ms: float|None, jitter_ms: float|None, loss_pct: float|None, warp: str, tier: str, idle: bool = False, rttvar_ms: float|None = None, retrans_total: int|None = None, data_segs_out: int|None = None, lastrcv_ms: int|None = None`
- `tier` değerleri: `"ok" | "yellow" | "red" | "unknown" | "idle"`
- WARP durumu değerleri: `"connected" | "disconnected" | "connecting" | "unknown"`

---

### Task 1: Proje iskeleti, yerel git deposu, yollar

**Files:**
- Create: `.gitignore`, `aion2_ag_izleyici/__init__.py`, `aion2_ag_izleyici/paths.py`, `bin/ag-izleyici`
- Test: `tests/__init__.py`, `tests/test_paths.py`

**Interfaces:**
- Produces: `APP_ID = "aion2-ag-izleyici"`, `VERSION = "1.0.0"` (`__init__.py`); `data_dir() -> Path`, `state_dir() -> Path`, `db_path() -> Path` (`paths.py`; çağrıldığında klasörü `mkdir(parents=True, exist_ok=True)` ile oluşturur).

- [ ] **Step 1: Yerel git deposunu başlat**

Run: `cd /home/hazars/Masaüstü/Aion2_Ag_Izleyici && git init -b main`
Expected: `Initialized empty Git repository`. Uzak depo eklenmez.

- [ ] **Step 2: `.gitignore` yaz** — içerik: `__pycache__/`, `*.pyc`, `*.db`, `*.db-wal`, `*.db-shm`, `/tmp/`.

- [ ] **Step 3: Başarısız testi yaz** (`tests/test_paths.py`, ortam değişkenleri `unittest.mock.patch.dict(os.environ, ...)` ile, klasörler `tempfile.TemporaryDirectory` içinde)

```python
def test_data_dir_uses_xdg_data_home(self):   # XDG_DATA_HOME=<tmp>
    self.assertEqual(paths.data_dir(), Path(tmp) / "aion2-ag-izleyici")
    self.assertTrue(paths.data_dir().is_dir())
def test_data_dir_default(self):              # XDG_DATA_HOME yok, HOME=<tmp>
    self.assertEqual(paths.data_dir(), Path(tmp) / ".local/share/aion2-ag-izleyici")
def test_state_dir_default(self):             # XDG_STATE_HOME yok, HOME=<tmp>
    self.assertEqual(paths.state_dir(), Path(tmp) / ".local/state/aion2-ag-izleyici")
def test_db_path_env_override(self):          # AG_IZLEYICI_DB=<tmp>/x.db
    self.assertEqual(paths.db_path(), Path(tmp) / "x.db")
def test_db_path_default(self):
    self.assertEqual(paths.db_path().name, "izleyici.db")
```

- [ ] **Step 4: Çalıştır, başarısız olduğunu gör**
Run: `python3 -m unittest tests.test_paths -v` → Expected: FAIL (`ModuleNotFoundError: aion2_ag_izleyici.paths`)

- [ ] **Step 5: `paths.py` ve `__init__.py`'yi yaz; `bin/ag-izleyici`'yi yaz** — sarmalayıcı kendi konumundan proje kökünü bulur (`cd "$(dirname "$(readlink -f "$0")")/.."`) ve `exec python3 -m aion2_ag_izleyici "$@"` çalıştırır; `chmod +x bin/ag-izleyici`.

- [ ] **Step 6: Çalıştır, geçtiğini gör**
Run: `python3 -m unittest tests.test_paths -v` → Expected: 5 test OK

- [ ] **Step 7: Commit**
```bash
git add .gitignore aion2_ag_izleyici bin tests docs
git commit -m "chore: proje iskeleti ve veri yolları"
```

---

### Task 2: Veritabanı şeması, kayıt katmanı ve şema belgesi

**Files:**
- Create: `aion2_ag_izleyici/db.py`, `docs/veritabani.md`
- Test: `tests/test_db.py`

**Interfaces:**
- Consumes: `paths.db_path()`
- Produces (`db.py`): `MeasurementRow` (yukarıdaki tanım), `SCHEMA_VERSION = 1`, `class Database`:
  - `__init__(self, path: Path)` — `check_same_thread=False`, tek `threading.Lock`, `PRAGMA journal_mode=WAL`, `PRAGMA user_version=1`, şemayı oluşturur.
  - `upsert_target(kind: str, host: str, port: int|None, name: str, source: str) -> int` (aynı `kind,host,port` varsa id döner, adı günceller)
  - `list_targets(include_disabled: bool = False) -> list[Target]`
  - `delete_target(target_id: int) -> bool` (yalnızca `source="manual"` olanı siler, ölçümleri de siler; değilse `False`)
  - `mark_seen(target_ids: Iterable[int], ts_ms: int) -> None`
  - `insert_measurements(rows: Sequence[MeasurementRow]) -> None` (tek transaction)
  - `series_since(since_ms: int) -> dict[int, list[MeasurementRow]]`
  - `measurements_between(from_ms: int, to_ms: int) -> Iterator[dict]` (CSV için, `local_time` ve hedef adıyla)
  - `open_event(target_id: int|None, metric: str, level: str, start_ms: int, value: float|None, threshold: float|None, detail: str) -> int`
  - `update_event_worst(event_id: int, worst: float) -> None`, `close_event(event_id: int, end_ms: int) -> None`
  - `close_dangling_events() -> int` (açık olayları, o hedefin son ölçüm zamanıyla — ölçüm yoksa `start_ms` ile — kapatır)
  - `events_between(from_ms: int, to_ms: int) -> list[dict]` (anahtarlar: `id, target_id, target_name, metric, level, start_ms, end_ms, start_local, end_local, worst_value, threshold, detail`; zaman aralığıyla kesişen olaylar, yeniden eskiye)
  - `get_setting_blob() -> dict`, `save_setting_blob(d: dict) -> None` (tek `settings` satırı, anahtar `"app"`, değer JSON)
  - `purge_old(now_ms: int, measurement_days: int, event_days: int) -> tuple[int, int]` (silinen ölçüm, olay sayısı)
  - `close() -> None`

Şema (bu metin `docs/veritabani.md`'ye de girer):

```sql
CREATE TABLE targets (id INTEGER PRIMARY KEY, kind TEXT NOT NULL CHECK (kind IN ('game','tcp','dns','icmp')),
  name TEXT NOT NULL, host TEXT NOT NULL, port INTEGER, source TEXT NOT NULL CHECK (source IN ('auto','default','manual')),
  enabled INTEGER NOT NULL DEFAULT 1, first_seen_ms INTEGER NOT NULL, last_seen_ms INTEGER,
  UNIQUE (kind, host, port));
CREATE TABLE measurements (id INTEGER PRIMARY KEY, ts_ms INTEGER NOT NULL, target_id INTEGER NOT NULL REFERENCES targets(id),
  ok INTEGER NOT NULL, rtt_ms REAL, jitter_ms REAL, loss_pct REAL, warp TEXT NOT NULL, tier TEXT NOT NULL,
  idle INTEGER NOT NULL DEFAULT 0, rttvar_ms REAL, retrans_total INTEGER, data_segs_out INTEGER, lastrcv_ms INTEGER);
CREATE INDEX idx_meas_target_ts ON measurements (target_id, ts_ms);
CREATE INDEX idx_meas_ts ON measurements (ts_ms);
CREATE TABLE events (id INTEGER PRIMARY KEY, target_id INTEGER REFERENCES targets(id),
  metric TEXT NOT NULL CHECK (metric IN ('latency_ms','loss_pct','jitter_ms','warp','connection')),
  level TEXT NOT NULL, start_ms INTEGER NOT NULL, end_ms INTEGER, start_local TEXT NOT NULL, end_local TEXT,
  worst_value REAL, threshold REAL, detail TEXT NOT NULL DEFAULT '');
CREATE INDEX idx_events_start ON events (start_ms);
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE VIEW v_measurements AS SELECT m.*, datetime(m.ts_ms/1000, 'unixepoch', 'localtime') AS local_time,
  t.name AS target_name, t.kind AS target_kind, t.host, t.port FROM measurements m JOIN targets t ON t.id = m.target_id;
CREATE VIEW v_events AS SELECT e.*, t.name AS target_name, t.host, t.port FROM events e LEFT JOIN targets t ON t.id = e.target_id;
```

`start_local` / `end_local`: `datetime.fromtimestamp(ms/1000).astimezone().isoformat(timespec="seconds")` (ör. `2026-11-19T00:56:03+03:00`).

- [ ] **Step 1: Başarısız testleri yaz** (`tests/test_db.py`, her test geçici dizinde yeni `Database`)

```python
def test_schema_version(self):  assert db.conn.execute("PRAGMA user_version").fetchone()[0] == 1
def test_wal_mode(self):        assert db.conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
def test_upsert_target_is_idempotent(self):
    a = db.upsert_target("tcp", "1.2.3.4", 443, "A", "manual"); b = db.upsert_target("tcp", "1.2.3.4", 443, "B", "manual")
    assert a == b and db.list_targets()[0]["name"] == "B"
def test_delete_only_manual(self):  # default kaynaklı hedef silinmez → False; manual → True ve ölçümleri de gider
def test_insert_and_series_since(self):  # 3 satır (ts 1000, 2000, 3000) → series_since(1500)[tid] uzunluğu 2, sıra artan ts
def test_view_local_time(self):  # ts_ms=1795038963000 → v_measurements.local_time == "2026-11-19 00:56:03"  (TZ=Europe/Istanbul, time.tzset ile)
def test_event_open_update_close(self):
    eid = db.open_event(tid, "latency_ms", "red", 1000, 250.0, 200.0, "")
    db.update_event_worst(eid, 900.0); db.close_event(eid, 5000)
    e = db.events_between(0, 10_000)[0]
    assert (e["worst_value"], e["end_ms"]) == (900.0, 5000) and e["end_local"] is not None
def test_events_between_overlap(self):  # olay 1000-5000; events_between(4000, 9000) onu içerir, events_between(6000, 9000) içermez
def test_close_dangling_events(self):   # açık olay start 1000, hedefin son ölçümü 7000 → close_dangling_events()==1, end_ms==7000
def test_settings_blob_roundtrip(self): # save_setting_blob({"interval_s": 5}) → get_setting_blob()=={"interval_s": 5}; boşken {}
def test_purge_old(self):
    # now=10 gün; ölçüm ts 1 gün ve 9 gün önce, olay 100 gün ve 1 gün önce
    assert db.purge_old(now, 7, 90) == (1, 1)
```

- [ ] **Step 2: Çalıştır** — `python3 -m unittest tests.test_db -v` → FAIL (`ModuleNotFoundError`)
- [ ] **Step 3: `db.py`'yi yukarıdaki imzalar ve şemayla yaz.** Bütün yazmalar `with self._lock, self.conn:` içinde.
- [ ] **Step 4: `docs/veritabani.md`'yi yaz** — Türkçe: dosyanın yeri, her tablonun ve sütunun anlamı (oyun satırlarında `rtt_ms` = çekirdeğin yumuşatılmış RTT'si, `jitter_ms` = çekirdeğin RTT sapması `rttvar`, `loss_pct` = yeniden gönderim oranı; aktif satırlarda `rtt_ms` = bağlantı/yanıt süresi, `ok=0` = yanıt yok), `tier` ve `idle` anlamı, uygulama açıkken okumanın güvenli olduğu (WAL; `sqlite3 -readonly <yol>`), ve üç örnek sorgu: "bir saat aralığında kırmızı olaylar", "WARP `connected` ve `disconnected` iken hedef başına ortalama `rtt_ms`" (`GROUP BY target_name, warp`), "belirli bir dakikadaki bütün ölçümler" (`v_measurements WHERE local_time BETWEEN ...`).
- [ ] **Step 5: Çalıştır** — `python3 -m unittest tests.test_db -v` → 11 test OK
- [ ] **Step 6: Commit** — `git add aion2_ag_izleyici/db.py tests/test_db.py docs/veritabani.md && git commit -m "feat: SQLite şeması ve kayıt katmanı"`

---

### Task 3: Sistemden salt-okuma: `ss`, varsayılan rota, WARP durumu

**Files:**
- Create: `aion2_ag_izleyici/ss_parser.py`, `aion2_ag_izleyici/system_readers.py`, `tests/fixtures/ss_tinp_sample.txt`
- Test: `tests/test_ss_parser.py`, `tests/test_system_readers.py`

**Interfaces:**
- Produces (`ss_parser.py`):
  - `@dataclass(frozen=True) class TcpSocketInfo: state: str; local_ip: str; local_port: int; peer_ip: str; peer_port: int; processes: tuple[str, ...]; rtt_ms: float|None; rttvar_ms: float|None; retrans_total: int; data_segs_out: int; segs_out: int; segs_in: int; lastrcv_ms: int|None`
  - `parse_ss_tinp(text: str) -> list[TcpSocketInfo]`
  - `find_game_sockets(sockets: Iterable[TcpSocketInfo], process_names: Collection[str]) -> dict[tuple[str, int], TcpSocketInfo]`
- Produces (`system_readers.py`):
  - `SS_COMMAND = ["ss", "-tinpH"]`; `read_ss(runner=subprocess.run) -> str` (zaman aşımı 3 sn; hata/yoksa `""`)
  - `parse_default_gateway(route_text: str) -> str|None`; `read_default_gateway(path="/proc/net/route") -> str|None`
  - `WARP_COMMAND = ["warp-cli", "status"]`; `parse_warp_status(text: str) -> str`; `read_warp_status(runner=subprocess.run) -> str` (zaman aşımı 3 sn; `FileNotFoundError`, zaman aşımı, sıfırdan farklı çıkış → `"unknown"`)

Ayrıştırma kuralları: `ss -tinpH` her soket için iki satır verir; ilk satır `STATE Recv-Q Send-Q local peer [users:((...))]`, ikinci satır sekmeyle başlar ve boşlukla ayrılmış `anahtar:değer` belirteçleri içerir. Belirteç adı tam eşleşmeyle okunur: `rtt:A/B` (A=rtt, B=rttvar; `rcv_rtt`, `minrtt` ile karışmaz), `retrans:X/Y` (Y=toplam; `bytes_retrans` ile karışmaz; belirteç yoksa 0), `data_segs_out:N`, `segs_out:N`, `segs_in:N` (yoksa 0), `lastrcv:N`. IPv6 adreslerindeki köşeli parantez atılır. `users:` yoksa `processes=()`. Süreç adları `(("GameThread",pid=..),("wineserver",..))` içinden tırnak arası metindir.

`find_game_sockets` kuralları: yalnızca `state == "ESTAB"`, `processes` ile `process_names` kesişiyor, karşı adres loopback değil (`ipaddress.ip_address(...).is_loopback`). Aynı `(peer_ip, peer_port)` için birden çok soket varsa `lastrcv_ms` en küçük olan (en son veri alan) seçilir.

- [ ] **Step 1: Fixture'ı yaz** — `tests/fixtures/ss_tinp_sample.txt`, bu makinede 2026-11-19'da oyun açıkken alınmış `ss -tinp` çıktısından birebir (her soket iki satır; ikinci satırlar sekme + boşlukla başlar):

```
ESTAB      0      0                                 192.168.1.200:47318                192.168.1.96:8009  users:(("chrome",pid=51471,fd=32))
	 cubic wscale:6,10 rto:204 rtt:3.4/1.449 ato:61 mss:1448 pmtu:1500 rcvmss:651 advmss:1448 cwnd:2 ssthresh:2 bytes_sent:189421 bytes_retrans:2310 bytes_acked:187112 bytes_received:8966660 segs_out:16900 segs_in:16485 data_segs_out:1696 data_segs_in:15228 send 6814118bps lastsnd:4251 lastrcv:4249 lastack:4249 pacing_rate 8176640bps delivery_rate 12336528bps delivered:1678 app_limited busy:13262ms retrans:0/21 dsack_dups:2 rcv_rtt:353.031 rcv_space:15443 rcv_ssthresh:86402 minrtt:2 rcv_ooopack:3 snd_wnd:97408 rcv_wnd:81920 rehash:1
ESTAB      0      0                                    172.16.0.2:48702              193.202.112.94:13328 users:(("GameThread",pid=84298,fd=825),("wineserver",pid=84184,fd=1486))
	 cubic wscale:13,2 rto:221 rtt:20.677/13.198 ato:40 mss:1248 pmtu:1300 rcvmss:1248 advmss:1248 cwnd:10 bytes_sent:363809 bytes_retrans:11 bytes_acked:363799 bytes_received:1484909 segs_out:40345 segs_in:40038 data_segs_out:32614 data_segs_in:31966 send 4828553bps lastsnd:28 lastrcv:17 lastack:17 pacing_rate 9657048bps delivery_rate 10036408bps delivered:32615 app_limited busy:802842ms retrans:0/1 dsack_dups:1 rcv_rtt:9 rcv_space:23052 rcv_ssthresh:141312 minrtt:8.595 rcv_ooopack:1 snd_wnd:139264 rcv_wnd:141312
CLOSE-WAIT 32     0                                    172.16.0.2:33490                3.108.113.18:443   users:(("GameThread",pid=84298,fd=196),("wineserver",pid=84184,fd=1786))
	 cubic wscale:13,10 rto:466 rtt:103.145/90.477 ato:40 mss:1248 pmtu:1300 rcvmss:1248 advmss:1248 cwnd:10 bytes_sent:2295 bytes_acked:2296 bytes_received:4621 segs_out:18 segs_in:18 data_segs_out:4 data_segs_in:8 send 967958bps lastsnd:1502570 lastrcv:1442130 lastack:1442130 pacing_rate 1935912bps delivery_rate 2194520bps delivered:5 app_limited busy:27ms rcv_space:12480 rcv_ssthresh:69966 minrtt:8.761 snd_wnd:139264 rcv_wnd:70656
ESTAB      0      0                                     127.0.0.1:47586                   127.0.0.1:57343 users:(("GameThread",pid=84298,fd=2555))
	 cubic wscale:10,10 rto:201 rtt:0.038/0.012 ato:40 mss:32768 pmtu:65535 rcvmss:21891 advmss:65483 cwnd:10 bytes_sent:10263 bytes_acked:10264 bytes_received:123770 segs_out:1543 segs_in:1916 data_segs_out:948 data_segs_in:1440 send 68985263158bps lastsnd:115143 lastrcv:115143 lastack:115143 pacing_rate 137068758168bps delivery_rate 174762666664bps delivered:949 app_limited busy:18ms rcv_rtt:286289 rcv_space:59392 rcv_ssthresh:124024 minrtt:0.023 snd_wnd:65536 rcv_wnd:124928
ESTAB      0      0                                    172.16.0.2:35420               20.113.126.57:443   users:(("GameThread",pid=84298,fd=1378),("wineserver",pid=84184,fd=2968))
	 cubic wscale:13,10 rto:210 rtt:9.005/0.103 ato:40 mss:1248 pmtu:1300 rcvmss:524 advmss:1248 cwnd:10 bytes_sent:8337 bytes_acked:8338 bytes_received:824982 segs_out:2234 segs_in:2234 data_segs_out:198 data_segs_in:1875 send 11087174bps lastsnd:25605 lastrcv:49023 lastack:25596 pacing_rate 22172192bps delivery_rate 2171136bps delivered:199 app_limited busy:1806ms rcv_rtt:5537.69 rcv_space:12480 rcv_ssthresh:64288 minrtt:8.213 snd_wnd:131072 rcv_wnd:64512
ESTAB      0      0                                    172.16.0.2:33728              216.107.254.84:443   users:(("GameThread",pid=84298,fd=192),("wineserver",pid=84184,fd=3193))
	 cubic wscale:13,10 rto:731 rtt:95.224/135.475 ato:40 mss:1248 pmtu:1300 rcvmss:536 advmss:1248 cwnd:10 bytes_sent:4600 bytes_acked:4601 bytes_received:2008 segs_out:52 segs_in:51 data_segs_out:10 data_segs_in:10 send 1048475bps lastsnd:31931 lastrcv:31593 lastack:31593 pacing_rate 2096936bps delivery_rate 2183488bps delivered:11 app_limited busy:81ms rcv_space:12480 rcv_ssthresh:64288 minrtt:8.745 snd_wnd:131072 rcv_wnd:65536
ESTAB      0      0      [2606:4700:110:8c0e:e71f:d345:7ec5:c459]:44170             [2607:6bc0::10]:443   users:(("chrome",pid=51471,fd=28))
	 cubic wscale:13,10 rto:210 rtt:9.027/0.105 ato:40 mss:1228 pmtu:1300 rcvmss:1228 advmss:1228 cwnd:10 bytes_sent:8648 bytes_acked:8649 bytes_received:6938 segs_out:418 segs_in:417 data_segs_out:175 data_segs_in:174 send 10882907bps lastsnd:10886 lastrcv:10833 lastack:10833 pacing_rate 21765512bps delivery_rate 2198496bps delivered:176 app_limited busy:1610ms rcv_space:12280 rcv_ssthresh:68408 minrtt:8.226 snd_wnd:139264 rcv_wnd:68608
```

- [ ] **Step 2: Başarısız testleri yaz**

```python
# tests/test_ss_parser.py
def test_parses_all_sockets(self):        assert len(parse_ss_tinp(FIXTURE)) == 7
def test_main_game_connection_fields(self):
    s = by_peer("193.202.112.94", 13328)
    assert (s.state, s.local_ip, s.local_port) == ("ESTAB", "172.16.0.2", 48702)
    assert s.processes == ("GameThread", "wineserver")
    assert (s.rtt_ms, s.rttvar_ms, s.retrans_total, s.data_segs_out, s.lastrcv_ms) == (20.677, 13.198, 1, 32614, 17)
    assert (s.segs_out, s.segs_in) == (40345, 40038)
def test_missing_retrans_is_zero(self):   s = by_peer("20.113.126.57", 443); assert (s.retrans_total, s.data_segs_out) == (0, 198)
def test_ipv6_brackets_removed(self):     assert by_peer("2607:6bc0::10", 443).local_ip == "2606:4700:110:8c0e:e71f:d345:7ec5:c459"
def test_line_without_users(self):        # fixture'daki chrome bloğundan users:(...) kısmı silinmiş metin → processes == ()
def test_empty_and_garbage_input(self):   assert parse_ss_tinp("") == [] and parse_ss_tinp("bozuk satır\n") == []
def test_find_game_sockets(self):
    assert set(find_game_sockets(parse_ss_tinp(FIXTURE), {"GameThread"})) == {
        ("193.202.112.94", 13328), ("20.113.126.57", 443), ("216.107.254.84", 443)}
def test_find_game_sockets_prefers_most_recent(self):  # aynı peer, lastrcv 500 ve 20 olan iki soket → lastrcv 20 olan seçilir
# tests/test_system_readers.py
def test_parse_default_gateway(self):
    text = "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT\n" \
           "eno1\t00000000\t0101A8C0\t0003\t0\t0\t100\t00000000\t0\t0\t0\n" \
           "docker0\t000011AC\t00000000\t0001\t0\t0\t0\t0000FFFF\t0\t0\t0\n"
    assert parse_default_gateway(text) == "192.168.1.1"
def test_parse_default_gateway_none(self):   # yalnızca docker0 satırı → None
def test_parse_warp_status(self):
    assert parse_warp_status("Status update: Connected\nNetwork: healthy\n") == "connected"
    assert parse_warp_status("Status update: Disconnected. Reason: Manual Disconnection\n") == "disconnected"
    assert parse_warp_status("Status update: Connecting\n") == "connecting"
    assert parse_warp_status("") == "unknown"
def test_read_warp_status_uses_only_status_command(self):
    calls = []; fake = lambda args, **kw: calls.append(args) or CompletedProcess(args, 0, "Status update: Connected\n", "")
    assert read_warp_status(runner=fake) == "connected" and calls == [["warp-cli", "status"]]
def test_read_warp_status_missing_binary(self):  # runner FileNotFoundError fırlatır → "unknown"
def test_read_ss_command_and_failure(self):      # runner çağrısı ["ss","-tinpH"]; runner hata fırlatırsa read_ss() == ""
```

- [ ] **Step 3: Çalıştır** — `python3 -m unittest tests.test_ss_parser tests.test_system_readers -v` → FAIL
- [ ] **Step 4: `ss_parser.py` ve `system_readers.py`'yi yaz.** Rota: `/proc/net/route` satırlarında `Destination == "00000000"` ve `Flags & 0x2` olan ilk satırın `Gateway` alanı küçük-endian hex'tir (`socket.inet_ntoa(struct.pack("<L", int(gw, 16)))`). `subprocess.run` çağrıları `capture_output=True, text=True, timeout=3`.
- [ ] **Step 5: Çalıştır** — aynı komut → 14 test OK
- [ ] **Step 6: Gerçek makinede salt-okuma denemesi** — Run: `python3 -c "from aion2_ag_izleyici import system_readers as s, ss_parser as p; print(s.read_default_gateway(), s.read_warp_status(), list(p.find_game_sockets(p.parse_ss_tinp(s.read_ss()), {'GameThread'})))"` → Expected: `192.168.1.1`, bir WARP durumu ve (oyun açıksa) `('193.202.112.x', 13328)` içeren liste; oyun kapalıysa boş liste.
- [ ] **Step 7: Commit** — `git commit -m "feat: ss, rota ve WARP durumunu salt-okuma"` (ilgili dosyalar `git add` ile)

---

### Task 4: Oyunun UDP trafiği keşfi (DURMA NOKTASI)

**Files:**
- Create: `tools/udp_kesif.py`, `docs/kesif/udp-kesif.md`
- Test: `tests/test_udp_kesif.py`

**Interfaces:**
- Consumes: `system_readers.read_ss`, `ss_parser.parse_ss_tinp`
- Produces (yalnızca bu araç için): `parse_udp_sockets(text: str, process_names: Collection[str]) -> list[dict]` (anahtarlar `local`, `peer`, `recv_q`, `send_q`; `ss -uanpH` çıktısından), `estimate_udp_packets(iface_delta: tuple[int,int], tcp_seg_delta: tuple[int,int], seconds: float) -> dict` (`{"tx_per_s": float, "rx_per_s": float}`; arayüz paket farkından aynı süredeki TCP segment farkı çıkarılır, negatifse 0).

Amaç (spec, "Plan yapana bırakılanlar"): oyun açıkken `GameThread` UDP soketlerinden gerçekten trafik akıp akmadığını ve hangi adreslere gittiğini **yalnızca okuyarak** belirlemek. Bu görevde trafiğe müdahale eden, paket gönderen veya yetki isteyen hiçbir şey yapılmaz.

Yöntem (araç `python3 tools/udp_kesif.py --sure 60` ile çalışır, salt-okuma):
1. 60 sn boyunca saniyede 5 kez `ss -uanpH` okunur: `GameThread` UDP soketlerinden karşı adresi `*` olmayan (bağlı) olan var mı, `Recv-Q`/`Send-Q` hiç sıfırdan farklı oluyor mu, sayılır; görülen bütün karşı adresler listelenir.
2. Oyunun ana bağlantısının geçtiği arayüz `ip route get <ana bağlantı adresi>` (salt-okuma) çıktısındaki `dev` alanından bulunur (WARP açıkken `CloudflareWARP`). Arayüzün yerel adresleri `ip -br addr show dev <arayüz>` (salt-okuma) ile alınır. Başta ve sonda `/sys/class/net/<arayüz>/statistics/{tx,rx}_packets` okunur; aynı sürede yerel adresi bu adreslerden biri olan bütün TCP soketlerinin `segs_out`/`segs_in` farkı `read_ss()` + `parse_ss_tinp` ile toplanır (fark soket başına `(local_ip, local_port, peer_ip, peer_port)` anahtarıyla hesaplanır: iki görüntüde de olan soket `son - ilk`, yalnız sonda olan soketin tamamı, yalnız başta olan soket hiç sayılmaz; böylece sürede kapanan uzun ömürlü bir bağlantı tahmini şişirmez — Görev 4 düzeltme turu 1); fark `estimate_udp_packets` ile "TCP dışı paket/sn" tahminine çevrilir.
3. Çıktı Türkçe özet: bağlı UDP soket sayısı, görülen karşı adresler, kuyrukları dolan soket sayısı, TCP dışı paket/sn tahmini, ve tahminin sınırı (WARP'ın kendi denetim trafiği ve diğer programlar karışabilir).

- [ ] **Step 1: Başarısız test yaz**

```python
def test_parse_udp_sockets(self):
    text = 'UNCONN 0      0      0.0.0.0:34505       0.0.0.0:*   users:(("GameThread",pid=84298,fd=881))\n' \
           'ESTAB  0      0      172.16.0.2:40000    203.0.113.5:7777   users:(("GameThread",pid=84298,fd=900))\n' \
           'UNCONN 0      0      127.0.0.1:37300     0.0.0.0:*   users:(("wineserver",pid=84184,fd=8267))\n'
    socks = parse_udp_sockets(text, {"GameThread"})
    assert len(socks) == 2 and socks[1]["peer"] == "203.0.113.5:7777"
def test_estimate_udp_packets(self):
    assert estimate_udp_packets((1300, 900), (1000, 1000), 10.0) == {"tx_per_s": 30.0, "rx_per_s": 0.0}
```

- [ ] **Step 2: Çalıştır** — `python3 -m unittest tests.test_udp_kesif -v` → FAIL
- [ ] **Step 3: `tools/udp_kesif.py`'yi yaz** (proje kökünü `sys.path`'e ekleyip modülleri kullanır; `argparse` ile `--sure` saniye, varsayılan 60).
- [ ] **Step 4: Çalıştır** — aynı komut → 2 test OK
- [ ] **Step 5: Commit** — `git commit -m "feat: UDP keşif aracı (salt-okuma)"`
- [ ] **Step 6: Kullanıcıdan oyunu açıp oyun dünyasına girmesini iste** (karakter hareket ederken veya başka oyuncular varken). Run: `python3 tools/udp_kesif.py --sure 60`. Çıktıyı `docs/kesif/udp-kesif.md`'ye tarih, WARP durumu ve sade bir yorumla yaz; commit et (`docs: UDP keşif bulguları`).
- [ ] **Step 7: DUR VE KULLANICIYA SOR.** Bulguyu sade dille anlat ve şu seçenekleri sonuçlarıyla birlikte sun:
  - (a) Belirgin UDP trafiği yok: "bilinen sınır" olarak README'ye yazılır, plan aynen devam eder.
  - (b) UDP trafiği var ama karşı adresler belirsiz: kesin adres için `tcpdump` kurulup (`sudo pacman -S tcpdump`) `sudo tcpdump -ni CloudflareWARP -c 500 udp` ile 60 sn pasif dinleme gerekir; bu sistem değişikliği ve yönetici yetkisi ister, yalnızca kullanıcı açıkça izin verirse yapılır. Bu komut trafiği yalnızca okur.
  - (c) UDP trafiği önemli: ilk sürüme ayrı bir UDP ölçüm yolu eklensin mi, yoksa "bilinen sınır" olarak ertelensin mi? Ekleme seçilirse yeni bir tasarım adımı gerekir; bu plan Görev 5'ten devam eder, UDP görevi kullanıcının onayladığı ayrı bir ek olarak yazılır.

  Kullanıcı cevap vermeden Görev 5'e geçilmez. Kararı `docs/kesif/udp-kesif.md`'nin sonuna ekle ve commit et.

---

### Task 5: Aktif ölçümler: TCP bağlantı süresi, UDP DNS, ICMP, ad çözümleme

**Files:**
- Create: `aion2_ag_izleyici/probes.py`
- Test: `tests/test_probes.py`

**Interfaces:**
- Produces:
  - `PROBE_TIMEOUT_S = 2.0`
  - `@dataclass(frozen=True) class ProbeResult: ok: bool; rtt_ms: float|None; error: str|None`
  - `tcp_connect_probe(ip: str, port: int, timeout_s: float = PROBE_TIMEOUT_S) -> ProbeResult` — `socket.socket` + `settimeout` + `connect_ex`; süre `time.perf_counter()` ile. Bağlantı kurulursa veya `ECONNREFUSED` gelirse (karşı taraf RST ile yanıt verdi, gidiş-dönüş ölçülmüş olur) `ok=True`; zaman aşımı ve diğer hatalar `ok=False, rtt_ms=None`. Bağlanınca hiç veri göndermeden kapatır.
  - `build_dns_query(qid: int, qname: str) -> bytes` — tek soru, tip A (1), sınıf IN (1), RD bayrağı açık.
  - `dns_udp_probe(server_ip: str, timeout_s: float = PROBE_TIMEOUT_S, qname: str = "example.com", port: int = 53) -> ProbeResult` — rastgele `qid`; gelen yanıtın ilk 2 baytı `qid` değilse beklemeye devam eder (süre dolana kadar).
  - `icmp_probe(ip: str, timeout_s: float = PROBE_TIMEOUT_S) -> ProbeResult` — yetkisiz ICMP (`socket.SOCK_DGRAM, socket.IPPROTO_ICMP`; bu makinede `net.ipv4.ping_group_range = 0 2147483647` olduğu için root gerekmez); `PermissionError` → `ok=False, error="ICMP izni yok"`.
  - `class Resolver: __init__(self, ttl_s: float = 300.0, resolve_fn=socket.getaddrinfo, clock=time.monotonic); resolve(self, host: str) -> str|None` — IPv4 (`AF_INET`) ilk adres; IP verilirse olduğu gibi döner; başarısızlık `None` (önbelleğe 30 sn yazılır).
- Hiçbir fonksiyon `bind()` veya `SO_BINDTODEVICE` kullanmaz (Global Constraints).

- [ ] **Step 1: Başarısız testleri yaz** (yalnızca `127.0.0.1`)

```python
def test_tcp_probe_open_port(self):      # dinleyen yerel soket → ok True, 0 <= rtt_ms < 100
def test_tcp_probe_refused_counts_as_reply(self):  # dinlenmeyen yerel port → ok True, rtt_ms not None
def test_tcp_probe_timeout(self):        # socket.socket yerine connect_ex'te socket.timeout fırlatan sahte (unittest.mock.patch) → ok False, rtt_ms None
def test_build_dns_query(self):
    q = build_dns_query(0x1234, "example.com")
    assert q[:2] == b"\x12\x34" and q[2:4] == b"\x01\x00" and q[12:] == b"\x07example\x03com\x00\x00\x01\x00\x01"
def test_dns_probe_against_local_server(self):  # 127.0.0.1:0'da UDP sunucu: gelen paketi yanıt bayrağıyla geri yollar → ok True
def test_dns_probe_ignores_wrong_id(self):      # sunucu yanlış qid ile yanıtlar → timeout_s=0.3'te ok False
def test_dns_probe_timeout(self):               # yanıt vermeyen yerel UDP soketi → ok False
def test_icmp_probe_loopback(self):             # icmp_probe("127.0.0.1") → ok True; PermissionError ise skipTest
def test_resolver_caches(self):                 # sahte resolve_fn iki çağrıda bir kez çağrılır; ttl geçince yeniden çağrılır
def test_resolver_failure_returns_none(self):   # resolve_fn socket.gaierror fırlatır → None
def test_no_bind_calls(self):                   # probes.py kaynak metninde "bind(" ve "SO_BINDTODEVICE" geçmez
```

- [ ] **Step 2: Çalıştır** — `python3 -m unittest tests.test_probes -v` → FAIL
- [ ] **Step 3: `probes.py`'yi yaz.**
- [ ] **Step 4: Çalıştır** — aynı komut → 11 test OK
- [ ] **Step 5: Commit** — `git commit -m "feat: TCP, UDP DNS ve ICMP ölçümleri"`

---

### Task 6: Ölçü hesapları, eşik kademeleri ve ayarlar

**Files:**
- Create: `aion2_ag_izleyici/stats.py`, `aion2_ag_izleyici/settings.py`
- Test: `tests/test_stats.py`, `tests/test_settings.py`

**Interfaces:**
- Produces (`stats.py`): `LOSS_WINDOW = 20`, `JITTER_WINDOW = 10`;
  - `jitter_ms(rtts: Sequence[float]) -> float|None` — ardışık farkların mutlak değer ortalaması; 2'den az örnek → `None`.
  - `loss_pct(oks: Sequence[bool]) -> float|None` — yanıtsız oranı ×100; boş → `None`.
  - `passive_loss_pct(deltas: Sequence[tuple[int, int]]) -> float|None` — `(retrans_farkı, data_segs_out_farkı)` çiftleri; `100 * Σretrans / Σsegs`, en çok 100; Σsegs = 0 ise `0.0`; boş → `None`.
  - `classify(value: float|None, yellow: float, red: float) -> str` — `None` → `"unknown"`, `>= red` → `"red"`, `>= yellow` → `"yellow"`, aksi `"ok"`.
  - `worst_tier(tiers: Iterable[str]) -> str` — sıra `red > yellow > ok > unknown`.
- Produces (`settings.py`):
  - `DEFAULT_SETTINGS = {"interval_s": 2, "window_min": 15, "thresholds": {"latency_ms": {"yellow": 100, "red": 200}, "loss_pct": {"yellow": 1, "red": 10}, "jitter_ms": {"yellow": 30, "red": 50}}, "retention_days": {"measurements": 7, "events": 90}, "game_process_names": ["GameThread"], "game_main_port": 13328, "auto_start": True}`
  - `PRESETS = {"latency_ms": [100, 200, 500], "loss_pct": [1, 5, 10], "jitter_ms": [20, 30, 50]}` (spec'teki hazır seçenekler; arayüz ayrıca "özel değer" kutusu sunar)
  - `WINDOW_OPTIONS = (5, 15, 30, 60)`
  - `class SettingsError(ValueError)` (mesajı Türkçe, arayüzde olduğu gibi gösterilir)
  - `merge_settings(stored: dict) -> dict` — varsayılanların üstüne kayıtlı değerler (iç içe birleştirme).
  - `apply_update(current: dict, update: dict) -> dict` — yalnızca `interval_s`, `window_min`, `thresholds`, `retention_days`, `auto_start` anahtarlarını kabul eder; geçersizse `SettingsError`.

Türkçe hata mesajları (birebir):
- `"Ölçüm aralığı 1 ile 60 saniye arasında tam sayı olmalı."`
- `"Süre penceresi 5, 15, 30 veya 60 dakika olmalı."`
- `"Eşik değerleri sıfırdan büyük sayı olmalı."`
- `"Sarı (dikkat) eşiği kırmızı (kötü) eşikten küçük olmalı."`
- `"Ölçüm saklama süresi 1 ile 90 gün arasında olmalı."`
- `"Olay saklama süresi 7 ile 365 gün arasında olmalı."`
- `"Bilinmeyen ayar: {anahtar}"`

- [ ] **Step 1: Başarısız testleri yaz**

```python
def test_jitter(self):          assert jitter_ms([10, 20, 15]) == 7.5 and jitter_ms([10]) is None
def test_loss(self):            assert loss_pct([True, True, False, True]) == 25.0 and loss_pct([]) is None
def test_passive_loss(self):    assert passive_loss_pct([(1, 100), (0, 100)]) == 0.5
def test_passive_loss_no_traffic(self): assert passive_loss_pct([(0, 0)]) == 0.0 and passive_loss_pct([]) is None
def test_passive_loss_capped(self):     assert passive_loss_pct([(5, 1)]) == 100.0
def test_classify(self):
    assert [classify(v, 100, 200) for v in (None, 50, 100, 199.9, 200)] == ["unknown", "ok", "yellow", "yellow", "red"]
def test_worst_tier(self):      assert worst_tier(["ok", "yellow", "unknown"]) == "yellow" and worst_tier([]) == "unknown"
# test_settings.py
def test_merge_defaults(self):  assert merge_settings({}) == DEFAULT_SETTINGS
def test_merge_nested(self):    assert merge_settings({"thresholds": {"latency_ms": {"red": 500}}})["thresholds"]["latency_ms"] == {"yellow": 100, "red": 500}
def test_interval_bounds(self):  # 0, 61, 2.5, "3" → SettingsError ("Ölçüm aralığı" geçer); 1 ve 60 kabul
def test_window_options(self):   # 10 → SettingsError; 30 kabul
def test_yellow_below_red(self): # latency yellow 300 red 200 → SettingsError("Sarı (dikkat)...")
def test_threshold_positive(self):  # loss red 0 → SettingsError
def test_retention_bounds(self): # measurements 0 / 91, events 6 / 366 → SettingsError
def test_unknown_key(self):      # {"game_main_port": 1} → SettingsError("Bilinmeyen ayar: game_main_port")
def test_update_does_not_mutate_current(self):
```

- [ ] **Step 2: Çalıştır** — `python3 -m unittest tests.test_stats tests.test_settings -v` → FAIL
- [ ] **Step 3: `stats.py` ve `settings.py`'yi yaz.** `bool` değerleri sayı yerine kabul edilmez (`isinstance(v, bool)` reddi).
- [ ] **Step 4: Çalıştır** → 16 test OK
- [ ] **Step 5: Commit** — `git commit -m "feat: titreme, kayıp, eşik kademesi ve ayar doğrulama"`

---

### Task 7: Olay takibi

**Files:**
- Create: `aion2_ag_izleyici/events.py`
- Test: `tests/test_events.py`

**Interfaces:**
- Consumes: `Database.open_event / update_event_worst / close_event`, `stats.classify`
- Produces: `METRICS = ("latency_ms", "loss_pct", "jitter_ms")`; `class EventTracker`:
  - `__init__(self, db: Database)`
  - `observe(self, target_id: int, ts_ms: int, values: dict[str, float|None], thresholds: dict) -> None`
  - `instant(self, target_id: int|None, metric: str, ts_ms: int, detail: str) -> int` — başlangıç = bitiş olan tek anlık olay (`metric` `"warp"` veya `"connection"`, `level="info"`)
  - `close_target(self, target_id: int, ts_ms: int) -> None` (hedef kaybolunca açık olaylarını kapatır)
  - `close_all(self, ts_ms: int) -> None`

Kural (spec "Olay kuralı"): her `(target_id, metric)` için değer `>= red` ise ve açık olay yoksa olay açılır (`level="red"`, `threshold=red`, `worst_value=değer`); açık olay varsa ve değer daha kötüyse `worst` güncellenir. Değer `< red` olduğunda olay `ts_ms` ile kapanır. Değer `None` ise durum değişmez. Sarı kademe olay yazmaz.

- [ ] **Step 1: Başarısız testleri yaz** (gerçek geçici `Database` ile)

```python
T = {"latency_ms": {"yellow": 100, "red": 200}, "loss_pct": {"yellow": 1, "red": 10}, "jitter_ms": {"yellow": 30, "red": 50}}
def test_consecutive_breaches_merge(self):
    for ts, v in [(1000, 250), (2000, 900), (3000, 300), (4000, 50)]: tr.observe(tid, ts, {"latency_ms": v}, T)
    [e] = db.events_between(0, 10_000)
    assert (e["start_ms"], e["end_ms"], e["worst_value"], e["threshold"]) == (1000, 4000, 900, 200)
def test_yellow_does_not_create_event(self):   # 150 → olay yok
def test_none_keeps_state(self):               # 250, None, 250, 10 → tek olay, end 4. ölçüm
def test_metrics_independent(self):            # aynı ölçümde latency 250 ve loss 20 → iki ayrı olay
def test_instant_event(self):                  # instant(None, "warp", 5000, "WARP bağlantısı kesildi") → start_ms == end_ms == 5000
def test_close_all(self):                      # açık olay + close_all(9000) → end_ms 9000; sonra observe yeni olay açar
def test_close_target(self):
```

- [ ] **Step 2: Çalıştır** — `python3 -m unittest tests.test_events -v` → FAIL
- [ ] **Step 3: `events.py`'yi yaz** (açık olaylar bellekte `dict[(target_id, metric)] -> (event_id, worst)`).
- [ ] **Step 4: Çalıştır** → 7 test OK
- [ ] **Step 5: Commit** — `git commit -m "feat: eşik olaylarının açılıp birleştirilmesi"`

---

### Task 8: Ölçüm döngüsü

**Files:**
- Create: `aion2_ag_izleyici/monitor.py`
- Test: `tests/test_monitor.py`

**Interfaces:**
- Consumes: `Database`, `MeasurementRow`, `parse_ss_tinp`, `find_game_sockets`, `read_ss`, `read_default_gateway`, `read_warp_status`, `tcp_connect_probe`, `dns_udp_probe`, `icmp_probe`, `Resolver`, `stats.*`, `settings.merge_settings / apply_update`, `EventTracker`
- Produces: `ACTIVE_MIN_INTERVAL_S = 2.0`, `IDLE_LASTRCV_MS = 10_000`, `WARP_REFRESH_S = 5.0`, `PURGE_EVERY_S = 3600`;
  `@dataclass class Readers: ss: Callable[[], str]; gateway: Callable[[], str|None]; warp: Callable[[], str]; tcp: Callable[[str, int], ProbeResult]; dns: Callable[[str], ProbeResult]; icmp: Callable[[str], ProbeResult]; resolver: Resolver` (varsayılanları gerçek okuyucular; testler sahtelerini verir);
  `class Monitor`:
  - `__init__(self, db: Database, readers: Readers | None = None, clock: Callable[[], float] = time.time)`
  - `settings(self) -> dict`; `update_settings(self, update: dict) -> dict` (`apply_update` + `db.save_setting_blob`)
  - `ensure_default_targets(self) -> None` — `icmp` router (`read_default_gateway()`, ad `"Ev router'ı"`; yoksa eklenmez), `dns` `1.1.1.1` (`"İnternet referansı (Cloudflare DNS)"`), `dns` `8.8.8.8` (`"İnternet referansı (Google DNS)"`), `tcp` `gateway.discord.gg:443` (`"Discord"`); hepsi `source="default"`.
  - `add_manual_target(self, kind: str, host: str, port: int|None, name: str) -> int` — `kind` `"tcp"|"dns"|"icmp"`; `tcp` için port 1-65535 zorunlu; adı boşsa `host[:port]`; host'un çözülmüş IP'si bilinen bir oyun hedefinin (`kind="game"`) IP'siyse `ValueError("Bu adres oyunun kendi bağlantısı; oyun bağlantıları yalnızca pasif izlenir.")`; geçersiz host/port → `ValueError("Geçersiz adres veya port.")`.
  - `tick(self) -> list[MeasurementRow]` — tek tam tur, eşzamanlı (testler bunu doğrudan çağırır).
  - `start(self) -> None`, `stop(self) -> None`, `is_running(self) -> bool`, `warp_status(self) -> str`, `shutdown(self) -> None` (`stop` + `events.close_all(now)`).
  - Açılışta `db.close_dangling_events()` çağrılır.

`tick` algoritması (sırasıyla):
1. `now_ms`; ayarlar; WARP durumu en geç `WARP_REFRESH_S`'de bir okunur. Önceki durumdan farklıysa (ilk okuma hariç) `events.instant(None, "warp", now_ms, "WARP durumu: Bağlı → Bağlı değil")` biçiminde Türkçe ayrıntıyla anlık olay.
2. `ss` tek kez okunur → `find_game_sockets(..., settings["game_process_names"])`. Her oyun karşı adresi için hedef `upsert_target("game", ip, port, ad, "auto")`; ad `port == game_main_port` ise `"Oyun ana bağlantısı"`, değilse `"Oyun bağlantısı"`. Sayaç farkları soketin 4'lüsü `(local_ip, local_port, peer_ip, peer_port)` ile tutulur; soket değişirse fark sıfırdan başlar. Satır: `rtt_ms=s.rtt_ms`, `jitter_ms=s.rttvar_ms`, `loss_pct=passive_loss_pct(son LOSS_WINDOW fark)`, ham alanlar da yazılır. **Boşta kuralı:** `lastrcv_ms > IDLE_LASTRCV_MS` ve bu turdaki `data_segs_out` farkı 0 ise `idle=True`, `tier="idle"`, olaylara gönderilmez.
3. Önceki turda görülen `game_main_port` bağlantısı bu turda yoksa: `events.instant(tid, "connection", now_ms, "Oyun ana bağlantısı kapandı: ip:port")` ve `events.close_target(tid, now_ms)`.
4. Aktif hedefler (`enabled`, `kind != "game"`): adı çözülür (`Resolver`); çözülemezse `ok=False` satırı. Çözülen IP bilinen bir oyun IP'siyse ölçüm yapılmaz, satır yazılmaz. Hedefin sırası geldiyse ölçülür: IP özel ağdaysa her tur, değilse en az `ACTIVE_MIN_INTERVAL_S` arayla. Ölçümler `ThreadPoolExecutor(max_workers=4)` ile paralel, tur hepsini bekler. Satır: `rtt_ms`, `loss_pct=loss_pct(son LOSS_WINDOW ok)`, `jitter_ms=jitter_ms(son JITTER_WINDOW başarılı rtt)`.
5. Her değerlendirilen satır için `tier = worst_tier(classify(...) üç ölçü için)` ve `events.observe(...)`.
6. Bütün satırlar tek `insert_measurements` çağrısıyla yazılır, `mark_seen` çağrılır; `PURGE_EVERY_S`'de bir `purge_old`.

Döngü: `start` bir arka plan iş parçacığı açar; her tur `interval_s` aralıklarla planlanır, tur aralığı aşarsa bir sonraki hemen başlar (birikmez); bekleme `threading.Event.wait` ile, böylece `stop` anında döner. Bir turdaki beklenmeyen hata günlüğe yazılır, döngü durmaz.

- [ ] **Step 1: Başarısız testleri yaz** — sahte okuyucularla: `ss` Görev 3 fixture metnini döner; `gateway` `"192.168.1.1"` döner; `warp` `"connected"` döner; `tcp/dns/icmp` sabit `ProbeResult(True, 10.0, None)` döner ve çağrılan IP'leri listeye yazar; `Resolver` sahte `resolve_fn` ile `gateway.discord.gg` → `"162.159.135.232"`; saat elle ilerletilir; `setUp` içinde `mon.ensure_default_targets()` çağrılır.

```python
def test_tick_records_game_and_default_targets(self):
    rows = mon.tick(); names = {t["name"] for t in db.list_targets()}
    assert {"Oyun ana bağlantısı", "Discord", "Ev router'ı"} <= names
    main = row_for("193.202.112.94"); assert (main.rtt_ms, main.jitter_ms, main.retrans_total) == (20.677, 13.198, 1)
def test_game_peers_never_probed(self):          # 3 tur sonra sahte tcp/dns/icmp çağrı listelerinde 193.202.112.94, 20.113.126.57, 216.107.254.84 yok
def test_tick_without_game_keeps_other_targets(self):  # ss "" döner → oyun satırı yok, router/DNS/Discord satırları var, hata yok
def test_idle_game_socket_not_evaluated(self):   # 216.107.254.84 iki turda aynı sayaçlarla → ikinci turda idle True, tier "idle", olay yok
def test_passive_loss_from_retrans_delta(self):  # ikinci ss metninde ana bağlantı retrans:0/3, data_segs_out:32814 → loss_pct == 1.0
def test_main_connection_lost_event(self):       # tur 1 fixture, tur 2 ana bağlantısız metin → "connection" olayı, detail "Oyun ana bağlantısı kapandı" içerir
def test_warp_change_event(self):                # warp "connected" → "disconnected" (saat WARP_REFRESH_S ilerletilir) → "warp" olayı; satırların warp alanı değişir
def test_active_rate_limit(self):                # interval_s=1, saat 1 sn ilerler → Discord (genel IP) 2 turda 1 kez ölçülür, router (192.168.1.1) 2 kez
def test_active_probe_skips_game_peer_ip(self):  # Resolver sahte: "gateway.discord.gg" → "193.202.112.94"; tur sonrası tcp çağrı listesinde bu IP yok
def test_manual_target_rejects_game_peer(self):  # bir tur sonra add_manual_target("tcp", "193.202.112.94", 13328, "") → ValueError, mesaj "pasif" içerir
def test_manual_target_validation(self):         # port 0 ve 70000 → ValueError("Geçersiz adres veya port."); geçerli ekleme id döner
def test_failed_probe_counts_as_loss(self):      # dns sahte ok=False döner; 4 turdan 1'i başarısız → loss_pct 25.0, ok=False satırında rtt_ms None
def test_red_latency_opens_event(self):          # tcp sahte rtt 900 → "latency_ms" olayı açık; sonra rtt 10 → kapanır
def test_start_stop_thread(self):                # start(); is_running() True; stop() 1 sn içinde döner, is_running() False
def test_dangling_events_closed_on_init(self):   # önceden açık olay bırakılmış db ile Monitor kurulur → olay kapanmış
```

- [ ] **Step 2: Çalıştır** — `python3 -m unittest tests.test_monitor -v` → FAIL
- [ ] **Step 3: `monitor.py`'yi yukarıdaki imzalar ve algoritmayla yaz.** Günlük için `logging` (`aion2_ag_izleyici` kaydedicisi).
- [ ] **Step 4: Çalıştır** → 15 test OK; ardından bütün testler: `python3 -m unittest discover -s tests -v` → hepsi OK
- [ ] **Step 5: Commit** — `git commit -m "feat: ölçüm döngüsü (pasif oyun, aktif oyun dışı hedefler)"`

---

### Task 9: Web sunucusu, JSON API ve CSV dışa aktarma

**Files:**
- Create: `aion2_ag_izleyici/web.py`, `aion2_ag_izleyici/__main__.py` (yalnızca `run` alt komutu; Görev 11 diğerlerini ekler), `aion2_ag_izleyici/static/index.html` (geçici iskelet; Görev 10 doldurur)
- Test: `tests/test_web.py`

**Interfaces:**
- Consumes: `Monitor`, `Database`, `paths.*`, `settings.PRESETS`, `settings.WINDOW_OPTIONS`, `settings.SettingsError`
- Produces: `DEFAULT_PORT = 8765`; `make_server(monitor: Monitor, db: Database, port: int = DEFAULT_PORT, on_shutdown: Callable[[], None] = lambda: None) -> ThreadingHTTPServer` (adres her zaman `127.0.0.1`).
- Produces (`__main__.py`): `main(argv: list[str] | None = None) -> int` ve `run [--port N] [--no-browser]` — ön planda: `Database(db_path())`, `Monitor`, `ensure_default_targets()`, `auto_start` açıksa `start()`, `make_server(..., on_shutdown=...)`; PID'i `state_dir()/izleyici.pid`'e, günlüğü `state_dir()/izleyici.log`'a (5 MB'de dönen `RotatingFileHandler`, 2 yedek) yazar; `SIGTERM`/`SIGINT` ve `/api/shutdown` → `monitor.shutdown()`, sunucu kapanır, `db.close()`, PID dosyası silinir, çıkış kodu 0. `--no-browser` yoksa sunucu hazır olunca `webbrowser.open("http://127.0.0.1:<port>")`. Port doluysa Türkçe mesaj `"<port> portu başka bir program tarafından kullanılıyor. Ağ İzleyici açılamadı."` stderr'e, çıkış 1.

Uç noktalar (bütün yanıtlar `application/json; charset=utf-8`, CSV hariç):

| Yöntem ve yol | Davranış |
|---|---|
| `GET /` , `GET /static/<dosya>` | `static/` altından dosya; `..` içeren veya klasör dışına çıkan yol → 404 |
| `GET /api/health` | `{"app": "aion2-ag-izleyici", "version": "1.0.0"}` |
| `GET /api/state` | `{"running": bool, "warp": str, "settings": {...}, "presets": PRESETS, "window_options": [5,15,30,60], "db_path": str, "targets": [Target...]}` |
| `GET /api/series?since_ms=N` | `{"now_ms": int, "series": {"<target_id>": [[ts_ms, rtt_ms, jitter_ms, loss_pct, ok(0/1), tier], ...]}}` |
| `GET /api/events?from=YYYY-MM-DDTHH:MM&to=...` | `events_between` listesi; parametre yoksa son 24 saat; biçim hatası → 400 `{"error": "Tarih biçimi YYYY-AA-GGTSS:DD olmalı."}` |
| `GET /api/export/events.csv?from&to` , `GET /api/export/measurements.csv?from&to` | `text/csv; charset=utf-8`, UTF-8 BOM, virgül ayraçlı, ilk sütun yerel saat; `Content-Disposition: attachment; filename="olaylar_<from>_<to>.csv"` / `"olcumler_..."` |
| `POST /api/control` `{"action": "start"\|"stop"}` | `{"running": bool}` |
| `POST /api/settings` (kısmi ayar) | güncel ayarlar; `SettingsError` → 400 `{"error": mesaj}` |
| `POST /api/targets` `{"kind","host","port","name"}` | `{"id": int}`; `ValueError` → 400 `{"error": mesaj}` |
| `DELETE /api/targets/<id>` | `{"deleted": bool}` (yalnızca elle eklenen) |
| `POST /api/shutdown` | `{"ok": true}` gönderilir, sonra ayrı iş parçacığında `on_shutdown()` |

Güvenlik: `Host` başlığı `127.0.0.1:<port>` veya `localhost:<port>` değilse 403. `POST`/`DELETE` gövdesi `Content-Type: application/json` değilse 415 (başka sitelerin tarayıcı üzerinden form göndermesini engeller). Gövde 64 KB'den büyükse 413. İstek günlükleri sessiz (`log_message` boş).

- [ ] **Step 1: Başarısız testleri yaz** — sunucu port 0 ile ayrı iş parçacığında, geçici `Database`, sahte okuyuculu `Monitor`; istemci `urllib.request`

```python
def test_health(self):                 assert get("/api/health") == {"app": "aion2-ag-izleyici", "version": "1.0.0"}
def test_state_contains_settings_and_targets(self):  # running, warp, settings["interval_s"] == 2, presets["latency_ms"] == [100, 200, 500]
def test_series_since(self):           # mon.tick() sonrası series_since=0 → en az bir hedefte satır; her satır 6 elemanlı
def test_settings_invalid_returns_400_turkish(self):  # {"interval_s": 0} → 400, error "Ölçüm aralığı" ile başlar
def test_add_and_delete_target(self):  # POST tcp 127.0.0.1:9 → id; DELETE → {"deleted": true}
def test_add_game_peer_rejected(self): # tick sonrası 193.202.112.94:13328 ekleme → 400, error "pasif" içerir
def test_control_start_stop(self):
def test_events_bad_date_400(self):    # from=dün → 400
def test_events_csv(self):             # bir olay oluştur → CSV ilk 3 bayt BOM, başlık satırı "yerel_baslangic,yerel_bitis,hedef,olcu,en_kotu,esik,ayrinti"
def test_measurements_csv_header(self):  # başlık "yerel_saat,hedef,adres,ok,rtt_ms,titreme_ms,kayip_yuzde,warp,kademe"
def test_rejects_foreign_host_header(self):  # Host: evil.example:8765 → 403
def test_rejects_non_json_post(self):  # Content-Type: application/x-www-form-urlencoded → 415
def test_static_path_traversal(self):  # /static/../web.py → 404
def test_shutdown_calls_callback(self):  # on_shutdown sahte Event'i set eder, 1 sn içinde set
def test_run_sigterm_cleanup(self):
    # subprocess: "python3 -m aion2_ag_izleyici run --port P --no-browser" (geçici AG_IZLEYICI_DB ve XDG_STATE_HOME;
    # db'ye önceden auto_start=False kaydedilmiş, böylece hiçbir aktif ölçüm atılmaz)
    # 10 sn içinde GET /api/health 200; PID dosyası var; SIGTERM → 10 sn içinde çıkış kodu 0, PID dosyası yok
```

- [ ] **Step 2: Çalıştır** — `python3 -m unittest tests.test_web -v` → FAIL
- [ ] **Step 3: `web.py` ve `__main__.py`'yi (`run`) yaz** (`http.server.ThreadingHTTPServer` + `BaseHTTPRequestHandler`; tarih parametreleri `datetime.strptime(..., "%Y-%m-%dT%H:%M").astimezone()` ile yerel saat kabul edilir; CSV `csv.writer` ile akıtılır).
- [ ] **Step 4: Çalıştır** → 15 test OK
- [ ] **Step 5: Commit** — `git commit -m "feat: yerel HTTP API, CSV dışa aktarma ve run komutu"`

---

### Task 10: Tarayıcı arayüzü (şerit düzeni A)

**Files:**
- Create: `aion2_ag_izleyici/static/index.html`, `static/app.js`, `static/style.css`, `static/vendor/uPlot.iife.min.js`, `static/vendor/uPlot.min.css`, `static/vendor/LICENSE-uPlot.txt`, `static/vendor/README.txt`
- Test: `tests/test_static.py`

**Interfaces:**
- Consumes: Görev 9'daki API uç noktaları ve JSON biçimleri.

Ekran (spec "Ekran düzeni A"), bütün metinler Türkçe:
- **Üst ayar çubuğu:** `Başlat` / `Durdur` düğmesi (duruma göre tek düğme), `Ölçüm aralığı (sn)` sayı kutusu (1-60), `Süre penceresi` seçimi (`5 dk`, `15 dk`, `30 dk`, `60 dk`), WARP göstergesi (`WARP: Bağlı` yeşil / `WARP: Bağlı değil` gri / `WARP: Bağlanıyor` sarı / `WARP: Bilinmiyor` gri), `Ayarlar` düğmesi, `Uygulamayı kapat` düğmesi (onay sorusu: "Ağ İzleyici kapatılsın mı? Ölçüm ve kayıt durur.").
- **Şeritler:** her hedef bir satır. Solda ad ve `adres:port` (oyun şeritlerinde alt satırda küçük not: "Pasif izleme (çekirdek ortalaması, kısa sıçramaları yumuşatabilir)"). Ortada büyük yazıyla anlık `ms` (başarısızsa `yanıt yok`), altında `Titreme: X ms` ve `Kayıp: %Y`. Sağda uPlot çizgi grafiği (x = saat, y = ms; gecikme düz çizgi, titreme ince kesik çizgi), yalnızca seçili süre penceresi. Kademe `red` olan örneklerin zamanında grafikte kırmızı dikey çizgi (uPlot `hooks.draw`). Şerit arka planı son örneğin kademesine göre: `yellow` açık sarı, `red` açık kırmızı, `idle` gri + "boşta" etiketi. Son 30 sn'dir veri gelmeyen oyun şeridi soluk ve "bağlantı yok" etiketli; pencere dışına çıkınca gizlenir. Sıra: oyun şeritleri (ana bağlantı en üstte), router, internet referansları, Discord, elle eklenenler.
- **Ayarlar paneli:** üç ölçü (`Gecikme (ms)`, `Paket kaybı (%)`, `Titreme (ms)`) için `Sarı (dikkat)` ve `Kırmızı (kötü)` alanları; her alan hazır değer seçimi (`PRESETS`) + `Özel…` seçilince sayı kutusu. Saklama: `Ölçümleri sakla (gün)`, `Olayları sakla (gün)`. Hedef ekleme: tür (`TCP bağlantısı`, `UDP DNS`, `Ping`), adres, port (yalnızca TCP), ad; elle eklenen hedeflerin yanında `Sil`. Veritabanı yolu bilgi olarak gösterilir. API'den dönen `error` metni kırmızı kutuda olduğu gibi gösterilir.
- **Olay listesi (alt bölüm):** `Başlangıç` ve `Bitiş` tarih-saat seçicileri (varsayılan son 24 saat), `Filtrele`, `Olayları CSV indir`, `Ölçümleri CSV indir`. Tablo sütunları: `Başlangıç`, `Bitiş` (açıksa `sürüyor`), `Bağlantı`, `Ölçü` (`Gecikme`, `Paket kaybı`, `Titreme`, `WARP`, `Bağlantı`), `En kötü değer`, `Eşik`, `Ayrıntı`.
- **Yenileme:** sayfa açılınca `/api/state` ve `/api/series?since_ms=<now - pencere>`; sonra her `interval_s` saniyede `/api/series?since_ms=<son ts>` (yeni satırlar eklenir, pencere dışı atılır) ve `/api/state`; olay listesi her 10 sn'de bir. Sunucu yanıt vermezse üstte "Uygulamaya ulaşılamıyor. Kapatılmış olabilir." şeridi.

- [ ] **Step 1: uPlot'u projeye göm** — Run: `curl -fsSLo aion2_ag_izleyici/static/vendor/uPlot.iife.min.js https://cdn.jsdelivr.net/npm/uplot@1.6.31/dist/uPlot.iife.min.js` ve aynı sürümün `dist/uPlot.min.css` ile `LICENSE` dosyası (`LICENSE-uPlot.txt` olarak). Bu tek seferlik indirmedir; uygulama çalışırken internete gitmez. `sha256sum` çıktılarını, sürümü ve kaynağı `static/vendor/README.txt`'ye yaz. 1.6.31 bulunamazsa en yeni 1.6.x kullanılır ve README'ye o sürüm yazılır.
- [ ] **Step 2: Başarısız testi yaz** (`tests/test_static.py`)

```python
def test_no_external_urls(self):    # static/ altındaki .html/.js/.css dosyalarında (vendor hariç) "http://" ve "https://" geçmez (yalnızca `http://www.w3.org/` ad alanı hariç)
def test_index_references_vendor(self):  # index.html "vendor/uPlot.iife.min.js" ve "vendor/uPlot.min.css" içerir; dosyalar mevcut ve boş değil
def test_index_is_turkish(self):    # index.html 'lang="tr"' ve "Başlat", "Ölçüm aralığı", "Süre penceresi", "Olay listesi" metinlerini içerir
def test_served_by_server(self):    # make_server ile GET / → 200 ve "Başlat"; GET /static/vendor/uPlot.iife.min.js → 200
```

- [ ] **Step 3: Çalıştır** — `python3 -m unittest tests.test_static -v` → FAIL
- [ ] **Step 4: `index.html`, `app.js`, `style.css`'i yaz** (çerçevesiz düz JS, `fetch`; açık ve koyu tema `prefers-color-scheme` ile).
- [ ] **Step 5: Çalıştır** → 4 test OK
- [ ] **Step 6: Elle doğrulama (tarayıcı)** — geçici veritabanıyla ön planda çalıştır:
  `AG_IZLEYICI_DB=/tmp/ag-izleyici-deneme.db python3 -m aion2_ag_izleyici run --port 8766 --no-browser` (`run` Görev 9'da yazıldı), tarayıcıda `http://127.0.0.1:8766` aç. Bu adım gerçek router, 1.1.1.1, 8.8.8.8 ve Discord'a aktif ölçüm yapar (oyun sunucularına yapmaz); bu, uygulamanın normal davranışıdır. Görülmesi gerekenler:
  1. Üst çubukta `Durdur` düğmesi, aralık `2`, pencere `15 dk`, WARP göstergesi `Bağlı` (WARP açıksa).
  2. `Ev router'ı`, iki internet referansı ve `Discord` şeritleri; 2 sn'de bir yeni nokta ve ms değeri.
  3. Oyun açıksa en üstte `Oyun ana bağlantısı 193.202.112.x:13328` ve diğer oyun şeritleri, "Pasif izleme" notuyla.
  4. Ayarlar'dan gecikme kırmızı eşiğini `Özel… 1` yap → birkaç saniyede şeritlerde kırmızı dikey çizgiler ve olay listesinde satırlar. Sarı `5`, kırmızı `1` girince Türkçe hata kutusu. Eşikleri `100/200`'e geri al.
  5. `Durdur` → grafikler durur; `Başlat` → devam eder.
  6. Hedef ekle: TCP `127.0.0.1` port `22` (veya yerelde açık başka port) → yeni şerit; `Sil` → kaybolur.
  7. `Olayları CSV indir` → `olaylar_....csv` iner, LibreOffice'te Türkçe karakterler doğru görünür.
  8. Tarayıcı geliştirici araçları Ağ sekmesinde `127.0.0.1` dışına hiçbir istek yok.
  Sonuç beklenenden farklıysa düzeltip yeniden doğrula. Ardından `rm /tmp/ag-izleyici-deneme.db*`.
- [ ] **Step 7: Commit** — `git commit -m "feat: şerit düzenli Türkçe tarayıcı arayüzü"`

---

### Task 11: Açma/kapama komutları, masaüstü kısayolları, README

**Files:**
- Create: `scripts/install.sh`, `scripts/uninstall.sh`, `README.md`
- Test: `tests/test_cli.py`

**Interfaces:**
- Consumes: `paths.*`, `Database`, `Monitor`, `make_server`, `DEFAULT_PORT`, `APP_ID`
- Modify: `aion2_ag_izleyici/__main__.py` (Görev 9'daki `main` ve `run` korunur)
- Produces: yeni alt komutlar:
  - `start [--port N]` — `health(port)` uygulamamızı döndürüyorsa yalnızca tarayıcıyı açar (çıkış 0). Port başka bir program tarafından kullanılıyorsa (bağlantı kurulur ama `health` bizim değil) Türkçe mesaj: `"8765 portu başka bir program tarafından kullanılıyor. Ağ İzleyici açılamadı."` → `notify-send "Ağ İzleyici" <mesaj>` (varsa) + stderr, çıkış 1. Aksi halde `run --no-browser`'ı `subprocess.Popen(start_new_session=True)` ile arka planda başlatır, `health` 10 sn içinde yanıt verince tarayıcıyı açar; vermezse aynı yolla `"Ağ İzleyici başlatılamadı. Ayrıntı: <günlük yolu>"`, çıkış 1.
  - `stop [--port N]` — `POST /api/shutdown`; yanıt yoksa PID dosyasındaki süreç `/proc/<pid>/cmdline` içinde `aion2_ag_izleyici` geçiyorsa `SIGTERM`. Çalışmıyorsa `"Ağ İzleyici zaten kapalı."`, çıkış 0.
  - `status [--port N]` — `"Ağ İzleyici çalışıyor: http://127.0.0.1:8765"` veya `"Ağ İzleyici kapalı."`.
  - `health(port: int, timeout_s: float = 1.0) -> str` — `"ours"` | `"other"` | `"none"`.

`scripts/install.sh` (yalnızca kullanıcının kendi klasörlerine yazar, `sudo` yok): `bin/ag-izleyici`'ye çalıştırma izni; iki `.desktop` dosyası oluşturur — `Ağ İzleyici` (`Exec="<proje>/bin/ag-izleyici" start`, `Icon=network-wired`, `Terminal=false`) ve `Ağ İzleyiciyi Kapat` (`Exec=... stop`, `Icon=process-stop`). Bunları `$(xdg-user-dir DESKTOP)` (bu makinede `~/Masaüstü`) ve `~/.local/share/applications/` altına `aion2-ag-izleyici.desktop` / `aion2-ag-izleyici-kapat.desktop` adıyla yazar ve `chmod +x` yapar (KDE'nin kısayolu çalıştırabilmesi için). Proje yolu `Masaüstü` gibi Türkçe karakter içerdiği için `Exec` içindeki yol çift tırnaklıdır. `scripts/uninstall.sh` yalnızca bu dört dosyayı siler; veritabanını silmez ve yerini ekrana yazar.

- [ ] **Step 1: Başarısız testleri yaz** (`tests/test_cli.py`; her test geçici `XDG_DATA_HOME`/`XDG_STATE_HOME`, boş port `socket` ile seçilir)

```python
def test_health_none_when_nothing_listens(self):  assert cli.health(free_port) == "none"
def test_health_other_for_foreign_server(self):   # 127.0.0.1'de 404 dönen basit http.server → "other"
def test_run_and_stop_roundtrip(self):
    # subprocess ile "python3 -m aion2_ag_izleyici run --port P --no-browser" (AG_IZLEYICI_DB geçici; auto_start=False kayıtlı db, aktif ölçüm atılmaz)
    # 10 sn içinde health == "ours"; PID dosyası var; main(["stop","--port",P]) == 0; 10 sn içinde süreç çıkar, PID dosyası yok
def test_start_when_already_running_opens_browser_only(self):  # health "ours" iken start → Popen çağrılmaz, webbrowser.open bir kez (mock)
def test_start_port_taken_by_other(self):  # health "other" → çıkış 1, notify-send çağrısı mesajı "başka bir program" içerir (subprocess.run mock)
def test_stop_when_not_running(self):      # çıkış 0, stdout "zaten kapalı"
def test_install_script_writes_desktop_files(self):
    # HOME=<tmp>, XDG_DESKTOP_DIR=<tmp>/Masaüstü ile scripts/install.sh → iki .desktop dosyası her iki yerde, çalıştırılabilir,
    # içerik 'Name=Ağ İzleyici' ve 'Exec="' + proje yolu + '/bin/ag-izleyici" start' içerir
```

`install.sh` masaüstü klasörünü `XDG_DESKTOP_DIR` ortam değişkeni varsa ondan, yoksa `xdg-user-dir DESKTOP`'tan alır (testin gerçek masaüstüne yazmaması için).

- [ ] **Step 2: Çalıştır** — `python3 -m unittest tests.test_cli -v` → FAIL
- [ ] **Step 3: `__main__.py`, `install.sh`, `uninstall.sh`'i yaz.**
- [ ] **Step 4: Çalıştır** → 7 test OK; ardından `python3 -m unittest discover -s tests -v` → hepsi OK
- [ ] **Step 5: `README.md`'yi yaz** — Türkçe, kod okumayan biri için, şu başlıklarla: *Ne işe yarar* (iki cümle); *Kurulum* (`bash scripts/install.sh` tek komut; masaüstünde iki simge belirir; KDE ilk tıklamada "güvenilir mi" sorarsa "Çalıştır/Güven" seçilir); *Açma* (masaüstündeki `Ağ İzleyici` simgesi; tarayıcı kendiliğinden açılır; açıksa yeniden tıklamak sadece sayfayı açar; adres `http://127.0.0.1:8765`); *Kapama* (sayfadaki `Uygulamayı kapat` düğmesi veya masaüstündeki `Ağ İzleyiciyi Kapat` simgesi; tarayıcı sekmesini kapatmak uygulamayı kapatmaz); *Ölçmeyi duraklatma* (`Durdur`); *Ekranda ne görürüm* (şerit, renkler, kırmızı çizgi, oyun şeritlerinin pasif olduğu); *Kayıtlar nerede* (`~/.local/share/aion2-ag-izleyici/izleyici.db`, ayrıntı `docs/veritabani.md`); *Uygulama neye dokunmaz* (WARP'ı, rotayı, DNS'i, güvenlik duvarını değiştirmez; oyun sunucusuna bağlantı denemesi yapmaz); *Bilinen sınırlar* (oyun bağlantısı değerleri çekirdeğin yumuşatılmış ortalamasıdır ve kısa sıçramaları gizleyebilir; eşikler bütün bağlantılar için ortaktır; UDP keşfinin sonucu — Görev 4 kararı); *Kaldırma* (`bash scripts/uninstall.sh`; veritabanı kalır, istenirse elle silinir).
- [ ] **Step 6: Kısayolları gerçek masaüstüne kur ve elle doğrula** — Run: `bash scripts/install.sh`. Görülmesi gerekenler: `~/Masaüstü`'nde `Ağ İzleyici` ve `Ağ İzleyiciyi Kapat` simgeleri. `Ağ İzleyici`'ye çift tıkla → birkaç saniyede tarayıcıda arayüz açılır. Yeniden çift tıkla → ikinci kopya başlamaz, yalnızca sayfa açılır (`python3 -m aion2_ag_izleyici status` tek PID'li çalışma gösterir; `pgrep -fc "aion2_ag_izleyici run"` çıktısı `1`). `Ağ İzleyiciyi Kapat` → sayfada "Uygulamaya ulaşılamıyor" şeridi, `status` çıktısı `Ağ İzleyici kapalı.`
- [ ] **Step 7: Oyun açıkken uçtan uca doğrulama (kullanıcıyla)** — kullanıcıdan oyunu açmasını iste, uygulamayı kısayolla aç. Doğrula: oyun şeritleri kendiliğinden belirir (ana bağlantı `193.202.112.x:13328`); `ss -tinp` çıktısındaki ana bağlantının `rtt` değeri ile şeritteki ms aynı büyüklükte; uygulama açıkken `ss -tnp | grep -c ":13328"` çıktısı oyunun kendi bağlantı sayısından fazla değil (uygulama oyun portuna bağlantı açmıyor); `top -b -n 1 | grep -i python` satırında uygulamanın CPU kullanımı düşük (sayıyı ölçüp kullanıcıya bildir). 10 dk sonra `sqlite3 -readonly ~/.local/share/aion2-ag-izleyici/izleyici.db "SELECT target_name, count(*), round(avg(rtt_ms),1) FROM v_measurements GROUP BY target_name"` çıktısı her şerit için satır gösterir. Kullanıcıya oyundan kopma veya donma yaşayıp yaşamadığını sor; yaşadıysa olay listesini birlikte incele.
- [ ] **Step 8: Commit** — `git add aion2_ag_izleyici/__main__.py scripts README.md tests/test_cli.py && git commit -m "feat: açma/kapama komutları, masaüstü kısayolları, README"`

---

### Task 12: Bilgisayar açılınca otomatik başlatma ve arayüzden aç/kapat

> **Kullanıcı kararı (2026-11-19, bu oturumda soruldu):** "Otomatik başlayabilir, fakat uygulamayı istediğim zaman arayüzden başlangıçta başlayıp başlamayacağını ayarlayabileceğim yapı ekle." Yani otomatik başlatma onaylandı ve KAPSAM GENİŞLEDİ: ayarın arayüzden (Ayarlar paneli) açılıp kapatılabilmesi gerekir. Kurulum ve kapatma yalnızca kullanıcının kendi oturumunda yapılır, `sudo` yoktur.

**Tasarım kararları (controller, Ruling 16):**
- Mekanizma, planın baştan beri öngördüğü systemd **kullanıcı** servisidir: `~/.config/systemd/user/aion2-ag-izleyici.service` (`${XDG_CONFIG_HOME:-~/.config}/systemd/user`; test için `AG_IZLEYICI_SYSTEMD_DIR` ortam değişkeni bu klasörü ve "systemctl çağrılmaz" kipini seçer).
- Tek bir uygulama (tek gerçek kaynak): `aion2_ag_izleyici/autostart.py`. Betikler, CLI alt komutu ve web API'si hepsi bunu çağırır.
- Servis dosyası: `[Unit] Description=Aion 2 Ağ İzleyici` (**`After=network-online.target` YOK**: kullanıcı yöneticisi sistem hedeflerine karşı sıralama yapamaz; WARP yarışı kullanıcı girişinden sonra oluşmaz), `[Service] ExecStart="<proje>/bin/ag-izleyici" run --no-browser`, `Restart=on-failure`, `RestartSec=10`, `[Install] WantedBy=default.target`. Temiz çıkış (kodu 0, "Uygulamayı kapat") yeniden başlatmayı tetiklemez.
- `enable`: dosyayı yazar, `systemctl --user daemon-reload`, `systemctl --user enable aion2-ag-izleyici.service` — **`--now` YOK** (uygulama zaten çalışıyor olabilir; ikinci kopya başlatılmaz). `disable`: `systemctl --user disable aion2-ag-izleyici.service`, dosyayı siler, `daemon-reload`; çalışan uygulamayı DURDURMAZ. Başka hiçbir komut çağrılmaz (kaynak tarama testi: `sudo`, `systemctl --system`, `loginctl`, `warp-cli`, `ip` yok).
- Servis çalışırken masaüstündeki `Ağ İzleyici` simgesi yalnızca sayfayı açar (Görev 11'deki `health == "ours"` yolu).

**Files:**
- Create: `aion2_ag_izleyici/autostart.py`, `scripts/enable-autostart.sh`, `scripts/disable-autostart.sh` (ikisi `python3 -m aion2_ag_izleyici autostart enable|disable` çağıran ince sarmalayıcılar; proje yolu `readlink -f` ile, tırnaklı)
- Modify: `aion2_ag_izleyici/__main__.py` (alt komut `autostart {enable,disable,status}`), `aion2_ag_izleyici/web.py` (uç noktalar), `aion2_ag_izleyici/static/index.html`, `static/app.js`, `static/style.css` (Ayarlar panelinde bölüm), `README.md` (bölüm: *Açılışta otomatik başlatma*)
- Test: `tests/test_autostart.py` (+ gerekli yerlerde `tests/test_web.py`, `tests/test_static.py`, `tests/test_cli.py` eklemeleri)

**Interfaces:**
- Produces (`autostart.py`): `UNIT_NAME = "aion2-ag-izleyici.service"`; `class AutostartError(Exception)` (mesajı Türkçe, arayüzde olduğu gibi gösterilir); `unit_dir() -> Path`; `render_unit(project_root: Path) -> str`; `status(runner=subprocess.run) -> dict` = `{"enabled": bool, "available": bool, "message": str | None}` (`available`: `systemctl` bulunur ya da test kipi; `enabled`: dosya var VE `systemctl --user is-enabled` `enabled` döner; test kipinde yalnızca dosya var mı); `enable(runner=subprocess.run) -> dict`; `disable(runner=subprocess.run) -> dict` (ikisi güncel `status()` sözlüğünü döner; `systemctl` yoksa/başarısızsa `AutostartError`, dosya yarım kalmaz).
- Produces (`web.py`): `GET /api/autostart` → `status()` sözlüğü; `POST /api/autostart` gövde `{"enabled": true|false}` (bool dışı → 400 `{"error": "Geçersiz istek gövdesi."}`) → güncel sözlük; `AutostartError` → 400 `{"error": mesaj}`. Diğer uçlarla aynı korumalar (Host, `Content-Type: application/json`, `Sec-Fetch-Site`, 64 KB sınırı, güvenlik başlıkları). `/api/state` `systemctl` ÇAĞIRMAZ (yavaş olabilir); arayüz bu ucu yalnızca Ayarlar paneli açılınca ve değiştirince çağırır. Web katmanı `systemctl`'i yalnızca `autostart.py` üzerinden çağırır; testler için `make_server`'a enjekte edilebilir bir `autostart` nesnesi/işlevi verilir (gerçek `systemctl` testte asla çağrılmaz).
- Arayüz (Ayarlar paneli, "Açılış" bölümü, bütün metin Türkçe): onay kutusu `Bilgisayara girişte Ağ İzleyici kendiliğinden başlasın`, altında sade not `Açıkken bilgisayarına giriş yaptığında arka planda çalışmaya başlar. İstediğin zaman buradan kapatabilirsin; çalışan uygulama durmaz.`; durum satırı (`Açık` / `Kapalı`), hata kutusu (sunucu metni olduğu gibi), `available=false` ise kutu devre dışı ve `Bu bilgisayarda otomatik başlatma kullanılamıyor (systemd bulunamadı).`; çift tıklama koruması; `innerHTML` yok, göreli URL (`api/autostart`), POST `Content-Type: application/json`.

- [ ] **Step 1: Başarısız testleri yaz** — `tests/test_autostart.py` (geçici `AG_IZLEYICI_SYSTEMD_DIR`, sahte `runner`):

```python
def test_render_unit_has_required_lines(self):   # ExecStart="<proje>/bin/ag-izleyici" run --no-browser, Restart=on-failure, RestartSec=10, WantedBy=default.target; "After=" ve "network-online" YOK; proje yolu "ü" içerir ve tırnaklıdır
def test_enable_writes_unit_and_calls_only_expected_systemctl(self):   # runner çağrıları tam olarak [["systemctl","--user","daemon-reload"],["systemctl","--user","enable",UNIT_NAME]]; "--now" YOK
def test_enable_is_idempotent(self):
def test_disable_removes_unit_and_does_not_stop_service(self):   # çağrılar: ["systemctl","--user","disable",UNIT_NAME], daemon-reload; "stop" ve "--now" YOK
def test_status_reports_enabled_only_when_file_and_systemctl_agree(self):
def test_status_unavailable_without_systemctl(self):   # runner FileNotFoundError → available False, enable/disable AutostartError (Türkçe)
def test_systemctl_failure_raises_and_leaves_no_half_written_unit(self):
def test_test_mode_env_var_never_calls_runner(self):
def test_source_scan_no_forbidden_commands(self):   # autostart.py ve scripts/*-autostart.sh: sudo, loginctl, warp-cli, "ip ", nft, iptables, resolvectl, "--system", "--now" geçmez
def test_scripts_are_thin_wrappers_and_work_in_test_mode(self):   # AG_IZLEYICI_SYSTEMD_DIR=<tmp> ile enable/disable betikleri dosyayı yazar/siler; gerçek ~/.config'e dokunmaz
```

ve `tests/test_web.py` içinde: `GET/POST /api/autostart` (sahte autostart nesnesiyle; bool olmayan gövde 400; `AutostartError` 400 Türkçe metin; yanlış Host 403; JSON olmayan 415; cross-site 403; güvenlik başlıkları var; `/api/state` autostart çağırmaz), `tests/test_static.py` içinde: index/app.js etiketleri, göreli URL, `innerHTML` yok, bölümün onay kutusu ve notu; `tests/test_cli.py` içinde: `autostart status|enable|disable` alt komutu test kipinde çalışır.
- [ ] **Step 2: Çalıştır, başarısız olduğunu gör**
- [ ] **Step 3: `autostart.py`, betikler, CLI alt komutu, web uçları, arayüz bölümü, README bölümünü yaz.**
- [ ] **Step 4: Çalıştır** — `python3 -W error -m unittest discover -s tests` hepsi OK
- [ ] **Step 5: Commit** — `git commit -m "feat: açılışta otomatik başlatma ve arayüzden aç/kapat"`
- [ ] **Step 6 (controller, gerçek makine):** arayüzden açma → `systemctl --user is-enabled aion2-ag-izleyici.service` → `enabled`; kapatma → `disabled`/dosya yok; kullanıcı kararına göre son durumda **açık** bırakılır. Tarayıcıda görsel doğrulama.

---

### Task 13: Tanı kayıt sistemi (veritabanına uyarı durumu kaydı)

> **Kullanıcı kararı (2026-11-19, bu oturumda):** "Lag yaşandığında sana haber vereceğim, 'şimdi takıldı' düğmesine gerek yok. WARP uyarısı bana (ekranda) verilmesine gerek yok; bunun yerine veritabanına bu gibi uyarı durumlarını kayıt altına alacağın bir log sistemi kurabilirsin." Yani: ekranda/arayüzde/CSV'de hiçbir şey değişmez; yalnızca veritabanında, Claude'un sonradan sorgulayabileceği bir **tanı günlüğü** tutulur.

**Neden:** 2026-11-19'da WARP tünel oturumu bozulunca (WARP "bağlı/sağlıklı" derken) TCP bağlantıları 2-20 sn sürdü, router ve UDP DNS normal kaldı; WARP'ı yenilemek düzeltti ve belirti yaklaşık 30 dk sonra yeniden çıktı. Bu desenin ne zaman başlayıp bittiği, oyun şeritleriyle aynı zamana denk gelip gelmediği ve "takıldı" anılarıyla ilişkisi veritabanında hazır durmalı.

**Tasarım kararları (controller, Ruling 19):**
- **Ayrı tablo, `events` değil:** `events.metric` CHECK kısıtı yeni bir değeri kabul etmez ve tablo yeniden kurmak gerçek veriyi riske atar; ayrıca olay listesi/CSV/arayüz değişmemeli. Yeni tablo `diagnostics` (şema sürümü 1 → 2, yalnızca ekleme). Arayüz, `/api/*` ve CSV bu tabloyu GÖSTERMEZ.
- **Göç (migration) güvenli ve yedekli olmalı:** `user_version == 1` ise, hiçbir şeyi değiştirmeden ÖNCE veritabanının tutarlı bir yedeği (`sqlite3.Connection.backup`, WAL ile uyumlu) `<db>.v1-yedek` adıyla aynı klasöre alınır (varsa üzerine yazılmaz, `.v1-yedek.2` …); sonra tek işlemde `diagnostics` tablosu + indeks + görünüm oluşturulur ve `user_version = 2` yapılır. Yeni (boş) veritabanı doğrudan 2 olarak açılır, yedek alınmaz. `user_version > 2` (daha yeni şema) → açmayı reddet, Türkçe hata. Göç başarısız olursa veritabanı sürüm 1'de kalır, uygulama çökmez ama hata günlüğe yazılır ve tanı günlüğü devre dışı kalır (ölçüm ve olaylar çalışmaya devam eder).
- **Tanı kodları (ilk sürüm, üç adet, hepsi nötr adlı ve olgusal):**
  1. `tcp_stall_udp_ok` — oyun dışı, özel ağ dışı **TCP** hedeflerinden (varsayılan Discord, elle eklenen TCP hedefleri) en az biri ardışık **3 turdur** "takılı" (`ok=False` ya da `rtt_ms >= 1000`) iken aynı son turda router yanıt veriyor (`ok=True`) ve en az bir **UDP DNS** referansı yanıt veriyor (`ok=True`). Açılır; kapanma: bu koşulu sağlayan hedef kalmaz (hiçbir TCP hedefi takılı değil) ya da router yanıtsız (o zaman `lan_down` konusu) hâlde ardışık **3 tur** geçince. Özet metni: "TCP bağlantıları takılıyor ama router ve UDP DNS normal (WARP durumu: <durum>)." Kanıt (JSON): takılı hedefler (ad, adres, son rtt/ok), router rtt, UDP DNS sonuçları, WARP durumu, en kötü rtt.
  2. `dns_sinkhole` — adla eklenen bir hedefin (Discord dahil) sistem DNS'iyle çözülen adresi bilinen **engelleme sayfası adresleri** kümesinde (`SINKHOLE_IPS = {"195.175.254.2"}`; kaynak: 2026-11-19 agy raporu, Türk Telekom/BTK engelleme IP'si; modülde bu not yorum olarak yazılır) olduğu sürece açık; çözülen adres kümeden çıkınca ya da hedef çözülemeyince kapanır (tek turluk kesinti için 3 tur histerezis). Kanıt: ad, çözülen adres.
  3. `lan_down` — router (ağ geçidi ICMP hedefi) ardışık **3 turdur** `ok=False`; geri gelince (3 tur ardışık `ok=True`) kapanır. Router hedefi yoksa hiç değerlendirilmez. Kanıt: son durum, WARP durumu.
- **Saf ve dokunmasız:** tanı katmanı HİÇBİR ağ erişimi yapmaz, yeni komut çalıştırmaz, yeni hedef eklemez; yalnızca `Monitor.tick()` içinde zaten yapılmış aktif ölçüm sonuçlarını ve WARP/çözümleme bilgisini okur. Oyun bağlantıları ve boşta (idle) satırlar asla girdi olmaz. Bir tanı hatası turu ASLA bozmaz (`try/except` + günlük).
- **Veri hijyeni:** tanı satırları olay saklama süresine (varsayılan 90 gün) tabidir (`purge_old`); uygulama kapanırken/açılırken açık tanılar kapatılır (`close_dangling_diagnostics`: bitiş = o ana kadarki son ölçüm zamanı, ölçüm yoksa başlangıç); aynı kod için aynı anda en çok bir açık satır; kanıt JSON boyutu sınırlı (en çok 4 KB, aşarsa kısaltılır).

**Görev 13b — ana bağlantıda "geçiş" (grace) süresi ve `main_reconnect` tanısı (kullanıcı kararı, Ruling 24):** Kullanıcı, ana bağlantının her 2-8 dakikada bir değişmesinin kendi karakter değiştirmesinden kaynaklandığını söyledi ve "bunu net doğrulayabilirsen ekle" dedi. Gerçek veri (2026-11-20 00:37, salt-okuma): ana bağlantı değişimi sakin saatlerde saatte 1-2 (21:00: 2, 22:00: 1), karakter değiştirme döneminde saatte 7-9 (23:00: 7, 00:00: 9); bir değişimden sonraki ilk 15 sn'de 113 satırın ortalama rtt'si 999 ms ve %28,3'ü >200 ms, geri kalan 5062 satırda ortalama 31 ms ve %0,2 >200 ms; ana bağlantı yalnızca iki adres arasında gidip geliyor (193.202.112.94 ↔ .130). Karakter geçişinin kendisi ağ verisinden görülemez; ama kural nedene bağlı değildir: **yeni kurulmuş bir soketin çekirdek RTT/sapma değerleri ilk saniyelerde güvenilir değildir**.
- **Kural (monitor.py):** `MAIN_GRACE_S = 15`. Ana bağlantı portundaki (`game_main_port`) bir soketin 4'lüsü (`local_ip, local_port, peer_ip, peer_port`) önceki ana soketten FARKLIYSA ve bu görme, monitörün İLK turundan sonra gerçekleşiyorsa (ilk turdaki soketlerin yaşı bilinmez: eski kuralla `lastrcv` kuralı uygulanır) yeni bir "ana bağlantı" başlamıştır ve `MAIN_GRACE_S` boyunca satırlar **kaydedilir** (ham `rtt_ms`, `jitter_ms`, sayaçlar aynen) ama `tier = "unknown"` olur, olaylara (`events.observe`) ve `worst_tier`'a GİRMEZ, açık olay açılmaz. Süre dolunca normal değerlendirme (N1 kuralı: ana bağlantıda eski idle kuralı) sürer. Grace içinde bağlantı gerçekten donarsa (grace bitince hâlâ kötüyse) normal olay açılır. Oyun ilk kez açıldığında da (monitör çalışırken yeni soket) aynı grace uygulanır. `idle` bayrağı grace için KULLANILMAZ (arayüzde "boşta" yazmasın). Ana olmayan oyun bağlantılarına grace uygulanmaz.
- **Tanı kodu 4: `main_reconnect`:** her ana bağlantı değişiminde bir tanı satırı: `start_ms` = yeni soketin ilk görüldüğü tur, `end_ms` = grace bitişi, `summary` = "Ana bağlantı değişti (<eski adres> → <yeni adres>); ilk <N> sn değerlendirilmedi.", `evidence` = `{"onceki": "ip:port", "yeni": "ip:port", "ilk_rtt_ms": …, "grace_icinde_en_yuksek_rtt_ms": …, "grace_satir_sayisi": …, "grace_sonrasi_ilk_rtt_ms": …}`, `worst_value` = grace içindeki en yüksek rtt. Bu sayede "bu takılma karakter geçişi miydi, yoksa gerçek donma mıydı" veritabanından sorgulanabilir (`SELECT * FROM v_diagnostics WHERE code='main_reconnect'`).
- **Testler (RED önce):** gerçek örüntü fixture'ı (yeni 4'lü, ilk satırlarda rtt 4461 → 266 → ~25, delta 0-1, lastrcv büyüyor) → grace içinde tier "unknown", ham değerler kayıtlı, olay YOK; grace sonrası aynı kötü değer kırmızı olay açar; ilk turdaki soket için grace uygulanmaz; ana olmayan bağlantıya uygulanmaz; grace bayrağı arayüzde "boşta" üretmez (tier "unknown", idle=0); `main_reconnect` satırı doğru alanlarla yazılır ve grace bitince kapanır; stop()/shutdown() açık `main_reconnect` satırını kapatır.

**Files:**
- Create: `aion2_ag_izleyici/diagnosis.py`, `tests/test_diagnosis.py`
- Modify: `aion2_ag_izleyici/db.py` (şema v2, göç, yedek, `open_diagnostic`, `update_diagnostic`, `close_diagnostic`, `close_dangling_diagnostics`, `diagnostics_between`, `purge_old` kapsamı), `aion2_ag_izleyici/monitor.py` (tick sonunda tanı beslemesi, açılış/kapanışta kapatma), `docs/veritabani.md` (tablo, sütunlar, tanı kodlarının tanımı ve eşikleri, üç örnek sorgu), `README.md` (*Kayıtlar nerede* bölümüne iki cümle: tanı günlüğü var, arayüzde görünmez, veritabanında `diagnostics` tablosunda), `tests/test_db.py`, `tests/test_monitor.py`
- Test: `tests/test_diagnosis.py` (+ eklemeler)

**Interfaces:**
- `db.py`: `SCHEMA_VERSION = 2`; tablo `diagnostics (id INTEGER PRIMARY KEY, code TEXT NOT NULL, start_ms INTEGER NOT NULL, end_ms INTEGER, start_local TEXT NOT NULL, end_local TEXT, warp TEXT NOT NULL, summary TEXT NOT NULL, evidence TEXT NOT NULL DEFAULT '{}', worst_value REAL)`; indeks `idx_diag_start (start_ms)`; görünüm `v_diagnostics` (kolonlar + `duration_s`); `Database.open_diagnostic(code, start_ms, warp, summary, evidence: dict, worst_value: float|None = None) -> int`; `update_diagnostic(diag_id, *, summary=None, evidence=None, worst_value=None)` (yalnızca verilenleri günceller; yalnızca değişince yazar); `close_diagnostic(diag_id, end_ms)`; `close_dangling_diagnostics() -> int`; `diagnostics_between(from_ms, to_ms) -> list[dict]` (olaylarla aynı kesişim kuralı, yeniden eskiye); `purge_old` dönüş değeri `(ölçüm, olay)` ÇİFTİ AYNI KALIR (tanı silmeleri olay sayısına eklenmez; ayrı sayaç `db.last_purge_diagnostics` özniteliği); `get_schema_version() -> int`.
- `diagnosis.py`: `STALL_RTT_MS = 1000.0`, `OPEN_AFTER_TICKS = 3`, `CLOSE_AFTER_TICKS = 3`, `SINKHOLE_IPS`; `@dataclass(frozen=True) class ProbeView: target_id: int; name: str; host: str; ok: bool; rtt_ms: float | None`; `@dataclass(frozen=True) class TickView: ts_ms: int; warp: str; router: ProbeView | None; tcp: tuple[ProbeView, ...]; dns: tuple[ProbeView, ...]; resolved: dict[str, str | None]` (ad → çözülen adres); `class DiagnosisTracker: __init__(self, db: Database)`; `observe(self, tick: TickView) -> None`; `close_all(self, ts_ms: int) -> None`.
- `monitor.py`: her `tick()` sonunda, yalnızca aktif (oyun dışı) satırlardan `TickView` kurar ve `DiagnosisTracker.observe` çağırır (hata yutulur+günlüğe); `__init__` `close_dangling_diagnostics()` çağırır; `shutdown()` VE `stop()` (tick kilidi altında, zaman aşımlı, `_stopping` bayrağı kuruluyken tanı beslemesi yapılmaz) açık tanıları `close_all` ile kapatır.

- [ ] **Step 1: Başarısız testleri yaz** — `tests/test_diagnosis.py` (gerçek geçici `Database`, saf `TickView` girdileri):

```python
def test_tcp_stall_opens_after_three_ticks_and_closes_after_three_clear_ticks(self):
def test_stall_requires_router_ok_and_udp_dns_ok(self):          # router yanıtsız veya tüm UDP DNS yanıtsız → tcp_stall_udp_ok AÇILMAZ
def test_rtt_exactly_1000_counts_as_stalled_999_does_not(self):
def test_private_and_game_targets_never_count(self):             # özel ağ TCP hedefi takılı olsa da sayılmaz (tcp listesine zaten girmez; ProbeView.host özel ise yok sayılır)
def test_flapping_does_not_open(self):                           # takılı-takılı-OK-takılı-takılı-OK → açılmaz
def test_dns_sinkhole_opens_and_closes_with_hysteresis(self):
def test_lan_down_opens_after_three_failed_router_ticks(self):
def test_one_open_row_per_code_and_worst_value_updates_only_when_worse(self):
def test_evidence_json_is_bounded_and_valid(self):
def test_close_all_and_close_dangling_use_last_measurement_time(self):
def test_tracker_never_touches_network(self):                    # kaynak taraması: socket/subprocess/ssl/urllib içe aktarılmaz
```

ve `tests/test_db.py` içinde göç testleri: boş veritabanı doğrudan v2; v1 veritabanı (eski şemayı elle kuran fixture, içinde ölçüm+olay) açılınca yedek dosyası oluşur ve yedeğin içeriği eski veriyle aynı, tüm eski veri bozulmadan durur, `user_version == 2`, `diagnostics` var; ikinci açılışta yedek TEKRAR alınmaz; göç yarıda başarısız olursa (ör. sahte hata) v1 kalır ve ölçüm/olay API'leri çalışır; v3 veritabanı açılmaz; `purge_old` tanıları olay saklama süresine göre siler ve eski `(ölçüm, olay)` dönüşünü korur. `tests/test_monitor.py` içinde: tick sonunda tanı beslenir; tanı hatası tick'i bozmaz; oyun/idle satırları girdi olmaz; `/api/events` ve CSV tanı satırı DÖNMEZ (`tests/test_web.py` ekle).
- [ ] **Step 2: Çalıştır, başarısız olduğunu gör**
- [ ] **Step 3: `db.py` göçü + yöntemleri, `diagnosis.py`, `monitor.py` bağlantısı, `docs/veritabani.md`, README cümlelerini yaz.**
- [ ] **Step 4: Çalıştır** — `python3 -W error -m unittest discover -s tests` hepsi OK
- [ ] **Step 5: Commit** — `git commit -m "feat: tanı günlüğü (diagnostics tablosu, göç ve yedek, üç tanı kodu)"`
- [ ] **Step 6 (controller, gerçek makine):** gerçek veritabanı yedeklenerek göç eder (uygulama kapalıyken: `~/.local/share/aion2-ag-izleyici/izleyici.db.v1-yedek` oluştu mu, eski ölçümler duruyor mu, `sqlite3 -readonly` ile `PRAGMA user_version` = 2), uygulama yeniden açılır, ölçüm devam eder.

---

## Self-Review sonuçları

1. **Spec kapsaması:** Ayrı şeritler ve canlı grafik → Görev 10; gerçek bağlantı süresi, titreme, kayıp → Görev 5, 6, 8; ping isteğe bağlı ikinci çizgi → router ve elle eklenen `Ping` türü olarak (Görev 5, 8, 10); eşikler (gecikme/kayıp/titreme, sarı/kırmızı, hazır + özel değer) → Görev 6, 10; olay kuralı (birleşen olay, en kötü değer, yalnızca kırmızı) → Görev 7; SQLite + belgelenmiş şema + yerel saat → Görev 2; saklama ve otomatik temizlik → Görev 2, 8; CSV dışa aktarma ve tarih aralığı filtresi → Görev 9, 10; WARP durumu salt-okuma → Görev 3, 8, 10; oyun adreslerinin otomatik bulunması, pasif okuma, 13328'e deneme yok → Görev 3, 8; oyun dışı hedefler (router, UDP DNS 1.1.1.1/8.8.8.8, Discord, elle) → Görev 5, 8; varsayılan rota, arayüze bağlama yok → Global Constraints + Görev 5 testi; 1-60 sn aralık, internet hedeflerinde 2 sn alt sınır → Görev 6, 8; UDP keşfi ve kullanıcıya sorma → Görev 4; açma/kapama, masaüstü kısayolu → Görev 11; isteğe bağlı kalıcı servis → Görev 12; çevrimdışı grafik → Görev 10; Türkçe arayüz → Görev 6, 10, 11; hafiflik → Global Constraints + Görev 11 Adım 7. Hedef olmayanlar (Docker, traceroute, hız testi, bildirim, bulut) hiçbir görevde yok; Görev 11'deki `notify-send` yalnızca açılış hatasını bildirir, eşik bildirimi değildir.
2. **Adım taraması:** "uygun doğrulama ekle" türü boş adım yok; her kod adımı imza ve sabit değerleri veriyor. Yalnızca algoritması imzadan çıkmayan `tick` sırası ve ss ayrıştırma kuralları düzyazıyla yazıldı.
3. **Tip tutarlılığı:** `MeasurementRow`, `Target`, `ProbeResult`, `TcpSocketInfo`, `Readers`, `tier` ve WARP değerleri tek yerde tanımlı; Görev 8, 9 ve 11 aynı adları kullanıyor (`events_between`, `series_since`, `close_dangling_events`, `apply_update`, `SettingsError`, `make_server`, `main`; `health` yalnızca Görev 11'de tanımlı ve Görev 12'de aynı adla anılıyor).
4. **Review Focus:** beş maddenin her birinin testi sahip görevde adıyla yazılı.
5. **Orantı:** plan spec'in yaklaşık 6 katı uzunlukta (`wc -m`: spec 11248, plan ~71000 karakter; bunun ~4600'ü gerçek `ss` çıktısından birebir alınmış fixture). Kod gövdesi yok; kod bloklarında yalnızca şema, fixture ve test iddiaları var. Uzunluk, 12 görevin her birinin imza + test adı + beklenen değer taşımasından geliyor; anlattığı programdan kısadır.

Öz-denetimde bulunup düzeltilenler:
- Görev 10'un tarayıcı doğrulaması, Görev 11'de yazılacak `run` komutuna dayanıyordu (sıra hatası). `run` Görev 9'a taşındı ve ona bir test eklendi (`test_run_sigterm_cleanup`); Görev 11 yalnızca `start/stop/status` ekliyor.
- Görev 2'deki yerel saat testinin zaman damgası yanlış yıla denk geliyordu; `1795038963000` → `"2026-11-19 00:56:03"` değeri SQLite ile ölçülerek düzeltildi.
- Görev 4'ün UDP tahmini `segs_out`/`segs_in` sayaçlarına ihtiyaç duyuyordu ama Görev 3'ün ayrıştırıcısı bunları okumuyordu; `TcpSocketInfo`'ya iki alan ve bir test iddiası eklendi.
- Görev 6'nın beklenen test sayısı 17 yazılmıştı, listelenen test 16; düzeltildi.
- Görev 8 testlerinde Discord'un adı sahte çözücüyle özel ağ aralığına (ör. 203.0.113.x, Python'da `is_private=True`) düşseydi hız sınırı testi yanlış sonuç verirdi; sahte çözücü değeri açıkça `162.159.135.232` (genel adres) olarak sabitlendi.
- Görev 10'un "dış adres yok" testi, SVG ad alanı `http://www.w3.org/` yüzünden yanlış kırmızı verebilirdi; istisna yazıldı.
