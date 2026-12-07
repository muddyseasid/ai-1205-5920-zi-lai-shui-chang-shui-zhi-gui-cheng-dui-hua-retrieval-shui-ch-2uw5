"""Service facade for M6 water_sop_registry_db with multi-module config_hash broadcast."""

from __future__ import annotations

import json
from typing import Any

from ..core.water_wal_db import WaterWalDatabase, load_json_config
from ..plant_zone_acl_filter.service import PlantZoneAclFilterService
from ..sop_effective_timeline.service import SopEffectiveTimelineService
from ..water_rag_evidence.service import WaterRagEvidenceService
from .contracts import (
    SopConfigSnapshot,
    SopMutationResult,
    SopNotFoundError,
    SopRegistryConfig,
)
from .sop_wal_registry import (
    apply_optimistic_sop_update,
    read_snapshot_conn,
    seed_sops_if_empty,
)


class WaterSopRegistryService:
    """Manages versioned SOP lifecycle in SQLite WAL and broadcasts config_hash to guards."""

    def __init__(
        self,
        db: WaterWalDatabase,
        config: SopRegistryConfig | None = None,
        acl_service: PlantZoneAclFilterService | None = None,
        timeline_service: SopEffectiveTimelineService | None = None,
        evidence_service: WaterRagEvidenceService | None = None,
        seed_sops: list[dict[str, Any]] | None = None,
    ) -> None:
        self.db = db
        self.config = config or SopRegistryConfig()
        self._acl_service = acl_service
        self._timeline_service = timeline_service
        self._evidence_service = evidence_service

        if seed_sops is None:
            raw_seed = load_json_config(self.config.seed_sops_path)
            sops_payload = list(raw_seed.get("sops", []))
        else:
            sops_payload = list(seed_sops)

        snapshot = seed_sops_if_empty(self.db, sops_payload)
        self._broadcast_config_hash(
            new_hash=snapshot.config_hash,
            version_seq=snapshot.version_seq,
            action="BOOTSTRAP",
            sop_id="*",
        )

    def _broadcast_config_hash(
        self,
        new_hash: str,
        version_seq: int,
        action: str,
        sop_id: str,
    ) -> tuple[str, ...]:
        targets: list[str] = []
        if self._acl_service is not None:
            self._acl_service.bind_config_hash(new_hash, version_seq)
            targets.append("plant_zone_acl_filter")
        if self._timeline_service is not None:
            self._timeline_service.bind_config_hash(new_hash, version_seq)
            targets.append("sop_effective_timeline")
        if self._evidence_service is not None:
            self._evidence_service.bind_config_hash(
                new_hash, version_seq, trigger_action=action, sop_id=sop_id
            )
            targets.append("water_rag_evidence")
        return tuple(targets)

    def _overlap_validator(self):
        if self.config.enforce_overlap_check and self._timeline_service is not None:
            return self._timeline_service.validate_candidate_schedule
        return None

    def get_snapshot(self) -> SopConfigSnapshot:
        """Read current active SOP snapshot and config_hash."""
        with self.db.read_connection() as conn:
            return read_snapshot_conn(conn)

    def get_revision_history(self, sop_id: str) -> list[dict[str, Any]]:
        """List all persisted revisions for a given sop_id."""
        with self.db.read_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM water_sop_revisions WHERE sop_id = ? ORDER BY revision ASC",
                (sop_id,),
            ).fetchall()
        return [
            {
                "sop_id": str(r["sop_id"]),
                "revision": int(r["revision"]),
                "status": str(r["status"]),
                "valid_from": str(r["valid_from"]),
                "valid_to": str(r["valid_to"]),
                "passages": json.loads(str(r["passages_json"])),
                "config_hash": str(r["config_hash"]),
                "change_summary": str(r["change_summary"]),
                "changed_by": str(r["changed_by"]),
                "changed_at": str(r["changed_at"]),
            }
            for r in rows
        ]

    def publish_revision(
        self,
        sop_id: str,
        expected_revision: int,
        operator_id: str,
        change_summary: str,
        new_passages: list[dict[str, Any]] | None = None,
        new_valid_from: str | None = None,
        new_valid_to: str | None = None,
        new_title: str | None = None,
        status: str = "ACTIVE",
    ) -> SopMutationResult:
        """Publish an SOP revision with BEGIN IMMEDIATE optimistic lock and broadcast config_hash."""
        old_hash, new_hash, _, new_seq, new_rev, ts = apply_optimistic_sop_update(
            db=self.db,
            sop_id=sop_id,
            expected_revision=expected_revision,
            new_status=status,
            operator_id=operator_id,
            change_summary=change_summary,
            new_valid_from=new_valid_from,
            new_valid_to=new_valid_to,
            new_passages=new_passages,
            new_title=new_title,
            overlap_validator=self._overlap_validator(),
        )
        broadcasts = self._broadcast_config_hash(new_hash, new_seq, "PUBLISH", sop_id)
        return SopMutationResult(
            action="PUBLISH",
            sop_id=sop_id,
            old_revision=expected_revision,
            new_revision=new_rev,
            status=status,
            old_config_hash=old_hash,
            new_config_hash=new_hash,
            version_seq=new_seq,
            broadcast_modules=broadcasts,
            updated_at=ts,
        )

    def deprecate_sop(
        self,
        sop_id: str,
        expected_revision: int,
        operator_id: str,
        reason: str = "工艺停用废止",
        new_valid_to: str | None = None,
    ) -> SopMutationResult:
        """Deprecate an SOP revision atomically and invalidate downstream caches via config_hash."""
        old_hash, new_hash, _, new_seq, new_rev, ts = apply_optimistic_sop_update(
            db=self.db,
            sop_id=sop_id,
            expected_revision=expected_revision,
            new_status="DEPRECATED",
            operator_id=operator_id,
            change_summary=reason,
            new_valid_to=new_valid_to,
            overlap_validator=self._overlap_validator(),
        )
        broadcasts = self._broadcast_config_hash(new_hash, new_seq, "DEPRECATE", sop_id)
        return SopMutationResult(
            action="DEPRECATE",
            sop_id=sop_id,
            old_revision=expected_revision,
            new_revision=new_rev,
            status="DEPRECATED",
            old_config_hash=old_hash,
            new_config_hash=new_hash,
            version_seq=new_seq,
            broadcast_modules=broadcasts,
            updated_at=ts,
        )

    def rollback_sop(
        self,
        sop_id: str,
        target_revision: int,
        expected_revision: int,
        operator_id: str,
        reason: str = "回滚至历史稳定工艺版本",
    ) -> SopMutationResult:
        """Roll back an SOP to target_revision state while incrementing monotonic revision."""
        with self.db.read_connection() as conn:
            hist = conn.execute(
                "SELECT * FROM water_sop_revisions WHERE sop_id = ? AND revision = ?",
                (sop_id, target_revision),
            ).fetchone()
        if hist is None:
            raise SopNotFoundError(f"Revision {target_revision} for {sop_id} not found")

        target_passages = json.loads(str(hist["passages_json"]))
        old_hash, new_hash, _, new_seq, new_rev, ts = apply_optimistic_sop_update(
            db=self.db,
            sop_id=sop_id,
            expected_revision=expected_revision,
            new_status=str(hist["status"]),
            operator_id=operator_id,
            change_summary=f"{reason} (from rev {target_revision})",
            new_valid_from=str(hist["valid_from"]),
            new_valid_to=str(hist["valid_to"]),
            new_passages=target_passages,
            overlap_validator=self._overlap_validator(),
        )
        broadcasts = self._broadcast_config_hash(new_hash, new_seq, "ROLLBACK", sop_id)
        return SopMutationResult(
            action="ROLLBACK",
            sop_id=sop_id,
            old_revision=expected_revision,
            new_revision=new_rev,
            status=str(hist["status"]),
            old_config_hash=old_hash,
            new_config_hash=new_hash,
            version_seq=new_seq,
            broadcast_modules=broadcasts,
            updated_at=ts,
        )
