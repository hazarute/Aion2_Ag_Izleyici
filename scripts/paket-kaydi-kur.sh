#!/usr/bin/env bash
# Paket kaydı servisini kurar: tcpdump'ı yalnızca paket BAŞLIKLARINI kaydeden, dönen (20 x 10 MB)
# bir sistem servisi olarak çalıştırır. Şu komutla, yönetici izniyle çalıştırılır:
#   sudo bash scripts/paket-kaydi-kur.sh
# Servis yalnızca dinler ve dosyaya yazar. Ağ ayarlarına, güvenlik duvarına ve DNS'e dokunmaz,
# tcpdump'a kalıcı yetki vermez. Tekrar çalıştırmak güvenlidir.
set -euo pipefail

UNIT_NAME="aion2-paket-kaydi.service"
UNIT_FILE="/etc/systemd/system/aion2-paket-kaydi.service"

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

if [ "$(ps -eo args | grep -c '[W]in64/AION2.exe' || true)" -gt 0 ]; then
  echo "Oyun açıkken kurulum yapılmaz. Oyunu kapat ve betiği yeniden çalıştır." >&2
  exit 1
fi

if [ ! -x /usr/bin/tcpdump ]; then
  echo "tcpdump bulunamadı (/usr/bin/tcpdump). Bu betik onu kurmaz; önce sistemin paket yöneticisiyle kur, sonra yeniden çalıştır." >&2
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

# Uygulama kayıt klasörünü ${XDG_STATE_HOME:-~/.local/state}/aion2-ag-izleyici/pcap/ring olarak arar.
# Betik root olarak çalıştığı için kullanıcının XDG_STATE_HOME'unu ancak sudo onu aktardıysa
# (örn. `sudo -E`) görür; sudo çoğunlukla ortamı temizler. Aktarılmadıysa varsayılan yol
# (ev klasörü + .local/state) kullanılır. Aktarılan değer mutlak bir yol değilse yok sayılır.
STATE_BASE="$HOME_DIR/.local/state"
if [ -n "${XDG_STATE_HOME:-}" ]; then
  case "$XDG_STATE_HOME" in
    /*) STATE_BASE="${XDG_STATE_HOME%/}" ;;
    *) echo "XDG_STATE_HOME değeri mutlak bir yol değil; yok sayıldı." ;;
  esac
fi
RING_DIR="$STATE_BASE/aion2-ag-izleyici/pcap/ring"

# Yol servis dosyasına yazılacak; boşluk, tırnak ve systemd'nin özel karakterleri sorun çıkarır.
case "$RING_DIR" in
  *[[:space:]\"\'\\%\$]*)
    echo "Kayıt klasörünün yolunda boşluk veya özel karakter var, kurulum yapılamıyor: $RING_DIR" >&2
    exit 1 ;;
esac

# Yolun üzerinde sembolik bağ (başka bir klasöre yönlendiren kısayol) varsa durulur: kullanıcının
# kontrol ettiği bir yol, root'un başka bir klasöre dokunmasına yol açmamalı. Kontrol, kullanıcının
# ev klasöründen aşağıya doğru her parça için yapılır (ev klasörü dışındaysa durum klasöründen).
if [ "${RING_DIR#"$HOME_DIR"/}" != "$RING_DIR" ]; then
  LINK_BASE="$HOME_DIR"
else
  LINK_BASE="$STATE_BASE"
fi
CURRENT="$LINK_BASE"
IFS=/ read -r -a PARTS <<< "${RING_DIR#"$LINK_BASE"/}"
for PART in "${PARTS[@]}"; do
  CURRENT="$CURRENT/$PART"
  if [ -L "$CURRENT" ]; then
    echo "Kayıt klasörünün yolunda sembolik bağ (başka klasöre yönlendiren kısayol) var, güvenlik için kurulum yapılmıyor: $CURRENT" >&2
    echo "Bu kısayolu kaldırıp betiği yeniden çalıştır." >&2
    exit 1
  fi
done

# Klasörü ve izni kullanıcının kendisi ayarlar (root değil); üst klasörler de ona ait olur.
# tcpdump -Z ile dosyaları da bu kullanıcı olarak yazar, uygulama bunları okuyabilir.
runuser -u "$KULLANICI" -- mkdir -p "$RING_DIR"
if [ "$(stat -c %U -- "$RING_DIR")" != "$KULLANICI" ]; then
  echo "Kayıt klasörü '$KULLANICI' kullanıcısına ait değil, kurulum yapılmıyor: $RING_DIR" >&2
  exit 1
fi
runuser -u "$KULLANICI" -- chmod 700 "$RING_DIR"
echo "Kayıt klasörü: $RING_DIR"
echo "Uygulamanın kullandığı klasör farklıysa (XDG_STATE_HOME ayarlıysa) betiği 'sudo -E bash scripts/paket-kaydi-kur.sh' ile çalıştır."

cat > "$UNIT_FILE" <<UNIT
[Unit]
Description=Aion 2 Ağ İzleyici paket başlığı kaydı (yalnız başlık, dönen 20x10 MB)
After=network-online.target
StartLimitIntervalSec=300
StartLimitBurst=5
[Service]
ExecStart=/usr/bin/tcpdump -i any -n -p -s 96 -U -Z ${KULLANICI} -C 10 -W 20 -w ${RING_DIR}/kayit.pcap "tcp port 13328 or (udp and not port 53 and not port 443 and not port 123 and not port 5353 and not port 2408)"
Restart=on-failure
RestartSec=10
ProtectSystem=strict
ReadWritePaths=${RING_DIR}
PrivateTmp=yes
[Install]
WantedBy=multi-user.target
UNIT
chmod 644 "$UNIT_FILE"

WAS_ACTIVE=0
if systemctl is-active --quiet "$UNIT_NAME"; then
  WAS_ACTIVE=1
fi

systemctl daemon-reload
systemctl enable --now aion2-paket-kaydi.service
if [ "$WAS_ACTIVE" -eq 1 ]; then
  systemctl restart "$UNIT_NAME"   # servis zaten çalışıyordu: yeni ayar için yeniden başlat
fi

sleep 5
if systemctl is-active --quiet aion2-paket-kaydi.service \
    && [ -n "$(find "$RING_DIR" -maxdepth 1 -name 'kayit.pcap*' -print -quit)" ]; then
  echo "Paket kaydı kuruldu ve çalışıyor."
  echo "Kayıt klasörü: $RING_DIR (en çok 200 MB, yalnız paket başlıkları)."
  echo "Kaldırmak için: sudo bash scripts/paket-kaydi-kaldir.sh"
else
  echo "Servis kuruldu ama çalıştığı doğrulanamadı." >&2
  echo "Durumu görmek için: systemctl status $UNIT_NAME" >&2
  exit 1
fi
