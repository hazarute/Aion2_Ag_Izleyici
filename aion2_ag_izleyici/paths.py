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


def pcap_ring_dir() -> Path:
    """Paket kaydı servisinin dönen arabellek klasörü. Uygulama oluşturmaz: klasörü kurulum
    betiği kullanıcı olarak (runuser ile, sahibi kullanıcı, izin 700) açar; yoksa paket kaydı
    kurulu sayılmaz."""
    return state_dir() / "pcap" / "ring"


def pcap_saved_dir() -> Path:
    """Kırmızı anların saklanan anlık görüntüleri."""
    path = state_dir() / "pcap" / "saved"
    path.mkdir(parents=True, exist_ok=True)
    return path
