# Aion 2 Ağ İzleyici

## Ne işe yarar

Aion 2 oynarken ağ bağlantının kalitesini canlı olarak gösterir: oyun sunucusuna gecikme (verinin gidip gelmesi için geçen süre), titreme (gecikmenin dalgalanması) ve paket kaybı (yolda kaybolan veri parçaları), ayrıca ev router'ın ve internetin genel durumu. Donma veya kopma olduğunda sorunun oyunda, evde ya da internette olduğunu anlamana yardım eder ve bütün olayları kaydeder.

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

Bir sorun olursa (örneğin bu port (bilgisayarın bir programa ayırdığı numaralı kapı) başka bir program tarafından kullanılıyorsa) bilgisayarında bildirim aracı varsa ekranda kısa bir bildirim görürsün; terminalden açtıysan mesaj terminale de yazılır. Port başka bir programa aitse bildirim ve terminal mesajı dışında hiçbir günlük dosyasına bir şey yazılmaz. Diğer başlatma sorunlarının ayrıntıları günlük dosyalarındadır: açılış sırasındaki hatalar `izleyici-baslatma.log`, uygulamanın çalışırken yazdığı notlar `izleyici.log` dosyasındadır; ikisi de `~/.local/state/aion2-ag-izleyici/` klasöründedir (aşağıda "Kayıtlar nerede" bölümüne bak).

Terminalden de kullanabilirsin: `bin/ag-izleyici start` açar, `bin/ag-izleyici stop` kapatır, `bin/ag-izleyici status` açık mı kapalı mı söyler.

## Kapama

İki yol var:

- Sayfadaki **Uygulamayı kapat** düğmesi (bir onay sorar).
- Masaüstündeki **Ağ İzleyiciyi Kapat** simgesi.

Tarayıcı sekmesini kapatmak uygulamayı kapatmaz; ölçüm ve kayıt arka planda devam eder. Sekmeyi yeniden açmak için **Ağ İzleyici** simgesine tıklaman yeter. Uygulama kapalıyken açık kalmış bir sayfada "Uygulamaya ulaşılamıyor" uyarısı görünür.

## Açılışta otomatik başlatma

İstersen Ağ İzleyici, bilgisayarına her giriş yaptığında kendiliğinden başlar. Bu özellik varsayılan olarak **kapalıdır**; sen açmadıkça hiçbir şey değişmez.

Açıkken, giriş yaptıktan kısa süre sonra uygulama arka planda çalışmaya başlar ve ölçüme devam eder; tarayıcı kendiliğinden açılmaz. Ekranı görmek için her zamanki gibi masaüstündeki **Ağ İzleyici** simgesine tıkla: uygulama zaten çalıştığı için ikinci bir kopya başlatılmaz, yalnızca sayfa açılır.

**Sayfadan açıp kapatma:** Sayfanın üstündeki **Ayarlar** → **Açılış** bölümündeki "Bilgisayara girişte Ağ İzleyici kendiliğinden başlasın" kutusunu işaretle ya da işaretini kaldır. Kutunun altında durum (**Açık** veya **Kapalı**) görünür. Değişiklik hemen uygulanır; **Kaydet** düğmesine basman gerekmez.

**Komutla açıp kapatma** (aynı işi yapar):

```
bash scripts/enable-autostart.sh
bash scripts/disable-autostart.sh
```

Durumu terminalden görmek için: `bin/ag-izleyici autostart status`

Bilmen gerekenler:

- **Kapatmak çalışan uygulamayı durdurmaz.** Yalnızca bir sonraki girişte kendiliğinden başlamasını engeller. Açmak da uygulamayı o an başlatmaz; ilk başlangıç bir sonraki girişte olur.
- **Uygulamayı kapat** düğmesi veya **Ağ İzleyiciyi Kapat** simgesi ile kapattığında sistem uygulamayı yeniden başlatmaz. Sistemin giriş sırasında kendisinin başlattığı kopya beklenmedik bir hatayla durursa 10 saniye sonra yeniden açılır; ama en çok 5 dakikada 5 kez dener. Bu denemelerde de başlamazsa (örneğin 8765 portu başka bir program tarafından kullanılıyorsa ya da proje klasörünü taşıdıysan veya sildiysen) sistem vazgeçer ve uygulama kapalı kalır; bir sonraki girişte sistem yeniden dener. Bu arada uygulamayı masaüstündeki **Ağ İzleyici** simgesiyle elle açabilirsin. Masaüstü simgesiyle açtığın kopya hatayla durursa yeniden açılmaz.
- Başlatma hatalarının nedeni `~/.local/state/aion2-ag-izleyici/izleyici.log` dosyasında yazar (port doluysa orada görürsün). Proje klasörü taşınmış ya da silinmişse uygulama hiç çalışamadığı için bu dosyaya bir şey yazılmaz.
- Açmak yönetici şifresi istemez. Özellik systemd (Linux'un arka plan programlarını başlatıp yöneten bölümü) üzerinden, yalnızca senin kullanıcı hesabına ait kısmıyla çalışır ve başka kullanıcıları etkilemez.
- Uygulama bunun için servis dosyasını yazar: `~/.config/systemd/user/aion2-ag-izleyici.service` (hangi programın giriş sırasında başlayacağını söyler). Açınca aynı `~/.config/systemd/user/` alanında, `default.target.wants` klasöründe küçük bir bağlantı kaydı da oluşur; kapatınca ikisi de silinir. Servis dosyası bu proje klasörünün yolunu içerir: klasörü başka bir yere taşırsan özelliği bir kez kapatıp yeniden aç. Klasör yolunda çift tırnak (`"`) veya ters bölü (`\`) karakteri varsa özellik açılamaz; klasörün adını değiştirmen gerekir.
- Bilgisayarında systemd yoksa kutu devre dışı kalır ve "Bu bilgisayarda otomatik başlatma kullanılamıyor (systemd bulunamadı)." yazar.

## Ölçmeyi duraklatma

Sayfanın üstündeki **Durdur** düğmesi ölçümü duraklatır; uygulama ve sayfa açık kalır, o ana kadarki kayıtlar silinmez. Aynı düğme bu sırada **Başlat** olur ve ölçümü sürdürür. Uygulamayı kapatıp yeniden açarsan ölçüm yine kendiliğinden başlar.

## Ekranda ne görürüm

Sayfanın üstünde ölçümü başlatan/durduran düğme, ölçüm aralığı (varsayılan 2 saniye), gösterilen süre penceresi (varsayılan 15 dakika), WARP (Cloudflare'in bağlantı hizmeti) durumu, **Ayarlar** ve **Uygulamayı kapat** düğmeleri bulunur.

Altında her bağlantı için bir **şerit** vardır. Şeritler şu sırayla dizilir: oyun bağlantıları (ana bağlantı en üstte), ev router'ın, internet referansları (Cloudflare ve Google DNS), Discord, sonra senin eklediğin hedefler. Her şeritte ad, adres, şu anki gecikme (ms), titreme ve paket kaybı ile son dakikaların grafiği görünür.

- **Renkler:** Şeridin arka planı son ölçüme göre değişir. Normalde sade kalır, **sarı** dikkat eşiğinin, **kırmızımsı** kötü eşiğin aşıldığını gösterir, **gri** "boşta" demektir (oyun bağlantısında o sırada trafik yok, değerler gerçeği yansıtmaz).
- **Grafik:** Mavi çizgi gecikme, mor çizgi titreme. Ölçümün yanıt vermediği anlarda çizgide boşluk kalır.
- **Kırmızı çizgi:** Grafikte dikey kırmızı çizgi, değerin kötü (kırmızı) eşiği aştığı anı işaretler.
- **Oyun şeritleri pasiftir:** Oyunun bağlantıları ölçülmez, yalnızca işletim sisteminin zaten tuttuğu bilgi okunur (şeritte "Pasif izleme" notu yazar). Oyun açılınca bu şeritler kendiliğinden belirir; bir bağlantı bitince şerit yaklaşık 30 saniye sonra soluklaşır ve "bağlantı yok" yazar, yaklaşık 2 dakika sonra da ekrandan kalkar (ölçüm aralığı uzunsa bu süreler de uzar). Ölçüm durdurulmuşken şeritler ekranda kalır. Kayıtlar silinmez; olay listesi ve CSV'ler etkilenmez.

Eşikleri (gecikme 100/200 ms, paket kaybı %1/%10, titreme 30/50 ms varsayılan) ve kayıtların saklanma süresini **Ayarlar** bölümünden değiştirebilir, kendi hedeflerini ekleyebilirsin.

Şeritlerin altındaki **Olay listesi**, eşiklerin aşıldığı anları ve WARP durum değişikliklerini tarih aralığıyla süzerek gösterir. **Olayları CSV indir** ve **Ölçümleri CSV indir** düğmeleri kayıtları CSV (Excel veya LibreOffice'te açılan basit tablo dosyası) olarak indirir. Olay listesinde ve olay CSV'sinde her olayın hedef adının yanında adresi de (`adres` sütunu) bulunur; böylece aynı adı taşıyan birden çok oyun bağlantısı birbirinden ayırt edilir. Tarih aralığını seçip **Filtrele**'ye basarsan ve **Bitiş** geçmişte kalıyorsa liste o aralıkta sabit kalır (ekranda bir ipucu çıkar); yeni olayları görmek için **Son 24 saate dön** düğmesine bas.

## Kayıtlar nerede

Ölçümler ve olaylar tek bir veritabanı dosyasında tutulur:

`~/.local/share/aion2-ag-izleyici/izleyici.db`

Dosyanın içindeki tabloların anlamı `docs/veritabani.md` belgesinde anlatılır. Ölçümler varsayılan olarak 7 gün, olaylar 90 gün saklanır; eskiler kendiliğinden silinir.

Uygulama ayrıca bir tanı günlüğü tutar: ağ sorunlarının deseni (ne zaman başladı, ne zaman bitti, WARP durumu neydi) arayüzde görünmez, yalnızca aynı veritabanındaki `diagnostics` tablosunda durur; tanı satırları olaylarla aynı süre (90 gün) saklanır. Oyunun ana bağlantısı yeni bir sokete geçtiğinde yeni bağlantının ilk 15 saniyesi kaydedilir ama kötü sayılmaz ve olay üretmez; çünkü yeni soketin ölçüm değerleri bu sürede güvenilir değildir. Uygulamanın yeni sürümü eski veritabanını ilk açışında yanına `izleyici.db.v1-yedek` adıyla bir yedek kopya alır.

Uygulamanın günlük dosyası (uygulamanın tuttuğu not defteri) ve çalışırken tuttuğu küçük süreç numarası dosyası `~/.local/state/aion2-ag-izleyici/` klasöründedir. Bir sorun olursa iki dosyaya bak: `izleyici-baslatma.log` son açılış denemesinin hata mesajlarını tutar (her açılışta sıfırlanır), `izleyici.log` uygulamanın çalışırken yazdığı notları ve hataları tutar.

### Yapay zekâ servisi ayarı (anahtar dosyası)

Saatlik değerlendirme için ücretsiz yapay zekâ servisleri sırayla denenir; biri kota, zaman aşımı veya hata verirse sıradakine geçilir. Servis listesi ve API anahtarları (servislere girişte kullanılan gizli şifre) yalnızca şu dosyada durur ve dosya izni 600 olmalıdır (yalnız sen okuyabilirsin):

`~/.config/aion2-ag-izleyici/ai.json`

```json
{
  "providers": [
    {"name": "groq", "base_url": "https://api.groq.com/openai/v1",
     "model": "openai/gpt-oss-120b", "api_key": "", "timeout_s": 60},
    {"name": "openrouter", "base_url": "https://openrouter.ai/api/v1",
     "model": "openrouter/free", "api_key": "", "timeout_s": 60},
    {"name": "gemini", "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
     "model": "gemini-3.8-flash", "api_key": "", "timeout_s": 60}
  ]
}
```

Liste sırası, servislerin deneme sırasıdır. `api_key` alanı boş olan servis atlanır; hiç anahtar yoksa değerlendirme kapalı kalır. Anahtarlar veritabanına, günlüğe veya rapora yazılmaz. Model adları servislerin belgelerinden alındı; servisler model adlarını zamanla değiştirir, bir servis "model bulunamadı" derse `model` alanını güncelle. OpenRouter'daki `openrouter/free`, ücretsiz modellerden birini kendisi seçer; ücretsiz kullanımda günlük istek sınırı düşüktür (belgeye göre en az 10 kredi yüklemeden günde 50). Gemini modelinin ücretsiz katmanda bulunduğu belgede model bazında **doğrulanamadı**.

## Uygulama neye dokunmaz

Uygulama bilgisayarının ağ ayarlarını **değiştirmez**. Yalnızca okur: açık bağlantıları (`ss`, açık ağ bağlantılarını listeleyen sistem komutu), WARP durumunu (`warp-cli status`) ve varsayılan ağ geçidini (router'ın adresi; sistemin `/proc` kayıtlarından, yani işletim sisteminin kendi bilgi dosyalarından). WARP'ı, trafiğin izlediği yolu (rota), DNS (site adlarını sayılara çeviren sistem) ayarını ve güvenlik duvarını değiştirmez.

Oyun sunucularına **hiçbir bağlantı denemesi yapmaz**; oyun adreslerine ölçüm göndermez ve oyun açıkken oyunun adreslerini hedef olarak eklemene de izin vermez.

Kendisinin aktif olarak ölçtüğü yalnızca şu hedefler vardır: ev router'ın (ping), 1.1.1.1 ve 8.8.8.8 (DNS sorgusu), Discord (`gateway.discord.gg`) ve senin elle eklediğin hedefler. Burada ping, karşıya küçük bir mesaj gönderip yanıt süresini ölçme yöntemidir.

## Bilinen sınırlar

- Oyun bağlantısının değerleri işletim sisteminin hesapladığı **yumuşatılmış ortalamadır**; çok kısa sıçramaları gizleyebilir. Bir anlık takılma şeritte görünmeyebilir.
- Eşikler bütün bağlantılar için ortaktır; oyun, router ve internet referansı aynı sarı/kırmızı sınırlarla değerlendirilir.
- Uygulama yalnızca oyunun TCP bağlantılarını ölçer; 2026-11-19'daki ölçümde oyunun sunucularıyla UDP trafiği görülmedi, ancak zindan, baskın veya sesli sohbet gibi durumlarda UDP kullanılıyorsa bu uygulama onu göremez. TCP ve UDP, bilgisayarların veri alışverişinde kullandığı iki ayrı yöntemdir; ölçümde oyunun ana trafiği TCP üzerinden akıyordu.
- CSV dosyalarında (yukarıda anlatılan indirme dosyaları) bir metin hücresi (hedef adı, adres veya ayrıntı) `=`, `+`, `-` veya `@` ile başlıyorsa, tablo programı onu formül sanmasın diye başına bir kesme işareti (`'`) konur. Sayılar olduğu gibi yazılır.
- Discord şeridi ve adla eklediğin hedefler, adı sistemin kendi DNS'iyle (site adlarını sayılara çeviren sistem) çözer; DNS'te bir sorun varsa bu şeritlerde "yanıt yok" olarak görünebilir. Router ve 1.1.1.1 / 8.8.8.8 şeritleri adresle ölçüldüğünden bundan etkilenmez.
- Router şeridi sistemin ping iznine bağlıdır; bilgisayarın buna izin vermiyorsa o şerit yanıt vermez.

## Kaldırma

Açılışta otomatik başlatmayı açtıysan önce onu kapat (**Ayarlar** → **Açılış** kutusunun işaretini kaldır ya da `bash scripts/disable-autostart.sh` çalıştır); yoksa sistem her girişte silinmiş programı başlatmayı dener (en çok 5 kez deneyip vazgeçer) ve boşuna hata kaydı bırakır. Sonra açıksa **Ağ İzleyiciyi Kapat** simgesiyle kapat ve bu klasörde şunu çalıştır:

```
bash scripts/uninstall.sh
```

Yalnızca masaüstündeki ve uygulama menüsündeki dört kısayol dosyası silinir. **Veritabanı kalır** (yeri komutun sonunda ekrana yazılır); istersen `~/.local/share/aion2-ag-izleyici/` klasörünü elle silebilirsin. Uygulamanın kendisini tamamen kaldırmak için bu proje klasörünü silmen yeter.
