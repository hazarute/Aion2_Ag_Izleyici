# Uyku, WARP ve rapor güvenilirliği düzeltmeleri (2026-11-23)

Kaynak: 22 Kas 00:00 – 23 Kas 00:00 raporlarının incelemesi (14 rapor). Kullanıcı düzeltmeleri onayladı;
oyunda o süre boyunca kötü bir durum yaşamadığını söyledi (yani "kotu" ve "donmanın nedeni" iddiaları yanlış alarmdı).

Ölçülen gerekçeler (gerçek DB ve journal, 2026-11-23 sorguları):
- Bilgisayar 22 Kas 17:42:55–18:05:32 ve 18:11:11–18:51:43 arasında uykudaydı (journal: `PM: suspend entry/exit`).
  18:11–18:51 arasında hiç ölçüm satırı yok; yine de `lan_down` tanısı 18:11:11–18:51:48 (2436 sn) açık kaldı,
  router/internet `loss_pct` uyarıları 2474 sn kırmızı sürdü, 18:05:31'de uyanış sonrası 6 sn `lan_down` açıldı.
  18:00 raporu bu yüzden uygulama kuralıyla "kotu" oldu, yapay zekâ "ev ağı 40 dk erişilemedi" yazdı.
- `warp-svc` servisi kapalı ve devre dışı (kullanıcı WARP'ı zaten kapalı tutuyor). `warp-cli status` çıkış kodu 1,
  stdout boş, stderr: `Unable to connect to the CloudflareWARP daemon: No such file or directory (os error 2)`.
  Bu yüzden 22 Kas 14:00'ten beri tüm ölçümler `warp=unknown`; raporlar her saat "WARP bilinmiyor" notu düşüyor.
- 15:00 raporu "34 s'ye varan sessizlik" yazdı; içerikte ana bağlantı `silence_ms` en kötü 75.
- 23:00 raporu 12 sn'lik sarı `disk_busy_pct` (80,6) anı için "donmaların muhtemel nedeni, guven yuksek" dedi.
- Yol takibi (route) anları bazı raporlarda `oyun_sunucusu_yolu` sebebiyle sınıflandı; yol takibi referans sitelere gider.
- `main_reconnect` tanıları ve `connection` olayları (seviye `bilgi`) yapay zekâya an olarak gidiyor; modeller bunları
  tek tek sınıflandırıp cevabı şişiriyor (ör. 17:00 raporunda 11 an).

## Global kısıtlar
- Python 3.14, yalnız standart kütüphane. Testler: `python3 -W error -m unittest discover -s tests` (şu an 948 OK) — hepsi geçmeli.
- Testler asla gerçek HOME/DB/systemctl/warp-cli'ye dokunmaz (geçici dizin, sahte okuyucular, enjekte edilen saatler).
- Gerçek DB'ye yazma yok; çalışan uygulamayı durdurma/başlatma yok; `scripts/` betiklerini çalıştırma yok; ağ/WARP ayarına dokunma yok.
- Kod yorumları ve kullanıcıya görünen metinler Türkçe, var olan üslupla. Yapay zekâya giden metinler (SYSTEM_PROMPT, payload açıklamaları) İngilizce kalır (commit 13201d7 kararı); JSON anahtarları ve enum değerleri Türkçe.
- Gizlilik: payload'a IP/ana makine adı girmez; `find_leaks` gizlilik taraması değişmez ve temiz kalır.
- Şema sürümü DEĞİŞMEZ (yeni tablo/sütun yok). Yeni tanı kodu `diagnostics.code` metin sütununa yazılır; `docs/veritabani.md` tanı kodları listesi güncellenir.
- README/README.tr.md'de değişen davranışı anlatan cümle varsa güncellenir; belge tutarlılık testleri geçmeli.
- Her görev kendi commit'ini atar (mesaj Türkçe, sonunda `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`).

## Görev 1 — WARP servisi çalışmıyorsa "disconnected"

`system_readers.read_warp_status`:
- `warp-cli` çalıştı ama çıkış kodu ≠ 0 ve stdout+stderr içinde (büyük/küçük harf duyarsız) `Unable to connect to the CloudflareWARP daemon` geçiyorsa → `"disconnected"` (servis kapalıyken trafik tünelden geçemez).
- `warp-cli` hiç yoksa (`FileNotFoundError`) → `"disconnected"` (WARP kurulu değil).
- Diğer hatalar (zaman aşımı, başka çıkış kodu/metin, başka OSError) → `"unknown"` (değişmez). Başarılı çıktı ayrıştırması değişmez.
- `_run`'ın diğer çağıranların (ss) davranışı değişmez; gerekirse WARP için ayrı küçük bir çalıştırıcı yazılır. Okuyucu istisna fırlatmama sözleşmesini korur.
- Testler: servis kapalı mesajı (stderr'de, rc=1) → disconnected; FileNotFoundError → disconnected; zaman aşımı → unknown; rc=1 başka metin → unknown; var olan testler geçer.

## Görev 2 — Bilgisayar uykusu ağ arızası sayılmaz

Uyku tespiti (`monitor.Monitor.tick`):
- Monitör kurucusuna testler için enjekte edilebilen `suspended: Callable[[], float]` eklenir; varsayılanı `time.clock_gettime(time.CLOCK_BOOTTIME) - time.monotonic()` (Linux'ta tekdüze saat uykuda ilerlemez, boot saati ilerler; fark toplam uyku süresidir). Okunamazsa (platformda yoksa) 0 döner, tespit yapılmaz.
- Her turda bu değer bir önceki turdakiyle karşılaştırılır; artış ≥ `SLEEP_MIN_S = 5` ise önceki turdan bu yana uyku olmuştur. İlk turda karşılaştırma yapılmaz.
- Uyku görüldüğünde, o turun ölçümleri işlenmeden ÖNCE:
  1. Açık olaylar, uyarılar ve tanılar son ölçüm turunun zamanıyla (`_last_tick_ms`) kapatılır (Durdur'daki kapatma ile aynı mantık); ardışık sayaçlar, kayıp/titreme pencereleri ve akış/hız sayaçları sıfırlanır (Durdur sonrası Başlat'taki gibi; kayıp yüzdesi uyku öncesi örnekleri taşımasın).
  2. `diagnostics` tablosuna `host_sleep` kodlu, açılıp hemen kapanan bir satır yazılır: başlangıç = `_last_tick_ms`, bitiş = bu turun `now_ms`, özet Türkçe (ör. "Bilgisayar uykudaydı (yaklaşık N dk); bu sürede ölçüm yapılmadı."), `worst_value` = uyku saniyesi (boot−monotonic artışı). `Database`'te uygun bir yöntem yoksa var olan open/close ile yazılır.
  3. Uyanış sonrası `RESUME_GRACE_S = 30` sn boyunca aktif yoklama (router/internet/dns/tcp) sonuçları ölçüm olarak YAZILMAZ ve tanı/uyarı takibine VERİLMEZ (ağ arayüzü uyanıştan sonra birkaç saniyede hazır oluyor; 18:05:31'deki 6 sn'lik `lan_down` buydu). Oyun soketi ölçümleri (ss tabanlı) normal sürer. Süre tekdüze saatle hesaplanır.
- Durdur/Başlat davranışı ve diğer turlar değişmez.

Rapor içeriği (`report_payload`):
- `host_sleep` tanıları `anlar`/`tek_satir_anlar`'a ve genel durum hesabına GİRMEZ.
- Yeni alan `"uyku"`: `{"sure_dk": <saat içine düşen toplam uyku dakikası, 1 ondalık>, "donemler": [{"baslangic": iso, "bitis": iso, "sure_sn": int}], "aciklama": "The computer was asleep; no measurements were taken and this is not a network fault."}` — dönemler saate kırpılır; uyku yoksa `sure_dk: 0`, `donemler: []` (alan yine yazılır). `fit_payload` kısa biçimi bu alanı korur.
- SYSTEM_PROMPT'a tek cümle: uyku dönemleri ağ arızası değildir ve sebep olarak gösterilmez.
- Testler: sahte `suspended` ile uyku tespiti (eşik altı/üstü, ilk tur), açık lan_down/uyarının son tur zamanında kapanması, `host_sleep` satırı, uyanış sonrası 30 sn aktif ölçüm yazılmaması ve sonra yeniden yazılması, kayıp penceresinin sıfırlanması; payload'da `uyku` alanı (kırpma, boş durum), `host_sleep`'in anlara ve genel duruma girmemesi; gizlilik taraması temiz.

## Görev 3 — Yapay zekâ cevabının güvenilirliği

### 3a. Bilgi anları sınıflandırmaya gitmez
- `report_payload`: seviyesi `bilgi` olan anlar (`main_reconnect` tanıları, `connection` olayları) `anlar`/`tek_satir_anlar`'dan çıkarılır, `toplam_an`'a sayılmaz; yerine `"ana_baglanti_degisimi": <main_reconnect tanı sayısı>` alanı yazılır (kısa biçim korur). Genel durum hesabı zaten bunları saymıyor; sonuç değişmemeli.
- Sınıflandırma, `MAX_MOMENTS` kesiminden önce yapılır; an kimlikleri ardışık kalır.
- SYSTEM_PROMPT'taki main_reconnect anlatımı yeni alana göre güncellenir.

### 3b. Cevapta uygulama tarafı düzeltmeler (`ai_client` / `reporter`)
Cevap doğrulandıktan sonra, an kimliğinin içerikteki katman/seviye bilgisiyle:
- Katmanı `host`, `nic` veya `route` olan ve seviyesi `sari` olan anların `guven` değeri `yuksek`/`orta` ise `dusuk`'a indirilir.
- Katmanı `route` olan anlarda `sebep == "oyun_sunucusu_yolu"` ise `belirsiz` yapılır (yol takibi referans sitelere gider).
- Bu düzeltmeler saklanan `response`'a yansır. İçerikte an bilgisi bulunamazsa dokunulmaz.

### 3c. Doğrulanamayan sayılar (yumuşak denetim, reddetmez)
- `ozet`, her `kanit` ve her not `metin`'indeki sayılar çıkarılır (`HH:MM` / `HH:MM:SS` saatleri ve `a12` gibi an kimlikleri hariç).
- İçerikteki (payload) tüm sayısal değerlerle karşılaştırılır: bir sayı, içerikteki bir değere |fark| ≤ max(0,5; değerin %5'i) yakınsa, ya da ×1000 / ÷1000 dönüşümüyle (sn↔ms) bu toleransla eşleşiyorsa doğrulanmış sayılır. İçerikteki metinlerin içindeki sayılar da (ör. `tek_satir_anlar`) havuza girer.
- Eşleşmeyenler, sırası korunup tekilleştirilerek saklanan `response`'a `"dogrulanmayan_sayilar": [..]` olarak eklenir (hiç yoksa alan eklenmez). Rapor yine kabul edilir.
- `bin/ag-izleyici rapor` çıktısı bu alan varsa "Doğrulanamayan sayılar: …" satırını gösterir.
- Örnek kabul testi: içerikte silence en kötü 75 iken "34 s" → doğrulanmayan; "2.8 s" ile içerikte 2770 → doğrulanmış; "42 ms" ile 41.6 → doğrulanmış.

### 3d. Talimat (SYSTEM_PROMPT, İngilizce)
Eklenecek kurallar (var olan üslupla, kısa):
- Use only numbers that appear in the payload; do not convert or invent values.
- A yellow or short moment on the computer, network card or route trace is not a cause of lag by itself; never claim it caused freezes unless the main connection was degraded at the same time.
- Route traces go to reference sites, not to the game server; never use `oyun_sunucusu_yolu` for them.
- Uyku cümlesi Görev 2'de eklendiyse tekrar edilmez.

### Testler
- 3a: bilgi anları çıkarılır ve sayılır; kimlikler ardışık; genel durum değişmez; kısa biçim alanı korur.
- 3b: sarı host anında yuksek→dusuk; kırmızı host anında değişmez; route + oyun_sunucusu_yolu → belirsiz; bilinmeyen an kimliğinde değişiklik yok.
- 3c: yukarıdaki üç örnek; saat ve an kimliği sayı sayılmaz; alan yokken eklenmez; CLI satırı.

## Düzeltme turu 1 (Görev 3 denetimi sonrası, denetleyici kararı)
Denetim gerçek DB'de ölçtü: 3c, 14 raporda hiçbir sayıyı işaretlemedi; 38'deki "34 s" de geçti. Sebep birimsiz karşılaştırma:
rapor 38'in havuzunda 466 değer var ve 1–100 arası tamsayıların çoğu bir değere yakın düşüyor (34 için ör. pencere örneğindeki silence_ms 34.0, yani model ms değerini "s" diye yazdı).
Karar: birim gözeten eşleme.
1. Metinde sayının hemen ardından birim gelirse (boşluklu ya da bitişik; büyük/küçük harf duyarsız):
   - saniye (`s`, `sec`, `secs`, `second(s)`, `sn`): yalnız saniye havuzuyla karşılaştırılır — anahtarı `_sn` ile biten ya da `sure_sn` olan değerler, `_ms` anahtarlı değerlerin ÷1000'i, içerik metinlerindeki `Nsn`/`N sn`, tek satırlık anlarda metrik adı `_ms` ile biten satırın `en_kotu=` değerinin ÷1000'i.
   - milisaniye (`ms`): `_ms` anahtarlı değerler, metrik adı `_ms` ile biten tek satırlık anın `en_kotu=` değeri, saniye havuzunun ×1000'i.
   - yüzde (`%`, `percent`): `_pct` anahtarlı değerler ve metrik adı `_pct` ile biten tek satırlık anın `en_kotu=` değeri.
   - dakika (`min`, `mins`, `minute(s)`, `dk`): `_dk` anahtarlı değerler, saniye havuzunun ÷60'ı, `oyun_acik_dk`.
2. Birimsiz sayılar tüm havuzla karşılaştırılır, ama ×1000/÷1000 serbestliği KALDIRILIR.
3. Tolerans aynı: |fark| ≤ max(0,5; değerin %5'i).
4. Binlik ayırıcı: virgülden (ya da noktadan) sonra tam 3 rakam geliyor ve ardından rakam yoksa, ve sayının tam kısmı 1–3 rakamsa binlik ayırıcı sayılır ("1,500" → 1500, "2,436" → 2436). "2,8" ve "2.8" ondalık kalır.
5. `ana_baglanti_degisimi` yalnız saat içinde BAŞLAYAN main_reconnect tanılarını sayar (önceki saatten taşan iki saatte sayılmasın).
6. Kabul: gerçekçi boyutta (pencere örnekleri olan) bir içerikle "34 s" testi; gerçek DB'deki id 33–47 raporlarına salt okunur uygulamada 38 için `[34]` çıkmalı, diğerlerinde çıkan her işaret raporda gerekçesiyle listelenmeli.
