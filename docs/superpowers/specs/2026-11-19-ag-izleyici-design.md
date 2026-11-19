# Aion 2 Ağ İzleyici: Tasarım Belgesi

Tarih: 2026-11-19. Durum: kullanıcı onayı bekliyor.

## Amaç ve neden

Kullanıcı Aion 2'yi (Global/Avrupa sunucusu, Steam + Proton, CachyOS Linux) oynuyor ve yaklaşık 2 haftadır lag, donma, anlık kopmalar yaşıyor. Cloudflare WARP deniyor. Lag'ın nereden geldiğini (kendi hattı mı, WARP mı, oyun sunucusu mu) ayırt etmek ve "şu an kötü" dediği anı veriyle yakalamak istiyor.

Bu sohbette elle yazılmış iki izleme betiği kullanıldı. İşe yaradı ama: bilgisayar yeniden başlayınca kayboluyorlar, arayüzleri yok, ayarlanamıyorlar ve kayıtları geçici klasörde duruyor. Hedef, bunları kullanıcının istediği zaman açıp kapatabileceği, grafik gösteren, kayıt tutan temiz bir uygulamaya dönüştürmek.

## Bu sohbette öğrenilen, plana girmesi gereken gerçekler

Kendi ölçümlerimiz (2026-11-18 ve 19, kullanıcının makinesi). Bunlar tasarımın gerekçesidir, plan yapan kişi bunları bilmelidir:

- **Ping (ICMP) yanıltıcıdır.** Oyunun ana bağlantı adresine (193.202.112.x) ping sabit yaklaşık 9 ms çıkarken, aynı adresin oyun portuna (13328) TCP bağlantı kurma süresi çoğu zaman 50-70 ms, arada 1-3 saniyelik sıçramalar gösterdi. Yalnızca ping gösteren bir araç bu sorunu kaçırır. Ana ölçüm gerçek bağlantı süresi olmalıdır.
- **Bazı oyun adresleri pinge hiç yanıt vermez** (ör. 216.107.254.84:443). Yine de TCP ile ölçülebilirler.
- **Oyunun bağlandığı adresler oturumdan oturuma değişir** (193.202.112.94, .167, .190, .236 gibi). Adresler elle sabitlenemez, çalışan oyunun bağlantılarından otomatik bulunmalıdır.
- **WARP'ın güvenlik duvarı** WARP açıkken ağ kartına doğrudan bağlanan (`ping -I eno1`) ölçümleri engeller. Ölçümler, oyunun kullandığı normal yoldan (varsayılan rota) geçmelidir. Ağ kartına özel bağlama yapılmamalıdır.
- **Normal (sağlıklı) değerler** WARP açıkken: oyun ana bağlantısı TCP yaklaşık 50-70 ms, oyun sunucusu (20.113.126.57:443) yaklaşık 75-90 ms, uzak servis (216.107.254.84:443) yaklaşık 320 ms, router yaklaşık 0,4 ms. Kötü anlarda 500 ms - 3 sn sıçramalar ve yanıtsız denemeler görüldü.
- **Çekirdek, oyunun açık TCP bağlantıları için kendi RTT ve yeniden gönderim değerlerini zaten tutar.** `ss -tinp` ile okunur, sunucuya hiçbir şey göndermez. Oyun açıkken ölçüldü (2026-11-19): ana bağlantı 193.202.112.94:13328 için `rtt:17.364/2.157` (ortalama/sapma, ms) ve `retrans:0/1`. Aynı anda aynı adrese elle yapılan TCP bağlantı denemelerinin süresi (50-70 ms) bundan farklı çıktı, sebebini bilmiyoruz. Bu değer çekirdeğin yumuşatılmış ortalamasıdır, kısa sıçramaları gizleyebilir.
- **Oyunun UDP soketleri var** (GameThread sürecinde bağlantısız/UNCONN UDP soketleri görüldü, 2026-11-19). Bu soketlerden gerçekten trafik aktığı ve hangi adreslere gittiği **bilinmiyor**. Şimdiye kadarki bütün bulgular yalnızca TCP'ye dayanıyor.
- **Kullanıcıyı oyundan koparan tek doğrulanmış olay:** WARP'ın oyun açıkken kapatılıp açılması. Oyunun 13328 portuna elle atılan birkaç TCP bağlantı denemesinin kopmaya yol açtığı görülmedi, ama güvenli olduğu da kanıtlanmadı.

## Hedefler

1. Oyunun ve ağın sağlığını etkileyen bağlantıları **ayrı ayrı**, canlı grafikle göstermek.
2. Her bağlantı için gerçek bağlantı süresi (ms), titreme (jitter) ve yanıtsız ölçüm oranı (paket kaybının gerçek bağlantılardaki karşılığı) göstermek. Ping isteğe bağlı ikinci bir çizgi olarak da gösterilebilir.
3. Kullanıcının belirlediği **eşikleri** aşan anları saatiyle birlikte bir **olay listesine** yazmak.
4. Ölçümleri ve olayları **SQLite** veritabanına kaydetmek, sonradan geriye bakılabilmesini sağlamak ve dışa aktarabilmek (paylaşmak için).
5. Kullanıcının istediği zaman açıp kapatabilmesi.

## Kullanıcının verdiği kararlar

- **Ekran düzeni "A" (şerit düzeni):** Her bağlantı alt alta bir şerit. Şeritte bağlantının adı ve adresi solda, anlık değer (ms) ve kayıp oranı ortada, kendi çizgi grafiği sağda durur. Eşik aşılan anlarda grafikte kırmızı dikey işaret çıkar. Üstte bir ayar çubuğu vardır: Başlat/Durdur düğmesi, ölçüm aralığı, süre penceresi (grafiğin kaç dakikalık geçmişi göstereceği) ve WARP durumu göstergesi.
- **Ölçüm aralığı ile grafik yenileme tek ayardır.** Her ölçümde grafik de yenilenir. Kullanıcı bu aralığı saniye cinsinden kendisi belirler.
- **Gösterilecek ölçüler:** gerçek bağlantı süresi, titreme, yanıtsız ölçüm oranı (paket kaybı), olay listesi, kaydetme. Kullanıcı bunların hepsini onayladı.
- **Eşikleri kullanıcı belirler.** Yalnızca ms için değil, paket kaybı için de, birden fazla değerle (kademe).
- **Kayıt basit bir SQL veritabanına yapılır.**
- **Uygulama doğrudan bilgisayarda çalışır** (Docker'da değil), arayüzü tarayıcıda açılır.
- **Plan, Opus 5.5 modeliyle çalışan bir alt ajan tarafından yazılır** (onaydan sonraki adım).

## Benim önerilerim (kullanıcı henüz onaylamadı, onay sırasında düzeltilebilir)

- **Oyunun kendi açık bağlantıları pasif ölçülsün:** Oyunun zaten açık olan TCP bağlantılarının gecikmesi (rtt, sapma) ve yeniden gönderim sayısı çekirdekten okunur (`ss -tinp` benzeri). Bu bağlantılara, özellikle ana bağlantı portuna (13328), düzenli yeni bağlantı denemesi **atılmaz**. Aktif ölçüm (TCP bağlantı süresi, UDP DNS) yalnızca oyunun dışındaki hedeflere (router, internet referansları, Discord, elle eklenenler) yapılır. Bu, kullanıcının "oyundan koparma" yasağına en güvenli yoldur. Kısa sıçramaların yumuşatma yüzünden kaçabileceği not edilmelidir.
- Ölçüm aralığı 1 ile 60 saniye arası seçilebilsin. Aktif ölçüm yapılan hedeflerde aşırı sık deneme atılmasın (alt sınır planlayıcıya bırakılmıştır, ama oyun sunucularını kapsayan hiçbir hedefte 2 sn'den sık olmasın).
- Eşikler üç ölçü için ayrı tanımlansın: gecikme (ms), paket kaybı (%), titreme (ms). Her ölçü için iki kademe olsun: sarı (dikkat) ve kırmızı (kötü). Varsayılanlar makul gelsin, kullanıcı arayüzden değiştirebilsin. Olay listesi kırmızı kademede olay yazsın, sarı kademe sadece renkle gösterilsin.
- İzlenecek bağlantılar: oyunun çalışırken bağlandığı adresler (otomatik bulunur), ev router'ı, bir internet referansı (ör. 1.1.1.1 ve 8.8.8.8 üzerinden UDP DNS ölçümü), Discord. Kullanıcı elle adres de ekleyebilsin.
- WARP durumu (bağlı/bağlı değil) üstte gösterilsin. Bu yalnızca okuma amaçlıdır.
- Dışa aktarma CSV olarak olsun.
- **Eşik kademeleri:** Her ölçü için hazır seçenekler (ör. gecikme için 100/200/500 ms, kayıp için %1/%5/%10) ve elle girilebilen özel değer olsun. Kullanıcının "farklı bir kaç değer" isteğini böyle yorumladım.
- **Olay kuralı:** Eşik aşıldığında olay açılır; ardışık aşan ölçümler tek bir olay olarak birleşir (başlangıç ve bitiş saati, en kötü değer). Her ölçüm için ayrı satır yazılmaz.
- **Saklama:** Ham ölçümler varsayılan olarak 7 gün, olaylar 90 gün saklansın. Süreler arayüzden değiştirilebilsin, eski kayıtlar otomatik temizlensin.
- **Geriye bakma (ilk sürüm):** Olay listesi tarih/saat aralığına göre filtrelenebilsin ve CSV'ye aktarılabilsin. Geçmiş bir saat aralığını şeritlerde grafik olarak yeniden açmak (zamanda gezinme) ilk sürümde **yok**. **Kullanıcı onayladı:** geçmişi genel olarak Claude değerlendirecek, bu yüzden arayüze iş yükü eklenmez.
- **Veritabanı Claude tarafından okunabilir olmalı:** Kullanıcı geçmişe bakmayı Claude'a bırakıyor. SQLite dosyası kalıcı ve bilinen bir klasörde (geçici klasörde değil) dursun, şeması sade ve belgelenmiş olsun (ölçümler, olaylar, hedefler, ayarlar) ki Claude sorgularla "00:56'da ne oldu", "WARP açıkken ve kapalıyken fark ne" gibi soruları cevaplayabilsin. Zaman damgaları yerel saatle okunabilir ya da açıkça saat dilimiyle saklanmalıdır.

## Hedef olmayanlar (şimdilik yapılmayacak)

- Docker'da çalıştırmak.
- Her bağlantının hangi ağ atlamalarından geçtiğini gösteren hop (traceroute) görünümü.
- İndirme/yükleme hızı ve bufferbloat ölçümü.
- Eşik aşılınca ses ya da masaüstü bildirimi.
- Bulut senkronizasyonu, uzaktan erişim, başkalarına paylaşım sunucusu.

## Yapılmaması gerekenler (başarısızlık sayılır)

- Yalnızca ping gösteren, gerçek bağlantı süresini ölçmeyen bir araç. Bu, bu sohbette gördüğümüz sorunu kaçırır.
- **Ağı veya WARP'ı değiştiren herhangi bir şey.** Uygulama yalnızca ölçer ve okur: WARP'ı bağlamaz/kapatmaz, rota, DNS, güvenlik duvarı ayarlarına dokunmaz. Kullanıcı daha önce bir testin oyundan kopmasına yol açtığını söyledi ve bunu açıkça yasakladı.
- Oyunun sunucusuna, özellikle ana bağlantı portuna (13328), düzenli yeni bağlantı denemesi atıp oyunun kendisini etkilemek ya da kötü niyetli tarama gibi görünmek. Oyunun kendi bağlantıları çekirdekten pasif okunmalıdır.
- Ağır bir izleme altyapısı (Grafana, Prometheus, ayrı veritabanı sunucusu) kurmak.
- Oyun açıkken bilgisayarı yavaşlatmak. Uygulama hafif olmalıdır.

## Kısıtlar

- Platform: CachyOS (Arch tabanlı) Linux, kullanıcı hesabı yetkisiyle çalışır (root gerekmez).
- Bilgisayarda Python 3.14 ve SQLite 3.54 hazır. Mümkünse ek kütüphane gerektirmeden ya da çok az bağımlılıkla yazılmalı.
- Arayüz tarayıcıda açılır, internet olmadan da çalışmalı (grafik kütüphanesi çevrimdışı gömülmeli, harici bir siteden yüklenmemeli).
- Arayüz dili Türkçe.
- Veriler yalnızca yerelde tutulur, dışarı gönderilmez.
- Kullanıcı kod okumuyor, yapılan işi sonucuyla bilmek istiyor. Kurulum ve kullanım adımları sade olmalı.
- Açıp kapatma: masaüstü kısayolu (veya benzeri tek tıkla başlatma) ile başlar, durdurulabilir. Bilgisayar açılınca kendiliğinden başlama (kalıcı servis) **ayrı bir isteğe bağlı adımdır** ve ancak kullanıcı onaylarsa kurulur.

## Yaklaşımlar

Üç yol değerlendirildi:

- **A, doğrudan bilgisayarda çalışan uygulama (seçildi):** Tek bir program, tek SQLite dosyası, arayüz tarayıcıda. Parça az, arıza sebebi bulması kolay.
- **B, Docker'da çalışan uygulama:** Aynı uygulama konteynerde. Oyunun bağlantılarını görebilmesi için bilgisayarın ağını ve süreçlerini paylaşan özel izinler gerekir, bu da izolasyon avantajını büyük ölçüde siler. Docker çalışmıyorsa izleme de çalışmaz. Elendi.
- **C, ölçüm bilgisayarda, arayüz ve veritabanı Docker'da:** İki parçayı yönetmek demek, ek fayda yok. Elendi.

Kullanıcı A'yı seçti. Gerekçe: daha basit, daha az arıza noktası, istenen açıp kapatma kolaylığını aynı şekilde sağlıyor. Docker'a taşımak ileride küçük bir iş olur.

## Başarı ölçütü

Kullanıcı oyunu oynarken uygulamayı açtığında: oyunun bağlandığı adresler kendiliğinden görünür, her biri kendi şeridinde canlı grafikle izlenir. "Şu an lag var" dediği anda hangi bağlantının eşiği aştığını görebilir. Sonradan "00:56'da ne oldu" diye baktığında olay listesinde o anı ve değerleri bulabilir.

## Plan yapana bırakılanlar

Web çatısı veya yerleşik sunucu seçimi, grafik kütüphanesi, veritabanı şeması, oyun bağlantılarını otomatik bulma yöntemi (bu sohbette `ss -tnp` ile "GameThread" süreç adı üzerinden bulundu, ama başka yöntem de olabilir), UDP ölçüm yöntemi, varsayılan eşik değerleri, klasör ve dosya yapısı, kısayolun nasıl kurulacağı, test stratejisi.

Planın içinde ayrıca bir **keşif görevi** bulunmalıdır: oyun açıkken, oyunun UDP soketlerinden gerçekten trafik akıp akmadığını ve hangi adreslere gittiğini (yalnızca okuyarak, trafiğe müdahale etmeden) belirlemek. UDP trafiği önemli çıkarsa ayrı bir ölçüm yolu gerekebilir; bunun ilk sürüme girmesi ya da "bilinen sınır" olarak belgelenip ertelenmesi kararı kullanıcıya aittir, plan bu noktada durup kullanıcıya sormalıdır.
