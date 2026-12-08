#!/usr/bin/env bash
# Paket kaydı servisini kaldırır. Şu komutla, yönetici izniyle çalıştırılır:
#   sudo bash scripts/paket-kaydi-kaldir.sh
# Servisi durdurur, servis dosyasını, yetki kuralını ve dönen arabelleği (bellekte) siler. Kırmızı anlardan
# saklanan anlık görüntüler ("saved" klasörü) silinmez. Tekrar çalıştırmak güvenlidir.
set -euo pipefail

UNIT_NAME="aion2-paket-kaydi.service"
UNIT_FILE="/etc/systemd/system/aion2-paket-kaydi.service"

if [ "$(id -u)" -ne 0 ]; then
  echo "Bu betik yönetici izniyle çalışmalı. Şunu dene: sudo bash scripts/paket-kaydi-kaldir.sh" >&2
  exit 1
fi

# Güncel kurulumda dönen kayıt bellekte (/run/aion2-paket-kaydi) durur; servis durdurulduktan
# sonra aşağıda silinir. Önceki sürüm kaydı kullanıcının ev klasörüne yazıyordu; o klasör
# kaldıysa o da silinir.
RING_DIR=""
if [ -n "${SUDO_USER:-}" ] && [ "$SUDO_USER" != "root" ]; then
  HOME_DIR="$(getent passwd "$SUDO_USER" | cut -d: -f6 || true)"
  if [ -n "$HOME_DIR" ]; then
    RING_DIR="$HOME_DIR/.local/state/aion2-ag-izleyici/pcap/ring"
  fi
fi

# Yetki kuralı önce silinir: açık kalan uygulama kaldırma sürerken servisi yeniden başlatamasın.
rm -f /etc/polkit-1/rules.d/50-aion2-paket-kaydi.rules
WAS_INSTALLED=0
if [ -f "$UNIT_FILE" ]; then
  WAS_INSTALLED=1
  systemctl disable --now aion2-paket-kaydi.service || true
  systemctl stop aion2-paket-kaydi.service || true
fi
rm -f /etc/systemd/system/aion2-paket-kaydi.service
systemctl daemon-reload
systemctl reset-failed "$UNIT_NAME" 2>/dev/null || true
echo "Paket kaydı servisi durduruldu ve kaldırıldı."
# /run root'a ait; kullanıcı bu yolu başka yere yönlendiremez. rm -rf içerideki bağları izlemez.
if [ -d /run/aion2-paket-kaydi ] && [ ! -L /run/aion2-paket-kaydi ]; then
  rm -rf -- /run/aion2-paket-kaydi
  echo "Bellekteki dönen kayıt silindi."
elif [ "$WAS_INSTALLED" -eq 1 ]; then
  echo "Bellekteki dönen kayıt zaten yoktu."
fi

# Yalnız ring klasörü gibi görünen bir yol silinir; başka bir şeyi silme riski alınmaz.
# Silme işini root değil, klasörün sahibi yapar; sembolik bağ üzerinden başka klasöre gidilmez.
case "$RING_DIR" in
  /*/aion2-ag-izleyici/pcap/ring)
    if [ -L "$RING_DIR" ]; then
      echo "Kayıt klasörü bir sembolik bağ (başka klasöre yönlendiren kısayol); güvenlik için silinmedi: $RING_DIR" >&2
    elif [ ! -d "$RING_DIR" ]; then
      :   # önceki sürümden kalan klasör yok
    else
      OWNER="$(stat -c %U -- "$RING_DIR")"
      OWNER_HOME="$(getent passwd "$OWNER" | cut -d: -f6 || true)"
      if [ "$OWNER" = "root" ]; then
        echo "Kayıt klasörü root'a ait; güvenlik için silinmedi: $RING_DIR" >&2
      else
        # Klasörün üzerindeki parçalardan biri sembolik bağsa silinmez.
        if [ -n "$OWNER_HOME" ] && [ "${RING_DIR#"$OWNER_HOME"/}" != "$RING_DIR" ]; then
          LINK_BASE="$OWNER_HOME"
        else
          LINK_BASE="${RING_DIR%/aion2-ag-izleyici/pcap/ring}"
        fi
        CURRENT="$LINK_BASE"
        LINKED=""
        IFS=/ read -r -a PARTS <<< "${RING_DIR#"$LINK_BASE"/}"
        for PART in "${PARTS[@]}"; do
          CURRENT="$CURRENT/$PART"
          if [ -L "$CURRENT" ]; then
            LINKED="$CURRENT"
          fi
        done
        if [ -n "$LINKED" ]; then
          echo "Kayıt klasörünün yolunda sembolik bağ var; güvenlik için silinmedi: $LINKED" >&2
        else
          runuser -u "$OWNER" -- rm -rf -- "$RING_DIR"
          echo "Önceki sürümden kalan kayıt klasörü silindi: $RING_DIR"
        fi
      fi
    fi
    echo "Saklanan anlık görüntüler (saved klasörü) korunur; istersen elle silebilirsin: $(dirname "$RING_DIR")/saved"
    ;;
  *)
    echo "Önceki sürümden kalan bir kayıt klasörü varsa elle silebilirsin: ~/.local/state/aion2-ag-izleyici/pcap/ring"
    echo "Saklanan anlık görüntüler (saved klasörü) korunur; istersen elle silebilirsin: ~/.local/state/aion2-ag-izleyici/pcap/saved"
    ;;
esac
