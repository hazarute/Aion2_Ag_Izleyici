#!/usr/bin/env bash
# Ağ İzleyici kısayollarını kurar: masaüstüne ve uygulama menüsüne iki .desktop dosyası yazar.
# Yalnızca kullanıcının kendi klasörlerine yazar; yönetici izni gerekmez. Tekrar çalıştırmak güvenlidir.
set -euo pipefail

SCRIPT_DIR="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"
# shellcheck source=lib.sh
. "$SCRIPT_DIR/lib.sh"

LAUNCHER="$PROJECT_ROOT/bin/ag-izleyici"
if [ ! -f "$LAUNCHER" ]; then
  echo "Başlatıcı bulunamadı: $LAUNCHER" >&2
  exit 1
fi
case "$PROJECT_ROOT" in
  *$'\n'*) echo "Proje klasörü yolunda satır sonu karakteri olamaz." >&2; exit 1 ;;
esac
chmod +x "$LAUNCHER"

# Desktop Entry `Exec` değerinde, çift tırnaklı yolun özel karakterleri kaçırılır:
# % -> %%, " -> \", $ -> \$, ` -> \`, \ -> \\\\ (iki kaçış katmanı).
escape_exec_path() {
  local text="$1" out="" char i
  for ((i = 0; i < ${#text}; i++)); do
    char="${text:i:1}"
    case "$char" in
      '%') out+='%%' ;;
      '\') out+='\\\\' ;;
      '"') out+='\"' ;;
      '$') out+='\$' ;;
      '`') out+='\`' ;;
      *) out+="$char" ;;
    esac
  done
  printf '%s' "$out"
}
EXEC_PATH="$(escape_exec_path "$LAUNCHER")"

# write_entry <klasör> <dosya adı> <başlık> <açıklama> <komut> <simge>
write_entry() {
  local target="$1/$2"
  mkdir -p "$1"
  if [ -L "$target" ]; then
    rm -f "$target"   # sembolik bağın gösterdiği dosyaya yazılmasın
  fi
  cat > "$target" <<ENTRY
[Desktop Entry]
Type=Application
Name=$3
Comment=$4
Exec="$EXEC_PATH" $5
Icon=$6
Terminal=false
Categories=Network;
ENTRY
  chmod +x "$target"
}

write_both() {
  write_entry "$1" "$DESKTOP_FILE_MAIN" "Ağ İzleyici" \
    "Aion 2 ağ bağlantısını izler ve tarayıcıda gösterir" "start" "network-wired"
  write_entry "$1" "$DESKTOP_FILE_STOP" "Ağ İzleyiciyi Kapat" \
    "Çalışan Ağ İzleyici'yi kapatır" "stop" "process-stop"
}

APPS_DIR="$(applications_dir)"
write_both "$APPS_DIR"
echo "Uygulama menüsüne yazıldı: $APPS_DIR"

DESKTOP_DIR="$(find_desktop_dir)"
if [ -n "$DESKTOP_DIR" ]; then
  write_both "$DESKTOP_DIR"
  echo "Masaüstüne yazıldı: $DESKTOP_DIR"
else
  echo "Masaüstü klasörü bulunamadı; masaüstü simgeleri atlandı (uygulama menüsündeki kısayollar kuruldu)."
fi

if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$APPS_DIR" >/dev/null 2>&1 || true
fi

echo "Kısayollar: 'Ağ İzleyici' (açar) ve 'Ağ İzleyiciyi Kapat' (kapatır)."
echo "Masaüstü ilk tıklamada \"güvenilir mi\" diye sorarsa \"Çalıştır\" veya \"Güven\" seçin."
