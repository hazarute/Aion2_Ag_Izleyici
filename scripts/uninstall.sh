#!/usr/bin/env bash
# Ağ İzleyici kısayollarını kaldırır: yalnızca install.sh'nin yazdığı dört dosyayı siler.
# Veritabanına, günlüklere ve başka hiçbir şeye dokunmaz. Tekrar çalıştırmak güvenlidir.
set -euo pipefail

SCRIPT_DIR="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
# shellcheck source=lib.sh
. "$SCRIPT_DIR/lib.sh"

remove_entry() {
  local target="$1/$2"
  if [ -f "$target" ] || [ -L "$target" ]; then
    rm -f -- "$target"
    echo "Silindi: $target"
  fi
}

remove_both() {
  remove_entry "$1" "$DESKTOP_FILE_MAIN"
  remove_entry "$1" "$DESKTOP_FILE_STOP"
}

APPS_DIR="$(applications_dir)"
remove_both "$APPS_DIR"
DESKTOP_DIR="$(find_desktop_dir)"
if [ -n "$DESKTOP_DIR" ]; then
  remove_both "$DESKTOP_DIR"
fi

if command -v update-desktop-database >/dev/null 2>&1 && [ -d "$APPS_DIR" ]; then
  update-desktop-database "$APPS_DIR" >/dev/null 2>&1 || true
fi

DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
STATE_HOME="${XDG_STATE_HOME:-$HOME/.local/state}"
echo "Kısayollar kaldırıldı."
echo "Veritabanı silinmedi: ${AG_IZLEYICI_DB:-$DATA_HOME/aion2-ag-izleyici/izleyici.db}"
echo "Günlük klasörü silinmedi: $STATE_HOME/aion2-ag-izleyici"
echo "İstersen bunları elle silebilirsin."
