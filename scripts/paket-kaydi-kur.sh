#!/usr/bin/env bash
# Paket kaydı servisini kurar: tcpdump'ı her paketin yalnız ilk 96 baytını kaydeden, dönen (20 x 10 MB)
# bir sistem servisi olarak kurar. Servis açılışta kendiliğinden başlamaz: Ağ İzleyici ölçüm yaparken
# açar, kapanınca durdurur; bunun için kullanıcıya yalnız bu servisi başlatıp durdurma izni yazılır.
# Dönen kayıt bellekte durur (SSD'ye yazılmaz). Şu komutla, yönetici izniyle çalıştırılır:
#   sudo bash scripts/paket-kaydi-kur.sh
# Servis yalnızca dinler ve dosyaya yazar. Ağ ayarlarına, güvenlik duvarına ve DNS'e dokunmaz,
# tcpdump'a kalıcı yetki vermez. Tekrar çalıştırmak güvenlidir.
set -euo pipefail

UNIT_NAME="aion2-paket-kaydi.service"
UNIT_FILE="/etc/systemd/system/aion2-paket-kaydi.service"
RULE_FILE="/etc/polkit-1/rules.d/50-aion2-paket-kaydi.rules"

if [ "$(id -u)" -ne 0 ]; then
  echo "Bu betik yönetici izniyle çalışmalı. Şunu dene: sudo bash scripts/paket-kaydi-kur.sh" >&2
  exit 1
fi

# Servis, kaydı kurulumu başlatan kullanıcının klasörüne yazar; kim olduğunu SUDO_USER söyler.
if [ -z "${SUDO_USER:-}" ] || [ "$SUDO_USER" = "root" ]; then
  echo "Kurulum 'sudo' ile, normal kullanıcı hesabından başlatılmalı (doğrudan root olarak değil)." >&2
  echo "Şunu dene: sudo bash scripts/paket-kaydi-kur.sh" >&2
  exit 1
fi
KULLANICI="$SUDO_USER"
# Ad, yetki kuralına metin olarak yazılır; kuralı bozabilecek karakter kabul edilmez.
if [[ ! "$KULLANICI" =~ ^[A-Za-z0-9_.-]+$ ]]; then
  echo "Kullanıcı adında beklenmeyen karakter var; kurulum yapılmadı." >&2
  exit 1
fi

if [ "$(ps -eo args | grep -c '[W]in64/AION2.exe' || true)" -gt 0 ]; then
  echo "Oyun açıkken kurulum yapılmaz. Oyunu kapat ve betiği yeniden çalıştır." >&2
  exit 1
fi

if [ ! -x /usr/bin/tcpdump ]; then
  echo "tcpdump bulunamadı (/usr/bin/tcpdump). Bu betik onu kurmaz; önce sistemin paket yöneticisiyle kur, sonra yeniden çalıştır." >&2
  exit 1
fi

if [ ! -d "$(dirname "$RULE_FILE")" ]; then
  echo "Yetki kuralı klasörü yok (polkit kurulu değil gibi görünüyor); kurulum yapılamıyor." >&2
  exit 1
fi

if ! command -v runuser >/dev/null 2>&1; then
  echo "'runuser' komutu bulunamadı; kurulum yapılamıyor." >&2
  exit 1
fi

HOME_DIR="$(getent passwd "$KULLANICI" | cut -d: -f6 || true)"
if [ -z "$HOME_DIR" ] || [ ! -d "$HOME_DIR" ]; then
  echo "'$KULLANICI' kullanıcısının ev klasörü bulunamadı." >&2
  exit 1
fi

# Dönen kayıt bellekte (RAM) tutulur, SSD'ye yazılmaz: /run bellekte duran bir dosya sistemidir
# ve bilgisayar kapanınca boşalır. Klasörü servis her başlarken `install -d` ile açar ve sahibini
# kullanıcı yapar (tcpdump -Z ile dosyaları kullanıcı olarak yazar, uygulama buradan okur).
# systemd'nin RuntimeDirectory= özelliği kullanılmaz: User= olmayan serviste klasörü her komut
# başlarken yeniden root'a verir ve uygulama kayıtları okuyamaz. /run root'a ait olduğu için
# kullanıcı bu yolu başka yere yönlendiremez. Yol uygulamadaki paths.PCAP_RING_DIR ile aynıdır.
RING_DIR="/run/aion2-paket-kaydi"
GRUP="$(id -gn "$KULLANICI")"
OLD_RING_DIR="$HOME_DIR/.local/state/aion2-ag-izleyici/pcap/ring"

# Eski sürüm servisi açılışta başlatıyordu; o bağ, birim dosyası yeniden yazılmadan önce kaldırılır.
if [ -f "$UNIT_FILE" ]; then
  systemctl disable "$UNIT_NAME" 2>/dev/null || true
fi

cat > "$UNIT_FILE" <<UNIT
[Unit]
Description=Aion 2 Ağ İzleyici paket başlığı kaydı (paket başına ilk 96 bayt, bellekte dönen 20x10 MB)
After=network-online.target
StartLimitIntervalSec=300
StartLimitBurst=20
[Service]
ExecStartPre=+/usr/bin/install -d -o ${KULLANICI} -g ${GRUP} -m 0700 ${RING_DIR}
ExecStart=/usr/bin/tcpdump -i any -n -p -s 96 -U -Z ${KULLANICI} -C 10 -W 20 -w ${RING_DIR}/kayit.pcap "tcp port 13328 or (udp and not port 53 and not port 443 and not port 123 and not port 5353 and not port 2408)"
Restart=on-failure
RestartSec=10
ProtectSystem=strict
ReadWritePaths=-${RING_DIR}
PrivateTmp=yes
UNIT
chmod 644 "$UNIT_FILE"

cat > "$RULE_FILE" <<RULE
// Aion 2 Ağ İzleyici: ${KULLANICI} yalnız paket kaydı servisini şifresiz başlatıp durdurabilir.
polkit.addRule(function(action, subject) {
    var verb = action.lookup("verb");
    if (action.id == "org.freedesktop.systemd1.manage-units" &&
        action.lookup("unit") == "${UNIT_NAME}" &&
        (verb == "start" || verb == "stop") &&
        subject.user == "${KULLANICI}") {
        return polkit.Result.YES;
    }
});
RULE
chmod 644 "$RULE_FILE"

systemctl daemon-reload
systemctl stop "$UNIT_NAME" 2>/dev/null || true   # çalışıyorsa yeni ayarla baştan başlasın
sleep 2   # yetki kuralı okunsun

# Deneme, uygulamanın yapacağı gibi kullanıcının kendisi olarak yapılır.
if ! runuser -u "$KULLANICI" -- systemctl --no-ask-password start "$UNIT_NAME"; then
  echo "Servis kuruldu ama '$KULLANICI' onu başlatamadı (yetki kuralı işlemedi)." >&2
  exit 1
fi

# Önceki sürümün SSD'deki kayıt klasörü artık kullanılmaz; kullanıcının kendisi olarak silinir
# (root olarak değil). Sembolik bağsa (başka klasöre yönlendiren kısayol) dokunulmaz.
if [ -d "$OLD_RING_DIR" ] && [ ! -L "$OLD_RING_DIR" ]; then
  runuser -u "$KULLANICI" -- rm -rf -- "$OLD_RING_DIR"
  echo "Eski (SSD'deki) kayıt klasörü silindi: $OLD_RING_DIR"
fi

sleep 5
DENEME_TAMAM=0
if systemctl is-active --quiet aion2-paket-kaydi.service \
    && [ -n "$(runuser -u "$KULLANICI" -- find "$RING_DIR" -maxdepth 1 -name 'kayit.pcap*' -print -quit 2>/dev/null)" ]; then
  DENEME_TAMAM=1
fi
runuser -u "$KULLANICI" -- systemctl --no-ask-password stop "$UNIT_NAME" || systemctl stop "$UNIT_NAME"

if [ "$DENEME_TAMAM" -eq 1 ]; then
  echo "Paket kaydı kuruldu."
  echo "Kendiliğinden başlamaz: Ağ İzleyici açılınca başlar, kapanınca durur. Uygulama açıksa kapatıp yeniden aç."
  echo "Kayıt klasörü: $RING_DIR (bellekte, en çok 200 MB, paket başına ilk 96 bayt; SSD'ye yazılmaz)."
  echo "Kaldırmak için: sudo bash scripts/paket-kaydi-kaldir.sh"
else
  echo "Servis kuruldu ama çalıştığı ya da kayıtların senin hesabınla okunabildiği doğrulanamadı." >&2
  echo "Durumu görmek için: systemctl status $UNIT_NAME" >&2
  exit 1
fi
