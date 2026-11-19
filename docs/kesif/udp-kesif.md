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
