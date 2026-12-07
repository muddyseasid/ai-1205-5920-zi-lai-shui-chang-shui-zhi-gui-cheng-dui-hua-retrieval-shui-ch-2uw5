"""SQLite WAL connection manager and optimistic-lock primitives for water plant SOP storage."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator


class OptimisticLockError(RuntimeError):
    """Raised when a concurrent SOP update conflicts on expected revision."""


def compute_canonical_hash(payload: Any) -> str:
    """Compute a deterministic SHA-256 hex digest for canonical JSON payloads."""
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def default_project_root() -> Path:
    """Locate repository root relative to this module."""
    return Path(__file__).resolve().parents[3]


def load_json_config(relative_path: str) -> dict[str, Any]:
    """Load a JSON file from project root or configured base directory."""
    candidate = Path(relative_path)
    if not candidate.is_absolute():
        candidate = default_project_root() / relative_path
    with candidate.open("r", encoding="utf-8") as handle:
        return json.load(handle)


class WaterWalDatabase:
    """Thread-safe SQLite WAL database manager with BEGIN IMMEDIATE locking."""

    def __init__(self, db_path: str | Path | None = None, busy_timeout_ms: int = 5000) -> None:
        raw_path = db_path or os.environ.get("WATER_RAG_DB_PATH") or str(
            default_project_root() / "var" / "water_plant_rag.db"
        )
        self.db_path = Path(raw_path)
        self.busy_timeout_ms = max(500, int(busy_timeout_ms))
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def connect(self) -> sqlite3.Connection:
        """Open a SQLite connection configured with WAL mode and busy timeout."""
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=self.busy_timeout_ms / 1000.0,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute(f"PRAGMA busy_timeout={self.busy_timeout_ms};")
        return conn

    @contextmanager
    def immediate_transaction(self) -> Iterator[sqlite3.Connection]:
        """Acquire an exclusive SQLite write lock via BEGIN IMMEDIATE."""
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            yield conn
            conn.execute("COMMIT;")
        except Exception:
            try:
                conn.execute("ROLLBACK;")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

    @contextmanager
    def read_connection(self) -> Iterator[sqlite3.Connection]:
        """Provide a read-only connection inside a managed close block."""
        conn = self.connect()
        try:
            yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        ddl_statements = (
            """
            CREATE TABLE IF NOT EXISTS water_sops (
                sop_id TEXT PRIMARY KEY,
                plant_id TEXT NOT NULL,
                zone_id TEXT NOT NULL,
                process_code TEXT NOT NULL,
                title TEXT NOT NULL,
                revision INTEGER NOT NULL,
                status TEXT NOT NULL,
                valid_from TEXT NOT NULL,
                valid_to TEXT NOT NULL,
                required_clearance TEXT NOT NULL,
                passages_json TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                updated_by TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS water_sop_revisions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sop_id TEXT NOT NULL,
                revision INTEGER NOT NULL,
                status TEXT NOT NULL,
                valid_from TEXT NOT NULL,
                valid_to TEXT NOT NULL,
                passages_json TEXT NOT NULL,
                config_hash TEXT NOT NULL,
                change_summary TEXT NOT NULL,
                changed_by TEXT NOT NULL,
                changed_at TEXT NOT NULL,
                UNIQUE(sop_id, revision)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS water_config_state (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                config_hash TEXT NOT NULL,
                version_seq INTEGER NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS water_evidence_ledger (
                receipt_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                role_id TEXT NOT NULL,
                plant_id TEXT NOT NULL,
                query_ts TEXT NOT NULL,
                config_hash TEXT NOT NULL,
                status TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS water_lab_readings (
                reading_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                plant_id TEXT NOT NULL,
                role_id TEXT NOT NULL,
                metric TEXT NOT NULL,
                canonical_value REAL NOT NULL,
                canonical_unit TEXT NOT NULL,
                raw_value REAL NOT NULL,
                raw_unit TEXT NOT NULL,
                source TEXT NOT NULL,
                status TEXT NOT NULL,
                supersedes_reading_id TEXT NOT NULL DEFAULT '',
                query_ts TEXT NOT NULL,
                recorded_at TEXT NOT NULL
            )
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_water_lab_readings_session
            ON water_lab_readings (session_id, plant_id, metric, status)
            """,
        )
        with self.immediate_transaction() as conn:
            for ddl in ddl_statements:
                conn.execute(ddl)
            row = conn.execute("SELECT id FROM water_config_state WHERE id = 1").fetchone()
            if row is None:
                initial_hash = compute_canonical_hash({"version_seq": 0, "sops": []})
                conn.execute(
                    "INSERT INTO water_config_state (id, config_hash, version_seq, updated_at) VALUES (1, ?, 0, ?)",
                    (initial_hash, "1970-01-01T00:00:00Z"),
                )

    def get_journal_mode(self) -> str:
        """Inspect active SQLite journal_mode pragma."""
        with self.read_connection() as conn:
            row = conn.execute("PRAGMA journal_mode;").fetchone()
            return str(row[0]).lower() if row else ""
