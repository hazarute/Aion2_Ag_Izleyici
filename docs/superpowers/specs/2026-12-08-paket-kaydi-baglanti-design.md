# Paket kaydını uygulamaya bağlama

2026-12-08. Kullanıcı onayladı.

## Amaç ve neden

Paket kaydı uygulamanın parçasıdır ama ayrı bir sistem servisi olarak açılışta kendi
başına başlıyor; uygulama kapatılınca çalışmaya devam ediyor. Kullanıcı bunu yanlış buluyor:
kayıt uygulamayla açılmalı, uygulamayla kapanmalı.

## Beklenen davranış

- Uygulama açılınca kayıt başlar, kapanınca durur.
- Bilgisayar açılışında kayıt kendi başına başlamaz.
- Arayüzdeki "Durdur" ölçümü duraklatınca kayıt da durur; "Başlat" ile geri gelir.
- Uygulama çökse ya da zorla kapatılsa da kayıt kapanır.
- Yönetici şifresi yalnız kurulumda bir kez girilir. Kurulum oyun kapalıyken yapılır.
- Kayıt kurulu değilse ya da açılamıyorsa uygulamanın geri kalanı aynen çalışır.

## Kapsam dışı

- Kaydın neyi yakaladığı, nerede ve ne kadar tuttuğu değişmez.
- Diske ayrılmış eski anlık görüntülere dokunulmaz.
- Uygulamanın kendi otomatik başlatma ayarı değişmez.

## Kısıtlar

- Trafiği okumak yönetici izni ister; uygulama normal kullanıcı olarak çalışır.
- Uygulamaya verilen izin yalnız bu tek servisi başlatıp durdurmaya yeter.
- tcpdump'a kalıcı yetki verilmez.
- Ağ ayarlarına, güvenlik duvarına, DNS'e dokunulmaz.
- Testler gerçek HOME, veritabanı ya da systemctl'e dokunmaz.
- Bu iş bitince uygulama ve kayıt, kullanıcı istemedikçe açık bırakılmaz.

## Yollar

1. **Seçilen:** sistem servisi kalır, açılışta etkin değildir; yalnız bu servis için dar bir
   izinle uygulama başlatıp durdurur. Bedeli: kurulumda bir yetki kuralı daha.
2. Uygulama tcpdump'ı kendi alt süreci olarak çalıştırır. Bağ doğal olur ama bir programa
   tüm trafiği dinleme yetkisi kalıcı olarak verilir. Gereğinden geniş.
3. Servis açılışta çalışıp uygulamayı bekler. Hâlâ kendi başına açılan ayrı bir parça olur.

## Kurana bırakılanlar

Yetki kuralının biçimi, çökme durumunda kaydın nasıl kapatılacağı, mevcut kurulum ve
kaldırma betiklerinin nasıl güncelleneceği.
