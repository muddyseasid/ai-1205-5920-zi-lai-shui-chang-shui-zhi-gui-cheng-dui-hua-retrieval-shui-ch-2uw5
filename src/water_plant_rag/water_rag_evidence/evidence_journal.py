"""Atomic JSON exporter and SQLite ledger persistence for disposal evidence receipts."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from ..core.water_wal_db import WaterWalDatabase
from .contracts import ConfigBroadcastEvent, DisposalEvidenceReceipt, EvidenceExportResult


def utc_now_iso() -> str:
    """Return current UTC ISO-8601 timestamp with Z suffix."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def persist_receipt_to_db(db: WaterWalDatabase, receipt: DisposalEvidenceReceipt) -> None:
    """Insert or replace an evidence receipt inside SQLite WAL immediate transaction."""
    payload_json = json.dumps(receipt.to_dict(), ensure_ascii=False, sort_keys=True)
    with db.immediate_transaction() as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO water_evidence_ledger (
                receipt_id, session_id, role_id, plant_id, query_ts,
                config_hash, status, payload_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                receipt.receipt_id,
                receipt.session_id,
                receipt.role_id,
                receipt.plant_id,
                receipt.query_ts,
                receipt.config_hash,
                receipt.status,
                payload_json,
                receipt.created_at,
            ),
        )


def load_recent_receipts_from_db(db: WaterWalDatabase, limit: int = 20) -> list[dict[str, Any]]:
    """Query most recent receipts ordered newest-first from SQLite ledger."""
    safe_limit = max(1, min(200, int(limit)))
    with db.read_connection() as conn:
        rows = conn.execute(
            "SELECT payload_json FROM water_evidence_ledger ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (safe_limit,),
        ).fetchall()
    return [json.loads(str(row["payload_json"])) for row in rows]


def atomic_write_json_bundle(
    target_path: str | Path,
    receipts: Sequence[DisposalEvidenceReceipt],
    broadcasts: Sequence[ConfigBroadcastEvent],
    active_config_hash: str,
    version_seq: int,
) -> EvidenceExportResult:
    """Write evidence receipts and config lineage atomically using tempfile + os.replace."""
    dest = Path(target_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    bundle = {
        "schema_version": "1.0",
        "exported_at": utc_now_iso(),
        "active_config_hash": active_config_hash,
        "version_seq": version_seq,
        "receipt_count": len(receipts),
        "broadcast_count": len(broadcasts),
        "broadcast_lineage": [ev.to_dict() for ev in broadcasts],
        "receipts": [rec.to_dict() for rec in receipts],
    }
    encoded = json.dumps(bundle, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")
    digest = hashlib.sha256(encoded).hexdigest()

    fd, tmp_name = tempfile.mkstemp(prefix=".water_evidence_", suffix=".json.tmp", dir=str(dest.parent))
    try:
        with os.fdopen(fd, "wb") as tmp_file:
            tmp_file.write(encoded)
            tmp_file.flush()
            os.fsync(tmp_file.fileno())
        os.replace(tmp_name, dest)
    except Exception:
        try:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
        except OSError:
            pass
        raise

    return EvidenceExportResult(
        output_path=str(dest),
        receipt_count=len(receipts),
        broadcast_count=len(broadcasts),
        config_hash=active_config_hash,
        export_sha256=digest,
    )
