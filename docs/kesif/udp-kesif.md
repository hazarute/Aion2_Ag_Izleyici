# UDP keşfi: Aion 2 oyun trafiği

Tarih ve saat: 2026-11-19 14:28 (yerel saat, +03:00). WARP durumu ölçümden hemen önce: `Connected` (bağlı), ağ sağlıklı.
Araç: `python3 tools/udp_kesif.py --sure 60` (yalnızca okur: `ss -uanpH`, `ip route get`, `ip -br addr show dev`, `/sys/class/net/.../statistics` ve `ss -tinpH`; hiçbir paket göndermez, ağ ayarlarına dokunmaz).
Araç sürümü: Görev 4 düzeltme turu 1 sonrası (TCP segment farkı soket başına hesaplanır).

## Ölçüm sonucu (araç çıktısı, birebir)

```
UDP keşfi (yalnızca okuma): 60 saniye, 270 okuma.

Oyunun UDP soket sayısı (aynı anda en çok): 28
Karşı adresi belli (bağlı) UDP soket sayısı: 0
Görülen karşı adresler: yok (soketlerin hiçbirinin karşı adresi belli değil)
Kuyruğu (Recv-Q/Send-Q) hiç dolan soket sayısı: 0

Oyunun kullandığı arayüz: CloudflareWARP
Tahmini TCP dışı paket hızı (UDP ve diğer): giden 9.7 paket/sn, gelen 10.5 paket/sn
```

## Sade yorum

- Oyunun 28 UDP soketi var, ama hiçbirinin karşı adresi belli değil. Yani oyun bu soketleri bir sunucuya "bağlamamış". Bağlantısız UDP soketi, her pakette adresi ayrıca yazarak veri gönderebilir; bu yüzden "karşı adres yok" demek "trafik yok" demek değildir.
- Arayüzde TCP dışı trafik yaklaşık 10 paket/sn giden, 10 paket/sn gelen. Bu düşük bir hız. Kendi başına bir oyun sunucusuyla yoğun UDP konuşmasına benzemiyor. Ancak bu sayıya WARP'ın kendi denetim trafiği, tarayıcı (QUIC), Discord ve DNS gibi başka programlar da karışır; ne kadarının oyundan geldiği bu ölçümden ayrılamıyor.
- Soketlerin hiçbirinin kuyruğu dolmadı: gelen veya giden paket birikmesi görülmedi.
- Bilinmeyenler: ölçüm sırasında karakterin gerçekten hareket edip etmediği ve yakında başka oyuncu olup olmadığı bu belgeye girmeden önce doğrulanmadı. Oyun boştayken ve hareket halindeyken fark ölçülmedi. Hangi karşı adreslere UDP gittiği (varsa) bu araçla görülemez; bunun için paket yakalama gerekir (`tcpdump`, yönetici yetkisi ister).
- Sonuç: oyunun belirgin bir UDP trafiği olduğuna dair kanıt bulunamadı, ama yokluğu da kanıtlanmadı.

## İkinci adım: tcpdump ile pasif dinleme (kullanıcı onayıyla)

Tarih: 2026-11-19, 14:34:10 - 14:35:25 (yaklaşık 75 sn). Komut (kullanıcı kendisi, yönetici yetkisiyle çalıştırdı): `sudo timeout 90 tcpdump -ni CloudflareWARP -p -c 500 udp`. Yalnızca UDP paketlerinin üst bilgisini okur, hiçbir şey göndermez. `tcpdump` bu amaçla kullanıcının izniyle kuruldu (`sudo pacman -S tcpdump`, sürüm 4.99.7).
Sonuç: 109 paket yakalandı, 0 paket çekirdek tarafından düşürüldü.

| Tür | Paket |
|---|---|
| Google QUIC (tarayıcı, IPv6 443) | 62 |
| DNS (ad çözme) | 41 |
| NTP (saat eşitleme) | 4 |
| Diğer (tek bir adrese 1300 baytlık bir paket, iki parça) | 2 |
| Oyun sunucusu adreslerine (193.202.112.x, 20.113.126.57, 216.107.254.84) UDP | 0 |

(Sayılar `udp-dinleme.txt` dosyasından birbirini dışlayan sınıflarla sayıldı: 62+41+4+2 = 109.)

Sade yorum:
- Oyunun bağlandığı üç adresin hiçbirine UDP paketi gitmedi veya gelmedi. Oyunun gerçek trafiği TCP üzerinden akıyor (ana bağlantı 193.202.112.x:13328).
- DNS sorgularından biri oyunun kendi servisine ait (`lime-frankfurt-p4-api.plaync.com`, cevap 20.113.126.57). Bu da o adresin oyunun yardımcı sunucusu olduğunu doğruluyor; trafiği zaten TCP üzerinden izleniyor.
- Tek "diğer" paket 212.102.63.140:27029 adresine gitti. Bu adresin ne olduğunu bilmiyoruz (port numarası Steam'in sık kullandığı aralıkta, ama bu bir tahmin).
- Bilinmeyen: dinleme sırasında karakterin ne kadar hareket ettiği bu kayıttan anlaşılamaz. Oyun dünyasında sunucuya giden UDP olsaydı 75 saniyede en az birkaç paket görülmesi beklenirdi; hiç görülmedi.
- Sonuç: bu ölçümde oyundan UDP trafiği yok. UDP ölçüm yolu eklemek için bir gerekçe bulunamadı.

## Karar (2026-11-19): UDP "bilinen sınır" olarak belgelenir

Seçenek (a). Kullanıcı karakterin ölçüm sırasında sürekli hareket ettiğini (toplama, NPC kesme, ışınlanma, yakında başka oyuncular) doğruladı ve kararı daha güçlü bir modele (Opus) bıraktı; Opus değerlendirmesi de (a) yönünde. Plan Görev 5'ten değişmeden devam eder; ilk sürümde UDP ölçüm yolu yoktur.

Kalan risk: tek ve kısa örnek; zindan, büyük baskın ve sesli sohbet denenmedi; dinleme yalnızca WARP arayüzünde yapıldı. UDP'ye yeniden bakmayı gerektirecek işaret: kullanıcı donma yaşadığı anda oyunun ana TCP bağlantısının RTT'si ve yeniden gönderim sayısı sakin kalıyorsa ve bu tekrar ediyorsa. O zaman aynı dinleme zindan/baskında bir kez daha yapılabilir.

README "Bilinen sınırlar" cümlesi (Görev 11'de kullanılır): "Uygulama yalnızca oyunun TCP bağlantılarını ölçer; 2026-11-19'daki ölçümde oyunun sunucularıyla UDP trafiği görülmedi, ancak zindan, baskın veya sesli sohbet gibi durumlarda UDP kullanılıyorsa bu uygulama onu göremez."
