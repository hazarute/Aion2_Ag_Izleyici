# Ertelenen iyileştirmeler ve bilinen eksikler

Bu belge, geliştirme sırasında denetçilerin bulduğu ama bilinçli olarak sonraya bırakılan küçük işleri toplar. Hiçbiri uygulamanın güvenliğini ya da ölçüm doğruluğunu bozmaz; sırayla ele alınabilir. Tarih: 2026-11-20.

## Kullanıcıyı etkileyebilecekler (önce bunlara bakılmalı)

- **Oyun hedefleri hiç silinmez.** Oyunun dokunduğu her adres (özellikle sürekli değişen 443 numaralı portlu adresler) `targets` tablosunda kalır ve arayüzde şerit olarak listelenir; zamanla çoğalır. Güvenlik kuralı (oyun adreslerine aktif ölçüm yok) bu kayıtları bilmeye ihtiyaç duyar, bu yüzden satırlar silinmemeli; ama arayüzde yalnızca pencere içinde görülenler gösterilebilir.
- **Veritabanı boyutu.** Satır başına yaklaşık 108 bayt. 14 hedef, 2 sn aralık, 7 gün saklamada tahminen 450 MB. Temizlik satırları siler ama dosyayı küçültmez. Faz 2 ile birlikte README'de "Disk kullanımı" bölümü ve `docs/veritabani.md`'de yeniden üretilebilir hesap var.
- **Ölçümün başarısızlık nedeni kaydedilmiyor.** "ICMP izni yok", "ad çözülemedi" gibi nedenler veritabanına ve arayüze ulaşmaz; yalnızca "yanıt yok" görünür.
- **Varsayılan hedef oyun adresine çözülürse sessizce atlanır.** (Cloudflare/CloudFront adresleri örtüşürse.) Güvenlidir ama şerit "veri bekleniyor" der; açıklayıcı bir not yok.
- **CSV'de `=`, `+`, `-`, `@` ile başlayan metin hücrelerinin başına `'` konur** (hedef adı ve ayrıntı sütunları). Tablo programlarının formül sanmasını önler; sayılar etkilenmez. Analizde bu önek temizlenmeli.
- **Durdur → Başlat sonrası** bilinmeyen yaştaki ana soket 15 sn geçiş süresi alır (Görev 13 küçük bulgusu 1) ve aynı-adrese yeniden bağlanmada açık kırmızı olay geçiş süresi boyunca açık kalabilir (bulgu 2).
- **İki işlem aynı anda başlarsa** ikisi de veritabanı göçünü atlar (veri sağlam kalır, bir sonraki başlatmada göç eder). Önerilen düzeltme: işlem numaralı geçici yedek adı ve `os.link`.
- **Saat geri alınırsa** `/api/series` sorgusunun üst sınırı yok; çalışır ama gereksiz satır gönderir.

## Arayüz

- Başlat/Durdur çift tıklama koruması yoklamada sıfırlanabiliyordu (düzeltilen kısmı dışında kalan alt durum), `ApiError` olmayan her istisna "Uygulamaya ulaşılamıyor" şeridi gibi görünür, CSV 400 hatası kutuda görünmez, başarısız örnekler arasında tek geçerli örnek çizilmez, kademe yalnız renkle anlatılır, ulaşılamazken geri çekilme yok, açık ayar formu dışarıdan değişen ayarlara uymaz.
- Geçiş süresindeki (grace) şerit nötr renk ve ham ms değeri gösterir; "geçiş" etiketi yok.

## Kod yapısı

- `__main__.py` (≈560 satır) çalıştırma, süreç denetimi, sağlık ve otomatik başlatma komutlarını birleştiriyor; süreç denetimi ayrı bir dosyaya alınabilir.
- Tur başına tek veritabanı işlemi hedefi: `insert_measurements` ve `mark_seen` ayrı iki küçük işlem. Birleşik bir yöntem eklenebilir.
- Sayı türü denetimi üç yerde, `>= kırmızı` kuralı iki yerde tekrarlanıyor.
- Ana soket geçiş süresi için `restart` sonrası `_sockets_read_once` sıfırlanmalı.

## Belgelerde

- `docs/veritabani.md` örnek sorgu 5'i ikinci bir geçişin geçiş satırlarını da alabilir (`tier <> 'unknown'` süzgeci eklenmeli).
- README yeniden deneme cümlesi "bir sonraki girişte yeniden dener" gerçek makinede denenmedi.

## Önceki görevlerden kalan çok küçük işler

Görev 1: göreli `XDG_*` değeri kabul ediliyor. Görev 2: `measurements_between` için `page_size` doğrulanmıyor. Görev 3: `%arayüz` ekli yerel adres. Görev 5: kullanılmayan DNS hata dalı, firewall kaynaklı ping hatası "ICMP izni yok" diye görünür. Görev 6: çok büyük sayı için `OverflowError` (sunucuda 400'e çevrilir). Görev 7: DB hatasında bellek/veritabanı sırası. Görev 8: tek turda sıralı ad çözümü; eski router adresi gateway değişince güncellenmez. Görev 9: `Sec-Fetch-Site` iki kez gelirse yalnız ilki okunur. Görev 12: `' * ? [` karakterli klasör yolu systemd tarafından reddedilir (gerçek yolda yok).
