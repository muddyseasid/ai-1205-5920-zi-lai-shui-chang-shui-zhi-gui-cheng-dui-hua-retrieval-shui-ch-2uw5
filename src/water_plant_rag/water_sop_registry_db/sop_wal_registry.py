"""SQLite WAL BEGIN IMMEDIATE operations and optimistic-lock version transitions for SOPs."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Any

from ..core.water_wal_db import OptimisticLockError, WaterWalDatabase, compute_canonical_hash
from .contracts import SopConfigSnapshot, SopNotFoundError


def now_utc_iso() -> str:
    """Return UTC timestamp formatted with Z suffix."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _row_to_sop_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "sop_id": str(row["sop_id"]),
        "plant_id": str(row["plant_id"]),
        "zone_id": str(row["zone_id"]),
        "process_code": str(row["process_code"]),
        "title": str(row["title"]),
        "revision": int(row["revision"]),
        "status": str(row["status"]),
        "valid_from": str(row["valid_from"]),
        "valid_to": str(row["valid_to"]),
        "required_clearance": str(row["required_clearance"]),
        "passages": json.loads(str(row["passages_json"])),
        "updated_at": str(row["updated_at"]),
        "updated_by": str(row["updated_by"]),
    }


def fetch_all_sops_conn(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Read all SOP rows in deterministic sop_id order within an open connection."""
    rows = conn.execute("SELECT * FROM water_sops ORDER BY sop_id ASC").fetchall()
    return [_row_to_sop_dict(r) for r in rows]


def compute_snapshot_hash(sops: list[dict[str, Any]], version_seq: int) -> str:
    """Compute canonical SHA-256 config_hash over all SOP metadata, statuses, windows, and passages."""
    canonical_items = [
        {
            "sop_id": s["sop_id"],
            "plant_id": s["plant_id"],
            "zone_id": s["zone_id"],
            "process_code": s["process_code"],
            "revision": s["revision"],
            "status": s["status"],
            "valid_from": s["valid_from"],
            "valid_to": s["valid_to"],
            "required_clearance": s["required_clearance"],
            "passages": s["passages"],
        }
        for s in sorted(sops, key=lambda x: str(x["sop_id"]))
    ]
    return compute_canonical_hash({"version_seq": version_seq, "sops": canonical_items})


def seed_sops_if_empty(db: WaterWalDatabase, seed_sops: list[dict[str, Any]], operator: str = "SYSTEM_SEED") -> SopConfigSnapshot:
    """Populate water_sops and initial revision log only when table is currently empty."""
    ts = now_utc_iso()
    with db.immediate_transaction() as conn:
        existing = conn.execute("SELECT COUNT(*) FROM water_sops").fetchone()[0]
        if existing == 0 and seed_sops:
            for item in seed_sops:
                passages_json = json.dumps(item.get("passages", []), ensure_ascii=False, sort_keys=True)
                rev = int(item.get("revision", 1))
                conn.execute(
                    """
                    INSERT INTO water_sops (
                        sop_id, plant_id, zone_id, process_code, title, revision,
                        status, valid_from, valid_to, required_clearance,
                        passages_json, updated_at, updated_by
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        item["sop_id"],
                        item["plant_id"],
                        item["zone_id"],
                        item["process_code"],
                        item["title"],
                        rev,
                        item["status"],
                        item["valid_from"],
                        item["valid_to"],
                        item.get("required_clearance", "PLANT_OPERATOR"),
                        passages_json,
                        ts,
                        operator,
                    ),
                )
            all_sops = fetch_all_sops_conn(conn)
            new_seq = 1
            new_hash = compute_snapshot_hash(all_sops, new_seq)
            for item in all_sops:
                conn.execute(
                    """
                    INSERT INTO water_sop_revisions (
                        sop_id, revision, status, valid_from, valid_to,
                        passages_json, config_hash, change_summary, changed_by, changed_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        item["sop_id"],
                        item["revision"],
                        item["status"],
                        item["valid_from"],
                        item["valid_to"],
                        json.dumps(item["passages"], ensure_ascii=False, sort_keys=True),
                        new_hash,
                        "Initial seed",
                        operator,
                        ts,
                    ),
                )
            conn.execute(
                "UPDATE water_config_state SET config_hash = ?, version_seq = ?, updated_at = ? WHERE id = 1",
                (new_hash, new_seq, ts),
            )
        return read_snapshot_conn(conn)


def read_snapshot_conn(conn: sqlite3.Connection) -> SopConfigSnapshot:
    """Read current config_state and SOP list from an open connection."""
    state_row = conn.execute("SELECT config_hash, version_seq, updated_at FROM water_config_state WHERE id = 1").fetchone()
    sops = fetch_all_sops_conn(conn)
    return SopConfigSnapshot(
        config_hash=str(state_row["config_hash"]),
        version_seq=int(state_row["version_seq"]),
        updated_at=str(state_row["updated_at"]),
        sop_count=len(sops),
        sops=tuple(sops),
    )


def apply_optimistic_sop_update(
    db: WaterWalDatabase,
    sop_id: str,
    expected_revision: int,
    new_status: str,
    operator_id: str,
    change_summary: str,
    new_valid_from: str | None = None,
    new_valid_to: str | None = None,
    new_passages: list[dict[str, Any]] | None = None,
    new_title: str | None = None,
    overlap_validator: Any | None = None,
) -> tuple[str, str, int, int, int, str]:
    """Execute BEGIN IMMEDIATE optimistic-lock update on water_sops and bump config_hash."""
    ts = now_utc_iso()
    with db.immediate_transaction() as conn:
        state_row = conn.execute("SELECT config_hash, version_seq FROM water_config_state WHERE id = 1").fetchone()
        old_hash = str(state_row["config_hash"])
        old_seq = int(state_row["version_seq"])

        row = conn.execute("SELECT * FROM water_sops WHERE sop_id = ?", (sop_id,)).fetchone()
        if row is None:
            raise SopNotFoundError(f"SOP {sop_id} not found")

        current_rev = int(row["revision"])
        if current_rev != expected_revision:
            raise OptimisticLockError(
                f"Optimistic lock conflict on {sop_id}: expected revision={expected_revision}, actual={current_rev}"
            )

        next_rev = current_rev + 1
        eff_from = new_valid_from if new_valid_from is not None else str(row["valid_from"])
        eff_to = new_valid_to if new_valid_to is not None else str(row["valid_to"])
        eff_title = new_title if new_title is not None else str(row["title"])
        eff_passages_json = (
            json.dumps(new_passages, ensure_ascii=False, sort_keys=True)
            if new_passages is not None
            else str(row["passages_json"])
        )

        cursor = conn.execute(
            """
            UPDATE water_sops
            SET title = ?, revision = ?, status = ?, valid_from = ?, valid_to = ?,
                passages_json = ?, updated_at = ?, updated_by = ?
            WHERE sop_id = ? AND revision = ?
            """,
            (
                eff_title,
                next_rev,
                new_status,
                eff_from,
                eff_to,
                eff_passages_json,
                ts,
                operator_id,
                sop_id,
                expected_revision,
            ),
        )
        if cursor.rowcount != 1:
            raise OptimisticLockError(
                f"Concurrent update race detected on {sop_id} for revision={expected_revision}"
            )

        all_sops = fetch_all_sops_conn(conn)
        if overlap_validator is not None:
            overlap_validator(all_sops)

        new_seq = old_seq + 1
        new_hash = compute_snapshot_hash(all_sops, new_seq)
        conn.execute(
            """
            INSERT INTO water_sop_revisions (
                sop_id, revision, status, valid_from, valid_to,
                passages_json, config_hash, change_summary, changed_by, changed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                sop_id,
                next_rev,
                new_status,
                eff_from,
                eff_to,
                eff_passages_json,
                new_hash,
                change_summary,
                operator_id,
                ts,
            ),
        )
        conn.execute(
            "UPDATE water_config_state SET config_hash = ?, version_seq = ?, updated_at = ? WHERE id = 1",
            (new_hash, new_seq, ts),
        )
        return old_hash, new_hash, old_seq, new_seq, next_rev, ts
