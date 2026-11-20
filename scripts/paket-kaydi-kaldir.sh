#!/usr/bin/env bash
# Paket kaydı servisini kaldırır. Şu komutla, yönetici izniyle çalıştırılır:
#   sudo bash scripts/paket-kaydi-kaldir.sh
# Servisi durdurur, servis dosyasını ve dönen arabellek klasörünü siler. Kırmızı anlardan
# saklanan anlık görüntüler ("saved" klasörü) silinmez. Tekrar çalıştırmak güvenlidir.
set -euo pipefail

UNIT_NAME="aion2-paket-kaydi.service"
UNIT_FILE="/etc/systemd/system/aion2-paket-kaydi.service"

if [ "$(id -u)" -ne 0 ]; then
  echo "Bu betik yönetici izniyle çalışmalı. Şunu dene: sudo bash scripts/paket-kaydi-kaldir.sh" >&2
  exit 1
fi

# Silinecek klasör, kurulumun servis dosyasına yazdığı yoldur (kurulum hangi yolu seçtiyse o).
# Servis dosyası yoksa, kuruluma benzer biçimde kullanıcının varsayılan yolu denenir.
RING_DIR=""
if [ -f "$UNIT_FILE" ]; then
  RING_DIR="$(sed -n 's/^ReadWritePaths=//p' "$UNIT_FILE" | head -n 1)"
fi
if [ -z "$RING_DIR" ] && [ -n "${SUDO_USER:-}" ] && [ "$SUDO_USER" != "root" ]; then
  HOME_DIR="$(getent passwd "$SUDO_USER" | cut -d: -f6 || true)"
  if [ -n "$HOME_DIR" ]; then
    RING_DIR="$HOME_DIR/.local/state/aion2-ag-izleyici/pcap/ring"
  fi
fi

if [ -f "$UNIT_FILE" ]; then
  systemctl disable --now aion2-paket-kaydi.service || true
fi
rm -f /etc/systemd/system/aion2-paket-kaydi.service
systemctl daemon-reload
systemctl reset-failed "$UNIT_NAME" 2>/dev/null || true
echo "Paket kaydı servisi durduruldu ve kaldırıldı."

# Yalnız ring klasörü gibi görünen bir yol silinir; başka bir şeyi silme riski alınmaz.
# Silme işini root değil, klasörün sahibi yapar; sembolik bağ üzerinden başka klasöre gidilmez.
case "$RING_DIR" in
  /*/aion2-ag-izleyici/pcap/ring)
    if [ -L "$RING_DIR" ]; then
      echo "Kayıt klasörü bir sembolik bağ (başka klasöre yönlendiren kısayol); güvenlik için silinmedi: $RING_DIR" >&2
    elif [ ! -d "$RING_DIR" ]; then
      echo "Dönen kayıt klasörü zaten yok."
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
          echo "Dönen kayıt klasörü silindi: $RING_DIR"
        fi
      fi
    fi
    echo "Saklanan anlık görüntüler (saved klasörü) korunur; istersen elle silebilirsin: $(dirname "$RING_DIR")/saved"
    ;;
  *)
    echo "Dönen kayıt klasörü bulunamadı; bir şey silinmedi. Varsa elle sil: ~/.local/state/aion2-ag-izleyici/pcap/ring" >&2
    ;;
esac
