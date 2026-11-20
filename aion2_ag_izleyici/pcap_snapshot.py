"""Kırmızı uyarı anının paket kaydı anlık görüntüsü (Faz 2).

Ayrı bir (root) servis başlık kayıtlı pcap dosyalarını dönen bir klasöre yazar; bu modül
yetkisiz uygulamada o dosyaları okur. Kırmızı uyarıda `[an-60 sn, an+60 sn]` penceresi için
ilgili halka dosyaları `saved/<uyarı>/` altına kopyalanır (dosyalar döngüde ezilir), pencere
çözümlenir ve sonuç `pcap_snapshots` tablosuna yazılır.

`on_red` ölçüm iş parçacığında, ölçümün kilidi tutulurken çağrılır: yalnız isteği not eder.
Dosya işi `step` içinde (paket iş parçacığında) yapılır.
"""

import logging
import re
import shutil
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator, Optional

from .pcap_reader import Packet, analyze_window, first_timestamp_ms, read_pcap

log = logging.getLogger("aion2_ag_izleyici")

WINDOW_BEFORE_MS = 60_000
WINDOW_AFTER_MS = 60_000
SHARE_WITHIN_MS = 120_000          # bu süre içindeki kırmızı uyarılar tek anlık görüntüyü paylaşır
AVAILABLE_WITHIN_S = 120           # halkada bu süre içinde değişmiş dosya varsa kayıt "kurulu"dur
COVER_SLACK_MS = 10_000            # pencere başından bu kadar sonra başlayan kayıt "kısmi" sayılır
SAVED_MAX_AGE_MS = 7 * 24 * 3600 * 1000
SAVED_MAX_BYTES = 300_000_000      # saklanan anlık görüntülerin toplam üst sınırı
SNAPSHOT_MAX_BYTES = 50_000_000    # tek anlık görüntüye en çok kopyalanan bayt (uzun duraklama koruması)
STEP_EVERY_S = 15
CLEANUP_EVERY_MS = 3600 * 1000

_PCAP_NAME = re.compile(r"\.pcap\d*$")


@dataclass
class _Request:
    alert_id: int
    ts_ms: int
    copied: bool = False           # ilk kopya yapıldı mı
    partial: bool = False          # ilk kopyada pencerenin başı eksikti


class PcapSnapshotter:
    def __init__(self, db, ring_dir: Path, saved_dir: Path,
                 game_peers: Callable[[int, int], set], clock: Callable[[], float] = time.time):
        self._db = db
        self._ring_dir = Path(ring_dir)
        self._saved_dir = Path(saved_dir)
        self._game_peers = game_peers
        self._clock = clock
        self._lock = threading.Lock()
        self._requests: list[_Request] = []
        self._last_anchor_ms: Optional[int] = None

    # --- dışarıya açık yüzey ------------------------------------------------------

    def available(self) -> bool:
        """Halka klasöründe son 120 sn içinde değişmiş bir dosya var mı (servis çalışıyor mu)."""
        cutoff = self._clock() - AVAILABLE_WITHIN_S
        try:
            return any(path.stat().st_mtime >= cutoff for path in self._ring_files())
        except OSError:
            return False

    def on_red(self, alert_id: int, ts_ms: int, layer: str) -> None:
        """Kırmızı uyarı dinleyicisi: yalnız isteği not eder (diske dokunmaz)."""
        with self._lock:
            last = self._last_anchor_ms
            if last is not None and abs(ts_ms - last) < SHARE_WITHIN_MS:
                return                                   # önceki anlık görüntüyü paylaşır
            self._last_anchor_ms = ts_ms
            self._requests.append(_Request(alert_id, ts_ms))

    def step(self, now_ms: int) -> None:
        """Bekleyen istekler için ilk kopyayı yapar; `an+60 sn` gelenleri bitirir.

        Kayıt servisi çalışmıyorsa (halkada yeni dosya yok) ilk kopyada istek bırakılır: satır
        yazılmaz, yoksa her kırmızı uyarı "paket kaydı var" izlenimi verirdi."""
        with self._lock:
            requests = list(self._requests)
        for request in requests:
            try:
                if not request.copied and not self.available():
                    log.info("Paket kaydı servisi çalışmıyor; anlık görüntü alınmadı (uyarı %s)",
                             request.alert_id)
                    self._drop(request)
                    continue
                self._advance(request, now_ms)
            except Exception:
                log.warning("Paket anlık görüntüsü başarısız oldu (uyarı %s)", request.alert_id,
                            exc_info=True)
                self._drop(request)

    def run_forever(self, stop_event: threading.Event) -> None:
        last_cleanup: Optional[int] = None
        while not stop_event.is_set():
            now_ms = int(self._clock() * 1000)
            try:
                self.step(now_ms)
            except Exception:
                log.warning("Paket adımı başarısız oldu", exc_info=True)
            if last_cleanup is None or abs(now_ms - last_cleanup) >= CLEANUP_EVERY_MS:
                last_cleanup = now_ms
                try:
                    self.cleanup(now_ms)
                except Exception:
                    log.warning("Paket anlık görüntülerini temizleme başarısız oldu",
                                exc_info=True)
            stop_event.wait(STEP_EVERY_S)

    def cleanup(self, now_ms: int) -> None:
        """7 günden eski anlık görüntüleri siler; toplam üst sınırı aşarsa en eskiden başlar."""
        try:
            entries = [d for d in self._saved_dir.iterdir() if d.is_dir() and not d.is_symlink()]
        except OSError:
            return
        with self._lock:
            pending = {str(r.alert_id) for r in self._requests}
        kept: list[tuple[float, int, Path]] = []
        for directory in entries:
            if directory.name in pending:
                continue
            newest, size = _newest_and_size(directory)
            if now_ms - newest * 1000 > SAVED_MAX_AGE_MS:
                self._remove(directory)
            else:
                kept.append((newest, size, directory))
        total = sum(size for _, size, _ in kept)
        for _newest, size, directory in sorted(kept):
            if total <= SAVED_MAX_BYTES:
                break
            self._remove(directory)
            total -= size

    # --- iç işler ------------------------------------------------------------------

    def _ring_files(self) -> Iterator[Path]:
        if not self._ring_dir.is_dir():
            return
        for path in self._ring_dir.iterdir():
            if _PCAP_NAME.search(path.name) and path.is_file():
                yield path

    def _drop(self, request: _Request) -> None:
        with self._lock:
            if request in self._requests:
                self._requests.remove(request)

    def _advance(self, request: _Request, now_ms: int) -> None:
        first_pass = not request.copied
        if first_pass:
            self._copy(request, first=True)
            request.copied = True
        if now_ms < request.ts_ms + WINDOW_AFTER_MS:
            return
        if not first_pass:
            self._copy(request, first=False)
        self._finish(request)
        self._drop(request)
        self.cleanup(now_ms)               # toplam sınırı saatlik temizliği beklemeden uygula

    def _copy(self, request: _Request, first: bool) -> None:
        """Pencereyle kesişen halka dosyalarını `saved/<uyarı>/` altına kopyalar.

        Pencerenin bitişinden sonra başlayan dosyalar alınmaz; toplam kopya `SNAPSHOT_MAX_BYTES`
        ile sınırlıdır (an'a en yakın dosyalar önce, sınır aşılırsa anlık görüntü "kısmi").
        Kopya adı, kopyanın kendisinden okunan ilk paket zamanını taşır: halka aynı adı yeni
        içerikle yeniden kullandığında önceki nesil ezilmez; aynı nesil ikinci kopyada güncel
        (daha uzun) hâliyle değişir. Halka klasörü listelenemezse `OSError` yukarı çıkar
        (`step` günlüğe yazar, satır yazılmaz).
        """
        start_ms = request.ts_ms - WINDOW_BEFORE_MS
        end_ms = request.ts_ms + WINDOW_AFTER_MS
        candidates = []
        for path in self._ring_files():
            try:
                info = path.stat()
                first_ts = first_timestamp_ms(path)
            except OSError:
                continue
            mtime_ms = info.st_mtime * 1000
            if first_ts is None or mtime_ms < start_ms or first_ts > end_ms:
                continue
            if first_ts <= request.ts_ms <= mtime_ms:
                distance = 0.0
            else:
                distance = min(abs(first_ts - request.ts_ms), abs(mtime_ms - request.ts_ms))
            candidates.append((distance, path.name, path, info.st_size))
        candidates.sort(key=lambda c: (c[0], c[1]))
        target = self._saved_dir / str(request.alert_id)
        used = 0                                      # bu anlık görüntüye kopyalanan bayt
        earliest: Optional[int] = None
        for _distance, _name, path, size in candidates:
            if used + size > SNAPSHOT_MAX_BYTES:
                request.partial = True
                break
            try:
                target.mkdir(parents=True, exist_ok=True)
                partial = target / f".{path.name}.part"
                shutil.copyfile(path, partial)
                first_ts = first_timestamp_ms(partial)    # halka kopya sırasında dönmüş olabilir
                if first_ts is None or first_ts > end_ms:
                    partial.unlink()
                    continue
                destination = target / f"{first_ts}-{path.name}"
                if destination.exists() and destination.stat().st_size > partial.stat().st_size:
                    partial.unlink()
                else:
                    partial.replace(destination)
                used += destination.stat().st_size
            except OSError as exc:
                log.warning("Paket kaydı dosyası kopyalanamadı (%s): %s", path.name, exc)
                continue
            earliest = first_ts if earliest is None else min(earliest, first_ts)
        if first and (earliest is None or earliest > start_ms + COVER_SLACK_MS):
            request.partial = True

    def _finish(self, request: _Request) -> None:
        start_ms = request.ts_ms - WINDOW_BEFORE_MS
        end_ms = request.ts_ms + WINDOW_AFTER_MS
        target = self._saved_dir / str(request.alert_id)
        files = sorted(p for p in target.iterdir() if _PCAP_NAME.search(p.name)) \
            if target.is_dir() else []
        if not files:
            self._db.insert_pcap_snapshot(request.alert_id, start_ms, end_ms, "", "none", {})
            return
        status = "partial" if request.partial else "full"
        try:
            peers = self._game_peers(start_ms, end_ms)
            stats = analyze_window(_all_packets(files), peers, start_ms, end_ms)
        except Exception:
            log.warning("Paket anlık görüntüsü çözümlenemedi (uyarı %s)", request.alert_id,
                        exc_info=True)
            stats, status = {}, "partial"
        self._db.insert_pcap_snapshot(request.alert_id, start_ms, end_ms, str(target), status,
                                      stats)

    @staticmethod
    def _remove(directory: Path) -> None:
        try:
            shutil.rmtree(directory)
        except OSError as exc:
            log.warning("Anlık görüntü klasörü silinemedi (%s): %s", directory.name, exc)


def _all_packets(files: list[Path]) -> Iterator[Packet]:
    for path in files:
        yield from read_pcap(path)


def _newest_and_size(directory: Path) -> tuple[float, int]:
    """Klasördeki en yeni dosya zamanı (sn) ve toplam bayt; dosya yoksa klasörün kendi zamanı."""
    newest, size = 0.0, 0
    try:
        for path in directory.iterdir():
            info = path.stat()
            newest = max(newest, info.st_mtime)
            size += info.st_size
        if newest == 0.0:
            newest = directory.stat().st_mtime
    except OSError:
        pass
    return newest, size
