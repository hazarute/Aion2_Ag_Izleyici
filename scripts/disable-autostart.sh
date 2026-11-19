#!/usr/bin/env bash
# Bilgisayara girişte otomatik başlatmayı kapatır. Asıl iş aion2_ag_izleyici/autostart.py'dedir.
# Yönetici izni gerekmez; çalışan uygulamayı durdurmaz.
set -euo pipefail

PROJECT_ROOT="$(dirname "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")")"
cd "$PROJECT_ROOT"
exec python3 -m aion2_ag_izleyici autostart disable
