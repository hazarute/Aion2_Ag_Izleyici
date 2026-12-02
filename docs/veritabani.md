# Veritabanı şeması

Bu belge, Aion 2 Ağ İzleyici'nin ölçüm kayıtlarını tutan SQLite veritabanını anlatır. Başka bir araç ya da yapay zeka bu veritabanını sorgulayacaksa gereken her şey burada yazılıdır.

## Dosyanın yeri

- Varsayılan yol: `~/.local/share/aion2-ag-izleyici/izleyici.db` (`XDG_DATA_HOME` ayarlıysa `$XDG_DATA_HOME/aion2-ag-izleyici/izleyici.db`).
- `AG_IZLEYICI_DB` ortam değişkeni ayarlıysa veritabanı o yoldadır.
- Şema sürümü `PRAGMA user_version` ile okunur; şu an `4`. (Sürüm 2, `diagnostics` tablosunu ve `v_diagnostics` görünümünü ekler; sürüm 3, Faz 2 tablolarını ekler: `game_flow`, `host_samples`, `alerts`, `route_traces`, `route_hops`, `ai_reports`, `ai_attempts`, `pcap_snapshots` ve `v_alerts`, `v_ai_reports`, `v_route_hops` görünümleri; sürüm 4, `host_samples` tablosuna `disk_busy_pct` sütununu ekler. Eski tablolar hiçbir sürümde değişmedi; şema değişiklikleri yalnızca ekleme yapar.)
- Eski sürümden (1, 2 ya da 3) geçişte uygulama önce veritabanının yedeğini alır; ayrıntı aşağıdaki "Yedek dosyası" bölümünde.

## Uygulama açıkken okumak güvenlidir

Veritabanı WAL kipindedir (`PRAGMA journal_mode=WAL`): uygulama yazarken başka bir süreç aynı anda okuyabilir, ikisi birbirini engellemez. Okumak için salt okunur açın, böylece yanlışlıkla bir şey değişmez:

```
sqlite3 -readonly ~/.local/share/aion2-ag-izleyici/izleyici.db
```

Uygulama dosyanın yanında `izleyici.db-wal` ve `izleyici.db-shm` dosyalarını da tutar; bunları silmeyin ve veritabanı dosyasını başka yere kopyalarken üçünü birlikte kopyalayın.

## Yedek dosyası (eski sürümden geçişte)

Uygulama, eski şemalı bir veritabanını ilk kez açtığında **hiçbir şeyi değiştirmeden önce** veritabanının tutarlı bir kopyasını aynı klasöre yazar (SQLite'ın kendi yedekleme işlevi kullanılır, WAL kipiyle uyumludur). Her sürüm adımının kendi yedeği vardır:

- Sürüm 1 şemalı veritabanı: `izleyici.db.v1-yedek` alınır, sonra tek bir işlemde `diagnostics` tablosu, indeksi ve görünümü eklenir ve sürüm `2` yapılır.
- Sürüm 2 şemalı veritabanı (sürüm 1'den yükseltilen dahil): `izleyici.db.v2-yedek` alınır, sonra tek bir işlemde Faz 2 tabloları, indeksleri ve görünümleri eklenir ve sürüm `3` yapılır. Sürüm 1'den gelen bir veritabanında ikisi de oluşur (`.v1-yedek` eski haliyle, `.v2-yedek` sürüm 2'ye geçmiş haliyle).
- Sürüm 3 şemalı veritabanı (eski sürümlerden yükseltilen dahil): `izleyici.db.v3-yedek` alınır, sonra tek bir işlemde `host_samples` tablosuna `disk_busy_pct` sütunu eklenir ve sürüm `4` yapılır. Eski satırlarda bu sütun `NULL` kalır.

- Aynı adlı bir dosya zaten varsa üzerine yazılmaz; yedek `izleyici.db.v1-yedek.2`, `.3`, ... (ya da `izleyici.db.v2-yedek.2`, `izleyici.db.v3-yedek.2`, ...) adıyla alınır.
- Yedek dosyası kendi içinde tamdır (yanında `-wal` dosyası olmaz) ve `sqlite3 -readonly` ile açılıp bakılabilir. Uygulama onu bir daha silmez ya da değiştirmez.
- Yedek yalnızca yükseltmede alınır. Yepyeni (boş) bir veritabanı doğrudan sürüm 4 olarak açılır ve yedek alınmaz; sürüm 4'e geçmiş bir veritabanı sonraki açılışlarda yeniden yedeklenmez.
- Yedek ya da geçiş başarısız olursa veritabanı o sürümde kalır (sürüm 1, 2 ya da 3), hata günlüğe (`izleyici.log`) yazılır ve uygulama çökmez: ölçüm ve olay kaydı çalışmaya devam eder. Sürüm 1'de kalırsa tanı günlüğü ve Faz 2 özellikleri; sürüm 2'de kalırsa yalnızca Faz 2 özellikleri (genişletilmiş ölçüm, uyarılar, yol takibi, raporlar, paket kaydı) kapalı kalır; sürüm 3'te kalırsa yalnızca disk meşguliyeti kaydedilmez (diğer her şey çalışır, disk uyarısı yine açılır). Bir sonraki açılışta geçiş yeniden denenir (bu durumda yeni bir yedek, bir sonraki boş adla alınır). Yedek yarım yazılırsa silinir, yarım dosya kalmaz.
- Veritabanı uygulamanın bildiğinden **daha yeni** bir sürümdeyse (`user_version` 4'ten büyükse) uygulama onu açmaz, Türkçe bir hata verir ve dosyaya dokunmaz.

## Zaman bilgisi

- `*_ms` sütunları Unix zamanıdır: 1970-01-01 UTC'den bu yana geçen **milisaniye**. Saat dilimi içermez.
- `local_time` (görünümlerde), makinenin yerel saatidir ve `YYYY-MM-DD HH:MM:SS` biçimindedir. SQLite bunu sorgu çalıştığı anda makinenin saat diliminden hesaplar.
- `events.start_local` / `events.end_local` olay yazıldığı andaki yerel saattir, saat dilimi farkıyla birlikte: `2026-11-19T00:56:03+03:00`. `diagnostics.start_local` / `end_local` ve `alerts.start_local` / `end_local` aynı biçimdedir.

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

**`tier` değerleri:** `ok` (sorun yok), `yellow` (dikkat eşiği aşıldı), `red` (kötü eşiği aşıldı), `unknown` (kademe belirlenemedi; oyun ana bağlantısında yeni kurulan soketin ilk 15 saniyesi de böyle yazılır, aşağıdaki "Ana bağlantıda geçiş süresi" bölümüne bakın), `idle` (boşta, değerlendirilmedi). Eşikler kullanıcı ayarlarındadır (`settings` tablosu), bu yüzden eşikler sonradan değişirse eski satırların `tier` değeri o günkü eşiğe göredir.

**`idle`:** Oyun bağlantısında trafik durduğunda ya da çok seyrekleştiğinde çekirdeğin RTT değerleri eski kalır ve gerçeği yansıtmaz. Ana bağlantı dışındaki oyun satırı, bir turda en az 3 veri parçası gönderilmediyse `idle=1`, `tier='idle'` olarak yazılır; ana bağlantıda ise yalnızca hiç veri gönderilmediyse ve son paket 10 saniyeden önce alınmışsa boşta sayılır (ana bağlantıdaki gerçek donma, az veri ve uzayan sessizlik biçiminde görünür ve değerlendirilmeye devam eder). (Bağlantının ilk görüldüğü turda fark hesaplanamaz; o zaman son paket 10 saniyeden önce alınmışsa boşta sayılır). Boşta satırlar olay üretmez; ortalama alırken `idle = 0` ile filtrelemek doğru sonuç verir.

**Ana bağlantıda geçiş süresi (`tier='unknown'`, `idle=0`):** Oyunun ana bağlantısı (ayarlardaki `game_main_port` portu, varsayılan 13328) yeni bir sokete geçtiğinde, yani soketin 4'lüsü (yerel adres, yerel port, karşı adres, karşı port) daha önce görülmüş hiçbir ana bağlantı soketinden farklıysa, yeni soketin çekirdek RTT ve sapma değerleri ilk saniyelerde güvenilir olmaz. Bu yüzden yeni ana soketin **ilk 15 saniyesindeki** satırlar ham değerleriyle (`rtt_ms`, `rttvar_ms`, sayaçlar, `lastrcv_ms`) kaydedilir ama `tier='unknown'` yazılır, `idle=0` kalır, olay üretmez ve açık olayı etkilemez. 15 saniye dolunca normal kural işler: bağlantı o zaman da kötüyse olay açılır. Bu süre bilgisayarın tekdüze saatiyle ölçülür. Kural yalnızca ana bağlantı portundaki soketlere uygulanır; diğer oyun bağlantılarına uygulanmaz. Uygulamanın ilk başarılı soket okumasındaki soketlere de uygulanmaz (yaşları bilinmez); oyun uygulama çalışırken açılırsa uygulanır. Her geçiş ayrıca `diagnostics` tablosuna bir `main_reconnect` satırı yazar (aşağıya bakın). Geçiş süresindeki satırları ayırmak için `tier = 'unknown'` süzgeci kullanılabilir; ortalama alırken bunları dışarıda bırakmak için `tier <> 'unknown'` kullanın.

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

### `diagnostics`: tanı günlüğü

Ağ sorunlarının **deseni** burada tutulur: ne zaman başladı, ne zaman bitti, hangi koşullarda. Bu tablo yalnızca veritabanındadır; uygulamanın ekranı, `/api/*` uçları ve CSV dışa aktarma bu tabloyu göstermez. Tanı katmanı ağa hiçbir erişim yapmaz; yalnızca ölçüm turunda zaten yapılmış ölçümlerin sonuçlarını okur. Oyun bağlantıları ve boşta satırlar, `main_reconnect` dışındaki tanılara girdi olmaz.

| Sütun | Anlamı |
|---|---|
| `id` | Tanı kimliği. |
| `code` | Tanının makinece okunur kodu (aşağıdaki beş koddan biri). |
| `start_ms`, `end_ms` | Başlangıç ve bitiş. Tanı sürüyorsa `end_ms` `NULL`. |
| `start_local`, `end_local` | Aynı anların yerel saat metni (`2026-11-19T00:56:03+03:00`). |
| `warp` | Tanı açıldığı anda WARP durumu: `connected`, `disconnected`, `connecting` ya da `unknown`. |
| `summary` | Türkçe özet cümle. Sabit olan `code`'dur; `summary` metni değişebilir. |
| `evidence` | Kanıt: JSON metni (aşağıda her kod için anahtarlar). En çok 4096 bayttır; aşarsa listeler ve uzun metinler kısaltılır, JSON geçerli kalır ve içinde `"kisaltildi": true` olur. |
| `worst_value` | Tanı boyunca görülen en kötü rtt, milisaniye; yoksa `NULL`. `host_sleep` satırında uyku süresi, saniye. |

Aynı `code` için aynı anda en çok **bir** açık satır (`end_ms IS NULL`) bulunur. `v_diagnostics` görünümü `duration_s` (saniye; sürüyorsa `NULL`) sütununu ekler.

**Tanı kodları:**

1. **`tcp_stall_udp_ok`**: TCP bağlantıları takılıyor ama router ve UDP DNS normal.
   - "Takılı" = bir TCP ölçümünde yanıt yok (`ok=0`) ya da `rtt_ms >= 1000`. Yalnızca oyun dışı, özel ağ dışı TCP hedefleri (hazır liste: Discord; ve elle eklenen TCP hedefleri) girer. Adı çözülemeyen hedef takılı sayılmaz (sorun TCP'de değil, ad çözümündedir).
   - **Açılış:** bir TCP hedefi ardışık **3 ölçümdür** takılıyken, aynı anda router (ev ağ geçidi, ICMP) yanıt veriyor ve özel ağ dışı en az bir UDP DNS referansı yanıt veriyorsa. Genel hedefler en çok 2 saniyede bir ölçüldüğü için "ardışık 3 ölçüm" her turda değil, ölçüldükleri turlarda sayılır; bu hedeflerin ve DNS referansının son sonucu 30 saniyeye kadar geçerli sayılır. `start_ms` takılma dizisinin ilk ölçümünün zamanıdır.
   - **Kapanış:** şu koşullardan biri **3 tur art arda** sürerse: hiçbir TCP hedefi takılı değil; router yanıtsız (o durum `lan_down` konusudur); hiçbir UDP DNS referansı yanıt vermiyor. `end_ms` bu temiz dizinin ilk turudur. Araya giren tek bir takılı tur sayacı sıfırlar.
   - `summary`: `TCP bağlantıları takılıyor ama router ve UDP DNS normal (WARP durumu: <durum>).`
   - `evidence` anahtarları: `takili_hedefler` (liste; her biri `ad`, `adres`, `ok`, `rtt_ms`; son durum), `router_rtt_ms`, `udp_dns` (liste; `ad`, `adres`, `ok`, `rtt_ms`), `warp`, `en_kotu_rtt_ms`. Kanıt en kötü rtt'nin görüldüğü andaki durumu yansıtır; yalnızca en kötü değer yükselince güncellenir. `worst_value` takılı dizilerdeki en yüksek rtt'dir.

2. **`dns_sinkhole`**: adla eklenen bir hedefin (Discord dahil) sistem DNS'iyle çözülen adresi bilinen engelleme sayfası adresleri kümesinde.
   - Bilinen küme şu an yalnızca `195.175.254.2` (Türk Telekom/BTK engelleme sayfası adresi; kaynak: 2026-11-19 agy raporu).
   - **Açılış:** böyle bir adres ilk görüldüğü turda. **Kapanış:** çözülen adres kümeden çıkınca ya da ad çözülemeyince, bu durum **3 tur art arda** sürerse (tek turluk kesinti kapatmaz); `end_ms` temiz dizinin ilk turudur. Birden çok ad etkilenirse tek açık satır olur.
   - `summary`: `Ad çözümü engelleme sayfası adresine yönleniyor: <ad> → <adres>.` (birden çok ad varsa sonuna ` (+N hedef daha)`).
   - `evidence` anahtarı: `hedefler` (liste; her biri `ad` ve `cozulen_adres`). `worst_value` `NULL`.

3. **`lan_down`**: router yanıt vermiyor.
   - **Açılış:** router (ağ geçidi ICMP hedefi) ardışık **3 turdur** `ok=0`. **Kapanış:** ardışık **3 tur** `ok=1`. `start_ms` ilk yanıtsız tur, `end_ms` ilk yanıtlı turdur. Router hedefi yoksa hiç değerlendirilmez.
   - `summary`: `Router art arda 3 turdur yanıt vermiyor (WARP durumu: <durum>).`
   - `evidence` anahtarları: `router` (`ad`, `adres`), `son_durum` (`ok`, `rtt_ms`), `warp`. `worst_value` `NULL`.

4. **`main_reconnect`**: oyunun ana bağlantısı yeni bir sokete geçti (yukarıdaki "Ana bağlantıda geçiş süresi" kuralı). Her geçiş için bir satır.
   - `start_ms`: yeni soketin ilk görüldüğü tur. `end_ms`: geçiş süresinin dolduğu ilk ölçüm turu (ölçüm aralığına bağlı olarak 15 saniyenin biraz üstünde); soket süre bitmeden kaybolursa ya da yeni bir geçiş başlarsa o turun zamanı, uygulama durdurulursa son ölçüm turunun zamanı. Aynı anda en çok bir açık `main_reconnect` satırı vardır.
   - `summary`: `Ana bağlantı değişti (<eski adres> → <yeni adres>); ilk 15 sn değerlendirilmedi.` (eski adres bilinmiyorsa `yok`).
   - `evidence` anahtarları: `onceki` (`ip:port` ya da `null`), `yeni` (`ip:port`), `ilk_rtt_ms` (yeni soketin ilk rtt'si), `grace_icinde_en_yuksek_rtt_ms`, `grace_satir_sayisi` (geçiş süresinde kaydedilen satır sayısı), `grace_sonrasi_ilk_rtt_ms` (süre bittikten sonraki ilk satırın rtt'si; satır yoksa `null`). `worst_value` geçiş süresindeki en yüksek rtt'dir.
   - Bu satır "takılma karakter geçişi miydi, yoksa gerçek donma mıydı" sorusunu sorgulamak içindir: geçişten sonra rtt normale dönüyorsa yüksek değerler geçiş etkisidir; süre bittikten sonra da yüksek kalıyorsa normal kural işler ve (kırmızı eşik aşılırsa) ayrıca bir olay açılır.

5. **`host_sleep`**: bilgisayar uykudaydı; bu sürede ölçüm yapılmadı. Ağ arızası **değildir**; saatlik raporda an sayılmaz, genel durumu etkilemez, ayrı `uyku` alanında özetlenir.
   - **Tespit:** her ölçüm turunda işletim sisteminin uykuda geçen toplam süresi (boot saati ile tekdüze saat arasındaki fark) bir önceki turdakiyle karşılaştırılır; fark en az **5 saniye** arttıysa iki tur arasında uyku olmuştur. Uygulama açıldıktan ve Durdur/Başlat'tan sonraki ilk turda karşılaştırma yapılmaz (duraklama uyku sayılmaz). Bu süre okunamıyorsa tespit yapılmaz.
   - Uyanış turunda, ölçümler işlenmeden önce açık olaylar, uyarılar ve tanılar uykudan önceki son ölçüm turunun zamanıyla kapatılır; ardışık sayaçlar, kayıp ve titreme pencereleri ile akış/hız sayaçları sıfırdan başlar. Uyanıştan sonraki **30 saniye** (tekdüze saatle) router, internet, DNS ve TCP hedefleri ölçülmez, tanılara ve uyarılara girdi olmaz (ağ kartı uyanıştan birkaç saniye sonra hazır olur); oyun bağlantıları izlenmeye devam eder. Uykudan önce açık olup uyanıştan sonra da duran oyun soketleri (ana ve yan) uyanıştan sonra ilk kez veri alana dek (`lastrcv_ms` uyanıştan geçen süreden küçük olana dek) ana bağlantı geçiş süresindeki gibi kaydedilir: ham değerler yazılır, `tier='unknown'`, `idle=0`, olay ve uyarı üretmez. Veri gelince soketin sayaç geçmişi sıfırdan başlar (uyanıştaki yeniden gönderimler kayıp yüzdesine girmez); soket kaybolursa beklenmez.
   - Durdur'a uyanış turu sürerken basılırsa tur kapatma ve `host_sleep` yazmaz; Durdur açık kalanları uykudan önceki son ölçüm turunun zamanıyla kapatır.
   - Satır açılıp hemen kapanır: `start_ms` uykudan önceki son ölçüm turu, `end_ms` uyanış sonrası ilk tur. `warp` son bilinen WARP durumudur.
   - `summary`: `Bilgisayar uykudaydı (yaklaşık <N> dk); bu sürede ölçüm yapılmadı.` (bir dakikadan kısa uykuda `<N> sn`).
   - `evidence` anahtarı: `uyku_sn` (işletim sisteminin saydığı uyku süresi, saniye). `worst_value` aynı süredir.
   - **Uykuya geçiş (saatlik rapor):** bilgisayar uyurken ağ kartı kapanır; bu yüzden uykudan hemen önce kısa bir kayıp görülebilir. Saatlik rapor, bir uykunun başlangıcından en çok 10 sn önce başlayıp uykuyla (±2 sn) biten anları (yol takibi hariç) an saymaz ve genel duruma katmaz; sayıları `uyku.uykuya_gecis_anlari` alanına yazılır (yoksa alan bulunmaz). Bu 10 sn içindeki ölçümler de rapor özetine girmez. Uyarı ve tanı satırları veritabanında kalır.

Uygulama beklenmedik biçimde kapanırsa açık kalan tanılar sonraki açılışta en son ölçüm zamanıyla kapatılır; uygulama Durdur'a basılınca ya da kapanırken açık tanılar son ölçüm turunun zamanıyla kapatılır; bilgisayar uykudan uyanınca da uykudan önceki son ölçüm turunun zamanıyla kapatılır.

### Faz 2 tabloları (sürüm 3; `host_samples.disk_busy_pct` sürüm 4)

Bu tablolar genişletilmiş ölçümü, uyarıları, yol takibini, yapay zekâ değerlendirmesini ve paket kaydı anlık görüntülerini tutar. Faz 1 tabloları ve davranışı değişmez. Sürüm 3'e geçilemediyse (bkz. "Yedek dosyası") bu tablolar hiç oluşmaz.

#### `game_flow`: oyun bağlantısı akış sayaçları

Oyun soketlerinden pasif okunan veri akışı; oyun bağlantısı başına ölçüm turlarında bir satır. Yeni bir ağ paketi gönderilmez.

| Sütun | Anlamı |
|---|---|
| `id` | Satır kimliği. |
| `ts_ms` | Örneğin zamanı. |
| `target_id` | Oyun hedefi (`targets.id`). |
| `bytes_in`, `bytes_out` | Soketin açılışından beri alınan ve gönderilen bayt (artan sayaç); okunamadıysa `NULL`. |
| `in_bps`, `out_bps` | Alma ve gönderme hızı; bir önceki örnekle arasındaki sayaç farkından hesaplanır, hesaplanamadıysa `NULL`. |
| `lastsnd_ms` | Bağlantıda son paketin gönderilmesinden bu yana geçen süre (ms). |
| `minrtt_ms` | Çekirdeğin gördüğü en küçük RTT (ms). |
| `delivery_bps` | Çekirdeğin tahmin ettiği teslim hızı (bit/sn). |

#### `host_samples`: bilgisayarın kendi durumu

Yerel okuyuculardan (`/proc`, `/sys`, varsa `nvidia-smi`) gelen örnek; yaklaşık 10 saniyede bir satır. Okunamayan alan `NULL` kalır.

| Sütun | Anlamı |
|---|---|
| `id`, `ts_ms` | Satır kimliği ve örnek zamanı. |
| `iface` | Ölçülen ağ arayüzünün adı. |
| `cpu_psi`, `mem_psi`, `io_psi` | İşlemci, bellek ve disk baskısı (Linux PSI, "some avg10", yüzde). `io_psi` kaydedilir ama uyarı açmaz ve rapor içeriğine girmez: io_uring ile bekleyen programlar (Discord gibi) disk gerçekte boştayken bile onu yüksek gösterir. |
| `disk_busy_pct` | Fiziksel disklerin (NVMe, SATA/SCSI, sanal ve SD kart diskleri; `loop`, `zram`, `ram`, `dm-*`, `md*` hariç) en meşgul olanının, bir önceki örnekten beri meşgul kaldığı sürenin yüzdesi (0-100); ilk örnekte ve okunamazsa `NULL`. Disk uyarısı ve rapor bundan beslenir. Sürüm 4'te eklendi. |
| `rx_bps`, `tx_bps` | Arayüzün alma ve gönderme hızı (bit/sn). |
| `rx_err`, `rx_drop`, `tx_err`, `tx_drop` | O örnekteki **artış** (bir önceki örnekle fark), toplam sayaç değil. |
| `game_cpu_pct` | Oyun sürecinin işlemci kullanımı (yüzde); süreç yoksa `NULL`. |
| `game_state` | Oyun sürecinin durumu (`R`, `S`, `D`, ...); süreç yoksa `NULL`. |
| `gpu_util_pct`, `gpu_temp_c`, `gpu_clock_mhz` | Ekran kartı kullanımı (yüzde), sıcaklığı (°C) ve saati (MHz); kart okunamıyorsa `NULL`. |

#### `alerts`: katmanlı uyarılar

Faz 1 `events` tablosundan ayrı, her ağ katmanı için sarı ve kırmızı eşik aşımlarının kaydı. `events` tablosu ve olay listesi değişmez.

| Sütun | Anlamı |
|---|---|
| `id` | Uyarı kimliği. |
| `layer` | Katman: `main` (oyun ana bağlantısı), `router`, `internet`, `nic` (ağ arayüzü), `host` (bilgisayar), `route` (yol takibi). |
| `metric` | Katmandaki ölçü adı (örn. `latency_ms`, `silence_ms`, `jitter_ms`, `loss_pct`, `errors_per_min`, `cpu_psi`, `disk_busy_pct`, `gpu_temp_c`, `hop_increase_ms`). |
| `key` | Aynı katmanda uyarıyı ayıran anahtar (örn. hedef ya da arayüz); uygulama aynı `(layer, metric, key)` için aynı anda en çok bir açık satır tutar. |
| `level` | `yellow` ya da `red`; yalnızca bu iki değer yazılabilir. Uyarı sürerken seviye yükselebilir. |
| `start_ms`, `end_ms` | Başlangıç ve bitiş; sürüyorsa `end_ms` `NULL`. |
| `start_local`, `end_local` | Aynı anların yerel saat metni. |
| `worst_value` | Uyarı boyunca görülen en kötü değer. |
| `threshold` | Aşılan eşik. |
| `target_id` | İlgili hedef (`targets.id`); hedefe bağlı olmayan katmanlarda `NULL`. |
| `detail` | Serbest metin; boş olabilir. |

Uygulama beklenmedik biçimde kapanırsa açık kalan uyarılar sonraki açılışta son ölçüm zamanıyla kapatılır (Faz 1 olaylarıyla aynı kural).

#### `route_traces` ve `route_hops`: yol takibi

Bir hedefe giden yolun anlık görüntüsü. `route_traces` her takip için bir satır; `route_hops` her durak için bir satır.

| Sütun | Anlamı |
|---|---|
| `route_traces.id` | Takip kimliği. |
| `route_traces.ts_ms` | Takibin zamanı. |
| `route_traces.label`, `host` | Hedefin ekran adı ve adresi. |
| `route_traces.warp` | Takip anında WARP durumu. |
| `route_traces.trigger` | `periodic` (periyodik takip) ya da `alert` (kırmızı uyarı üzerine ek takip). |
| `route_traces.reached` | `1` = hedefe ulaşıldı, `0` = ulaşılamadı. |
| `route_hops.trace_id` | Hangi takip (`route_traces.id`). |
| `route_hops.hop` | Durağın sırası (1'den başlar). |
| `route_hops.addr` | Durağın adresi; yanıt vermeyen durakta `NULL`. |
| `route_hops.rtt_ms` | Durağın gecikmesi (ms); yanıt yoksa `NULL`. |
| `route_hops.loss_pct` | Durağa yapılan denemelerde kayıp (yüzde). |

**Hedefler ve seçim gerekçesi.** Yol takibi iki hedefe yapılır (`ROUTE_TARGETS`):

| Etiket | Ana makine | Seçim ölçümü (3 ICMP echo, 2026-11-20) |
|---|---|---|
| `frankfurt` | `mirror.fra10.de.leaseweb.net` (Leaseweb Frankfurt, FRA-10 veri merkezi, tek konumlu, anycast değil) | 43,3 / 43,6 / 43,5 ms; takipte 14 durak, hedefe ulaşıldı |
| `turkiye` | `www.ulakbim.gov.tr` (ULAKBİM, Ankara, ulusal akademik ağ; tarafsız, Türkiye içi) | 17,8 / 18,1 / 19,0 ms; takipte 10 durak, hedefe ulaşıldı |

Frankfurt gecikmesi Türkiye hedefinden tutarlı biçimde yüksektir. Seçimden elenenler: `fra-de-ping.vultr.com` (42,6-42,8 ms, yedek aday), `speedtest.turk.net` (8,8-9,1 ms; ticari bir servis sağlayıcıya ait), `ftp.metu.edu.tr`, `ftp.linux.org.tr`, `www.itu.edu.tr`, `www.boun.edu.tr`, `speedtest.turktelekom.com.tr` (ICMP yanıtı yok). Seçilen adreslerin hiçbiri `targets` tablosundaki oyun adreslerinde yer almaz; oyun adreslerine hiçbir paket gönderilmez, çözülen hedef oyun adresi kümesindeyse o hedef atlanır.

**Değerlendirme.** Bir durak, yalnız kendisi ve ondan sonraki yanıt veren tüm duraklar kötüyse kötü sayılır; tek bir ara durağın yanıtsızlığı ya da hız sınırı kötü sayılmaz. Kayıp: durakta `loss_pct > 0`. Artış: durak gecikmesi, aynı etiketin son 24 saatteki takiplerinden durak başına ortanca gecikmeyi sarı eşik (`hop_increase_ms`, 30 ms) kadar ya da fazla aşıyor. Kötü bölge (ilk kötü duraktan son yanıt veren durağa) en az 2 yanıt veren durağa yayılmalıdır; tek duraklık bölge yalnızca kayıp için ve kayıp en az %66,6 ise (3 denemenin 2'si) sayılır. Hedef atlandığında, takip hata verdiğinde ya da hiçbir durak yanıt vermediğinde o hedefin açık `route` uyarıları kapatılır. Uyarılar `route` katmanında, anahtar olarak hedef etiketiyle (`frankfurt`, `turkiye`) açılır. Takip, yetkisiz ICMP soketiyle (root gerekmez) her durakta 3 deneme, deneme başına 1 sn zaman aşımı ve en çok 20 durakla yapılır.

#### `ai_reports` ve `ai_attempts`: yapay zekâ değerlendirmesi

Saat başına en çok bir rapor satırı vardır (`hour_start_ms` benzersizdir). Yapay zekâ cevabı yalnızca veri olarak saklanır; hiçbir ayara uygulanmaz.

| Sütun | Anlamı |
|---|---|
| `ai_reports.hour_start_ms`, `hour_local` | Raporun kapsadığı saatin başlangıcı (ms) ve yerel saat metni. |
| `ai_reports.status` | `pending` (gönderilmeyi bekliyor), `done` (cevap alındı), `quiet` (sessiz saat, gönderilmedi), `failed` (değerlendirilemedi), `disabled` (değerlendirme kapalı). |
| `ai_reports.created_ms`, `updated_ms` | Satırın açıldığı ve son güncellendiği an. |
| `ai_reports.payload` | Servise gönderilen içerik (JSON metni; adres ve kullanıcı bilgisi içermez). Oyunun hiç açık olmadığı saatte `oyun_kapali` notu bulunur ve `son_24_saat` ana bağlantı/akış ortancalarını içermez (model bunları o saatin değeri gibi anlatmasın). Router ve internet hedeflerinin titreme (`jitter_ms`) ve kayıp (`loss_pct`) anlarında `sure_sn` asıl sıçramanın süresidir: titreme son 10 gecikmeden, kayıp son 20 denemeden hesaplandığı için tek bir sıçrama göstergeyi çok daha uzun süre yüksek tutar; ham gecikme sıçramaları (ardışık fark sarı titreme eşiğini aşan örnekler) ya da yanıtsız denemeler bulunamazsa süre değişmez. |
| `ai_reports.response` | Servisin doğrulanmış cevabı (JSON metni); cevap yoksa `NULL`. Saklanmadan önce uygulama cevabı içerikle karşılaştırır: bilgisayar, ağ kartı ya da yol takibi katmanındaki sarı bir anın `guven` değeri `yuksek`/`orta` ise `dusuk` yazılır; yol takibi anında `sebep` `oyun_sunucusu_yolu` ise `belirsiz` yazılır (yol takibi oyun sunucusuna değil referans sitelere gider). Özet, kanıt ve not metinlerinde içerikte karşılığı bulunmayan sayılar varsa `dogrulanmayan_sayilar` listesine yazılır (yoksa alan bulunmaz); bir sayı içerikteki bir değere en çok 0,5 ya da değerin %5'i kadar yakınsa doğrulanmış sayılır. Ardında birim olan sayı yalnız o birimdeki değerlerle karşılaştırılır: saniye (`s`, `sec`, `seconds`, `sn`) `_sn` alanları, `Nsn` metinleri ve milisaniye değerlerinin binde biriyle; milisaniye (`ms`) `_ms` alanları ve saniye değerlerinin bin katıyla; yüzde (`%`, `percent`) `_pct`/`_yuzde` alanlarıyla; dakika (`min`, `dk`) `_dk` alanları ve saniye değerlerinin altmışta biriyle. Bir alanın birimi en yakın birimli anahtardan (ör. `latency_ms` altındaki `en_kotu`), anlarda metrik adından gelir. Birimsiz sayı bütün değerlerle dönüşümsüz karşılaştırılır. "1,500" gibi binlik ayırıcılı yazım 1500 okunur, "2,8" ondalıktır. Önceki raporların özetleri karşılaştırmaya girmez. Servis zinciri cevabı içerikle çelişirse reddeder ve sıradaki servisi dener: içerikte olmayan sayı (eşik önerisi, yani `sinir_onerisi` türündeki notlar bu denetime girmez; tanımı gereği yeni bir sayı önerirler), oyun kapalıyken (`oyun_acik_dk` 0) ana bağlantının durumunu anlatan cümle, ana bağlantı sorunu (ana bağlantı anı ya da onu etkileyen yan an) yokken olumsuzlanmamış donma iddiası, diğer hedeflerin de bozulduğu (`diger_hedefler` `etkilendi`) internet anına "tek hedef / yalıtılmış" diyen kanıt. Hiçbir servis temiz cevap vermezse ilk reddedilen cevap saklanır ve çelişkiler `icerik_sorunlari` listesine (Türkçe) yazılır; yoksa alan bulunmaz. Cevabın sebep yazmadığı her an için uygulama `sebep` `belirsiz`, `guven` `dusuk`, `duzeltme` ["yapay zekâ bu ana sebep yazmadı"] olan bir an ekler. |
| `ai_reports.provider`, `model` | Cevabı veren servis ve modeli. Servis cevapta gerçek model adını bildirdiyse o yazılır (ör. `openrouter/free` arka planda başka bir modele yönlenebilir); bildirmediyse ayar dosyasındaki ad. |
| `ai_reports.overall`, `summary` | Genel durum ve Türkçe özet. Özet cevaptan alınır; genel durum, rapor içeriğinde `genel_durum` varsa uygulamanın kuralıyla belirlenen değerdir (cevaptakinin yerine geçer), yoksa (eski bekleyen raporlar) cevaptaki değerdir. |
| `ai_reports.fail_reason` | `failed` durumunda neden. |
| `ai_attempts.report_id` | Hangi rapor (`ai_reports.id`). |
| `ai_attempts.ts_ms`, `provider`, `model` | Denemenin zamanı, servisi ve modeli (cevapta bildirilen gerçek model; yoksa ayar dosyasındaki ad). |
| `ai_attempts.outcome` | `ok`, `quota`, `http_error`, `timeout`, `network`, `invalid` ya da `rejected` (cevap şemaya uydu ama içerikle çelişti; bkz. `ai_reports.response`). |
| `ai_attempts.duration_ms` | Çağrının süresi. |
| `ai_attempts.tokens_in`, `tokens_out` | Servisin bildirdiği belirteç sayıları; bildirilmediyse `NULL`. |
| `ai_attempts.rate_info` | Servisin bildirdiği kota bilgisi (JSON metni; anahtar içermez). |

Bir saat için servis zincirindeki her deneme `ai_attempts` içinde ayrı satırdır; zincir bir cevap kabul ederse `ai_reports.status` `done` olur: son deneme `ok` olabilir ya da hiçbir servis temiz cevap vermediğinde ilk `rejected` cevap saklanmış olabilir (o zaman son deneme `rejected` ya da başka bir hata olabilir).

#### `pcap_snapshots`: paket kaydı anlık görüntüleri

Kırmızı bir uyarı sırasında dönen paket kaydı dosyalarından alınan anlık görüntünün künyesi (yalnızca başlıklar kaydedilir).

| Sütun | Anlamı |
|---|---|
| `id` | Satır kimliği. |
| `alert_id` | Anlık görüntüyü başlatan uyarı (`alerts.id`); yoksa `NULL`. |
| `start_ms`, `end_ms` | Anlık görüntünün kapsadığı aralık. |
| `path` | Saklanan dosyanın yolu. |
| `status` | `full` (tam), `partial` (kısmi), `none` (kayıt yok). |
| `stats` | Paket sayıları gibi özet (JSON metni). |

### `settings`: uygulama ayarları

Tek satır tutar: `key='app'`, `value` = JSON metni (ölçüm aralığı, eşikler, saklama süreleri vb.). Ayarları değiştirmek için uygulamanın ayar panelini kullanın; bu tabloyu elle değiştirmeyin.

## Görünümler (sorgulamak için bunları kullanın)

Görünümler tabloları birleştirir ve okunur sütunlar ekler. Ham tablolar yerine bunlara sorgu yazmak genellikle daha kolaydır.

- **`v_measurements`**: `measurements`'ın bütün sütunları + `local_time` (yerel saat), `target_name`, `target_kind`, `host`, `port`.
- **`v_events`**: `events`'in bütün sütunları + `target_name`, `host`, `port` (hedefsiz olaylarda bu üçü `NULL`).
- **`v_diagnostics`**: `diagnostics`'in bütün sütunları + `duration_s` (süre, saniye; tanı sürüyorsa `NULL`).
- **`v_alerts`**: `alerts`'in bütün sütunları + `duration_s` (süre, saniye; uyarı sürüyorsa `NULL`).
- **`v_ai_reports`**: `ai_reports`'un bütün sütunları + `local_time` (raporun saatinin yerel saati) ve `created_local` (satırın açıldığı anın yerel saati).
- **`v_route_hops`**: yol takibi ile durakların birleşimi: `trace_id`, `ts_ms`, `local_time`, `label`, `host`, `warp`, `trigger`, `reached`, `hop`, `addr`, `rtt_ms`, `loss_pct`.

## Saklama

Ölçümler varsayılan olarak 7 gün, olaylar ve tanılar 90 gün tutulur (ayar panelinden değişir; tanılar olay saklama süresini izler). Faz 2 tablolarından `game_flow`, `host_samples`, `route_traces` (+ `route_hops`) ve `pcap_snapshots` ölçüm süresini; `alerts`, `ai_reports` ve `ai_attempts` olay süresini izler. Eski kayıtları uygulama siler, ama bunu yalnızca ölçüm çalışırken yapar: uygulama açıldıktan sonraki ilk turda ve sonra saatte bir (Durdur ile Başlat arasında temizlik yeniden tetiklenmez; saatlik sayaç uygulama açıkken sürer). Bu yüzden çalışan bir uygulamada bu sürelerden yaklaşık bir saate kadar eski kayıt görülebilir; uygulama kapalıyken temizlik yapılmaz, uzun süre kapalı kalmış bir veritabanında sürelerden çok daha eski kayıtlar bulunabilir ve bunlar uygulama bir sonraki açıldığında ilk turda silinir. Olaylardan, tanılardan ve uyarılardan yalnızca bitmiş olanlar silinir; rapor ve deneme satırları saatin başlangıcına göre silinir.

## Disk kullanımı tahmini

README'deki "Disk kullanımı" sayıları buradaki hesaptan gelir. Hesap iki adımdır: (1) gerçek şemayla geçici bir veritabanı kurulur, her tabloya gerçekçi değerli satırlar yazılır ve satır başına bayt ölçülür (dizinler dahil); (2) bu ölçüler, aşağıdaki varsayımlarla günlük satır sayısıyla çarpılır. Gerçek veritabanına dokunmaz; aşağıdaki betik proje klasöründe çalıştırılarak (kod bloğunu `disk.py` diye kaydedip `python3 disk.py`) yeniden üretilir:

```python
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, ".")   # proje klasöründen çalıştırılır
from aion2_ag_izleyici.db import Database

# Varsayımlar (değiştirip yeniden çalıştırın)
OYUN_SOKETI = 10          # aynı anda açık oyun soketi
SONDA = 4                 # router, 1.1.1.1, 8.8.8.8, Discord
TUR_S = 2                 # ölçüm aralığı (varsayılan); ölçümler ve game_flow her turda
HOST_S = 10               # host_samples aralığı
YOL_HEDEF, YOL_S, DURAK = 2, 300, 15   # yol takibi: 2 hedef, 5 dk, ortalama 15 durak
OLCUM_GUN, OLAY_GUN = 7, 90            # varsayılan saklama süreleri
RAPOR_BAYT = 18000        # rapor içeriği tavanı: 6000 belirteç x 3 karakter (en kötü durum)
N = 20000
T0 = 1_795_172_400_000

SQL = {
  "olcum_oyun": ("INSERT INTO measurements (ts_ms, target_id, ok, rtt_ms, jitter_ms, loss_pct, warp, tier, idle, rttvar_ms, retrans_total, data_segs_out, lastrcv_ms) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
    lambda i: (T0 + i * 2000, i % 10 + 1, 1, 23.37 + i % 7, 1.23 + i % 3, 0.4, "connected", "ok", 0, 3.17, i // 40, 900 + i, 120 + i % 500)),
  "olcum_sonda": ("INSERT INTO measurements (ts_ms, target_id, ok, rtt_ms, jitter_ms, loss_pct, warp, tier, idle) VALUES (?,?,?,?,?,?,?,?,?)",
    lambda i: (T0 + i * 2000, i % 4 + 1, 1, 11.37 + i % 7, 0.83 + i % 3, 0.0, "connected", "ok", 0)),
  "game_flow": ("INSERT INTO game_flow (ts_ms, target_id, bytes_in, bytes_out, in_bps, out_bps, lastsnd_ms, minrtt_ms, delivery_bps) VALUES (?,?,?,?,?,?,?,?,?)",
    lambda i: (T0 + i * 2000, i % 10 + 1, 824982 + i * 900, 8337 + i * 90, 3600.5 + i % 97, 360.5 + i % 31, 25 + i % 400, 8.213, 2171136.5 + i)),
  "host_samples": ("INSERT INTO host_samples (ts_ms, iface, cpu_psi, mem_psi, io_psi, rx_bps, tx_bps, rx_err, rx_drop, tx_err, tx_drop, game_cpu_pct, game_state, gpu_util_pct, gpu_temp_c, gpu_clock_mhz, disk_busy_pct) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
    lambda i: (T0 + i * 10000, "wlan0", 1.37 + i % 5, 0.13, 0.27 + i % 3, 41234.5 + i, 9123.5 + i, 0, 0, 0, 0, 38.5 + i % 9, "S", 41.5 + i % 20, 52.5, 1650.5, 3.5 + i % 11)),
  "route_traces": ("INSERT INTO route_traces (ts_ms, label, host, warp, trigger, reached) VALUES (?,?,?,?,?,?)",
    lambda i: (T0 + i * 300000, "frankfurt", "mirror.fra10.de.leaseweb.net", "connected", "periodic", 1)),
  "route_hops": ("INSERT INTO route_hops (trace_id, hop, addr, rtt_ms, loss_pct) VALUES (?,?,?,?,?)",
    lambda i: (i // 15 + 1, i % 15 + 1, "10.%d.%d.%d" % (i % 250, i % 200, i % 100), 12.37 + i % 40, 0.0)),
  "ai_reports": ("INSERT INTO ai_reports (hour_start_ms, hour_local, status, created_ms, updated_ms, payload, response, provider, model, overall, summary) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
    lambda i: (T0 + i * 3600000, "2026-11-20T14:00:00+03:00", "done", T0, T0, "x" * RAPOR_BAYT, "y" * 2000, "groq", "openai/gpt-oss-120b", "dikkat", "z" * 300)),
}


def boyut(yol):
    db = Database(yol)
    db.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    sayfa = db.conn.execute("PRAGMA page_count").fetchone()[0] - db.conn.execute("PRAGMA freelist_count").fetchone()[0]
    return db, sayfa * db.conn.execute("PRAGMA page_size").fetchone()[0]


bayt = {}
with tempfile.TemporaryDirectory() as tmp:
    db, bos = boyut(Path(tmp) / "bos.db")
    db.close()
    for ad, (sql, uret) in SQL.items():
        n = 2000 if ad == "ai_reports" else N
        db, _ = boyut(Path(tmp) / (ad + ".db"))
        db.conn.executemany(sql, (uret(i) for i in range(n)))
        db.conn.commit()
        db.close()
        db, toplam = boyut(Path(tmp) / (ad + ".db"))
        db.close()
        bayt[ad] = (toplam - bos) / n
print("satır başına bayt:", {k: round(v, 1) for k, v in bayt.items()})

TUR_GUNDE = 86400 // TUR_S
for oyun_saat in (24, 4):
    oyun_tur = TUR_GUNDE * oyun_saat // 24           # oyun soketi ölçülen tur sayısı / gün
    parca = {
      "ölçümler": OLCUM_GUN * (SONDA * TUR_GUNDE * bayt["olcum_sonda"] + OYUN_SOKETI * oyun_tur * bayt["olcum_oyun"]),
      "game_flow": OLCUM_GUN * OYUN_SOKETI * oyun_tur * bayt["game_flow"],
      "host_samples": OLCUM_GUN * (86400 // HOST_S) * bayt["host_samples"],
      "yol takibi": OLCUM_GUN * YOL_HEDEF * (86400 // YOL_S) * (bayt["route_traces"] + DURAK * bayt["route_hops"]),
      "rapor içerikleri": OLAY_GUN * 24 * bayt["ai_reports"],
    }
    faz1 = parca["ölçümler"]
    faz2 = sum(v for k, v in parca.items() if k != "ölçümler")
    print(f"oyun günde {oyun_saat} saat -> " + ", ".join(f"{k} {v / 1e6:.0f} MB" for k, v in parca.items())
          + f" | Faz 1 {faz1 / 1e6:.0f} MB, Faz 2 eki {faz2 / 1e6:.0f} MB, toplam {(faz1 + faz2) / 1e6:.0f} MB")
```

Varsayımlar ve sınırlar:

- **Satır başına bayt ölçülür, tahmin edilmez.** Faz 1 ölçüm satırı oyun soketinde yaklaşık 111, sondada yaklaşık 96 bayttır; eskiden yazılan "yaklaşık 108 bayt" bu ikisinin karışımıdır. Ölçümde kullanılan değerler gerçekçidir ama uydurmadır; gerçek veritabanı bundan biraz farklı çıkabilir.
- **Oyun soketi sayısı** (10) ve **oyunun günlük süresi** (24 ya da 4 saat) kullanıcıya göre değişir; hesap iki ucu gösterir. Oyun kapalıyken yalnız 4 sonda hedefi ölçülür. MB, 1 000 000 bayttır.
- **Rapor içeriği** tavanda (18000 bayt) alınmıştır; sessiz saatlerde içerik saklanmaz, gerçek değer genellikle daha küçüktür. Rapor satırları olay süresince (90 gün) tutulduğu için bu kalemin payı büyüktür.
- **Hesaba katılmayanlar:** `events`, `diagnostics`, `alerts`, `ai_attempts` ve `pcap_snapshots` satırları ile WAL dosyası (hepsi küçük; toplamları birkaç MB). Temizlik satırları siler ama dosyayı küçültmez; boşalan alan yeniden kullanılır, bu yüzden dosya yaklaşık tepe boyutunda kalır.
- Paket kaydı dosyaları veritabanında değil ayrı klasördedir; sınırları README'de yazılıdır.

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
CREATE TABLE diagnostics (id INTEGER PRIMARY KEY, code TEXT NOT NULL, start_ms INTEGER NOT NULL, end_ms INTEGER,
  start_local TEXT NOT NULL, end_local TEXT, warp TEXT NOT NULL, summary TEXT NOT NULL,
  evidence TEXT NOT NULL DEFAULT '{}', worst_value REAL);
CREATE INDEX idx_diag_start ON diagnostics (start_ms);
CREATE VIEW v_diagnostics AS SELECT d.*, CASE WHEN d.end_ms IS NULL THEN NULL ELSE (d.end_ms - d.start_ms) / 1000.0 END AS duration_s
  FROM diagnostics d;
CREATE TABLE game_flow (id INTEGER PRIMARY KEY, ts_ms INTEGER, target_id INTEGER REFERENCES targets(id),
  bytes_in INTEGER, bytes_out INTEGER, in_bps REAL, out_bps REAL, lastsnd_ms INTEGER, minrtt_ms REAL, delivery_bps REAL);
CREATE INDEX idx_game_flow_ts ON game_flow (ts_ms);
CREATE TABLE host_samples (id INTEGER PRIMARY KEY, ts_ms INTEGER, iface TEXT, cpu_psi REAL, mem_psi REAL, io_psi REAL,
  rx_bps REAL, tx_bps REAL, rx_err INTEGER, rx_drop INTEGER, tx_err INTEGER, tx_drop INTEGER, game_cpu_pct REAL,
  game_state TEXT, gpu_util_pct REAL, gpu_temp_c REAL, gpu_clock_mhz REAL, disk_busy_pct REAL);
CREATE INDEX idx_host_samples_ts ON host_samples (ts_ms);
CREATE TABLE alerts (id INTEGER PRIMARY KEY, layer TEXT NOT NULL, metric TEXT NOT NULL, key TEXT NOT NULL,
  level TEXT NOT NULL CHECK (level IN ('yellow','red')), start_ms INTEGER, end_ms INTEGER, start_local TEXT, end_local TEXT,
  worst_value REAL, threshold REAL, target_id INTEGER, detail TEXT NOT NULL DEFAULT '');
CREATE INDEX idx_alerts_start ON alerts (start_ms);
CREATE TABLE route_traces (id INTEGER PRIMARY KEY, ts_ms INTEGER, label TEXT, host TEXT, warp TEXT,
  trigger TEXT CHECK (trigger IN ('periodic','alert')), reached INTEGER);
CREATE TABLE route_hops (trace_id INTEGER REFERENCES route_traces(id), hop INTEGER, addr TEXT, rtt_ms REAL, loss_pct REAL);
CREATE INDEX idx_route_traces_ts ON route_traces (ts_ms);
CREATE INDEX idx_route_hops_trace ON route_hops (trace_id);
CREATE TABLE ai_reports (id INTEGER PRIMARY KEY, hour_start_ms INTEGER NOT NULL UNIQUE, hour_local TEXT, status TEXT NOT NULL,
  created_ms INTEGER, updated_ms INTEGER, payload TEXT, response TEXT, provider TEXT, model TEXT, overall TEXT,
  summary TEXT, fail_reason TEXT);
CREATE TABLE ai_attempts (id INTEGER PRIMARY KEY, report_id INTEGER REFERENCES ai_reports(id), ts_ms INTEGER, provider TEXT,
  model TEXT, outcome TEXT, duration_ms INTEGER, tokens_in INTEGER, tokens_out INTEGER, rate_info TEXT);
CREATE TABLE pcap_snapshots (id INTEGER PRIMARY KEY, alert_id INTEGER, start_ms INTEGER, end_ms INTEGER, path TEXT,
  status TEXT CHECK (status IN ('full','partial','none')), stats TEXT);
CREATE VIEW v_alerts AS SELECT a.*, CASE WHEN a.end_ms IS NULL THEN NULL ELSE (a.end_ms - a.start_ms) / 1000.0 END AS duration_s
  FROM alerts a;
CREATE VIEW v_ai_reports AS SELECT r.*, datetime(r.hour_start_ms/1000, 'unixepoch', 'localtime') AS local_time,
  datetime(r.created_ms/1000, 'unixepoch', 'localtime') AS created_local FROM ai_reports r;
CREATE VIEW v_route_hops AS SELECT h.trace_id, t.ts_ms, datetime(t.ts_ms/1000, 'unixepoch', 'localtime') AS local_time,
  t.label, t.host, t.warp, t.trigger, t.reached, h.hop, h.addr, h.rtt_ms, h.loss_pct
  FROM route_hops h JOIN route_traces t ON t.id = h.trace_id;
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

### 4. Tanıların oyun ana bağlantısıyla aynı zamana denk gelmesi

Oyunun ana bağlantısında açılan kırmızı olaylarla zaman olarak kesişen tanılar (bir tanı sürüyorsa bitişi "şimdi" sayılır):

```sql
SELECT d.code, d.start_local AS tani_basi, d.end_local AS tani_sonu, d.warp,
       e.metric, e.worst_value, e.start_local AS olay_basi, e.end_local AS olay_sonu
FROM v_diagnostics d
JOIN v_events e
  ON e.target_name = 'Oyun ana bağlantısı' AND e.level = 'red'
 AND e.start_ms <= COALESCE(d.end_ms, CAST(strftime('%s', 'now') AS INTEGER) * 1000)
 AND COALESCE(e.end_ms, CAST(strftime('%s', 'now') AS INTEGER) * 1000) >= d.start_ms
ORDER BY d.start_ms DESC, e.start_ms;
```

(Ana bağlantı hedefinin adı oluşturulduğu anda "Oyun ana bağlantısı" olarak yazılır. Hiç satır dönmüyorsa o aralıkta tanı ve ana bağlantı olayı kesişmemiştir.)

### 5. `main_reconnect` satırları ile geçiş sonrası en yüksek rtt

Her ana bağlantı geçişi için: geçiş süresindeki en yüksek rtt, süre bittikten sonraki ilk rtt ve süre bittikten sonraki 60 saniyedeki en yüksek rtt (boşta olmayan satırlar):

```sql
SELECT d.start_local, d.summary,
       json_extract(d.evidence, '$.grace_icinde_en_yuksek_rtt_ms') AS grace_en_yuksek_ms,
       json_extract(d.evidence, '$.grace_sonrasi_ilk_rtt_ms')      AS sonra_ilk_ms,
       (SELECT MAX(m.rtt_ms) FROM v_measurements m
         WHERE m.target_name = 'Oyun ana bağlantısı' AND m.idle = 0
           AND m.ts_ms > d.end_ms AND m.ts_ms <= d.end_ms + 60000) AS sonraki_60sn_en_yuksek_ms
FROM v_diagnostics d
WHERE d.code = 'main_reconnect' AND d.end_ms IS NOT NULL
ORDER BY d.start_ms DESC;
```

(`json_extract` JSON alanını okur. Geçişten sonraki 60 saniyede de yüksek bir rtt görünüyorsa, bu geçişten sonra bağlantı gerçekten kötü kalmıştır.)

### 6. Tüm tanılar ve süreleri

```sql
SELECT code, start_local, end_local, duration_s, warp, summary
FROM v_diagnostics
ORDER BY start_ms DESC
LIMIT 50;
```

### 7. Son 24 saatin kırmızı uyarıları

```sql
SELECT start_local, end_local, duration_s, layer, metric, key, worst_value, threshold, detail
FROM v_alerts
WHERE level = 'red'
  AND start_ms >= (CAST(strftime('%s', 'now') AS INTEGER) - 24 * 3600) * 1000
ORDER BY start_ms DESC;
```

(`layer` katmanı, `metric` ölçüyü, `key` hangi hedef ya da arayüz olduğunu söyler. Sürüyorsa `duration_s` boştur.)

### 8. Son N raporun geliştirme notları

`response` içindeki `gelistirme_notlari` bir JSON listesidir; `json_each` her notu ayrı satıra açar. Son 10 rapor için:

```sql
SELECT r.hour_local, r.provider, n.value AS gelistirme_notu
FROM (SELECT * FROM ai_reports WHERE status = 'done' ORDER BY hour_start_ms DESC LIMIT 10) r,
     json_each(r.response, '$.gelistirme_notlari') n
ORDER BY r.hour_start_ms DESC;
```

### 9. Sebep dağılımı

Raporlardaki `anlar[].sebep` değerlerinin kaç kez geçtiği:

```sql
SELECT json_extract(a.value, '$.sebep') AS sebep, COUNT(*) AS adet
FROM ai_reports r, json_each(r.response, '$.anlar') a
WHERE r.status = 'done'
GROUP BY sebep
ORDER BY adet DESC;
```

### 10. Bir saatin servis denemeleri

2026-11-19 günü 00:00 saatinin (yerel) raporu için hangi servis hangi sonucu verdi:

```sql
SELECT t.ts_ms, datetime(t.ts_ms/1000, 'unixepoch', 'localtime') AS yerel, t.provider, t.model,
       t.outcome, t.duration_ms, t.tokens_in, t.tokens_out, t.rate_info
FROM ai_attempts t JOIN ai_reports r ON r.id = t.report_id
WHERE r.hour_start_ms = strftime('%s', '2026-11-19 00:00:00', 'utc') * 1000
ORDER BY t.ts_ms, t.id;
```

### 11. Belirli bir anın yol takibi durakları

2026-11-19 günü 00:56 yerel saatine en yakın takip (önce ya da sonra) ve durakları:

```sql
SELECT local_time, label, host, trigger, reached, hop, addr, rtt_ms, loss_pct
FROM v_route_hops
WHERE trace_id = (
  SELECT id FROM route_traces
  ORDER BY ABS(ts_ms - strftime('%s', '2026-11-19 00:56:00', 'utc') * 1000)
  LIMIT 1)
ORDER BY hop;
```
