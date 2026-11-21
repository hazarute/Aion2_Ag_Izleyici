"""Uygulamanın veri ve durum klasörleri (XDG kurallarına uyar)."""

import os
from pathlib import Path

from . import APP_ID


def _xdg_dir(env_name: str, default_rel: str) -> Path:
    value = os.environ.get(env_name)
    base = Path(value) if value else Path.home() / default_rel
    path = base / APP_ID
    path.mkdir(parents=True, exist_ok=True)
    return path


def data_dir() -> Path:
    return _xdg_dir("XDG_DATA_HOME", ".local/share")


def state_dir() -> Path:
    return _xdg_dir("XDG_STATE_HOME", ".local/state")


def config_dir() -> Path:
    return _xdg_dir("XDG_CONFIG_HOME", ".config")


def db_path() -> Path:
    override = os.environ.get("AG_IZLEYICI_DB")
    if override:
        return Path(override)
    return data_dir() / "izleyici.db"


# Paket kaydı servisinin dönen arabelleği bellekte (/run tmpfs) durur; SSD'ye sürekli yazılmasın
# diye. scripts/paket-kaydi-kur.sh'deki RING_DIR ile aynı olmalı.
PCAP_RING_DIR = Path("/run/aion2-paket-kaydi")


def pcap_ring_dir() -> Path:
    """Paket kaydı servisinin dönen arabellek klasörü. Uygulama oluşturmaz: klasörü servis her
    başlarken açar (sahibi kullanıcı, izin 700); yoksa paket kaydı kurulu sayılmaz. Servis
    durduğunda klasör kalabilir; o zaman eski dosyalar yüzünden servis çalışmıyor sayılır."""
    return PCAP_RING_DIR


def pcap_saved_dir() -> Path:
    """Kırmızı anların saklanan anlık görüntüleri."""
    path = state_dir() / "pcap" / "saved"
    path.mkdir(parents=True, exist_ok=True)
    return path
