# Aion 2 Ağ İzleyici

[English](README.md) · **Türkçe**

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

## Yapay zekâ değerlendirmesi

Bu özellik **isteğe bağlıdır ve kapalı başlar**. Açarsan Ağ İzleyici, biten her saatin ölçümlerini ücretsiz bir yapay zekâ servisine özetletir ve cevabı kaydeder. Cevap yalnızca okuman için saklanır; uygulama onu hiçbir ayara uygulamaz, hiçbir şeyi kendiliğinden değiştirmez.

**Ne yapar.** Her saat bittikten yaklaşık 2 dakika sonra o saatin ölçümlerinden kısa bir özet hazırlanır: katman başına (oyun bağlantısı, router, internet, bilgisayarın kendisi) tipik ve en kötü değerler, saat içindeki sorunlu anlar ve yol takibi özeti. Servis bu anların büyük ihtimalle nereden kaynaklandığını (ev ağı, internet sağlayıcı, WARP, oyun sunucusuna giden yol, bilgisayar ya da belirsiz) ve ne kadar emin olduğunu söyler. Ana bağlantı sağlıklıyken yan oyun bağlantılarında olan gecikme sıçramaları tek tek anlatılmaz, tek bir satırda sayılır (yan bağlantılar az veri taşıdığı için gecikmeleri kendiliğinden sıçrayabilir); ana bağlantı ölçülmezken (ör. oyun açılırken) olan yan sıçramalar da tek tek anlatılmaz, aynı satırda ayrıca sayılır. Ana bağlantıdaki bir kesinti oyunun yeniden bağlanmasıyla bittiyse raporda bu belirtilir. Saatin "iyi / dikkat / kötü" durumunu servis değil uygulama, sabit bir kuralla belirler; raporda gösterilen durum budur. Bilgisayarda, ağ kartında ya da yol takibinde görülen kırmızı an durumu ancak oyunun ana bağlantısı aynı anda bozulduysa "dikkat"e çeker. Bilgisayarın uykuda geçirdiği süre sorunlu an sayılmaz ve durumu kötüleştirmez; özette ayrıca belirtilir. Oyunun ana bağlantısının yenilenmesi (ör. karakter değiştirme) servise sorunlu an olarak gitmez, yalnız kaç kez olduğu yazılır. Rapor saklanmadan önce uygulama servisin abartılarını ve katmana ya da zamana uymayan sebepleri düzeltir: bilgisayarda, ağ kartında ya da yol takibinde görülen sarı bir an için "yüksek" ya da "orta" güven "düşük"e iner; yol takibi oyun sunucusuna değil referans sitelere gittiği için yol takibindeki bir an "oyun sunucusuna giden yol"a ya da bilgisayara bağlanmaz; bilgisayar ya da ağ kartı anı bilgisayar dışında bir sebebe bağlanmaz; bu durumlarda sebep "belirsiz" yazılır, "yüksek" ya da "orta" güven "düşük"e iner; oyun bağlantısı, router, internet ya da tanı anına "bilgisayar" sebebi verilmişse ve aynı anda (10 saniye payla) bilgisayarda ya da ağ kartında bir an yoksa sebep "belirsiz", güven "düşük" olur (saklanan özetteki an listesi kesildiyse bu denetim yapılmaz). Düzeltilen her anın altında raporda "Uygulama düzeltmesi" satırı nedenini gösterir. Servisin cevabı ölçümlerle çelişirse (özette olmayan bir sayı, oyun kapalıyken oyun bağlantısını anlatmak, oyun bağlantısında sorun yokken donma iddia etmek, birlikte bozulan internet hedeflerine "tek hedef" demek) cevap reddedilir ve sıradaki servis denenir; hiçbir servis temiz cevap vermezse ilk cevap saklanır, raporda "İçerik uyarısı" satırı çelişkiyi gösterir. Özette karşılığı bulunmayan sayılar ayrıca listelenir. Servisin sebep yazmadığı anlar raporda "belirsiz" olarak gösterilir. Bilgisayar uykuya geçerken ağ kartı kapandığı için görülen kısa kopma sorunlu an sayılmaz. Oyunun hiç açık olmadığı saatte servise oyun bağlantısının ölçülmediği açıkça söylenir. Router ve internet hedeflerinde titreme ve kayıp anlarının süresi, göstergenin yüksek kaldığı süre değil, asıl sıçramanın süresidir. Raporda ve kayıtta modelin adı, servisin cevapta bildirdiği gerçek modeldir. Ayrıca "şu ölçüm eksik", "şu alarm şüpheli" gibi geliştirme notları yazar. Servise giden talimat ve servisin yazdığı rapor metni (özet, kanıtlar, geliştirme notları) İngilizcedir, çünkü ücretsiz modeller İngilizce talimatı daha güvenilir izler; durum ve sebep adları uygulamada olduğu gibi kalır. Oyunun açık olmadığı ve hiçbir sorunun yaşanmadığı sessiz saatler için ve ölçüm yapılmamış saatler için servise hiçbir şey gönderilmez. Uygulama bir süre kapalı kaldıysa açıldığında yalnızca son 24 saatin eksik raporları hazırlanır; bir saat için en çok bir rapor vardır.

**Servise ne gider, ne gitmez.** Gönderilen şey ham kayıtların kendisi değil, uygulamanın hesapladığı sayısal bir özettir. Bu özetten önce şunlar silinir ya da başka bir şeyle değiştirilir (buna maskeleme denir): bütün IP adresleri ("router_a", "ana_sunucu_a" gibi etiketlerle değiştirilir), bilgisayarının adı, kullanıcı adın ve klasör yolları. Gönderimden hemen önce özet bir kez daha taranır; içinde bir adres ya da ad kalırsa o rapor hiç gönderilmez ve "başarısız" sayılır. API anahtarların (servislere girişte kullanılan gizli şifre) yalnızca aşağıdaki ayar dosyasında durur; veritabanına, günlüğe, rapora ya da servise giden özete yazılmaz.

**Açmak için gerekenler.** Aşağıdaki servislerden en az birinden ücretsiz bir API anahtarı alıp ayar dosyasına yazman gerekir. Üçünü de eklersen sırayla denenir: biri kota (servisin ücretsiz sunduğu kullanım sınırı) doldurduysa, yanıt vermezse ya da hata verirse sıradakine geçilir.

1. **OpenRouter:** `openrouter.ai` adresinde hesap aç, **Keys** bölümünden **Create Key** de ve anahtarı kopyala.
2. **Groq:** tarayıcıda `console.groq.com` adresine git, hesap aç, **API Keys** bölümünden **Create API Key** düğmesine bas ve çıkan anahtarı kopyala.
3. **Google Gemini:** `aistudio.google.com` adresinde Google hesabınla gir, **Get API key** düğmesinden anahtar oluştur ve kopyala.

Sonra ayar dosyasını oluştur. Terminalde şunları sırayla çalıştır:

```
mkdir -p ~/.config/aion2-ag-izleyici
nano ~/.config/aion2-ag-izleyici/ai.json
chmod 600 ~/.config/aion2-ag-izleyici/ai.json
```

`nano` açılınca aşağıdaki metni yapıştır, aldığın anahtarları ilgili `"api_key"` alanlarına yaz (almadığın servisin anahtarını boş bırakabilirsin), **Ctrl+O**, **Enter**, **Ctrl+X** ile kaydet. Son komut dosyanın iznini 600 yapar: dosyayı yalnız sen okuyabilirsin. İzin bundan geniş olursa uygulama günlüğe bir uyarı yazar. Dosya `${XDG_CONFIG_HOME}` ayarlıysa o klasörde, değilse `~/.config/aion2-ag-izleyici/ai.json` yolundadır.

```json
{
  "providers": [
    {"name": "openrouter", "base_url": "https://openrouter.ai/api/v1",
     "model": "openrouter/free", "api_key": "", "timeout_s": 60},
    {"name": "groq", "base_url": "https://api.groq.com/openai/v1",
     "model": "openai/gpt-oss-120b", "api_key": "", "timeout_s": 60,
     "max_input_tokens": 5000},
    {"name": "gemini", "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
     "model": "gemini-3.8-flash", "api_key": "", "timeout_s": 60}
  ]
}
```

Dosyayı kaydettikten sonra uygulamayı kapatman gerekmez; yaklaşık bir dakika içinde değişiklik fark edilir. Liste sırası servislerin deneme sırasıdır. `max_input_tokens` alanı isteğe bağlıdır: o servise giden özet bu boyuta (yaklaşık token, yani yazının servisin saydığı küçük parçaları) kısaltılır. Kısaltmada en kötü anların ayrıntısı korunur, diğer anlar tek satıra iner. Groq'un ücretsiz katmanı dakikada 8000 token kabul ettiği ve tam özet (yaklaşık 9000 token) reddedildiği için Groq'ta bu alan 5000'dir. Bu sınır dakika başına olduğu için, uygulama uzun süre kapalı kaldıktan sonra biriken raporlar art arda Groq'a düşerse ikincisi kotaya takılabilir; o zaman Groq bir saat dinlendirilir ve sıradaki servis denenir. `api_key` alanı boş olan servis atlanır; hiç anahtar yoksa, dosya yoksa ya da dosya bozuksa değerlendirme kapalı kalır, uygulama normal çalışmaya devam eder ve günlüğe bir kez Türkçe uyarı yazılır.

**Kotalar ve model adları sık değişir.** Servislerin ücretsiz kullanım sınırları ve model adları zamanla değişir; aşağıdakiler yazıldığı andaki belgelere göredir. Bir servis "model bulunamadı" derse `model` alanını servisin güncel belgesine göre düzelt. OpenRouter'daki `openrouter/free`, ücretsiz modellerden birini kendisi seçer; ücretsiz kullanımda günlük istek sınırı düşüktür (belgeye göre en az 10 kredi yüklemeden günde 50). Gemini modelinin ücretsiz katmanda bulunduğu belgede model bazında **doğrulanamadı**. Saatte bir istek bu sınırların hepsinin çok altındadır.

**Ekranda.** Sayfanın üst çubuğunun altındaki kutu son değerlendirmeyi gösterir ve dakikada bir yenilenir. Kutu **yeşilse** genel durum iyi, **sarıysa** dikkat edilmesi gereken bir şey var, **kırmızıysa** kötü demektir. Kutuda şunlardan biri yazar:

- "Son değerlendirme (14:00–15:00): …" ve servisin özeti.
- "Değerlendirme kapalı — API anahtarı eklenmemiş." (ayar dosyası yok ya da anahtar yok.)
- "Henüz değerlendirme yok." (açık ama henüz biten bir saatin raporu çıkmadı.)
- "Değerlendirme bekliyor (servislere ulaşılamadı)." (rapor hazır ama hiçbir servisten cevap alınamadı; uygulama yeniden dener.)
- "Değerlendirme yapılamadı (14:00–15:00)." (rapor 24 saat içinde gönderilemedi ya da gizlilik taramasından geçmedi.)

**Raporları terminalde okumak.** Ayrıntı için kutu yetmez; terminalde şu komutu kullan (uygulama açıkken de çalışır, veritabanını yalnızca okur):

```
bin/ag-izleyici rapor
```

Her rapor için yerel saat, durum, cevap veren servis, genel durum, özet, varsa özette karşılığı bulunamayan sayılar ("Doğrulanamayan sayılar" satırı), varsa cevabın ölçümlerle çeliştiği yerler ("İçerik uyarısı" satırı), sorunlu anlar (her biri için kimliği, hangi katmanda olduğu, büyük ihtimalle sebebi, ne kadar emin olunduğu ve kanıtı) ve geliştirme notları yazılır; en yeni rapor en üsttedir. Varsayılan olarak son 5 rapor gösterilir; `bin/ag-izleyici rapor --son 10` sayıyı değiştirir. `bin/ag-izleyici rapor --notlar` yalnız son raporların geliştirme notlarını türüne göre gruplayıp aynı notun kaç kez tekrarlandığıyla birlikte yazar; bu, uygulamayı geliştirirken neyin eksik olduğunu görmek içindir. Hiç rapor yoksa "Henüz değerlendirme raporu yok." yazılır.

## Paket kaydı (isteğe bağlı)

Bu özellik **isteğe bağlıdır ve ayrı kurulur**; kurmazsan Ağ İzleyici bunsuz da tam çalışır, hiç disk yeri tutmaz. Kurarsan, Ağ İzleyici ölçüm yaparken arka planda küçük bir kayıt servisi çalışır; uygulamayı kapatınca ya da **Durdur**'a basınca kayıt da durur. Servis bilgisayar açılışında kendiliğinden başlamaz; uygulama çökse ya da zorla kapatılsa da kapanır. Ağ İzleyici bir kırmızı uyarı (kötü bir an) yakaladığında, o anın etrafındaki paket kaydına bakıp sorunun izini sürmeye çalışır. Kurulmadıysa uygulama bunu sorun etmez: değerlendirmeye paket bilgisi eklenmez (servise özetle birlikte "paket kaydı yok" bilgisi gider).

**Neyi kaydeder.** Amacı paketlerin **başlıklarını** kaydetmektir (paket, internette gönderilen veri parçasıdır; başlık da üstündeki "kimden kime" etiketidir). Her paketin yalnızca ilk 96 baytını tutar; başlık bundan kısaysa asıl veriden (oyunun ya da başka bir programın gönderdiği içerikten) birkaç on bayt da kayda girebilir. Uygulama bu baytları yorumlamaz. Yalnızca iki tür trafiği dinler: oyunun ana bağlantısı (port 13328; port, bilgisayarın bir programa ayırdığı numaralı kapıdır) ve DNS, web (443), saat, yerel ağ duyurusu ve WARP tüneli (2408) kapıları dışındaki UDP trafiği. UDP, TCP'ye benzeyen ikinci bir veri alışverişi yöntemidir. Web gezintisi dahil diğer TCP trafiği ve DNS (site adlarını sayılara çeviren sistem) sorguları kaydedilmez. Servis yalnızca dinler; hiçbir şey göndermez.

**Ne kadar yer tutar.** Servis her biri 10 MB olan 20 dosyayı sırayla yazar; dolunca en eskisinin üstüne yazar. Yani dönen kayıt hiçbir zaman 200 MB'ı geçmez. Bu dönen kayıt SSD'ye değil belleğe (RAM) yazılır: SSD'yi sürekli yazmayla yıpratmaz, bilgisayar yeniden başlayınca da silinir. Servis durdurulursa son kayıt bilgisayar yeniden başlayana ya da kaldırma betiği çalışana kadar bellekte kalır (en çok 200 MB). Kırmızı bir anın kaydı kopyalanıp ayrıca saklanır; bu kopyalar toplam en çok 300 MB tutar ve **7 gün** sonra silinir. Her şey birlikte en çok 1 GB'ı geçmez.

**Kurmak için.** Önce oyunu kapat; oyun açıkken kurulum yapılmaz. Sonra bu klasörde terminalde şunu çalıştır:

```
sudo bash scripts/paket-kaydi-kur.sh
```

Betik senden yönetici şifresini ister. Kurulum, `tcpdump` programının bilgisayarında kurulu olmasını gerektirir (`tcpdump`, ağ paketlerini dinleyen standart bir araçtır); yoksa betik bunu söyler ve durur, kendisi bir şey kurmaz. Bitince "Paket kaydı kuruldu." yazar; Ağ İzleyici o sırada açıksa kapatıp yeniden aç. Kurulum, hesabına yalnız bu kayıt servisini şifresiz başlatıp durdurma izni verir (başka hiçbir servise değil). Kaydı yalnız varsayılan portta (8765) çalışan uygulama yönetir. Daha önce kurduysan yeni davranış için betiği bir kez daha çalıştır. Dönen kayıt bellekteki `/run/aion2-paket-kaydi` klasöründe durur ve yalnızca senin okuyabileceğin biçimde saklanır. Önceki sürüm kaydı SSD'deki `~/.local/state/aion2-ag-izleyici/pcap/ring` klasörüne yazıyordu; kurulum o klasör varsa onu siler. Betik, bilgisayarın ağ ayarlarına (WARP, rota, DNS, güvenlik duvarı) dokunmaz ve `tcpdump`'a kalıcı bir yetki de vermez.

**Kaldırmak için.**

```
sudo bash scripts/paket-kaydi-kaldir.sh
```

Servis durdurulur ve silinir, bellekteki dönen kayıt da silinir. Kırmızı anlardan saklanan kopyalar (`~/.local/state/aion2-ag-izleyici/pcap/saved`) **silinmez**; betik bunu söyler, istersen o klasörü elle silebilirsin.

## Kayıtlar nerede

Ölçümler ve olaylar tek bir veritabanı dosyasında tutulur:

`~/.local/share/aion2-ag-izleyici/izleyici.db`

Dosyanın içindeki tabloların anlamı `docs/veritabani.md` belgesinde anlatılır. Ölçümler varsayılan olarak 7 gün, olaylar 90 gün saklanır; eskiler kendiliğinden silinir.

Uygulama ayrıca bir tanı günlüğü tutar: ağ sorunlarının deseni (ne zaman başladı, ne zaman bitti, WARP durumu neydi) arayüzde görünmez, yalnızca aynı veritabanındaki `diagnostics` tablosunda durur; tanı satırları olaylarla aynı süre (90 gün) saklanır. Oyunun ana bağlantısı yeni bir sokete geçtiğinde yeni bağlantının ilk 15 saniyesi kaydedilir ama kötü sayılmaz ve olay üretmez; çünkü yeni soketin ölçüm değerleri bu sürede güvenilir değildir. Bilgisayar uykudayken ölçüm yapılmaz: uyanınca açık olaylar, uyarılar ve tanılar uykudan önceki son ölçüm zamanıyla kapanır, uyku `host_sleep` tanısı olarak yazılır ve ağ kartı hazır olsun diye ilk 30 saniye router ve internet ölçülmez (oyun bağlantıları izlenmeye devam eder; uykudan sağ çıkan oyun bağlantısı yeniden veri alana dek kötü sayılmaz). Uyku ağ arızası sayılmaz. Uygulamanın yeni sürümü eski veritabanını ilk açışında yanına `izleyici.db.v1-yedek` adıyla bir yedek kopya alır.

Uygulamanın günlük dosyası (uygulamanın tuttuğu not defteri) ve çalışırken tuttuğu küçük süreç numarası dosyası `~/.local/state/aion2-ag-izleyici/` klasöründedir. Bir sorun olursa iki dosyaya bak: `izleyici-baslatma.log` son açılış denemesinin hata mesajlarını tutar (her açılışta sıfırlanır), `izleyici.log` uygulamanın çalışırken yazdığı notları ve hataları tutar.

## Disk kullanımı

Ölçümler 7 gün, olaylar ve yapay zekâ raporları 90 gün tutulur, eskiler kendiliğinden silinir (süreleri **Ayarlar**'dan değiştirebilirsin). Silinen kayıtlar dosyayı küçültmez, yalnızca boşalan yer yeniden kullanılır; yani veritabanı dosyası zamanla en yüksek boyutuna yaklaşır ve orada kalır. Bu sayılar bir tahmindir, ölçüm değildir; nasıl hesaplandığı ve varsayımları `docs/veritabani.md` belgesinde "Disk kullanımı tahmini" bölümünde, yeniden çalıştırılabilir bir betikle yazılıdır. Varsayımlar: 2 saniyelik ölçüm aralığı, aynı anda 10 oyun bağlantısı, 7 günlük varsayılan saklama ve en büyük boyutta rapor içerikleri.

| Kullanım | Faz 1 kayıtları (ölçümler) | Faz 2 ile eklenenler | Veritabanı toplamı |
|---|---|---|---|
| Oyun günde 24 saat açık (en kötü durum) | yaklaşık 453 MB | yaklaşık 299 MB | yaklaşık 752 MB |
| Oyun günde 4 saat açık | yaklaşık 172 MB | yaklaşık 96 MB | yaklaşık 269 MB |

Faz 2 ile eklenenler: oyun bağlantılarının veri akışı kayıtları (en büyük kalem), bilgisayarın kendi durumu, yol takibi ve yapay zekâ raporları. Oyun kapalıyken yalnızca router, internet ve Discord ölçüldüğü için büyüme çok yavaştır.

Paket kaydı özelliği (isteğe bağlıdır, ayrı kurulur; kurmazsan hiç yer tutmaz; ayrıntı için "Paket kaydı (isteğe bağlı)" bölümüne bak) veritabanından ayrı yer tutar: dönen arabellek 20 dosya × 10 MB = 200 MB (bellekte, SSD'de değil), saklanan anlık görüntüler en çok 300 MB ve 7 gün; her şey birlikte en çok 1 GB'ı geçmez.

Yerini şu komutla görebilirsin: `du -sh ~/.local/share/aion2-ag-izleyici/`

## Uygulama neye dokunmaz

Uygulama bilgisayarının ağ ayarlarını **değiştirmez**. Yalnızca okur: açık bağlantıları (`ss`, açık ağ bağlantılarını listeleyen sistem komutu), WARP durumunu (`warp-cli status`) ve varsayılan ağ geçidini (router'ın adresi; sistemin `/proc` kayıtlarından, yani işletim sisteminin kendi bilgi dosyalarından). WARP'ı, trafiğin izlediği yolu (rota), DNS (site adlarını sayılara çeviren sistem) ayarını ve güvenlik duvarını değiştirmez.

Oyun sunucularına **hiçbir bağlantı denemesi yapmaz**; oyun adreslerine ölçüm göndermez ve oyun açıkken oyunun adreslerini hedef olarak eklemene de izin vermez.

Kendisinin aktif olarak ölçtüğü yalnızca şu hedefler vardır: ev router'ın (ping), 1.1.1.1 ve 8.8.8.8 (DNS sorgusu), Discord (`gateway.discord.gg`) ve senin elle eklediğin hedefler. Burada ping, karşıya küçük bir mesaj gönderip yanıt süresini ölçme yöntemidir.

Yol takibi (verinin internette hangi duraklardan geçtiğini gösteren izleme) için yalnızca iki tarafsız sunucuya küçük ICMP yoklamaları gönderilir: Leaseweb'in Frankfurt yansısı (`mirror.fra10.de.leaseweb.net`) ve ULAKBİM (`www.ulakbim.gov.tr`). ICMP, ping'in kullandığı küçük deneme mesajıdır. Bu yoklamalar hiçbir zaman oyun sunucularına gönderilmez; oyunun bağlandığı bir adres yol takibinin hedefi olursa o tur atlanır.

Paket kaydı servisini kurduysan o da yalnızca dinler: ağdan geçen paketlerin ilk 96 baytını (başlık kısmını) dosyaya yazar, hiçbir şey göndermez ve ağ ayarlarını değiştirmez. Kurmadıysan hiçbir şey dinlenmez.

Yapay zekâ değerlendirmesini açtıysan, biten her saat için ayar dosyasındaki servislere internet üzerinden maskelenmiş bir özet gönderilir; cevap alınamazsa sonra yeniden denenir. Ayrıntı için "Yapay zekâ değerlendirmesi" bölümüne bak. Açmadıysan bu özellik hiçbir yere bağlanmaz.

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
