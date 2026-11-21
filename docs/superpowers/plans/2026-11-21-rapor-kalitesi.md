# Rapor kalitesi düzeltmeleri (2026-11-21)

Kaynak: 18 saatlik raporun incelemesi (2026-11-21). Kullanıcı beş düzeltmeyi onayladı.
Ölçülen gerekçeler (gerçek DB, 2026-11-21 sorguları):
- `/proc/pressure/io` "full avg10" ~%84-87 iken iki diskin `/sys/block/*/stat` io_ticks farkı 10 sn'de %0. Yüksek PSI, io_uring ile bekleyen süreçlerden (Discord, ghostty, node) geliyor; gerçek disk baskısı değil. WARP kapandıktan (2026-11-20 15:45) sonra 4 kırmızı io_psi uyarısı toplam ~285 dk sürdü.
- 15:45 sonrası yan oyun bağlantılarında 198 kırmızı olay (ort. 2-3 sn); 186'sında ana bağlantının ±5 sn içindeki en yüksek gecikmesi < 60 ms, 12'sinde ana ölçüm yok.

## Global kısıtlar
- Python 3.14, yalnız standart kütüphane. Testler: `python3 -W error -m unittest discover -s tests` (şu an 857 OK) — hepsi geçmeli.
- Testler asla gerçek HOME/DB/systemctl'e dokunmaz (geçici dizin, sahte okuyucular).
- Gerçek DB'ye (`~/.local/share/aion2-ag-izleyici/izleyici.db`) yazma yok; çalışan uygulamayı durdurma/başlatma yok; `scripts/` betiklerini çalıştırma yok; ağ ayarına dokunma yok.
- Kod yorumları ve kullanıcıya görünen metinler Türkçe, var olan üslupla.
- Gizlilik: rapor içeriğine (payload) IP/ana makine adı girmez; yeni alanlar yalnız rol etiketleri, sayılar ve süreler taşır. `find_leaks` gizlilik taraması değişmez.
- Belgeler: `docs/veritabani.md` (şema/sütun değişirse) ve README'deki ilgili cümleler güncellenir; README/belge tutarlılık testleri (`tests/test_cli.py`) geçmeli.
- Her görev kendi commit'ini atar (mesaj Türkçe, sonunda `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`).

## Görev 1 — Disk uyarısı gerçek disk meşguliyetinden

Sorun: `host/io_psi` uyarısı yanlış alarm (yukarıdaki ölçüm).

İstenen davranış:
1. Yeni bilgisayar ölçüsü `disk_busy_pct`: bilgisayardaki fiziksel disklerin en meşgul olanının, son örnekten bu yana geçen sürede meşgul kaldığı zamanın yüzdesi (0-100, üstü 100'e kırpılır).
   - Kaynak: `/sys/block/<ad>/stat` 10. alan (io_ticks, ms). Yalnız adı `nvme\d+n\d+`, `sd[a-z]+`, `vd[a-z]+`, `mmcblk\d+` olan aygıtlar; `loop*`, `zram*`, `ram*`, `dm-*`, `md*` alınmaz.
   - İlk örnekte, süre ≤ 0 iken ya da hiçbir aygıt okunamıyorsa `None`. Sayaç geri giderse o aygıtın artışı 0 (var olan `_delta` kuralı). Aygıt listesi her örnekte yeniden okunur (takılan/çıkarılan disk).
   - `HostSampler` kurucusuna testler için `block_root: Path = Path("/sys/block")` eklenir.
2. `HostSample` ve `host_samples` tablosuna `disk_busy_pct REAL` sütunu. Şema sürümü 3 → 4: `ALTER TABLE host_samples ADD COLUMN disk_busy_pct REAL`. Var olan göç düzeniyle aynı: göçten önce `.v3-yedek` yedeği, tek işlem, başarısızsa sürüm 3'te kalır ve uygulama çalışmaya devam eder (yeni sütun yazılmaz; ayrıntıyı uygulayıcı var olan `faz2_enabled` benzeri bir bayrakla çözer). Taze kurulum doğrudan v4.
3. Eşik tablosu (`thresholds.LAYER_THRESHOLDS`): `("host","io_psi")` kaldırılır; `("host","disk_busy_pct"): (80, 95)` eklenir. Monitör `io_psi` için uyarı açmaz, `disk_busy_pct` için açar (aynı `bilgisayar` anahtarı). `io_psi` ölçülüp kaydedilmeye devam eder (geçmişle karşılaştırma için) ama rapor içeriğine (`report_payload._HOST_METRICS`) girmez; yerine `disk_busy_pct` girer.
4. Arayüzde io_psi gösteriliyorsa aynı yere disk meşguliyeti konur; gösterilmiyorsa arayüze dokunulmaz.
5. Testler: aygıt süzme, yüzde hesabı (kırpma, ilk örnek None, sayaç geri gitmesi), v3→v4 göçü (yedek alınır, veri korunur, sütun eklenir), taze v4, monitörün io_psi için uyarı açmaması ve disk_busy_pct ≥ 95 için kırmızı açması, rapor özetinde io_psi yok/disk_busy_pct var.

## Görev 2 — Yan sunucu sıçramaları, kurallı genel durum, gerçek model adı

### 2a. Ana bağlantı etkilenmediyse yan sıçramalar tek satırda toplanır
`report_payload.build_payload` içinde, `_moments` sonucundan `kaynak == "olay"` ve `katman == "yan"` olan her an için ana bağlantının durumu belirlenir:
- Pencere: anın başlangıcından 5 sn önce ile bitişinden (başlangıç + sure_sn) 5 sn sonrası.
- Bu penceredeki `("main","latency_ms")` değerlerinin en büyüğü < 80 (main latency sarı eşiği; sabit yazılmaz, `LAYER_THRESHOLDS`'tan okunur) VE `("main","silence_ms")` değerlerinin en büyüğü < 1500 (main silence sarı eşiği) ise ana bağlantı **etkilenmedi**. Pencerede hiç main latency değeri yoksa **olcum_yok**. Aksi halde **etkilendi**.
- "etkilenmedi" anları `anlar`/`tek_satir_anlar`'dan çıkarılır ve tek bir özet alanında toplanır:
  `"yan_sicramalar": {"ana_etkilenmedi": N, "hedef_sayisi": K, "metrikler": {"latency_ms": n1, "jitter_ms": n2, ...}, "en_kotu_gecikme_ms": X | null, "aciklama": "Ana oyun bağlantısı aynı anda sağlıklıydı; yan bağlantılar az veri taşıdığı için gecikme ölçüsü kendiliğinden sıçrayabilir."}` (N = 0 ise alan yine yazılır, sayılar 0, en_kotu null).
- "etkilendi" ve "olcum_yok" anları kalır ve `"ana_baglanti": "etkilendi" | "olcum_yok"` alanı alır (tek satırlık biçimde `_line` bu bilgiyi de taşır, ör. sona ` ana=etkilendi`).
- `toplam_an` süzmeden sonraki an sayısıdır; süzme `MAX_MOMENTS` kesiminden ÖNCE yapılır (yer açılsın).
- `fit_payload` kısa biçimi `yan_sicramalar` alanını korur.

### 2b. Genel durum uygulamanın kuralıyla
`build_payload` içeriğe `"genel_durum"` ("iyi" | "dikkat" | "kotu") ve `"genel_durum_kurali"` (kuralın tek cümlelik Türkçe açıklaması) yazar. Kural, 2a süzmesinden SONRAKİ anlar (MAX_MOMENTS kesiminden önceki tam liste) üzerinden:
- "Önemli katmanlar": `main`, `router`, `internet`, `yan` (yalnız "etkilendi" olanlar) ve `tani` (metrik `main_reconnect` hariç).
- **kotu**: önemli katmanlardaki kırmızı anların toplam süresi ≥ 60 sn, ya da kırmızı an sayısı ≥ 5.
- **dikkat** (kotu değilse): önemli katmanlarda en az bir kırmızı an; ya da önemli katmanlardaki sarı anların toplam süresi ≥ 60 sn; ya da `host`, `nic` veya `route` katmanında en az bir kırmızı an.
- **iyi**: diğer durumlar.
Eşik sayıları (60, 5) adlandırılmış sabit olur. `fit_payload` kısa biçimi `genel_durum` ve `genel_durum_kurali` alanlarını korur.
`reporter._send_one` raporu tamamlarken içerikte `genel_durum` varsa cevaptaki `genel_durum`'u onunla değiştirir (hem saklanan `response` içinde hem `overall` sütununda); yoksa (eski bekleyen raporlar) yapay zekânın değeri kalır.

### 2c. Cevabı gerçekte hangi model yazdı
`ai_client.call_provider` başarılı cevaptaki üst düzey `"model"` alanını (boş olmayan metinse) okur. `AttemptResult`'a varsayılanı `None` olan `served_model: str | None = None` eklenir (var olan konumsal kurulumlar bozulmaz). `reporter`: deneme kaydında (`ai_attempts.model`) ve tamamlanan raporda (`ai_reports.model`) `served_model or cfg.model` yazılır. Şema değişmez. `run_chain`'in "invalid"e çevirdiği sonuç da `served_model`'i korur.

### Testler
- 2a: ana sağlıklıyken yan an çıkarılır ve sayılır; ana gecikmeliyken (≥ 80) ya da sessizken (≥ 3000, Düzeltme turu 1) kalır ve `ana_baglanti: etkilendi`; main ölçümü yokken `olcum_yok`; süzme sonrası `toplam_an` ve an kimlikleri ardışık; kısa biçim alanı korur; gizlilik taraması temiz.
- 2b: üç seviye için sınır değerleri (59/60 sn, 4/5 an), yalnız host kırmızısı → dikkat, yalnız "etkilenmedi" yan sıçramaları → iyi, `main_reconnect` sayılmaz; reporter içerikteki değerle değiştirir, içerikte yoksa değiştirmez.
- 2c: cevapta model varsa kaydedilir, yoksa/boşsa cfg.model; invalid sonuçta da korunur.

## Düzeltme turu 1 (Görev 2 denetimi sonrası, denetleyici kararı)
Gerçek veride (2026-11-21 01:00, 02:00) birkaç saniyelik yan sıçramalar saati "kotu" yaptı: (i) ana bağlantının 1,5-2,8 sn'lik sessizliği yan anı "etkilendi" sayıyordu; (ii) tek bir sıçrama `latency_ms` ve `jitter_ms` olarak iki an üretip "kırmızı sayı ≥ 5" sınırına erken ulaşıyordu.
- 2a değişikliği: "etkilenmedi" koşulundaki sessizlik sınırı main silence **kırmızı** eşiği olur (`LAYER_THRESHOLDS[("main","silence_ms")][1]`, şu an 3000). Gecikme sınırı sarı eşik olarak kalır.
- 2b değişikliği: kırmızı ölçüler an sayısı ve süre toplamı yerine **zaman aralıklarının birleşimi** üzerinden hesaplanır. Önemli katmanlardaki her kırmızı an için aralık `[başlangıç, başlangıç + max(sure_sn, 1) sn]` (saate kırpılmış); aralarındaki boşluk ≤ 5 sn olan aralıklar (katman, hedef, metrik fark etmeksizin) tek "kırmızı bölüm" olur. **kotu**: bölümlerin toplam süresi ≥ 60 sn ya da bölüm sayısı ≥ 5. Sarı süre toplamı da aynı birleşimle (sarı anlar kendi aralarında) hesaplanır. Birleştirme boşluğu (5 sn) adlandırılmış sabit olur. `genel_durum_kurali` metni bu anlamı yansıtır.
- Küçük: `report_payload.py` fazladan boş satır; reporter düzeyinde "invalid'e çevrilen denemede ai_attempts.model gerçek model adını taşır" testi.

## Düzeltme turu 2 (denetleyici kararı)
Saat başından önce başlamış bir anın aralığı `[saate kırpılmış başlangıç, saate kırpılmış başlangıç + sure_sn]` kurulunca, `sure_sn` saat öncesini de içerdiği için bu saatteki süre şişiyor (ör. 50 dk önce başlayıp saate 10 sn giren kırmızı an `kotu` veriyor; doğrusu 10 sn → `dikkat`). Aralık **gerçek başlangıç** ile **gerçek başlangıç + max(sure_sn, 1) sn** arasında kurulur, sonra iki ucu da saate (`[hour_start, hour_end]`) kırpılır. Kırpılınca boş kalan aralık sayılmaz. Bu durumu sınayan test eklenir. İç alanlar içeriğe sızmaz.
