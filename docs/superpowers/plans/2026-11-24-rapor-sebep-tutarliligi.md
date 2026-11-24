# Rapor sebep tutarlılığı düzeltmeleri (2026-11-24)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Yapay zekâ raporlarının bir anı zamanı uyuşmayan başka bir ana bağlamasını, yanlış katmana sebep vermesini ve eşik altı değerlerden donma yorumu çıkarmasını engellemek; yeniden bağlanmayla biten ana bağlantı kesintilerini rapora açıkça taşımak; bilgi taşımayan "dikkat"leri ve tekrarlayan yan anları azaltmak.

**Architecture:** İçerik (`report_payload.build_payload`) iki yeni bilgi taşır (kesintinin yeniden bağlanmayla bitmesi, ana ölçülmezken olan yan sıçramaların sayısı) ve genel durum kuralı bilgisayar/ağ kartı/yol takibi kırmızılarında ana bağlantıya bakar. Cevap tarafında (`ai_client.apply_payload_checks`) katmana uymayan sebepler ve zamanı uyuşmayan "bilgisayar" sebepleri düzeltilir, düzeltme cevaba kaydedilir ve `ag-izleyici rapor` çıktısında görünür.

**Tech Stack:** Python 3.14, yalnız standart kütüphane, `unittest`.

**Spec:** Bu belgenin "Kaynak" bölümü (ayrı tasarım belgesi yok; önceki plan `docs/superpowers/plans/2026-11-23-uyku-warp-rapor.md` aynı alanın son durumudur).

## Kaynak

23 Kas 00:00 – 24 Kas 18:00 raporlarının incelemesi (26 rapor + 1 sessiz; gerçek DB, 2026-11-24 19:40 salt okunur sorgular):
- id 72 (24 Kas 17:00): ana bağlantıda kırmızı `silence_ms` uyarısı 17:09:14–17:09:32 (en kötü 17682); 17:09:32'de `main_reconnect` tanısı (aynı sunucuya yeniden bağlanma). Model a1'i "bilgisayar, yüksek" yaptı ve 17:29:02'deki disk uyarısıyla (96,3) "çakışıyor" dedi; kesinti sırasında pencere `disk_busy_pct` 0,4–0,7. Kullanıcı o saatlerde oyunun birkaç kez yeniden bağlanmaya çalıştığını söyledi (kesin değil).
- id 65 (24 Kas 01:00): `route` katmanındaki a1'e sebep "bilgisayar".
- id 52 (23 Kas 12:00) ve id 65: hiç uyarı yokken eşik altı disk değerlerinden (en kötü 60,4) "donmalara sebep olabilir" yorumu.
- id 71 (24 Kas 16:00), 60, 61: tek kırmızı an 12 sn disk, ana bağlantı aynı anda sağlıklı → genel durum "dikkat"; modelin kendisi "yanlış alarm" notu düştü.
- id 50 (23 Kas 10:00): oyun açılırken ana bağlantı yokken 13 adet `ana=olcum_yok` yan an tek tek sınıflandırıldı.

## Global Constraints

- Testler: `python3 -W error -m unittest discover -s tests` (şu an 995 OK) — hepsi geçmeli.
- Testler asla gerçek HOME/DB/systemctl/warp-cli'ye dokunmaz.
- Gerçek DB'ye yazma yok; çalışan uygulamayı durdurma/başlatma yok; ağ/WARP ayarına dokunma yok. Gerçek veriyle kabul denetimi yalnız `sqlite3 ~/.local/share/aion2-ag-izleyici/izleyici.db ".backup <scratchpad>/kopya.db"` ile alınan kopya üzerinde ya da DB'den okunan saklı `payload`/`response` üzerinde yapılır.
- Kod yorumları ve kullanıcıya görünen metinler Türkçe; yapay zekâya giden metinler (SYSTEM_PROMPT, payload açıklamaları, `_STATUS_RULE`) İngilizce; JSON anahtarları ve enum değerleri Türkçe.
- Gizlilik: payload'a IP/ana makine adı girmez; `find_leaks` temiz kalır.
- Şema sürümü DEĞİŞMEZ.
- README.md ve README.tr.md'de değişen davranışı anlatan cümleler güncellenir; belge tutarlılık testleri geçmeli.
- Her görev kendi commit'ini atar (mesaj Türkçe, sonunda `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`).

## Review Focus

1. Gece yarısını kesen saat (23:00 raporu, an 23:59:50'de başlar; ya da 00:00 raporu, an önceki gün 23:59:55'te başlar): tek satırlık anın `HH:MM:SS` saati yanlış güne oturursa zaman çakışması yanlış hesaplanır → Görev 2 testi `test_cause_check_across_midnight`.
2. Kısa biçimli (`kisaltildi`) içerik: pencereli an yok, yalnız `tek_satir_anlar` var; zaman denetimi yine çalışmalı → Görev 2 testi `test_cause_check_on_short_payload`.
3. Kesintinin yeniden bağlanmadan önce bitmesi (sessizlik 17:09:32'de biter, yenilenme 17:09:40'ta başlar) yine "yeniden bağlanmayla bitti" sayılmalı; 30 sn sonraki yenilenme sayılmamalı → Görev 1 testleri.
4. Saklı eski cevaplar (`duzeltme` alanı olmayan) `ag-izleyici rapor` çıktısında hatasız gösterilmeli → Görev 2 CLI testi.
5. Bilgisayar kırmızısı ana bağlantının sarı anıyla çakışıyorsa "dikkat" korunmalı (yalnız ana bağlantı hiç bozulmadıysa düşer) → Görev 3 testi.

---

### Görev 1: Yeniden bağlanmayla biten kesinti ve ana ölçülmezken olan yan sıçramalar (içerik)

**Files:**
- Modify: `aion2_ag_izleyici/report_payload.py` (`build_payload`, `_split_side_moments`, `SIDE_NOTE`, `_line`)
- Modify: `aion2_ag_izleyici/ai_client.py` (SYSTEM_PROMPT)
- Test: `tests/test_report_payload.py`, `tests/test_ai_client.py`

**Interfaces:**
- Produces: ana katmanda `metrik == "silence_ms"` olan anlarda isteğe bağlı alan `"sonu": "yeniden_baglanti"`; tek satırlık biçimde satır sonuna ` sonu=yeniden_baglanti`. `yan_sicramalar` içinde yeni tamsayı alan `"ana_olcum_yok"`.
- Sabit: `RECONNECT_AFTER_SILENCE_MS = 10_000` (report_payload.py).

Kurallar:
- Bir ana `silence_ms` anının bitişi = `_start + sure_sn*1000`. Saat içindeki bütün anlardan (`all_moments`, bilgi anları dahil) `metrik == "main_reconnect"` olan bir tanının `_start`'ı [bitiş − 2000, bitiş + RECONNECT_AFTER_SILENCE_MS] aralığındaysa an `"sonu": "yeniden_baglanti"` alır. Bu, `_start` atılmadan önce yapılır. Genel durum hesabı değişmez (kesinti gerçek bir sorundur, sayılmaya devam eder).
- `_split_side_moments`: `ana_baglanti` durumu `olcum_yok` olan yan anlar artık anlardan çıkar ve `yan_sicramalar.ana_olcum_yok` sayısına girer. `metrikler`, `hedef_sayisi`, `en_kotu_gecikme_ms` çıkarılan bütün yan anlar (etkilenmedi + olcum_yok) üzerinden hesaplanır; `ana_etkilenmedi` yalnız etkilenmedi olanları sayar. `ana=etkilendi` yan anlar anlarda kalır (değişmez).
- `SIDE_NOTE` yeniden yazılır: "Secondary connections carry little data, so their latency measurement can spike on its own. In 'ana_etkilenmedi' spikes the main game connection was healthy at the same time; in 'ana_olcum_yok' spikes the main connection was not measured (e.g. while the game was starting), so their effect is unknown."
- SYSTEM_PROMPT: `yan_sicramalar` paragrafından `olcum_yok` yan an cümlesi kaldırılır, `ana_olcum_yok` anlatılır. Yeni cümle: `"sonu": "yeniden_baglanti"` (single-line "sonu=yeniden_baglanti") on a main "silence_ms" moment means the game lost its main connection and reconnected; the player most likely saw a freeze or a reconnect. This is a real problem; its cause is unknown unless another layer (router, internet, host) was degraded at the same time.
- `fit_payload` kısa biçimi `yan_sicramalar`'ı zaten korur; ek iş yok.

- [ ] **Adım 1: Başarısız testleri yaz** (`tests/test_report_payload.py`)
  - `test_silence_ending_in_reconnect_is_marked`: kırmızı ana silence uyarısı 17:09:14–17:09:32, main_reconnect tanısı 17:09:32 → ilgili anda `sonu == "yeniden_baglanti"`; `genel_durum` değişmeden "dikkat".
  - `test_reconnect_shortly_after_silence_is_marked`: tanı bitişten 8 sn sonra → işaretli.
  - `test_reconnect_long_after_silence_is_not_marked`: tanı bitişten 30 sn sonra → `"sonu"` yok.
  - `test_single_line_moment_shows_reconnect_end`: an 6. sıradaysa (pencere yok) satır ` sonu=yeniden_baglanti` ile biter.
  - `test_side_moments_without_main_measurement_are_counted`: ana ölçümü olmayan 3 yan olay → `anlar`/`tek_satir_anlar`'da yok, `yan_sicramalar["ana_olcum_yok"] == 3`, `ana_etkilenmedi == 0`; `toplam_an` bunları saymaz; `ana=etkilendi` olan yan an anlarda kalır.
  - Var olan `olcum_yok` yan anlarının anlarda kaldığını bekleyen testler yeni davranışa göre güncellenir.
- [ ] **Adım 2: Testleri çalıştır, başarısız olduklarını gör**
  Run: `python3 -W error -m unittest tests.test_report_payload -v 2>&1 | tail -20` — yeni testler FAIL.
- [ ] **Adım 3: Kuralları uygula** (yukarıdaki maddeler; SYSTEM_PROMPT dahil). `tests/test_ai_client.py`'de SYSTEM_PROMPT'un `ana_olcum_yok` ve `yeniden_baglanti` sözcüklerini içerdiğini doğrulayan bir test ekle.
- [ ] **Adım 4: Bütün testleri çalıştır**
  Run: `python3 -W error -m unittest discover -s tests` — OK.
- [ ] **Adım 5: Gerçek veriyle kabul** — DB kopyası üzerinde 24 Kas 17:00 saati için `build_payload` çalıştır: a1 (`silence_ms`, 17682) `sonu == "yeniden_baglanti"` almalı; 23 Kas 10:00 saati için `anlar`+`tek_satir_anlar`'da `ana=olcum_yok` yan an kalmamalı, `yan_sicramalar.ana_olcum_yok` > 0 olmalı; `find_leaks` boş.
- [ ] **Adım 6: README.md / README.tr.md** — yan sıçrama cümlesine "ana bağlantı ölçülmezken olanlar da ayrıca sayılır" ve "yeniden bağlanmayla biten kesinti raporda belirtilir" anlamı eklenir.
- [ ] **Adım 7: Commit** — `feat: yeniden bağlanmayla biten kesinti işaretlenir, ana ölçülmezken olan yan sıçramalar sayılır`

### Görev 2: Cevapta sebep tutarlılığı ve düzeltme kaydı

**Files:**
- Modify: `aion2_ag_izleyici/ai_client.py` (`_moment_info`, `apply_payload_checks`, SYSTEM_PROMPT)
- Modify: `aion2_ag_izleyici/__main__.py` (`_format_report`)
- Test: `tests/test_ai_client.py`, `tests/test_cli.py`

**Interfaces:**
- Consumes: içerikteki an alanları (`katman`, `seviye`, `baslangic`, `sure_sn`) ve tek satırlık biçim `"<an_id> <kaynak> <katman>[ <hedef>] <metrik> <seviye> HH:MM:SS <N>sn ..."`; içeriğin `saat` alanı.
- Produces: `_moment_info(payload) -> dict[str, MomentInfo]`; `MomentInfo` = `(layer: str, level: str, start_s: float | None, end_s: float | None)` (Unix saniye; çözülemezse None). Düzeltilen an `"duzeltme": list[str]` alanı alır (Türkçe kısa açıklamalar). Var olan iki düzeltme (sarı → dusuk; route + oyun_sunucusu_yolu → belirsiz) da bu alana açıklama yazar.
- Sabit: `CAUSE_OVERLAP_MARGIN_S = 10`.

Kurallar (`apply_payload_checks`, var olan düzeltmelerden sonra):
1. `route` katmanında sebep `bilgisayar` → `belirsiz` (açıklama: "yol takibi bilgisayara bağlanamaz").
2. `host` / `nic` katmanında sebep `bilgisayar` ya da `belirsiz` dışındaysa → `belirsiz`.
3. Diğer katmanlarda (`main`, `yan`, `router`, `internet`, `tani`) sebep `bilgisayar` ise: içerikte, aralığı bu anın aralığıyla ±`CAUSE_OVERLAP_MARGIN_S` içinde kesişen bir `host` ya da `nic` anı (her seviye) yoksa sebep `belirsiz`, güven `dusuk` olur (açıklama: "aynı anda bilgisayar anı yok"). Anın ya da adayların zamanı çözülemiyorsa dokunulmaz.
- Tek satırlık anın zamanı: içerikteki `saat`'in tarihi + `HH:MM:SS`, `saat`'in saat dilimiyle; sonuç `saat + 1 saat`'ten büyükse bir gün geri alınır (gece yarısı). Bitiş = başlangıç + `N` sn.
- SYSTEM_PROMPT'a kural: "Only the moments in \"anlar\" and \"tek_satir_anlar\" can be causes; values below the yellow threshold are normal and must not be named as a possible cause of freezes. Say that two moments happened together only if their times overlap."
- `_format_report`: bir anda `duzeltme` listesi varsa kanıt satırından sonra `    Uygulama düzeltmesi: <açıklamalar "; " ile>` satırı yazılır. Alan yoksa çıktı değişmez.

- [ ] **Adım 1: Başarısız testleri yaz** (`tests/test_ai_client.py`)
  - `test_computer_cause_without_overlapping_host_moment_is_unknown`: içerik a1 = main silence 17:09:14 18 sn, a2 = host disk 17:29:02 12 sn; cevap a1 sebep bilgisayar güven yuksek → a1 `belirsiz`/`dusuk`, `duzeltme` dolu; a2 bilgisayar/yuksek değişmez.
  - `test_computer_cause_with_overlapping_host_moment_is_kept`: host anı 17:09:20 → a1 değişmez, `duzeltme` yok.
  - `test_route_computer_cause_is_unknown` ve `test_host_cause_outside_computer_is_unknown` (host + ev_agi → belirsiz).
  - `test_cause_check_across_midnight`: `saat` 2026-11-24T00:00:00+03:00, tek satırlık main anı `23:59:55 10sn`, host anı `00:00:02 12sn` → çakışır, değişmez.
  - `test_cause_check_on_short_payload`: yalnız `tek_satir_anlar` olan kısa içerikte kural 3 uygulanır.
  - Var olan sarı → dusuk testi `duzeltme` alanını da bekler.
  - `tests/test_cli.py`: `duzeltme`'li cevapta "Uygulama düzeltmesi:" satırı; `duzeltme`'siz eski cevapta satır yok.
- [ ] **Adım 2: Testleri çalıştır, FAIL gör** — `python3 -W error -m unittest tests.test_ai_client tests.test_cli -v 2>&1 | tail -20`
- [ ] **Adım 3: Uygula** (yukarıdaki kurallar ve arayüzler).
- [ ] **Adım 4: Bütün testler OK** — `python3 -W error -m unittest discover -s tests`
- [ ] **Adım 5: Gerçek veriyle kabul** — DB'den id 47–72 raporlarının saklı `payload` ve `response`'u okunur, `apply_payload_checks` uygulanır (yazma yok): id 72 a1 → belirsiz/dusuk; id 65 a1 → belirsiz. Değişen her an kimliği ve sebebiyle listelenir; beklenmeyen bir değişim varsa gerekçesi yazılır.
- [ ] **Adım 6: README.md / README.tr.md** — "iki tür abartı" cümlesi yeni düzeltmeleri (yol takibi bilgisayara bağlanmaz; aynı anda bilgisayar anı yoksa "bilgisayar" sebebi "belirsiz" olur; düzeltmeler raporda gösterilir) kapsayacak biçimde güncellenir.
- [ ] **Adım 7: Commit** — `fix: yapay zekâ sebebi katmana ve zamana uymuyorsa düzeltilir, düzeltme raporda görünür`

### Görev 3: Bilgisayar/ağ kartı/yol takibi kırmızısı ana bağlantı bozulmadıysa durumu yükseltmez

**Files:**
- Modify: `aion2_ag_izleyici/report_payload.py` (`_overall_status`, `_STATUS_RULE`)
- Test: `tests/test_report_payload.py`

**Interfaces:**
- Consumes: Görev 1'den sonraki an listesi (`_start`, `sure_sn`, `katman`, `seviye`).

Kural: `host` / `nic` / `route` katmanındaki kırmızı an "dikkat" sebebi ancak aralığı ±`STATUS_MERGE_GAP_MS` içinde bir ana bağlantı sorunuyla kesişirse olur. Ana bağlantı sorunu = `main` katmanında (sarı ya da kırmızı) bir an veya `ana_baglanti == "etkilendi"` olan bir yan an. Diğer bütün kurallar değişmez (router ve internet kırmızıları eskisi gibi sayılır). `_STATUS_RULE` metnindeki son koşul buna göre yeniden yazılır: "...or the computer, network card or route trace has a red moment while the main connection was degraded at the same time; otherwise iyi (good)."

- [ ] **Adım 1: Başarısız testleri yaz**
  - `test_host_red_alone_keeps_status_good`: tek an host disk kırmızı 12 sn, ana ölçümleri sağlıklı → "iyi".
  - `test_host_red_with_main_degradation_is_warning`: aynı host anı + çakışan ana `silence_ms` sarı anı → "dikkat" (Review Focus 5).
  - `test_route_red_alone_keeps_status_good`.
  - Var olan "host kırmızı → dikkat" testleri yeni kurala göre güncellenir.
- [ ] **Adım 2: FAIL gör** — `python3 -W error -m unittest tests.test_report_payload -v 2>&1 | tail -20`
- [ ] **Adım 3: Uygula.**
- [ ] **Adım 4: Bütün testler OK.**
- [ ] **Adım 5: Gerçek veriyle kabul** — DB kopyasında 23 Kas 20:00, 23 Kas 21:00 ve 24 Kas 16:00 saatleri için `build_payload(...)["genel_durum"] == "iyi"`; 24 Kas 17:00 için "dikkat" kalır (ana kesinti nedeniyle); 24 Kas 12:00 ve 13:00 değişmez ("dikkat").
- [ ] **Adım 6: README.md / README.tr.md** — durum kuralını anlatan cümle varsa güncellenir.
- [ ] **Adım 7: Commit** — `fix: bilgisayar kırmızısı ana bağlantı bozulmadıysa genel durumu dikkate çekmez`
