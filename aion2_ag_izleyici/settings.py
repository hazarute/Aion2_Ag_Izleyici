"""Ayarlar: varsayılanlar, birleştirme ve doğrulama."""

import copy
import math

DEFAULT_SETTINGS = {
    "interval_s": 2,
    "window_min": 15,
    "thresholds": {
        "latency_ms": {"yellow": 100, "red": 200},
        "loss_pct": {"yellow": 1, "red": 10},
        "jitter_ms": {"yellow": 30, "red": 50},
    },
    "retention_days": {"measurements": 7, "events": 90},
    "game_process_names": ["GameThread"],
    "game_main_port": 13328,
    "auto_start": True,
}

PRESETS = {
    "latency_ms": [100, 200, 500],
    "loss_pct": [1, 5, 10],
    "jitter_ms": [20, 30, 50],
}

WINDOW_OPTIONS = (5, 15, 30, 60)

_UPDATABLE_KEYS = ("interval_s", "window_min", "thresholds", "retention_days", "auto_start")

_INTERVAL_MSG = "Ölçüm aralığı 1 ile 60 saniye arasında tam sayı olmalı."
_WINDOW_MSG = "Süre penceresi 5, 15, 30 veya 60 dakika olmalı."
_POSITIVE_MSG = "Eşik değerleri sıfırdan büyük sayı olmalı."
_ORDER_MSG = "Sarı (dikkat) eşiği kırmızı (kötü) eşikten küçük olmalı."
_AUTO_START_MSG = "Otomatik başlatma ayarı açık veya kapalı olmalı."
_RETENTION_RULES = {
    "measurements": (1, 90, "Ölçüm saklama süresi 1 ile 90 gün arasında olmalı."),
    "events": (7, 365, "Olay saklama süresi 7 ile 365 gün arasında olmalı."),
}


class SettingsError(ValueError):
    """Geçersiz ayar; mesajı Türkçedir ve arayüzde olduğu gibi gösterilir."""


def _deep_merge(base: dict, override: dict) -> dict:
    """base'in kopyasının üstüne override'ı iç içe uygular; yeni nesne döner."""
    result = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def merge_settings(stored: dict) -> dict:
    """Varsayılanların üstüne kayıtlı değerleri iç içe uygular (yeni sözlük)."""
    return _deep_merge(DEFAULT_SETTINGS, stored)


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_positive_number(value) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value > 0
    )


def _apply_thresholds(current: dict, update) -> dict:
    if not isinstance(update, dict):
        raise SettingsError(_POSITIVE_MSG)
    for metric, levels in update.items():
        if metric not in current:
            raise SettingsError(f"Bilinmeyen ayar: {metric}")
        if not isinstance(levels, dict):
            raise SettingsError(_POSITIVE_MSG)
        for level in levels:
            if level not in ("yellow", "red"):
                raise SettingsError(f"Bilinmeyen ayar: {level}")
    result = _deep_merge(current, update)
    # Önce her değer sayı ve > 0 mu, sonra sarı < kırmızı mı (birleşmiş sonuçta).
    for levels in result.values():
        for value in levels.values():
            if not _is_positive_number(value):
                raise SettingsError(_POSITIVE_MSG)
    for levels in result.values():
        if not levels["yellow"] < levels["red"]:
            raise SettingsError(_ORDER_MSG)
    return result


def _apply_retention(current: dict, update) -> dict:
    if not isinstance(update, dict):
        raise SettingsError(_RETENTION_RULES["measurements"][2])
    for key in update:
        if key not in _RETENTION_RULES:
            raise SettingsError(f"Bilinmeyen ayar: {key}")
    result = copy.deepcopy(current)
    for key, value in update.items():
        low, high, message = _RETENTION_RULES[key]
        if not _is_int(value) or not low <= value <= high:
            raise SettingsError(message)
        result[key] = value
    return result


def apply_update(current: dict, update: dict) -> dict:
    """Güncellemeyi doğrulayıp uygulanmış YENİ ayar sözlüğünü döner.

    current ve update değiştirilmez; geçersiz bir parça varsa hiçbir şey uygulanmaz.
    """
    for key in update:
        if key not in _UPDATABLE_KEYS:
            raise SettingsError(f"Bilinmeyen ayar: {key}")
    result = copy.deepcopy(current)
    if "interval_s" in update:
        value = update["interval_s"]
        if not _is_int(value) or not 1 <= value <= 60:
            raise SettingsError(_INTERVAL_MSG)
        result["interval_s"] = value
    if "window_min" in update:
        value = update["window_min"]
        if not _is_int(value) or value not in WINDOW_OPTIONS:
            raise SettingsError(_WINDOW_MSG)
        result["window_min"] = value
    if "thresholds" in update:
        result["thresholds"] = _apply_thresholds(result["thresholds"], update["thresholds"])
    if "retention_days" in update:
        result["retention_days"] = _apply_retention(
            result["retention_days"], update["retention_days"]
        )
    if "auto_start" in update:
        value = update["auto_start"]
        if not isinstance(value, bool):
            raise SettingsError(_AUTO_START_MSG)
        result["auto_start"] = value
    return result
