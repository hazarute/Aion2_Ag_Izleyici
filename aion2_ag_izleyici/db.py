"""SQLite şeması ve kayıt katmanı. Yalnızca standart kütüphane kullanır."""

import json
import logging
import os
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable, Iterator, Optional, Sequence

SCHEMA_VERSION = 2

log = logging.getLogger("aion2_ag_izleyici")

EVIDENCE_MAX_BYTES = 4096
_BACKUP_SUFFIX = ".v1-yedek"

_DAY_MS = 86_400_000
_PAGE_SIZE = 5000

_SCHEMA = """
CREATE TABLE IF NOT EXISTS targets (id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL CHECK (kind IN ('game','tcp','dns','icmp')),
  name TEXT NOT NULL, host TEXT NOT NULL, port INTEGER,
  source TEXT NOT NULL CHECK (source IN ('auto','default','manual')),
  enabled INTEGER NOT NULL DEFAULT 1, first_seen_ms INTEGER NOT NULL, last_seen_ms INTEGER,
  UNIQUE (kind, host, port));
CREATE TABLE IF NOT EXISTS measurements (id INTEGER PRIMARY KEY, ts_ms INTEGER NOT NULL,
  target_id INTEGER NOT NULL REFERENCES targets(id),
  ok INTEGER NOT NULL, rtt_ms REAL, jitter_ms REAL, loss_pct REAL, warp TEXT NOT NULL, tier TEXT NOT NULL,
  idle INTEGER NOT NULL DEFAULT 0, rttvar_ms REAL, retrans_total INTEGER, data_segs_out INTEGER, lastrcv_ms INTEGER);
CREATE INDEX IF NOT EXISTS idx_meas_target_ts ON measurements (target_id, ts_ms);
CREATE INDEX IF NOT EXISTS idx_meas_ts ON measurements (ts_ms);
CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, target_id INTEGER REFERENCES targets(id),
  metric TEXT NOT NULL CHECK (metric IN ('latency_ms','loss_pct','jitter_ms','warp','connection')),
  level TEXT NOT NULL, start_ms INTEGER NOT NULL, end_ms INTEGER, start_local TEXT NOT NULL, end_local TEXT,
  worst_value REAL, threshold REAL, detail TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS idx_events_start ON events (start_ms);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE VIEW IF NOT EXISTS v_measurements AS SELECT m.*, datetime(m.ts_ms/1000, 'unixepoch', 'localtime') AS local_time,
  t.name AS target_name, t.kind AS target_kind, t.host, t.port FROM measurements m JOIN targets t ON t.id = m.target_id;
CREATE VIEW IF NOT EXISTS v_events AS SELECT e.*, t.name AS target_name, t.host, t.port FROM events e LEFT JOIN targets t ON t.id = e.target_id;
"""

# Sürüm 2'de eklenenler (yalnızca ekleme; eski tablolara dokunulmaz). Göç bunları tek işlemde çalıştırır.
_DIAG_STATEMENTS = (
    "CREATE TABLE IF NOT EXISTS diagnostics (id INTEGER PRIMARY KEY, code TEXT NOT NULL, "
    "start_ms INTEGER NOT NULL, end_ms INTEGER, start_local TEXT NOT NULL, end_local TEXT, "
    "warp TEXT NOT NULL, summary TEXT NOT NULL, evidence TEXT NOT NULL DEFAULT '{}', "
    "worst_value REAL)",
    "CREATE INDEX IF NOT EXISTS idx_diag_start ON diagnostics (start_ms)",
    "CREATE VIEW IF NOT EXISTS v_diagnostics AS SELECT d.*, "
    "CASE WHEN d.end_ms IS NULL THEN NULL ELSE (d.end_ms - d.start_ms) / 1000.0 END AS duration_s "
    "FROM diagnostics d",
)

_MEASUREMENT_COLUMNS = (
    "ts_ms, target_id, ok, rtt_ms, jitter_ms, loss_pct, warp, tier, idle, "
    "rttvar_ms, retrans_total, data_segs_out, lastrcv_ms"
)


@dataclass(frozen=True)
class MeasurementRow:
    ts_ms: int
    target_id: int
    ok: bool
    rtt_ms: Optional[float]
    jitter_ms: Optional[float]
    loss_pct: Optional[float]
    warp: str
    tier: str
    idle: bool = False
    rttvar_ms: Optional[float] = None
    retrans_total: Optional[int] = None
    data_segs_out: Optional[int] = None
    lastrcv_ms: Optional[int] = None


def _local_iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000).astimezone().isoformat(timespec="seconds")


def _row_to_measurement(r: Sequence) -> MeasurementRow:
    return MeasurementRow(
        ts_ms=r[0], target_id=r[1], ok=bool(r[2]), rtt_ms=r[3], jitter_ms=r[4],
        loss_pct=r[5], warp=r[6], tier=r[7], idle=bool(r[8]), rttvar_ms=r[9],
        retrans_total=r[10], data_segs_out=r[11], lastrcv_ms=r[12],
    )


def _dicts(cursor: sqlite3.Cursor) -> list[dict]:
    names = [d[0] for d in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


class DatabaseVersionError(RuntimeError):
    """Veritabanı bu uygulamadan daha yeni bir şemayla yazılmış; açılmaz."""


def _shrink(value, list_limit: int, text_limit: int):
    if isinstance(value, dict):
        return {k: _shrink(v, list_limit, text_limit) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_shrink(v, list_limit, text_limit) for v in list(value)[:list_limit]]
    if isinstance(value, str) and len(value) > text_limit:
        return value[:text_limit]
    return value


def _encode_evidence(evidence) -> str:
    """Kanıtı JSON metnine çevirir; EVIDENCE_MAX_BYTES'ı aşarsa geçerli kalacak biçimde kısaltır."""
    def dump(obj) -> str:
        return json.dumps(obj, ensure_ascii=False, default=str, separators=(",", ":"))

    text = dump({} if evidence is None else evidence)
    if len(text.encode("utf-8")) <= EVIDENCE_MAX_BYTES:
        return text
    base = evidence if isinstance(evidence, dict) else {"kanit": evidence}
    for list_limit, text_limit in ((50, 120), (20, 80), (10, 60), (5, 40), (2, 30), (0, 20)):
        shrunk = _shrink(base, list_limit, text_limit)
        shrunk["kisaltildi"] = True
        text = dump(shrunk)
        if len(text.encode("utf-8")) <= EVIDENCE_MAX_BYTES:
            return text
    return dump({"kisaltildi": True})


def _backup_target(db_path: Path) -> Path:
    """Var olan bir yedeğin üzerine yazmayan ilk ad: .v1-yedek, .v1-yedek.2, ..."""
    candidate = db_path.with_name(db_path.name + _BACKUP_SUFFIX)
    number = 2
    while candidate.exists():
        candidate = db_path.with_name(f"{db_path.name}{_BACKUP_SUFFIX}.{number}")
        number += 1
    return candidate


def _verify_backup(path: Path) -> None:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        result = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if result != "ok":
            raise sqlite3.DatabaseError(f"yedek doğrulanamadı: {result}")
    finally:
        conn.close()


def _make_backup(source: sqlite3.Connection, db_path: Path) -> Path:
    """Tutarlı yedeği (WAL ile uyumlu) geçici adla yazar, doğrular, sonra son adına taşır.

    Hata olursa ne yedek ne de yarım dosya kalır.
    """
    final = _backup_target(db_path)
    part = final.with_name(final.name + ".part")
    part.unlink(missing_ok=True)
    try:
        dest = sqlite3.connect(str(part))
        try:
            source.backup(dest)
            dest.execute("PRAGMA journal_mode=DELETE")   # yedek tek, kendi içinde tam dosya olsun
        finally:
            dest.close()
        _verify_backup(part)
        os.replace(part, final)
    except BaseException:
        part.unlink(missing_ok=True)
        for extra in (part.with_name(part.name + "-wal"), part.with_name(part.name + "-shm"),
                      part.with_name(part.name + "-journal")):
            extra.unlink(missing_ok=True)
        raise
    return final


class Database:
    def __init__(self, path: Path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._lock = threading.Lock()
        self.last_purge_diagnostics = 0
        self.diagnostics_enabled = True
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        try:
            with self._lock:
                self._prepare()
        except BaseException:
            self.conn.close()
            raise

    def _prepare(self) -> None:
        """Sürümü okur; gerekirse (yalnızca v1 ise) yedekleyip v2'ye geçirir."""
        version = self.conn.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise DatabaseVersionError(
                f"Bu veritabanı (sürüm {version}) uygulamanın bildiği şemadan "
                f"(sürüm {SCHEMA_VERSION}) daha yeni; veri bozulmasın diye açılmadı. "
                "Uygulamayı güncelleyin.")
        has_data = self.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'targets'"
        ).fetchone() is not None
        if version == 0 and has_data:
            version = 1          # sürüm yazılmamış ama eski tablolar var: v1 gibi ele alınır
        backed_up = True
        if version == 1:
            # Hiçbir şeyi değiştirmeden önce tutarlı yedek; olmazsa şema değişmez.
            try:
                backup = _make_backup(self.conn, self.path)
                log.info("Veritabanı yedeği alındı: %s", backup)
            except Exception:
                backed_up = False
                log.exception("Veritabanı yedeği alınamadı; tanı günlüğü devre dışı, şema "
                              "sürüm 1'de bırakıldı")
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        if version == 0:
            self._create_fresh()
        elif version == 1:
            if backed_up:
                self._migrate_v1_to_v2()
            else:
                self.diagnostics_enabled = False
        # version == 2: şema zaten güncel

    def _in_transaction(self, statements: Iterable[str], new_version: int) -> None:
        """Verilen deyimleri ve user_version'ı tek işlemde uygular; hata olursa geri alır."""
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            for statement in statements:
                self.conn.execute(statement)
            self.conn.execute(f"PRAGMA user_version={new_version}")
        except BaseException:
            self.conn.rollback()
            raise
        self.conn.commit()

    def _create_fresh(self) -> None:
        statements = [part.strip() for part in _SCHEMA.split(";") if part.strip()]
        self._in_transaction(statements + list(_DIAG_STATEMENTS), SCHEMA_VERSION)

    def _migrate_v1_to_v2(self) -> None:
        try:
            self._in_transaction(_DIAG_STATEMENTS, SCHEMA_VERSION)
        except Exception:
            self.diagnostics_enabled = False
            log.exception("Veritabanı sürüm 2'ye geçirilemedi; sürüm 1'de kaldı, tanı "
                          "günlüğü devre dışı (ölçüm ve olaylar çalışmaya devam eder)")

    def get_schema_version(self) -> int:
        with self._lock:
            return self.conn.execute("PRAGMA user_version").fetchone()[0]

    # --- hedefler ---------------------------------------------------------

    def upsert_target(self, kind: str, host: str, port: Optional[int],
                      name: str, source: str) -> int:
        with self._lock, self.conn:
            # UNIQUE (kind, host, port) NULL portları çakışmış saymaz; "IS" ile elle bakılır.
            row = self.conn.execute(
                "SELECT id FROM targets WHERE kind = ? AND host = ? AND port IS ?",
                (kind, host, port),
            ).fetchone()
            if row:
                self.conn.execute("UPDATE targets SET name = ? WHERE id = ?", (name, row[0]))
                return row[0]
            cur = self.conn.execute(
                "INSERT INTO targets (kind, name, host, port, source, first_seen_ms) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (kind, name, host, port, source, int(time.time() * 1000)),
            )
            return cur.lastrowid

    def list_targets(self, include_disabled: bool = False) -> list[dict]:
        sql = ("SELECT id, kind, name, host, port, source, enabled, last_seen_ms "
               "FROM targets")
        if not include_disabled:
            sql += " WHERE enabled = 1"
        sql += " ORDER BY id"
        with self._lock:
            rows = self.conn.execute(sql).fetchall()
        return [
            {"id": r[0], "kind": r[1], "name": r[2], "host": r[3], "port": r[4],
             "source": r[5], "enabled": bool(r[6]), "last_seen_ms": r[7]}
            for r in rows
        ]

    def delete_target(self, target_id: int) -> bool:
        with self._lock, self.conn:
            row = self.conn.execute(
                "SELECT source, name, host, port FROM targets WHERE id = ?",
                (target_id,)).fetchone()
            if not row or row[0] != "manual":
                return False
            _source, name, host, port = row
            address = host if port is None else f"{host}:{port}"
            note = f"Silinen hedef: {name} ({address})"
            self.conn.execute("DELETE FROM measurements WHERE target_id = ?", (target_id,))
            # Olay geçmişi korunur; hedefe bağ kopar ama adı ayrıntıda kalır.
            self.conn.execute(
                "UPDATE events SET target_id = NULL, "
                "detail = CASE WHEN detail = '' THEN ? ELSE detail || ' | ' || ? END "
                "WHERE target_id = ?", (note, note, target_id))
            self.conn.execute("DELETE FROM targets WHERE id = ?", (target_id,))
            return True

    def mark_seen(self, target_ids: Iterable[int], ts_ms: int) -> None:
        with self._lock, self.conn:
            self.conn.executemany(
                "UPDATE targets SET last_seen_ms = ? WHERE id = ?",
                [(ts_ms, tid) for tid in target_ids],
            )

    # --- ölçümler ---------------------------------------------------------

    def insert_measurements(self, rows: Sequence[MeasurementRow]) -> None:
        data = [
            (r.ts_ms, r.target_id, int(r.ok), r.rtt_ms, r.jitter_ms, r.loss_pct,
             r.warp, r.tier, int(r.idle), r.rttvar_ms, r.retrans_total,
             r.data_segs_out, r.lastrcv_ms)
            for r in rows
        ]
        with self._lock, self.conn:
            self.conn.executemany(
                f"INSERT INTO measurements ({_MEASUREMENT_COLUMNS}) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                data,
            )

    def series_since(self, since_ms: int) -> dict[int, list[MeasurementRow]]:
        with self._lock:
            rows = self.conn.execute(
                f"SELECT {_MEASUREMENT_COLUMNS} FROM measurements "
                "WHERE ts_ms >= ? ORDER BY target_id, ts_ms, id",
                (since_ms,),
            ).fetchall()
        out: dict[int, list[MeasurementRow]] = {}
        for r in rows:
            out.setdefault(r[1], []).append(_row_to_measurement(r))
        return out

    def measurements_between(self, from_ms: int, to_ms: int,
                             page_size: int = _PAGE_SIZE) -> Iterator[dict]:
        """Satırları (ts_ms, id) sırasıyla sayfa sayfa üretir.

        Kilit yalnızca bir sayfa çekilirken tutulur; satırlar kilit dışında
        verilir, böylece uzun bir dışa aktarma ölçüm yazmayı engellemez.
        """
        last = (from_ms, -1)
        while True:
            with self._lock:
                cur = self.conn.execute(
                    "SELECT * FROM v_measurements "
                    "WHERE ts_ms BETWEEN ? AND ? AND (ts_ms, id) > (?, ?) "
                    "ORDER BY ts_ms, id LIMIT ?",
                    (from_ms, to_ms, last[0], last[1], page_size),
                )
                page = _dicts(cur)
            yield from page
            if len(page) < page_size:
                return
            last = (page[-1]["ts_ms"], page[-1]["id"])

    # --- olaylar ----------------------------------------------------------

    def open_event(self, target_id: Optional[int], metric: str, level: str,
                   start_ms: int, value: Optional[float],
                   threshold: Optional[float], detail: str) -> int:
        with self._lock, self.conn:
            cur = self.conn.execute(
                "INSERT INTO events (target_id, metric, level, start_ms, start_local, "
                "worst_value, threshold, detail) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (target_id, metric, level, start_ms, _local_iso(start_ms),
                 value, threshold, detail),
            )
            return cur.lastrowid

    def update_event_worst(self, event_id: int, worst: float) -> None:
        with self._lock, self.conn:
            self.conn.execute("UPDATE events SET worst_value = ? WHERE id = ?",
                              (worst, event_id))

    def close_event(self, event_id: int, end_ms: int) -> None:
        with self._lock, self.conn:
            self.conn.execute(
                "UPDATE events SET end_ms = ?, end_local = ? WHERE id = ?",
                (end_ms, _local_iso(end_ms), event_id),
            )

    def reopen_event(self, event_id: int) -> bool:
        """Kapanmış olayı yeniden açar (bitiş boşaltılır); başka alana dokunmaz.

        Olay yoksa False döner; zaten açıksa değişiklik olmaz.
        """
        with self._lock, self.conn:
            return self.conn.execute(
                "UPDATE events SET end_ms = NULL, end_local = NULL WHERE id = ?",
                (event_id,),
            ).rowcount > 0

    def close_dangling_events(self) -> int:
        with self._lock, self.conn:
            open_events = self.conn.execute(
                "SELECT e.id, e.start_ms, "
                "(SELECT MAX(m.ts_ms) FROM measurements m WHERE m.target_id = e.target_id) "
                "FROM events e WHERE e.end_ms IS NULL"
            ).fetchall()
            for event_id, start_ms, last_ts in open_events:
                end_ms = start_ms if last_ts is None else max(start_ms, last_ts)
                self.conn.execute(
                    "UPDATE events SET end_ms = ?, end_local = ? WHERE id = ?",
                    (end_ms, _local_iso(end_ms), event_id),
                )
            return len(open_events)

    def events_between(self, from_ms: int, to_ms: int) -> list[dict]:
        with self._lock:
            cur = self.conn.execute(
                "SELECT id, target_id, target_name, host, port, metric, level, start_ms, end_ms, "
                "start_local, end_local, worst_value, threshold, detail FROM v_events "
                "WHERE start_ms <= ? AND (end_ms IS NULL OR end_ms >= ?) "
                "ORDER BY start_ms DESC, id DESC",
                (to_ms, from_ms),
            )
            return _dicts(cur)

    # --- tanılar ----------------------------------------------------------

    def _require_diagnostics(self) -> None:
        if not self.diagnostics_enabled:
            raise RuntimeError("Tanı günlüğü devre dışı (veritabanı sürüm 2'ye geçirilemedi).")

    def open_diagnostic(self, code: str, start_ms: int, warp: str, summary: str,
                        evidence: dict, worst_value: Optional[float] = None) -> int:
        self._require_diagnostics()
        with self._lock, self.conn:
            cur = self.conn.execute(
                "INSERT INTO diagnostics (code, start_ms, start_local, warp, summary, "
                "evidence, worst_value) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (code, start_ms, _local_iso(start_ms), warp, summary,
                 _encode_evidence(evidence), worst_value),
            )
            return cur.lastrowid

    def update_diagnostic(self, diag_id: int, *, summary: Optional[str] = None,
                          evidence: Optional[dict] = None,
                          worst_value: Optional[float] = None) -> bool:
        """Yalnızca verilen alanları günceller ve yalnızca değer değiştiyse yazar."""
        self._require_diagnostics()
        wanted: dict = {}
        if summary is not None:
            wanted["summary"] = summary
        if evidence is not None:
            wanted["evidence"] = _encode_evidence(evidence)
        if worst_value is not None:
            wanted["worst_value"] = worst_value
        if not wanted:
            return False
        with self._lock, self.conn:
            row = self.conn.execute(
                "SELECT summary, evidence, worst_value FROM diagnostics WHERE id = ?",
                (diag_id,)).fetchone()
            if row is None:
                return False
            current = dict(zip(("summary", "evidence", "worst_value"), row))
            changed = {k: v for k, v in wanted.items() if current[k] != v}
            if not changed:
                return False
            assignments = ", ".join(f"{column} = ?" for column in changed)
            self.conn.execute(f"UPDATE diagnostics SET {assignments} WHERE id = ?",
                              (*changed.values(), diag_id))
            return True

    def close_diagnostic(self, diag_id: int, end_ms: int) -> None:
        self._require_diagnostics()
        with self._lock, self.conn:
            self.conn.execute(
                "UPDATE diagnostics SET end_ms = ?, end_local = ? WHERE id = ?",
                (end_ms, _local_iso(end_ms), diag_id),
            )

    def close_dangling_diagnostics(self) -> int:
        """Açık kalmış tanıları en son ölçüm zamanıyla (ölçüm yoksa başlangıçla) kapatır."""
        if not self.diagnostics_enabled:
            return 0
        with self._lock, self.conn:
            last_ts = self.conn.execute("SELECT MAX(ts_ms) FROM measurements").fetchone()[0]
            open_rows = self.conn.execute(
                "SELECT id, start_ms FROM diagnostics WHERE end_ms IS NULL").fetchall()
            for diag_id, start_ms in open_rows:
                end_ms = start_ms if last_ts is None else max(start_ms, last_ts)
                self.conn.execute(
                    "UPDATE diagnostics SET end_ms = ?, end_local = ? WHERE id = ?",
                    (end_ms, _local_iso(end_ms), diag_id),
                )
            return len(open_rows)

    def diagnostics_between(self, from_ms: int, to_ms: int) -> list[dict]:
        if not self.diagnostics_enabled:
            return []
        with self._lock:
            cur = self.conn.execute(
                "SELECT id, code, start_ms, end_ms, start_local, end_local, warp, summary, "
                "evidence, worst_value, duration_s FROM v_diagnostics "
                "WHERE start_ms <= ? AND (end_ms IS NULL OR end_ms >= ?) "
                "ORDER BY start_ms DESC, id DESC",
                (to_ms, from_ms),
            )
            return _dicts(cur)

    # --- ayarlar ----------------------------------------------------------

    def get_setting_blob(self) -> dict:
        with self._lock:
            row = self.conn.execute(
                "SELECT value FROM settings WHERE key = 'app'").fetchone()
        return json.loads(row[0]) if row else {}

    def save_setting_blob(self, d: dict) -> None:
        with self._lock, self.conn:
            self.conn.execute(
                "INSERT INTO settings (key, value) VALUES ('app', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (json.dumps(d, ensure_ascii=False),),
            )

    # --- bakım ------------------------------------------------------------

    def purge_old(self, now_ms: int, measurement_days: int,
                  event_days: int) -> tuple[int, int]:
        with self._lock, self.conn:
            m = self.conn.execute(
                "DELETE FROM measurements WHERE ts_ms < ?",
                (now_ms - measurement_days * _DAY_MS,),
            ).rowcount
            e = self.conn.execute(
                "DELETE FROM events WHERE end_ms IS NOT NULL AND end_ms < ?",
                (now_ms - event_days * _DAY_MS,),
            ).rowcount
            # Tanılar olay saklama süresine tabidir; sayıları dönüş çiftine eklenmez.
            self.last_purge_diagnostics = 0
            if self.diagnostics_enabled:
                self.last_purge_diagnostics = self.conn.execute(
                    "DELETE FROM diagnostics WHERE end_ms IS NOT NULL AND end_ms < ?",
                    (now_ms - event_days * _DAY_MS,),
                ).rowcount
        return m, e

    def close(self) -> None:
        with self._lock:
            self.conn.close()
