"""SQLite şeması ve kayıt katmanı. Yalnızca standart kütüphane kullanır."""

import json
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable, Iterator, Optional, Sequence

SCHEMA_VERSION = 1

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


class Database:
    def __init__(self, path: Path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._lock = threading.Lock()
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        with self._lock:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=NORMAL")
            self.conn.executescript(_SCHEMA)
            self.conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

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
        return m, e

    def close(self) -> None:
        with self._lock:
            self.conn.close()
