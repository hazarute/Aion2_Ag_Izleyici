# Aion 2 Ağ İzleyici

## Ne işe yarar

Aion 2 oynarken ağ bağlantının kalitesini canlı olarak gösterir: oyun sunucusuna gecikme, titreme ve paket kaybı, ayrıca ev router'ın ve internetin genel durumu. Donma veya kopma olduğunda sorunun oyunda, evde ya da internette olduğunu anlamana yardım eder ve bütün olayları kaydeder.

Uygulama yalnızca senin bilgisayarında çalışır. Ekran, tarayıcında `http://127.0.0.1:8765` adresinde açılır ve dışarıdan erişilemez.

## Kurulum

1. Bu klasörde bir terminal aç.
2. Şu komutu çalıştır:

   ```
   bash scripts/install.sh
   ```

Masaüstünde iki simge belirir: **Ağ İzleyici** (açar) ve **Ağ İzleyiciyi Kapat** (kapatır). Aynı kısayollar uygulama menüsüne de eklenir. Komut yalnızca senin kendi klasörlerine yazar, yönetici şifresi istemez ve istediğin kadar tekrar çalıştırılabilir.

KDE masaüstü simgeye ilk tıklamanda "güvenilir mi?" diye sorarsa **Çalıştır** (veya **Güven**) seçeneğini seç.

Bilgisayarında Python 3 yüklü olmalıdır (3.14 ile denendi); başka bir şey kurman gerekmez.

## Açma

Masaüstündeki **Ağ İzleyici** simgesine çift tıkla. Birkaç saniye içinde varsayılan tarayıcın kendiliğinden açılır ve ekran gelir. Ölçüm, uygulama açıldığı anda kendiliğinden başlar.

Uygulama zaten açıksa simgeye yeniden tıklamak ikinci bir kopya başlatmaz, yalnızca sayfayı tarayıcıda açar.

Sayfayı kendin açmak istersen adres: `http://127.0.0.1:8765`

Bir sorun olursa (örneğin bu port başka bir program tarafından kullanılıyorsa) bilgisayarında bildirim aracı varsa ekranda kısa bir bildirim görürsün; terminalden açtıysan mesaj terminale de yazılır. Ayrıntılar günlük dosyasındadır (aşağıda "Kayıtlar nerede" bölümüne bak).

Terminalden de kullanabilirsin: `bin/ag-izleyici start` açar, `bin/ag-izleyici stop` kapatır, `bin/ag-izleyici status` açık mı kapalı mı söyler.

## Kapama

İki yol var:

- Sayfadaki **Uygulamayı kapat** düğmesi (bir onay sorar).
- Masaüstündeki **Ağ İzleyiciyi Kapat** simgesi.

Tarayıcı sekmesini kapatmak uygulamayı kapatmaz; ölçüm ve kayıt arka planda devam eder. Sekmeyi yeniden açmak için **Ağ İzleyici** simgesine tıklaman yeter. Uygulama kapalıyken açık kalmış bir sayfada "Uygulamaya ulaşılamıyor" uyarısı görünür.

## Ölçmeyi duraklatma

Sayfanın üstündeki **Durdur** düğmesi ölçümü duraklatır; uygulama ve sayfa açık kalır, o ana kadarki kayıtlar silinmez. Aynı düğme bu sırada **Başlat** olur ve ölçümü sürdürür. Uygulamayı kapatıp yeniden açarsan ölçüm yine kendiliğinden başlar.

## Ekranda ne görürüm

Sayfanın üstünde ölçümü başlatan/durduran düğme, ölçüm aralığı (varsayılan 2 saniye), gösterilen süre penceresi (varsayılan 15 dakika), WARP durumu, **Ayarlar** ve **Uygulamayı kapat** düğmeleri bulunur.

Altında her bağlantı için bir **şerit** vardır. Şeritler şu sırayla dizilir: oyun bağlantıları (ana bağlantı en üstte), ev router'ın, internet referansları (Cloudflare ve Google DNS), Discord, sonra senin eklediğin hedefler. Her şeritte ad, adres, şu anki gecikme (ms), titreme ve paket kaybı ile son dakikaların grafiği görünür.

- **Renkler:** Şeridin arka planı son ölçüme göre değişir. Normalde sade kalır, **sarı** dikkat eşiğinin, **kırmızımsı** kötü eşiğin aşıldığını gösterir, **gri** "boşta" demektir (oyun bağlantısında o sırada trafik yok, değerler gerçeği yansıtmaz).
- **Grafik:** Mavi çizgi gecikme, mor çizgi titreme. Ölçümün yanıt vermediği anlarda çizgide boşluk kalır.
- **Kırmızı çizgi:** Grafikte dikey kırmızı çizgi, değerin kötü (kırmızı) eşiği aştığı anı işaretler.
- **Oyun şeritleri pasiftir:** Oyunun bağlantıları ölçülmez, yalnızca işletim sisteminin zaten tuttuğu bilgi okunur (şeritte "Pasif izleme" notu yazar). Oyun açılınca bu şeritler kendiliğinden belirir; oyun kapanınca bir süre sonra şerit soluklaşır ve "bağlantı yok" yazar.

Eşikleri (gecikme 100/200 ms, paket kaybı %1/%10, titreme 30/50 ms varsayılan) ve kayıtların saklanma süresini **Ayarlar** bölümünden değiştirebilir, kendi hedeflerini ekleyebilirsin.

Şeritlerin altındaki **Olay listesi**, eşiklerin aşıldığı anları ve WARP durum değişikliklerini tarih aralığıyla süzerek gösterir. **Olayları CSV indir** ve **Ölçümleri CSV indir** düğmeleri kayıtları tablo programında (Excel, LibreOffice) açılacak dosya olarak indirir.

## Kayıtlar nerede

Ölçümler ve olaylar tek bir veritabanı dosyasında tutulur:

`~/.local/share/aion2-ag-izleyici/izleyici.db`

Dosyanın içindeki tabloların anlamı `docs/veritabani.md` belgesinde anlatılır. Ölçümler varsayılan olarak 7 gün, olaylar 90 gün saklanır; eskiler kendiliğinden silinir.

Uygulamanın günlük dosyası ve çalışırken tuttuğu küçük süreç numarası dosyası `~/.local/state/aion2-ag-izleyici/` klasöründedir (bir sorun olursa `izleyici.log` dosyasına bak).

## Uygulama neye dokunmaz

Uygulama bilgisayarının ağ ayarlarını **değiştirmez**. Yalnızca okur: açık bağlantıları (`ss` komutu), WARP durumunu (`warp-cli status`) ve varsayılan ağ geçidini (sistemin `/proc` kayıtlarından). WARP'ı, rotayı, DNS'i ve güvenlik duvarını açıp kapatmaz, değiştirmez.

Oyun sunucularına **hiçbir bağlantı denemesi yapmaz**; oyun adreslerine ölçüm göndermez ve oyun açıkken oyunun adreslerini hedef olarak eklemene de izin vermez.

Kendisinin aktif olarak ölçtüğü yalnızca şu hedefler vardır: ev router'ın (ping), 1.1.1.1 ve 8.8.8.8 (DNS sorgusu), Discord (`gateway.discord.gg`) ve senin elle eklediğin hedefler.

## Bilinen sınırlar

- Oyun bağlantısının değerleri işletim sisteminin hesapladığı **yumuşatılmış ortalamadır**; çok kısa sıçramaları gizleyebilir. Bir anlık takılma şeritte görünmeyebilir.
- Eşikler bütün bağlantılar için ortaktır; oyun, router ve internet referansı aynı sarı/kırmızı sınırlarla değerlendirilir.
- Uygulama yalnızca oyunun TCP bağlantılarını ölçer; 2026-11-19'daki ölçümde oyunun sunucularıyla UDP trafiği görülmedi, ancak zindan, baskın veya sesli sohbet gibi durumlarda UDP kullanılıyorsa bu uygulama onu göremez.
- CSV dosyalarında bir metin hücresi (hedef adı veya ayrıntı) `=`, `+`, `-` veya `@` ile başlıyorsa, tablo programı onu formül sanmasın diye başına bir kesme işareti (`'`) konur. Sayılar olduğu gibi yazılır.
- Discord şeridi ve adla eklediğin hedefler, adı sistemin kendi DNS'iyle çözer; DNS'te bir sorun varsa bu şeritlerde "yanıt yok" olarak görünebilir. Router ve 1.1.1.1 / 8.8.8.8 şeritleri adresle ölçüldüğünden bundan etkilenmez.
- Router şeridi sistemin ping iznine bağlıdır; bilgisayarın buna izin vermiyorsa o şerit yanıt vermez.

## Kaldırma

Önce açıksa **Ağ İzleyiciyi Kapat** simgesiyle kapat, sonra bu klasörde şunu çalıştır:

```
bash scripts/uninstall.sh
```

Yalnızca masaüstündeki ve uygulama menüsündeki dört kısayol dosyası silinir. **Veritabanı kalır** (yeri komutun sonunda ekrana yazılır); istersen `~/.local/share/aion2-ag-izleyici/` klasörünü elle silebilirsin. Uygulamanın kendisini tamamen kaldırmak için bu proje klasörünü silmen yeter.
