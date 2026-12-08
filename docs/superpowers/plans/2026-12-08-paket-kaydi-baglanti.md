# Paket kaydını uygulamaya bağlama Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:executing-plans. Steps use checkbox syntax.

**Goal:** Paket kaydı servisi yalnız uygulama ölçüm yaparken çalışsın.

**Architecture:** Servis açılışta etkin değildir; dar bir polkit kuralı kullanıcıya yalnız bu
birimi `start`/`stop` ettirir. Uygulamada bir iş parçacığı servisi `Monitor.is_running()` ile
eşler; ayrı oturumda bir "bekçi" alt süreç uygulama ölünce (boru EOF) servisi durdurur.

**Tech Stack:** Python 3 standart kitaplık, bash, systemd, polkit.

**Spec:** `docs/superpowers/specs/2026-12-08-paket-kaydi-baglanti-design.md`

## Global Constraints

- tcpdump komutu, kayıt yeri ve boyutu değişmez; tcpdump'a kalıcı yetki yok.
- Uygulama `systemctl`'i her zaman `--no-ask-password` ile çağırır (şifre penceresi çıkmaz).
- Yalnız varsayılan porttaki (8765) kopya servisi yönetir; testler boş port kullandığı için
  gerçek `systemctl`'e dokunmaz.
- Ağ ayarlarına dokunulmaz. Testler gerçek HOME, veritabanı, systemctl kullanmaz.

## Review Focus

- Eski kurulum (birim var, izin kuralı yok): uygulama çalışır, 300 sn'de bir dener, günlüğe bir kez yazar.
- `systemctl` yok ya da takılıyor: uygulama etkilenmez, çağrı 5 sn'de kesilir.
- Ölçüm sürerken servis dışarıdan durdu: 15 sn içinde geri başlar.
- Uygulama `kill -9` yedi: bekçi servisi durdurur.
- Başka portta ikinci kopya: servise dokunmaz.

### Task 1: `pcap_service` modülü ve uygulamaya bağlama

**Files:** Create `aion2_ag_izleyici/pcap_service.py`, `tests/test_pcap_service.py`; Modify `aion2_ag_izleyici/__main__.py`

**Interfaces (Produces):**
- `UNIT_NAME = "aion2-paket-kaydi.service"`, `UNIT_FILE = Path("/etc/systemd/system")/UNIT_NAME`,
  `CHECK_EVERY_S = 15`, `RETRY_AFTER_S = 300`, `POLL_S = 1.0`
- `PcapService(runner=subprocess.run, unit_file=UNIT_FILE)`: `installed() -> bool`,
  `is_active() -> bool`, `start() -> bool`, `stop() -> bool` (aktif değilse komutsuz True)
- `follow(service, wanted: Callable[[], bool], stop_event, clock=time.monotonic) -> None`
  (çıkarken `stop()`)
- `spawn_guard() -> subprocess.Popen`, `close_guard(proc) -> None`,
  `guard_main(stream, service) -> None` (akış EOF olunca `stop()`)
- `__main__.start_capture_control(app, monitor, port, service=None, spawn=spawn_guard) -> None`

- [ ] Testler: start/stop komutları tam olarak `["systemctl","--no-ask-password",verb,UNIT_NAME]`;
  OSError/TimeoutExpired → False; follow ölçüm açılınca start, kapanınca stop, çıkışta stop;
  dışarıdan duran servis 15 sn sonra başlar; başarısız start 300 sn beklenir ve bir kez günlüklenir;
  gerçek alt süreçle: ebeveyn borusu kapanınca bekçi stop çağırır; `start_capture_control`
  varsayılan olmayan portta ya da kurulu değilken hiçbir şey yapmaz.
- [ ] Başarısız olduklarını gör, uygula, `_run` içinden çağır, bütün testleri koş, commit.

### Task 2: Kurma/kaldırma betikleri ve belgeler

**Files:** Modify `scripts/paket-kaydi-kur.sh`, `scripts/paket-kaydi-kaldir.sh`,
`tests/test_pcap_scripts.py`, `README.md`, `README.tr.md`

**Interfaces:** Consumes `UNIT_NAME`. Kural dosyası `/etc/polkit-1/rules.d/50-aion2-paket-kaydi.rules`.

- [ ] Testler: birimde `[Install]`/`WantedBy` yok; kurulum eski açılış bağını birimi yeniden
  yazmadan önce `disable` eder, `enable` etmez; kural node ile koşturulduğunda yalnız
  (bu kullanıcı, bu birim, start|stop) için YES döner; kurulum izni `runuser` ile kullanıcı
  olarak dener ve sonunda servisi durdurur; geçersiz kullanıcı adı reddedilir; kaldırma kuralı siler.
- [ ] Başarısız olduklarını gör, betikleri ve README'leri güncelle, bütün testleri koş, commit.
