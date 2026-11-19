# Veritabanı şeması

Bu belge, Aion 2 Ağ İzleyici'nin ölçüm kayıtlarını tutan SQLite veritabanını anlatır. Başka bir araç ya da yapay zeka bu veritabanını sorgulayacaksa gereken her şey burada yazılıdır.

## Dosyanın yeri

- Varsayılan yol: `~/.local/share/aion2-ag-izleyici/izleyici.db` (`XDG_DATA_HOME` ayarlıysa `$XDG_DATA_HOME/aion2-ag-izleyici/izleyici.db`).
- `AG_IZLEYICI_DB` ortam değişkeni ayarlıysa veritabanı o yoldadır.
- Şema sürümü `PRAGMA user_version` ile okunur; şu an `1`.

## Uygulama açıkken okumak güvenlidir

Veritabanı WAL kipindedir (`PRAGMA journal_mode=WAL`): uygulama yazarken başka bir süreç aynı anda okuyabilir, ikisi birbirini engellemez. Okumak için salt okunur açın, böylece yanlışlıkla bir şey değişmez:

```
sqlite3 -readonly ~/.local/share/aion2-ag-izleyici/izleyici.db
```

Uygulama dosyanın yanında `izleyici.db-wal` ve `izleyici.db-shm` dosyalarını da tutar; bunları silmeyin ve veritabanı dosyasını başka yere kopyalarken üçünü birlikte kopyalayın.

## Zaman bilgisi

- `*_ms` sütunları Unix zamanıdır: 1970-01-01 UTC'den bu yana geçen **milisaniye**. Saat dilimi içermez.
- `local_time` (görünümlerde), makinenin yerel saatidir ve `YYYY-MM-DD HH:MM:SS` biçimindedir. SQLite bunu sorgu çalıştığı anda makinenin saat diliminden hesaplar.
- `events.start_local` / `events.end_local` olay yazıldığı andaki yerel saattir, saat dilimi farkıyla birlikte: `2026-11-19T00:56:03+03:00`.

## Tablolar

### `targets`: izlenen bağlantılar

| Sütun | Anlamı |
|---|---|
| `id` | Hedefin kimliği; `measurements.target_id` ve `events.target_id` buna bağlanır. |
| `kind` | `game` (oyun bağlantısı, pasif okunur), `tcp` (TCP bağlantı süresi ölçülür), `dns` (UDP DNS sorgusu süresi ölçülür), `icmp` (ping). |
| `name` | Ekranda görünen ad. |
| `host` | IP adresi ya da alan adı. |
| `port` | Port numarası; `icmp` hedeflerinde `NULL`. |
| `source` | Hedef nereden geldi: `auto` (oyun bağlantısı otomatik bulundu), `default` (uygulamanın hazır listesi), `manual` (kullanıcı ekledi). Yalnızca `manual` hedefler silinebilir. |
| `enabled` | `1` = ölçülüyor, `0` = kapalı. |
| `first_seen_ms` | Hedefin ilk eklendiği an. |
| `last_seen_ms` | Hedefin son görüldüğü an (oyun bağlantıları için en son soketin görüldüğü tur); hiç görülmediyse `NULL`. |

`(kind, host, port)` üçlüsü benzersizdir.

### `measurements`: her ölçüm turunda her hedef için bir satır

| Sütun | Anlamı |
|---|---|
| `id` | Satır kimliği. |
| `ts_ms` | Ölçümün zamanı (milisaniye). |
| `target_id` | Hangi hedef (`targets.id`). |
| `ok` | `1` = ölçüm sonuç verdi, `0` = **yanıt yok** (zaman aşımı, bağlantı kurulamadı, ad çözülemedi). `ok=0` satırlarında `rtt_ms` genellikle `NULL` olur. |
| `rtt_ms` | Gecikme, milisaniye. Anlamı hedef türüne göre değişir (aşağıya bakın). |
| `jitter_ms` | Titreme, milisaniye. Anlamı hedef türüne göre değişir. |
| `loss_pct` | Paket kaybı, yüzde. Anlamı hedef türüne göre değişir. |
| `warp` | O anda Cloudflare WARP durumu: `connected`, `disconnected`, `connecting` ya da `unknown` (durum okunamadı). Uygulama WARP'a dokunmaz, yalnızca durumunu okur. |
| `tier` | Satırın kademesi (aşağıya bakın). |
| `idle` | `1` = oyun bağlantısı o sırada boştaydı (aşağıya bakın); diğer satırlarda `0`. |
| `rttvar_ms` | Yalnızca oyun satırları: çekirdeğin ham RTT sapması. Diğer satırlarda `NULL`. |
| `retrans_total` | Yalnızca oyun satırları: bağlantının açılışından beri toplam yeniden gönderilen parça sayısı (artan sayaç). Diğer satırlarda `NULL`. |
| `data_segs_out` | Yalnızca oyun satırları: bağlantının açılışından beri gönderilen veri parçası sayısı (artan sayaç). Diğer satırlarda `NULL`. |
| `lastrcv_ms` | Yalnızca oyun satırları: bağlantıda son paketin alınmasından bu yana geçen süre, milisaniye. Diğer satırlarda `NULL`. |

**Oyun satırları (`kind='game'`)** işletim sisteminin kendi TCP bilgisinden pasif okunur; oyun sunucusuna ek bağlantı denemesi yapılmaz:

- `rtt_ms` = çekirdeğin **yumuşatılmış** RTT'si (ortalama). Kısa sıçramaları gizleyebilir.
- `jitter_ms` = çekirdeğin RTT sapması (`rttvar`); `rttvar_ms` ile aynı kaynaktır.
- `loss_pct` = son turlardaki **yeniden gönderim oranı** (gerçek paket kaybının yaklaşık göstergesi).

**Aktif satırlar (`kind` = `tcp`, `dns`, `icmp`)** uygulama kendisi dener:

- `rtt_ms` = bağlantı kurma ya da yanıt gelme süresi. `ok=0` ise yanıt gelmemiştir.
- `jitter_ms` = son ölçümlerin ardışık farklarının mutlak değer ortalaması.
- `loss_pct` = son denemelerin kaçının yanıtsız kaldığı, yüzde.
- Genel internet adreslerine (ör. `1.1.1.1`, `8.8.8.8`, `gateway.discord.gg`) aktif ölçüm en çok 2 saniyede bir yapılır. Bu yüzden ölçüm aralığı 1 saniyeyse bu hedeflerin satırı her turda değil, iki turda bir yazılır. Ev router'ı gibi yerel adresler her turda ölçülür.

**`tier` değerleri:** `ok` (sorun yok), `yellow` (dikkat eşiği aşıldı), `red` (kötü eşiği aşıldı), `unknown` (kademe belirlenemedi), `idle` (boşta, değerlendirilmedi). Eşikler kullanıcı ayarlarındadır (`settings` tablosu), bu yüzden eşikler sonradan değişirse eski satırların `tier` değeri o günkü eşiğe göredir.

**`idle`:** Oyun bağlantısında trafik durduğunda ya da çok seyrekleştiğinde çekirdeğin RTT değerleri eski kalır ve gerçeği yansıtmaz. Ana bağlantı dışındaki oyun satırı, bir turda en az 3 veri parçası gönderilmediyse `idle=1`, `tier='idle'` olarak yazılır; ana bağlantıda ise yalnızca hiç veri gönderilmediyse ve son paket 10 saniyeden önce alınmışsa boşta sayılır (ana bağlantıdaki gerçek donma, az veri ve uzayan sessizlik biçiminde görünür ve değerlendirilmeye devam eder). (Bağlantının ilk görüldüğü turda fark hesaplanamaz; o zaman son paket 10 saniyeden önce alınmışsa boşta sayılır). Boşta satırlar olay üretmez; ortalama alırken `idle = 0` ile filtrelemek doğru sonuç verir.

**Kayıp kademesi:** Bir hedefin `loss_pct` değeri her satıra yazılır, ama kademe ve olaylar için ancak kayıp penceresinde en az 5 örnek birikince dikkate alınır (ölçümün ilk turlarında tek başarısız örnek %100 okunurdu). O zamana kadar kademe yalnızca gecikme ve titremeye bakar.

### `events`: eşik aşımı ve durum değişikliği olayları

| Sütun | Anlamı |
|---|---|
| `id` | Olay kimliği. |
| `target_id` | İlgili hedef; hedefe bağlı olmayan olaylarda ya da hedef silindiyse `NULL`. |
| `metric` | `latency_ms`, `loss_pct`, `jitter_ms` (eşik aşımı), `warp` (WARP durumu değişti), `connection` (bağlantıyla ilgili anlık durum olayı). |
| `level` | Eşik olaylarında `red` (yalnızca kırmızı eşik aşımı olay yazar; sarı yazmaz). WARP ve bağlantı olaylarında `info`. |
| `start_ms`, `end_ms` | Olayın başlangıcı ve bitişi. Olay sürüyorsa `end_ms` `NULL`. Anlık olaylarda ikisi aynıdır. |
| `start_local`, `end_local` | Aynı anların yerel saat metni (`2026-11-19T00:56:03+03:00`). |
| `worst_value` | Olay boyunca görülen en kötü değer (`metric` birimiyle: ms ya da %). |
| `threshold` | Aşılan eşik değeri. |
| `detail` | Serbest metin açıklama; boş olabilir. |

Ardışık kötü ölçümler tek olayda birleşir; değer eşiğin altına inince olay kapanır (`end_ms` = eşiğin altındaki ilk örneğin zamanı). Olay kapandıktan sonra 10 saniye içinde değer yeniden kırmızı eşiği aşarsa yeni olay açılmaz, aynı olay yeniden açılır ve aradaki kısa düzelme olayın aralığına dahil olur; `worst_value` en kötü değeri tutar. 10 saniyeden uzun aradan sonraki ihlal yeni olaydır. Bu birleştirme yalnızca uygulama çalışırken bellekte tutulur; uygulama yeniden başlarsa yeni olay açılır.

Olayın hangi bağlantıya ait olduğu `target_name` ve `host`/`port` ile (`v_events` görünümünde) bulunur. Elle eklenen hedef silinirse hedefin açık olayı kapatılır, `target_id` `NULL` olur ve silinen hedefin adı `detail` alanına `Silinen hedef: <ad> (<host>:<port>)` olarak yazılır (`detail` doluysa ` | ` ile eklenir). Ölçüm duraklatılınca (Durdur) açık olaylar da kapatılır.

Uygulama beklenmedik biçimde kapanırsa açık kalan olaylar sonraki açılışta hedefin son ölçüm zamanıyla kapatılır.

### `settings`: uygulama ayarları

Tek satır tutar: `key='app'`, `value` = JSON metni (ölçüm aralığı, eşikler, saklama süreleri vb.). Ayarları değiştirmek için uygulamanın ayar panelini kullanın; bu tabloyu elle değiştirmeyin.

## Görünümler (sorgulamak için bunları kullanın)

Görünümler tabloları birleştirir ve okunur sütunlar ekler. Ham tablolar yerine bunlara sorgu yazmak genellikle daha kolaydır.

- **`v_measurements`**: `measurements`'ın bütün sütunları + `local_time` (yerel saat), `target_name`, `target_kind`, `host`, `port`.
- **`v_events`**: `events`'in bütün sütunları + `target_name`, `host`, `port` (hedefsiz olaylarda bu üçü `NULL`).

## Saklama

Ölçümler varsayılan olarak 7 gün, olaylar 90 gün tutulur (ayar panelinden değişir). Eski kayıtları uygulama siler, ama bunu yalnızca ölçüm çalışırken yapar: uygulama açıldıktan sonraki ilk turda ve sonra saatte bir (Durdur ile Başlat arasında temizlik yeniden tetiklenmez; saatlik sayaç uygulama açıkken sürer). Bu yüzden çalışan bir uygulamada bu sürelerden yaklaşık bir saate kadar eski kayıt görülebilir; uygulama kapalıyken temizlik yapılmaz, uzun süre kapalı kalmış bir veritabanında sürelerden çok daha eski kayıtlar bulunabilir ve bunlar uygulama bir sonraki açıldığında ilk turda silinir. Olaylardan yalnızca bitmiş olanlar silinir.

## Şemanın kendisi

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

## Örnek sorgular

### 1. Bir saat aralığında kırmızı olaylar

2026-11-19 günü 00:00 ile 01:00 (yerel saat) arasında başlayan ya da o aralıkla kesişen kırmızı olaylar:

```sql
SELECT start_local, end_local, target_name, metric, worst_value, threshold, detail
FROM v_events
WHERE level = 'red'
  AND start_ms <= strftime('%s', '2026-11-19 01:00:00', 'utc') * 1000
  AND (end_ms IS NULL OR end_ms >= strftime('%s', '2026-11-19 00:00:00', 'utc') * 1000)
ORDER BY start_ms;
```

(`strftime('%s', ..., 'utc')` yerel saat metnini milisaniye hesabı için Unix saniyesine çevirir; `end_ms IS NULL` hâlâ süren olayları da dahil eder.)

### 2. WARP bağlıyken ve değilken hedef başına ortalama gecikme

```sql
SELECT target_name, host, port, warp, ROUND(AVG(rtt_ms), 1) AS ort_rtt_ms, COUNT(*) AS olcum
FROM v_measurements
WHERE ok = 1 AND idle = 0 AND warp IN ('connected', 'disconnected')
GROUP BY target_name, host, port, warp
ORDER BY target_name, host, port, warp;
```

(Oyun bağlantılarının çoğu aynı adı, "Oyun bağlantısı"nı taşır; yalnızca `target_name` ile gruplamak farklı sunucuların satırlarını tek satırda karıştırır. Bu yüzden `host` ve `port` da gruplanır.)

### 3. Belirli bir dakikadaki bütün ölçümler

2026-11-19 günü 00:56 dakikası (yerel saat):

```sql
SELECT local_time, target_name, ok, rtt_ms, jitter_ms, loss_pct, warp, tier
FROM v_measurements
WHERE local_time BETWEEN '2026-11-19 00:56:00' AND '2026-11-19 00:56:59'
ORDER BY local_time, target_name;
```

Not: `local_time` üzerindeki süzgeç indeks kullanamaz; büyük aralıklarda daha hızlı olması için `ts_ms BETWEEN ... AND ...` (milisaniye) kullanın.
