# install.sh ve uninstall.sh'nin ortak işlevleri (doğrudan çalıştırılmaz, `source` edilir).
# Yalnızca kullanıcının kendi klasörleriyle çalışır; yönetici izni gerektirmez.

: "${HOME:?HOME tanımlı olmalı}"

DESKTOP_FILE_MAIN="aion2-ag-izleyici.desktop"
DESKTOP_FILE_STOP="aion2-ag-izleyici-kapat.desktop"

# Uygulama menüsü klasörü (kullanıcıya ait).
applications_dir() {
  printf '%s' "${XDG_DATA_HOME:-$HOME/.local/share}/applications"
}

# Masaüstü klasörü: önce XDG_DESKTOP_DIR, sonra `xdg-user-dir DESKTOP`, o da yoksa yalnızca
# var olan $HOME/Desktop. Hiçbiri yoksa boş döner. (`xdg-user-dir` masaüstü ayarlı değilse
# $HOME döner; bu geçerli bir masaüstü sayılmaz.)
find_desktop_dir() {
  local dir=""
  if [ -n "${XDG_DESKTOP_DIR:-}" ]; then
    dir="$XDG_DESKTOP_DIR"
  elif command -v xdg-user-dir >/dev/null 2>&1; then
    dir="$(xdg-user-dir DESKTOP 2>/dev/null)" || dir=""
    if [ "$dir" = "$HOME" ] || [ "$dir" = "$HOME/" ]; then
      dir=""
    fi
  fi
  if [ -z "$dir" ] && [ -d "$HOME/Desktop" ]; then
    dir="$HOME/Desktop"
  fi
  printf '%s' "$dir"
}
