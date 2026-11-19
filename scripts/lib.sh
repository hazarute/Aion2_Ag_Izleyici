# install.sh ve uninstall.sh'nin ortak işlevleri (doğrudan çalıştırılmaz, `source` edilir).
# Yalnızca kullanıcının kendi klasörleriyle çalışır; yönetici izni gerektirmez.

: "${HOME:?HOME tanımlı olmalı}"

DESKTOP_FILE_MAIN="aion2-ag-izleyici.desktop"
DESKTOP_FILE_STOP="aion2-ag-izleyici-kapat.desktop"

# Uygulama menüsü klasörü (kullanıcıya ait).
applications_dir() {
  printf '%s' "${XDG_DATA_HOME:-$HOME/.local/share}/applications"
}

# Geçerli bir masaüstü klasörü mü? Mutlak yol olmalı ve $HOME'un kendisi olmamalı.
is_valid_desktop_dir() {
  case "$1" in
    /*) ;;
    *) return 1 ;;
  esac
  local home="${HOME%/}" dir="${1%/}"
  [ "$dir" != "$home" ] && [ -n "$dir" ]
}

# Masaüstü klasörünü bulup DESKTOP_DIR değişkenine yazar (bulunamazsa boş).
# Sıra: geçerli XDG_DESKTOP_DIR, sonra `xdg-user-dir DESKTOP`, o da yoksa yalnızca var olan
# $HOME/Desktop. Geçersiz XDG_DESKTOP_DIR (göreli yol ya da $HOME) yok sayılır ve söylenir.
# (`xdg-user-dir` masaüstü ayarlı değilse $HOME döner; bu da geçerli sayılmaz.)
resolve_desktop_dir() {
  DESKTOP_DIR=""
  if [ -n "${XDG_DESKTOP_DIR:-}" ]; then
    if is_valid_desktop_dir "$XDG_DESKTOP_DIR"; then
      DESKTOP_DIR="$XDG_DESKTOP_DIR"
    else
      echo "XDG_DESKTOP_DIR değeri geçersiz (mutlak bir klasör yolu olmalı ve ev klasörünün kendisi olmamalı); yok sayıldı."
    fi
  fi
  if [ -z "$DESKTOP_DIR" ] && command -v xdg-user-dir >/dev/null 2>&1; then
    local found
    found="$(xdg-user-dir DESKTOP 2>/dev/null)" || found=""
    if [ -n "$found" ] && is_valid_desktop_dir "$found"; then
      DESKTOP_DIR="$found"
    fi
  fi
  if [ -z "$DESKTOP_DIR" ] && [ -d "$HOME/Desktop" ]; then
    DESKTOP_DIR="$HOME/Desktop"
  fi
}
