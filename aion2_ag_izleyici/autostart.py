"""Bilgisayara girişte otomatik başlatma: systemd kullanıcı servisi.

Bu modül tek gerçek kaynaktır; web arayüzü, `autostart` komutu ve betikler yalnızca buradaki
`status`, `enable` ve `disable` işlevlerini çağırır.

Servis dosyası kullanıcının kendi klasörüne yazılır (`~/.config/systemd/user`), yönetici izni
gerekmez. Çağrılan `systemctl` komutları yalnızca şunlardır: `daemon-reload`, `enable`,
`disable`, `is-enabled` (hepsi `--user` ile). Servis hiçbir zaman bu modülden başlatılmaz ya da
durdurulur; çalışan uygulamaya dokunulmaz.

`AG_IZLEYICI_SYSTEMD_DIR` tanımlıysa test kipi açılır: servis dosyası o klasöre yazılır ve
hiçbir komut çalıştırılmaz.
"""

import contextlib
import logging
import os
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Callable

log = logging.getLogger("aion2_ag_izleyici")

UNIT_NAME = "aion2-ag-izleyici.service"
TEST_DIR_ENV = "AG_IZLEYICI_SYSTEMD_DIR"
PROJECT_ROOT = Path(__file__).resolve().parent.parent

_LAUNCHER_REL = Path("bin") / "ag-izleyici"
_TIMEOUT_S = 5
_LOCK = threading.Lock()   # aynı anda gelen iki değişiklik isteği sıraya girer

_NO_SYSTEMD = "Bu bilgisayarda otomatik başlatma kullanılamıyor (systemd bulunamadı)."
_TIMED_OUT = "systemd zamanında yanıt vermedi. Biraz sonra yeniden dene."
_COMMAND_FAILED = "Otomatik başlatma ayarı değiştirilemedi (systemd komutu başarısız oldu)."
_WRITE_FAILED = "Servis dosyası yazılamadı."
_REMOVE_FAILED = "Servis dosyası silinemedi."
_LAUNCHER_MISSING = ("Başlatıcı bulunamadı ya da çalıştırılabilir değil. "
                     "Önce 'bash scripts/install.sh' komutunu çalıştır.")
_BAD_PATH = ("Proje klasörünün yolunda çift tırnak, ters bölü veya denetim karakteri "
             "(satır sonu gibi) olamaz. Klasörün adını değiştir.")


class AutostartError(Exception):
    """İletisi düz Türkçedir; arayüzde olduğu gibi gösterilir."""


class _SystemdMissing(AutostartError):
    """`systemctl` bulunamadı."""


def _test_dir() -> str:
    return os.environ.get(TEST_DIR_ENV, "")


def unit_dir() -> Path:
    """Servis dosyasının klasörü (oluşturulmaz)."""
    override = _test_dir()
    if override:
        return Path(override)
    config_home = os.environ.get("XDG_CONFIG_HOME", "")
    base = Path(config_home) if config_home and os.path.isabs(config_home) \
        else Path.home() / ".config"
    return base / "systemd" / "user"


def _unit_path() -> Path:
    return unit_dir() / UNIT_NAME


def _quote_exec_path(path: str) -> str:
    """systemd için çift tırnaklı yürütülebilir yol. `%` systemd'de özel olduğu için ikiye
    katlanır; `$` olduğu gibi kalır. systemd, yürütülebilir yolundaki `"` ve `\\` karakterlerini
    kabul etmez (birimin tamamını reddeder); denetim karakterleri de olamaz."""
    if any(ord(char) < 32 or ord(char) == 127 or char in ('"', "\\") for char in path):
        raise AutostartError(_BAD_PATH)
    return '"' + path.replace("%", "%%") + '"'


def render_unit(project_root: Path) -> str:
    launcher = _quote_exec_path(str(project_root / _LAUNCHER_REL))
    return (
        "[Unit]\n"
        "Description=Aion 2 Ağ İzleyici\n"
        "StartLimitIntervalSec=300\n"   # en çok 5 deneme / 5 dakika: sonsuz yeniden deneme olmaz
        "StartLimitBurst=5\n"
        "\n"
        "[Service]\n"
        f"ExecStart={launcher} run --no-browser\n"
        "Restart=on-failure\n"
        "RestartSec=10\n"
        "\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )


def _result(enabled: bool, available: bool = True, message=None) -> dict:
    return {"enabled": enabled, "available": available, "message": message}


# --- systemctl --------------------------------------------------------------------

def _systemctl(runner: Callable, verb: str, *extra: str):
    """`systemctl --user <verb> ...`; her başarısızlık AutostartError olur."""
    command = ["systemctl", "--user", verb, *extra]
    try:
        return runner(command, capture_output=True, text=True, errors="replace",
                      timeout=_TIMEOUT_S)
    except FileNotFoundError:
        raise _SystemdMissing(_NO_SYSTEMD) from None
    except subprocess.TimeoutExpired:
        raise AutostartError(_TIMED_OUT) from None
    except (OSError, subprocess.SubprocessError, ValueError):
        raise AutostartError(_COMMAND_FAILED) from None


def _require_success(result) -> None:
    code = getattr(result, "returncode", None)
    if code != 0:
        detail = str(getattr(result, "stderr", "") or "").strip()[:300]
        log.warning("systemctl komutu başarısız (kod %s): %s", code, detail)
        raise AutostartError(_COMMAND_FAILED)


# --- servis dosyası -----------------------------------------------------------------

def _atomic_write(path: Path, data: bytes) -> None:
    """Aynı klasörde geçici dosyaya yazıp `os.replace` ile yerine koyar: yarım dosya olmaz."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".aion2-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.chmod(temp, 0o644)
        os.replace(temp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp)
        raise


def _install_unit(path: Path, content: str) -> "bytes | None":
    """Dosyayı yazar; öncesindeki içeriği (yoksa None) döner. İçerik zaten aynıysa dokunmaz."""
    data = content.encode("utf-8")
    try:
        try:
            previous = path.read_bytes()
        except FileNotFoundError:
            previous = None
        if previous != data:
            _atomic_write(path, data)
    except OSError:
        raise AutostartError(_WRITE_FAILED) from None
    return previous


def _roll_back(path: Path, previous: "bytes | None", content: str) -> None:
    """Başarısız `enable` sonrası dosyayı eski haline getirir (yoksa siler)."""
    with contextlib.suppress(OSError):
        if previous is None:
            path.unlink(missing_ok=True)
        elif previous != content.encode("utf-8"):
            _atomic_write(path, previous)


# --- genel işlevler ------------------------------------------------------------------

def status(runner: Callable = subprocess.run) -> dict:
    """`{"enabled", "available", "message"}`; asla istisna fırlatmaz."""
    with _LOCK:
        file_exists = _unit_path().is_file()
        if _test_dir():
            return _result(file_exists)
        try:
            answer = _systemctl(runner, "is-enabled", UNIT_NAME)
        except _SystemdMissing as exc:
            return _result(False, available=False, message=str(exc))
        except AutostartError as exc:
            return _result(False, message=str(exc))
        listed = getattr(answer, "returncode", None) == 0 \
            and str(getattr(answer, "stdout", "") or "").strip() == "enabled"
        return _result(file_exists and listed)


def enable(runner: Callable = subprocess.run) -> dict:
    """Servis dosyasını yazar ve `systemctl --user enable` ile açar (servisi başlatmaz)."""
    with _LOCK:
        content = render_unit(PROJECT_ROOT)
        launcher = PROJECT_ROOT / _LAUNCHER_REL
        if not (launcher.is_file() and os.access(launcher, os.X_OK)):
            raise AutostartError(_LAUNCHER_MISSING)
        path = _unit_path()
        previous = _install_unit(path, content)
        if _test_dir():
            return _result(True)
        try:
            _require_success(_systemctl(runner, "daemon-reload"))
            _require_success(_systemctl(runner, "enable", UNIT_NAME))
        except AutostartError:
            _roll_back(path, previous, content)
            raise
        return _result(True)


def disable(runner: Callable = subprocess.run) -> dict:
    """`systemctl --user disable` ile kapatır ve servis dosyasını siler; çalışan uygulamayı
    durdurmaz."""
    with _LOCK:
        path = _unit_path()
        existed = path.exists() or path.is_symlink()
        if not _test_dir():
            answer = _systemctl(runner, "disable", UNIT_NAME)
            if existed:
                _require_success(answer)   # dosya yokken "bulunamadı" hatası zaten kapalı demektir
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            raise AutostartError(_REMOVE_FAILED) from None
        if not _test_dir():
            _require_success(_systemctl(runner, "daemon-reload"))
        return _result(False)
