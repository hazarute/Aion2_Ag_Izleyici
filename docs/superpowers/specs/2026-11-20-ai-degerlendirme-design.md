# Aion 2 Ağ İzleyici, Faz 2: Genişletilmiş veri toplama ve yapay zekâ değerlendirmesi — Tasarım Belgesi

Tarih: 2026-11-20. Durum: kullanıcı onayladı (2026-11-20).
İlgili: `docs/genisletme-onerileri.md` (tartışma notları), `docs/superpowers/specs/2026-11-19-ag-izleyici-design.md` (Faz 1 tasarımı), `docs/veritabani.md` (şema).

## Amaç ve neden

Kullanıcı Aion 2'de lag/donma yaşıyor ve sebebi (ev ağı, internet sağlayıcısı, WARP, oyun sunucusu/yolu, bilgisayar) ayırt etmek istiyor. Faz 1 uygulaması ölçüyor ve kaydediyor, ama kayıtları yorumlamak için kullanıcının lag saatini hatırlayıp Claude'a söylemesi gerekiyor. Kullanıcı elle işaretleme (düğme/kısayol) istemiyor.

Kullanıcının istediği sistem:
1. Ağla ilgili izlenebilen veriyi olabildiğince geniş izlemek.
2. Her ölçünün sarı/kırmızı sınırlarını modelin (Claude) belirlemesi.
3. Verileri düzenli aralıklarla ücretsiz bir yapay zekâ servisine gönderip değerlendirme raporu almak.
4. Raporları veritabanına kaydetmek.
5. Kullanıcı ile Claude'un düzenli aralıklarla raporları inceleyip uygulamayı birlikte geliştirmesi. **Uygulama kendi ayarını veya kodunu kendiliğinden değiştirmez** (kullanıcı 2026-11-20'de bunu açıkça düzeltti).
6. Birden çok ücretsiz servis kullanılması; biri kotasını doldurur veya hata verirse sıradakine geçilmesi (kullanıcının saydıkları: Groq, OpenRouter, Google Gemini).

Kullanıcı teknik kararları Claude'a bıraktı ve soru-cevap istemiyor; aşağıdaki "Claude'un kararları" bölümündekiler bu yetkiyle verildi ve onay sırasında düzeltilebilir.

## Bilinen gerçekler (plan yapan bilmeli)

- **Sunucu oyun sırasında neredeyse kesintisiz veri gönderiyor.** Gerçek veritabanı, salt okuma, 2026-11-19 21:05 – 2026-11-20 18:35, ana bağlantı (port 13328), `lastrcv_ms` dolu ölçümler: 13279 ölçümün %99.5'inde son 1 sn içinde veri gelmiş; 29 ölçümde sunucu en az 3 sn susmuş. Bu 29'un lag mı yükleme ekranı/karakter seçimi gibi normal durum mu olduğu bilinmiyor. Sorgu: `v_measurements` üzerinde `target_kind='game' AND port=13328 AND lastrcv_ms IS NOT NULL`.
- Oyun trafiği TCP; 2026-11-19 dinlemesinde oyun sunucularına UDP görülmedi (`docs/kesif/udp-kesif.md`).
- Kablolu ağ kartının adı `eno1` (2026-11-20, `ip -br link`). Ekran kartı NVIDIA RTX 4070 Ti, `nvidia-smi` kurulu. Çekirdek baskı (PSI) dosyaları `/proc/pressure/{cpu,io,memory,irq}` mevcut. `mangohud` ve `tcpdump` kurulu, `mtr`/`traceroute` kurulu değil.
- Mevcut uygulama oyun soketlerini `ss -tinpH` ile okuyor (`ss_parser.TcpSocketInfo`); bugün ayrıştırılan alanlar: rtt, rttvar, retrans, data_segs_out, segs_out, segs_in, lastrcv. `ss -ti` çıktısında başka alanlar da var (ör. bytes_received, bytes_acked, lastsnd, delivery_rate, minrtt); bunların bu çekirdekte oyun soketinde bulunduğu **oyun açıkken doğrulanmadı** — plan yapan, ilk görevde oyun açıkken bir `ss -tinpH` örneği alıp alan listesini kesinleştirmeli (salt okuma).
- Ücretsiz servis kotaları (2026-11-20 web araması, çoğu ikincil kaynak, sık değişiyor): Groq bazı modellerde günde ~1000 istek, dakikada ~8K token (ör. gpt-oss-120b, ikincil kaynak); OpenRouter `:free` modeller dakikada 20, günde 50 istek (ömür boyu ≥10$ yüklemede günde 1000); Gemini Flash ücretsiz kotası günde ~20 isteğe düştüğü bildiriliyor. Veri kullanımı: Gemini ücretsiz katmanında gönderilenler ürün geliştirmede kullanılabilir ve insanlarca okunabilir (ikincil kaynak); Groq personeli müşteri verisiyle eğitim yapmadıklarını söylüyor, saklama süresi belgelerde çelişkili; OpenRouter ücretsiz modellerinde modeli sunan şirkete bağlı, doğrulanmadı.

## Hedefler

1. **Yeni ölçümler** (hepsi pasif/okuma; oyun sunucusuna hiçbir paket gönderilmez):
   - Oyun bağlantıları: gelen/giden veri miktarı ve hızı, sunucu susma süresi (lastrcv) ve bizim tarafın susma süresi (lastsnd), en düşük gecikme (minrtt), teslim hızı — `ss` alan doğrulamasına bağlı.
   - Ağ kartı (`eno1` ve WARP arayüzü varsa o): düşen/hatalı paket sayaçlarının artışı (`/sys/class/net/*/statistics`).
   - Bilgisayar: işlemci, bellek ve disk baskısı (PSI), ekran kartı kullanımı/sıcaklığı/saat hızı (`nvidia-smi`, düşük sıklıkta), oyun sürecinin işlemci kullanımı ve durumu (`/proc/<pid>`).
2. **Sınır tablosu:** her ölçü için sarı/kırmızı sınırı ve katmana göre (ana bağlantı, yan bağlantı, router, internet, DNS) ayrı değerler.
3. **Saatlik değerlendirme:** her saat başı o saatin özeti ve sarı/kırmızı anların ayrıntılı pencereleri yapay zekâya gönderilir, cevap rapor olarak kaydedilir.
4. **Servis zinciri:** sıralı servis listesi; kota/hata/zaman aşımında sıradakine geçiş; hepsi başarısızsa özet kuyruğa alınır.
5. **Yol takibi** (kullanıcı 2026-11-20'de faza ekledi): internet yolunun her durağı (ev router'ı → internet sağlayıcısı → yurtdışı çıkışı → Frankfurt bölgesi) düzenli izlenir; her durağın gecikmesi ve yanıt kaybı kaydedilir. Böylece sorun TurkNet içinde mi, yurtdışı çıkışında mı, Avrupa tarafında mı ayrılır.
6. **Paket başlığı kaydı** (kullanıcı 2026-11-20'de faza ekledi): oyunun kullandığı arayüzde paketlerin yalnız başlıkları (kimden kime, ne zaman, ne büyüklükte, hangi TCP bayraklarıyla; içerik yok) sürekli dönen, boyutu sınırlı bir arabellekte tutulur. Kırmızı bir an yakalanınca o anın öncesi ve sonrası kalıcı olarak saklanır ve uygulama bu kayıttan sayılar çıkarır (paket arası en uzun boşluk, yeniden gönderimler, yinelenen onaylar, pencere sıfırlanması, bağlantı sıfırlama). Bu sayılar o anın değerlendirme içeriğine eklenir.
7. **İnceleme desteği:** raporlar ve rapordaki geliştirme notları Claude'un oturumda kolayca okuyabileceği biçimde saklanır ve belgelenir; arayüzde son raporun kısa özeti görünür.

## Hedef olmayanlar (bu fazda yok)

- Uygulamanın raporlara göre kendi ayarını/kodunu değiştirmesi.
- Kare süresi kaydı (MangoHud; oyunun başlatma ayarına dokunmayı gerektirir) ve ayrı bir UDP izleme yolu. Bunlar raporlar bir eksik gösterirse sonraki fazda ele alınır. (Paket başlığı kaydı UDP paketlerini de görür; oyun UDP kullanmaya başlarsa bu kayıtta görünür ve rapora "oyundan UDP trafiği görüldü" notu düşer.)
- Paket içeriğinin kaydı; paket kayıtlarının yapay zekâya gönderilmesi (yalnız çıkarılan sayılar gider).
- Ham ölçüm satırlarının tamamını yapay zekâya göndermek.
- Yeni arayüz sayfaları; tek eklenen bir "son değerlendirme" kutusudur.

## Yapılmaması gerekenler (başarısızlık sayılır)

- Oyun sunucularına (oyun süreci soketlerinin karşı adresleri) herhangi bir aktif ölçüm. Bu kural yapay zekâ çıktısından, ayarlardan veya servis cevaplarından etkilenemez.
- API anahtarlarının veritabanına, CSV'ye, günlük dosyalarına, rapora veya yapay zekâya gönderilen içeriğe yazılması.
- Yapay zekâya maskelenmemiş IP adresi, ev ağı adresi, kullanıcı adı veya klasör yolu gönderilmesi.
- Yapay zekâ cevabının çalıştırılması ya da ayara uygulanması (cevap yalnızca metin/veri olarak saklanır).
- Yapay zekâ çağrısının ölçüm döngüsünü bekletmesi veya yavaşlatması.
- Yol takibinin hedefi olarak oyun sunucusu adresi veya oyun süreci soketlerinin karşı adreslerinden biri kullanılması — "son duraktan önce durdurma" (TTL sınırı) biçiminde bile. Yol takibi yalnız tarafsız hedeflere yapılır.
- Paket kaydının tam paket içeriği tutması veya arabelleğin sınırsız büyümesi.
- Yönetici yetkisi gereken kurulum adımının kullanıcıya sorulmadan, ya da oyun açıkken yapılması. Ağ ayarlarına (WARP, rota, DNS, güvenlik duvarı) dokunulmaz.
- Mevcut Faz 1 davranışını ve testlerini bozmak; gerçek HOME/DB/systemctl'e testlerden dokunmak.

## Kısıtlar

- Python standart kütüphanesi (Faz 1 ile aynı; yeni bağımlılık yok). HTTPS çağrıları standart kütüphaneyle.
- Veritabanı değişiklikleri yalnızca ekleme (yeni tablo/sütun), Faz 1 göç düzeniyle; göç öncesi yedek alınır.
- Ücretsiz kotalar: günde en fazla 24 değerlendirme isteği (+ geçiş denemeleri). Tek istek dakikalık token sınırının altında kalmalı; hedef gönderilen içerik ≤ ~6000 token (tahmin; plan yapan gerçek bir örnekle ölçmeli).
- **Yol takibi yetkisi:** `tracepath` kurulu ve yönetici yetkisi istemiyor; uygulamanın kendi yetkisiz ICMP ölçümü de çalışıyor (`net.ipv4.ping_group_range` = `0 2147483647`, 2026-11-20). `mtr`/`traceroute` kurulu değil. Yol takibi yetki gerektirmeyen bir yolla yapılmalı.
- **WARP etkisi:** WARP açıkken yol tünelin içinden geçer ve ara duraklar görünmeyebilir; yol takibi kaydına o anki WARP durumu yazılır ve rapor bunu hesaba katar. (2026-11-20 itibarıyla WARP kapalı.)
- **Paket kaydı yetkisi:** `tcpdump` kurulu (4.99.7) ama yetkisi yok (`getcap` boş); paket yakalamak yönetici yetkisi ister. Bu yüzden paket kaydı uygulamadan ayrı, tek seferlik `sudo` ile kurulan küçük bir sistem servisi olarak çalışır; kayıt dosyaları kullanıcıya ait klasöre, kullanıcının okuyabileceği izinle yazılır; uygulamanın kendisi yetkisiz kalır. Kurulum ayrı bir komutla yapılır, kullanıcıdan açık onay alınır, oyun kapalıyken yapılır ve tek komutla geri alınabilir. Servis kurulu değilse uygulama paket kaydı olmadan normal çalışır ve raporda "paket kaydı yok" yazar.
- **Paket kaydı boyutu:** yalnız başlık (küçük yakalama boyu), dönen arabellek toplam üst sınırı ve saklanan kırmızı an kayıtları için ayrı üst sınır (en eskisi silinir). Değerleri plan yapan belirler; varsayılan toplam disk kullanımı 1 GB'ı geçmemeli.
- Veritabanı boyutu Faz 1'de 7 günde ~450 MB tahmin ediliyordu; yeni ölçümler bunu artırır. Yeni ölçümler ayrı, seyrek (ör. 10 sn) tabloda tutulmalı; plan yapan tahmini yeniden hesaplamalı.

## Yaklaşımlar

- **A — Saatlik özet + sorunlu anların pencereleri (seçilen).** Her saat: genel istatistikler (tüm saat) + her sarı/kırmızı anın 1 dk öncesi/sonrası tüm katmanların sıkıştırılmış verisi + son 24 saatin kısa karşılaştırması. Normal durumla sorunlu anı karşılaştırma imkânı verir, kotaya sığar.
- **B — Ham verinin tamamı.** Saatte binlerce satır; ücretsiz kotalara ve token sınırına sığmaz, yapay zekâ ham sayılarda hesap hatası yapar. Elendi.
- **C — Yalnız sorun anında anlık gönderim.** Sorunlu saatlerde onlarca istek, kota hızla biter; "normal hâl" görülmediği için karşılaştırma yapılamaz. Elendi.
- **Not — yerel model (bilgisayarda çalışan yapay zekâ).** Kota ve gizlilik sorunu yok, ama ekran kartını oyunla paylaşır ve ölçmeye çalıştığımız takılmayı kendisi yaratabilir. Bu fazda yok; istenirse yalnız oyun kapalıyken çalışan son yedek olarak eklenebilir.

Kullanıcı A'yı ("1 saat arayla sarı/kırmızı anların tüm ağ verileri") kendi önerisi olarak tarif etti; genel saatlik özet ve 24 saat karşılaştırması Claude'un eklemesi.

## Claude'un kararları (kullanıcı yetki verdi, onayda düzeltilebilir)

### Gönderilecek içerik (saatlik)

1. **Saat özeti:** oyun açık kaldığı süre, WARP durumu/değişimleri; her katman ve ölçü için ortanca, %95'lik değer, en kötü değer, sarı ve kırmızıda geçen süre yüzdesi. Sayıları uygulama hesaplar.
2. **Sorunlu anlar:** o saatte açılan her sarı/kırmızı an (ve Faz 1 `diagnostics` kayıtları). Her biri için anın 60 sn öncesi ile 60 sn sonrası arası, tüm katmanların 10 sn dilimlerle özetlenmiş değerleri. Çok an varsa en kötü 5'i tam pencereyle, kalanlar tek satırla.
   Her sorunlu ana, varsa o anın en yakın yol takibi sonucu (durak başına gecikme/kayıp, sorunun hangi durakta başladığı) ve paket kaydından çıkarılan sayılar eklenir.
3. **Bağlam:** son 24 saatin katman ortancaları ve önceki raporların tek cümlelik sonuçları; geçerli sınır tablosu.
4. **Maskeleme:** adresler etiketle değiştirilir ("ana sunucu A", "yan sunucu 2", "router", "internet DNS 1"); etiketler oturum içinde tutarlıdır.
5. **Atlama:** saatin tamamında oyun kapalıysa ve hiç sarı/kırmızı yoksa istek gönderilmez; saat "sessiz" olarak kaydedilir.

### İstenen cevap (yapılandırılmış, JSON)

- Genel durum: iyi / dikkat / kötü ve 2-3 cümlelik sade özet (2026-11-21'den beri talimat ve rapor metni İngilizce; ücretsiz modeller İngilizceyi daha güvenilir izliyor).
- Her sorunlu an için: en olası sebep (ev ağı, internet sağlayıcı, WARP, oyun sunucusu/yolu, bilgisayar, belirsiz), güven (düşük/orta/yüksek), dayandığı kanıt.
- Geliştirme notları: eksik görülen ölçüm, yanlış alarm şüphesi olan sınır, sınır önerisi (yalnız öneri).
- Geçersiz JSON veya alan eksikse cevap "geçersiz" sayılır ve zincirdeki sonraki servis denenir.

### Servis zinciri

- Varsayılan sıra: OpenRouter (`:free` modeller) → Groq → Google Gemini (2026-11-21 kullanıcı kararıyla değişti; önce Groq ilkti). Groq'a özet `max_input_tokens` 5000 sınırına kısaltılarak gider: tam özet ~9000 token, Groq ücretsiz katmanı dakikada 8000 token kabul ediyor (HTTP 413 ölçüldü). Sıra, servis başına model adı ve zaman aşımı ayar dosyasından değiştirilebilir; anahtarı olmayan servis atlanır.
- Sıradakine geçme nedenleri: kota/hız sınırı cevabı, sunucu hatası, zaman aşımı, geçersiz cevap.
- Hepsi başarısızsa saat özeti "bekliyor" durumunda saklanır, sonraki saatlerde yeniden denenir; 24 saatten eski bekleyenler "değerlendirilemedi" olur.
- Her denemede kaydedilir: servis, model, sonuç, süre, kullanılan token (servis bildiriyorsa), servisin bildirdiği kalan kota (başlıklarda varsa).
- API anahtarları kullanıcının yapılandırma klasöründe yalnız kullanıcının okuyabildiği (600) bir dosyada durur.

### Yol takibi

- Hedefler: (1) Frankfurt bölgesinde bulunan, oyunla ilgisiz, tek konumlu (anycast olmayan) bir ya da iki tarafsız adres; (2) karşılaştırma için Türkiye içi tarafsız bir adres. Seçimi plan yapan yapar ve belgeye gerekçesiyle yazar; seçilen adres oyun adresleri listesinde görülürse kullanılmaz (Faz 1'deki "oyun adresine çözülürse atla" kuralı).
- Sıklık: normalde 5 dakikada bir; kırmızı bir an açılınca ek bir takip (en fazla dakikada bir). Her takip durak başına birkaç deneme gönderir; toplam trafik çok düşüktür.
- Kaydedilen: zaman, WARP durumu, hedef, her durağın adresi, gecikmesi ve yanıt kaybı. Durak adresleri yapay zekâya etiketle gider ("durak 3 — internet sağlayıcı", "durak 7 — yurtdışı"); etiketleme için adresin hangi ağa ait olduğu yerelde bilinen aralıklarla veya ilk durakların konumuyla belirlenir (plan yapan yöntemi seçer, dışarıya sorgu atılmaz).
- Ara durakların yanıt vermemesi tek başına sorun sayılmaz (birçok yönlendirici bu denemelere bilerek yanıt vermez); sorun, bir duraktan itibaren sonraki tüm duraklarda gecikme/kayıp artmasıdır.

### Paket başlığı kaydı

- Ayrı sistem servisi `tcpdump` ile oyunun kullandığı arayüzü (WARP açıksa onun arayüzü, kapalıysa `eno1`) dinler; yalnız TCP ve UDP başlıkları, dönen dosyalara.
- Uygulama kırmızı an açıldığında anın 60 sn öncesi–60 sn sonrasını kapsayan dosyaları "saklanan" klasörüne kopyalar ve kendi içinde çözümler (standart kütüphane ile pcap okuma).
- Oyun dışı trafik (tarayıcı, Discord) de kayda girer; çözümleme oyun bağlantılarını o anki oyun soket listesinden süzer, ayrıca "aynı anda diğer trafik ne durumdaydı" sayısını da çıkarır (ör. büyük indirme sürerken lag).
- Paket kayıtları yerelde kalır; 7 gün sonra silinir (ölçümlerle aynı süre).

### Sınır tablosu (başlangıç önerisi)

Bu değerler başlangıç önerisidir; ilk inceleme oturumunda biriken veriyle yeniden ayarlanır. Gerçek ölçüme dayanan satırlar kaynağıyla işaretlidir.

| Ölçü | Katman | Sarı | Kırmızı | Dayanak |
|---|---|---|---|---|
| Gecikme (çekirdek rtt) | Ana oyun bağlantısı | 80 ms | 150 ms | Faz 1 belgesi: sağlıklı ~17 ms (2026-11-19); bellek notu: ortanca ~24 ms |
| Gecikme | Router | 5 ms | 20 ms | Faz 1 belgesi: ~0,4 ms |
| Gecikme | İnternet/DNS hedefleri | 60 ms | 150 ms | öneri |
| Sunucu susması (lastrcv) | Ana oyun bağlantısı | 1,5 sn | 3 sn | %99.5'i ≤1 sn (yukarıdaki ölçüm) |
| Dalgalanma (rttvar/jitter) | Tümü | 30 ms | 50 ms | Faz 1 varsayılanı |
| Kayıp/yeniden gönderim | Tümü | %1 | %10 | Faz 1 varsayılanı |
| Ağ kartı düşen/hatalı paket | eno1 | dakikada >0 | dakikada >10 | öneri |
| İşlemci baskısı (PSI some avg10) | Bilgisayar | %20 | %50 | öneri |
| Bellek baskısı (PSI some avg10) | Bilgisayar | %5 | %20 | öneri |
| Disk baskısı (PSI some avg10) | Bilgisayar | %20 | %50 | öneri |
| Ekran kartı sıcaklığı | Bilgisayar | 80 °C | 88 °C | öneri |
| Durak gecikmesi artışı (kendi normaline göre) | Yol takibi | +30 ms | +80 ms | öneri |
| Durak yanıt kaybı (sonraki tüm duraklarda sürüyorsa) | Yol takibi | %5 | %20 | öneri |
| Oyun bağlantısında paket arası boşluk | Paket kaydı | 1,5 sn | 3 sn | sunucu susmasıyla aynı dayanak |

Faz 1'deki tek global eşik (gecikme 100/200 ms vb.) yan oyun bağlantıları ve elle eklenen hedefler için korunur; plan yapan katman eşiklerinin Faz 1 olay mantığıyla (`events`) nasıl birleşeceğini belirler. Karakter değişimi geçiş süresi (grace) Faz 1'deki gibi sorunlu an sayılmaz.

### Saklama ve görünüm

- Yeni tablolar: genişletilmiş ölçümler, değerlendirme raporları (saat aralığı, gönderilen içerik, cevap, durum, servis), servis denemeleri. Raporlar olaylar gibi 90 gün saklanır.
- `docs/veritabani.md`'ye yeni tablolar ve inceleme oturumu için hazır sorgular eklenir (son N raporun geliştirme notları, sebebe göre dağılım).
- `bin/ag-izleyici rapor` komutu son raporları ve birikmiş geliştirme notlarını düz metin yazar (inceleme oturumunda kullanılmak üzere).
- Arayüzde "Son değerlendirme" kutusu: saat, genel durum rengi, kısa özet, cevap veren servis; hiç anahtar yoksa "değerlendirme kapalı" notu.

## Başarı ölçütü

- Oyun açıkken bir saat boyunca yeni ölçümler veritabanına yazılıyor, oyun sunucusuna aktif bir şey gönderilmiyor (testle ve gerçek çalışmada doğrulanır).
- Saat başında bir rapor kaydediliyor; ilk servis kapatıldığında/kota hatası taklit edildiğinde ikinci servis cevap veriyor; hiçbiri yokken özet kuyruğa giriyor.
- Gönderilen içerikte hiçbir gerçek IP adresi veya anahtar yok (testle doğrulanır).
- Yol takibi 5 dakikada bir kaydediliyor; hedefleri arasında hiçbir oyun adresi yok (testle doğrulanır).
- Paket kaydı servisi kuruluyken bir kırmızı an saklanan kaydı ve çıkarılmış sayıları üretiyor; servis kurulu değilken uygulama hatasız çalışıyor; kaldırma komutu servisi ve yetkileri tamamen geri alıyor; toplam paket kaydı disk kullanımı üst sınırı aşmıyor.
- Claude, bir inceleme oturumunda yalnız `bin/ag-izleyici rapor` ve belgelenmiş sorgularla "son 3 günde lag'lerin sebebi ne" sorusunu cevaplayabiliyor.

## Plan yapana bırakılanlar

- `ss` alanlarının oyun açıkken doğrulanması ve hangilerinin ayrıştırılacağı.
- Yeni ölçümlerin sıklığı (ör. ağ kartı ve PSI 2 sn, `nvidia-smi` 10 sn) ve tablo yapısı; boyut tahmini.
- Her servis için ücretsiz model adı seçimi ve istek biçimi; kota bilgisinin cevaptan okunması.
- Saatlik işin zamanlaması (ölçüm döngüsünü engellemeden), uygulama kapalıyken geçen saatlerin ne olacağı.
- Gönderilen içeriğin gerçek token ölçümü ve 6000 sınırına sığdırma kuralı.
- Kullanıcıya API anahtarı alma adımlarının README'ye yazılması (sade dille).
- Yol takibinin yetkisiz yöntemi (`tracepath` çağırmak ya da yetkisiz ICMP ile kendi uygulaması) ve tarafsız hedeflerin seçimi.
- Paket kaydı servisinin biçimi (systemd sistem servisi önerilir), kurulum/kaldırma komutları, dönen dosya boyutları, oyunun hangi arayüzü kullandığının servis tarafından nasıl izleneceği (WARP açılıp kapanınca), pcap çözümleme ayrıntıları.
- İş sırası önerisi: önce yetki gerektirmeyen parçalar (yeni ölçümler, yol takibi, yapay zekâ zinciri), en son paket kaydı; böylece sudo adımı hazır olmadan sistem çalışır durumda olur.
