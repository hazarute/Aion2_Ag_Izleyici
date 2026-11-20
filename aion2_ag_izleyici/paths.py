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
