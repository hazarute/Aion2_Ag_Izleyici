# Aion 2 Ağ İzleyici — genişletme önerileri (taslak, 2026-11-20)

Durum: tartışılıyor, henüz hiçbiri onaylanmadı ve yapılmadı.
Sabit kural: oyun sunucularına hiçbir aktif ölçüm gönderilmez; her şey yalnızca dinleme/okumadır.

## Bugünkü sınır

Uygulama bugün görüyor: oyunun ana (13328) ve yan bağlantılarının gecikmesi, gecikme dalgalanması, yeniden gönderim (kayıp) sayısı, sunucudan son veri gelişinden bu yana geçen süre (`lastrcv_ms`), karakter değişiminde bağlantı yenilenmesi, ev ağı/internet/DNS/WARP durumu, tanı kayıtları (`diagnostics`).

Göremiyor: bağlantıdan akan veri miktarı, bilgisayar tarafı takılmaları (işlemci, ekran kartı, bellek, oyunun kendi donması), oyunun kare çizim süreleri, olası UDP trafiği (zindan, baskın, sesli sohbet).

## Öneriler (önem sırasıyla)

### Hızlı ve çok faydalı
1. **Lag anlarının belirlenmesi.** İlk öneri elle basılan bir "lag oldu" düğmesiydi. Kullanıcı bunu istemedi: lag anları uygulama tarafından otomatik bulunmalı (bkz. aşağıdaki "Karar notları").
2. **Veri akışı takibi.** Oyun bağlantısından saniyede ne kadar veri gidip geldiği ve sunucunun sustuğu anlar kaydedilir.
3. **Bilgisayar tarafı.** İşlemci, ekran kartı, bellek yükü ve oyun sürecinin takılıp takılmadığı kaydedilir. Ağ temizken yaşanan donmayı ayırt etmek için.
4. **Ağ kartı hataları.** Kablo/kart seviyesinde düşen veya bozuk paket sayaçları okunur.

### Orta büyüklükte
5. **Kare süresi kaydı.** Oyunun kare çizim süreleri kaydedilir (oyunun başlatma ayarına küçük bir ekleme gerekir). Oyun mu ağ mı ayrımında en kesin bilgi.
6. **Lag raporu sayfası.** Her lag anı için tek özet: o anda ev ağı, internet, WARP, sunucu, bilgisayar ne durumdaydı ve en olası sebep.
7. **Yol takibi.** Oyun sunucusuyla aynı bölgedeki (Frankfurt) tarafsız bir adrese giden yolun her durağı izlenir; sorun TurkNet'te mi yurtdışı çıkışında mı ayrılır. Oyun sunucusuna dokunulmaz.

### Büyük, yönetici yetkisi gerektirir
8. **Lag anında otomatik paket başlığı kaydı.** Son birkaç dakikanın paket başlıkları arka planda tutulur, lag anı yakalanınca saklanır.
9. **Zindan/baskın kontrolü.** Oyun UDP kullanmaya başlarsa uygulama bunu kendiliğinden fark eder.

## İlk önerilen sıra

Önce 1 (otomatik), 2, 3, 4; ardından 6. 5, 7, 8 ilk gruptan sonra belirsiz kalan bir şey olursa.

## Karar notları

- 2026-11-20: Kullanıcı soru-cevap istemiyor; teknik kararlar modele bırakıldı, kullanıcı sonuçtan haberdar edilecek.
- 2026-11-20: Elle "lag oldu" düğmesi reddedildi. Yerine: ağ sorunlarını kendisi anlayan ve takibini otomatik yapan bir sistem.
- 2026-11-20: Kullanıcının vizyonu: (1) ağla ilgili izlenebilen her veriyi izle, (2) her verinin sarı/kırmızı sınırlarını model belirlesin, (3) verileri düzenli aralıklarla ücretsiz bir yapay zekâ servisine (Google Gemini veya Groq) gönderip değerlendirme raporu al, (4) raporları veritabanına kaydet, (5) rapor sonuçlarına göre uygulama düzenli aralıklarla kendini iyileştirsin/revize etsin.
- Modelin değerlendirmesi (2026-11-20): 1-4 yapılabilir. 5 yalnızca sınırlı ve güvenli biçimde: yapay zekâ sabit güvenli aralıklar içinde eşik değişikliği önerir, uygulama bunu uygular ve kaydeder; kod değişikliği veya yeni ölçüm önerileri bir "öneri listesi"ne yazılır, model ile kullanıcı birlikte uygular. Oyun sunucusuna aktif ölçüm yasağı yapay zekânın değiştiremeyeceği sabit kuraldır.
- Kısıtlar: ücretsiz kotalar küçük ve sık değişiyor (Gemini Flash için günde ~20 isteğe düşürüldüğü bildirildi; Groq bazı modellerde günde ~1000 istek, üçüncü taraf kaynak); Gemini ücretsiz katmanında gönderilen verinin ürün geliştirmede kullanılabileceği ve insanlarca okunabileceği bildiriliyor; ham veri çok büyük olduğu için uygulama önce özet çıkarır, yapay zekâya yalnız özet gider; sayıları uygulama hesaplar, yapay zekâ yorumlar; adresler maskelenir.
- 2026-11-20 DÜZELTME (madde 5): Kullanıcı uygulamanın kendini otomatik değiştirmesini kastetmedi. Kastettiği: raporlar birikir, kullanıcı ile model (Claude Code oturumunda) düzenli aralıklarla raporları inceler ve uygulamayı birlikte geliştirir/günceller. Uygulama kendi ayarını veya kodunu kendiliğinden değiştirmez.
- 2026-11-20: Birden çok ücretsiz yapay zekâ servisi kullanılacak; biri kotasını doldurur veya hata verirse uygulama sıradakine geçer. Kullanıcının saydıkları: Groq, OpenRouter (ücretsiz modeller), Google Gemini; liste genişletilebilir. Araştırma (2026-11-20, web araması, ikincil kaynaklar ağırlıklı, kesin rakam için servis panelinden doğrulanmalı): OpenRouter ücretsiz modeller dakikada 20, günde 50 istek (ömür boyu en az 10$ yükleme yapılmışsa günde 1000); Groq model başına değişir, bazı modellerde günde ~1000 istek; Groq personeli müşteri verisiyle eğitim yapmadıklarını söylüyor, saklama süresi belgelerde çelişkili (sıfır saklama seçeneği var). OpenRouter ücretsiz modellerinde veri kullanımı modeli sunan şirkete göre değişir, doğrulanmadı.
- 2026-11-20: Tasarım belgesi yazıldı (`docs/superpowers/specs/2026-11-20-ai-degerlendirme-design.md`). Kullanıcı yol takibi (öneri 7) ve paket başlığı kaydının (öneri 8) da bu faza alınmasını istedi; belgeye eklendi.
- Dayanak ölçüm (gerçek veritabanı, salt okuma, 2026-11-19 21:05 – 2026-11-20 18:35 arası, ana bağlantı 13328): 13279 ölçümün %99.5'inde sunucudan son 1 saniye içinde veri gelmişti; 29 ölçümde sunucu en az 3 saniyedir susuyordu. Yani sunucu oyun sırasında neredeyse kesintisiz veri gönderiyor ve uzun susma, oyuncunun hissettiği donmanın güçlü bir otomatik işareti. Sorgu: `docs/veritabani.md` içindeki `v_measurements` görünümü üzerinden `target_kind='game' AND port=13328 AND lastrcv_ms IS NOT NULL` süzgeciyle.
