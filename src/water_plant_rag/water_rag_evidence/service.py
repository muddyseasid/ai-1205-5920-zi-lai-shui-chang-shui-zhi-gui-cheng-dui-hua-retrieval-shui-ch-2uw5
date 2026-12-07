"""Service facade for M7 water_rag_evidence."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from ..core.water_wal_db import WaterWalDatabase
from ..plant_zone_acl_filter.contracts import AclFilterDecision
from ..quote_fidelity_auditor.contracts import QuoteAuditReport
from ..sop_effective_timeline.contracts import TimelineFilterResult
from .contracts import (
    ConfigBroadcastEvent,
    DisposalEvidenceReceipt,
    EvidenceConfigHashMismatchError,
    EvidenceExportResult,
)
from .evidence_journal import (
    atomic_write_json_bundle,
    load_recent_receipts_from_db,
    persist_receipt_to_db,
    utc_now_iso,
)


class WaterRagEvidenceService:
    """Collects disposal receipts, ACL/timeline rejection proofs, and exports atomic JSON."""

    def __init__(
        self,
        db: WaterWalDatabase | None = None,
        initial_config_hash: str = "bootstrap-unversioned",
        version_seq: int = 0,
    ) -> None:
        self._db = db
        self._bound_config_hash = initial_config_hash
        self._version_seq = version_seq
        self._receipts: list[DisposalEvidenceReceipt] = []
        self._broadcasts: list[ConfigBroadcastEvent] = []

    @property
    def bound_config_hash(self) -> str:
        """Return active SOP library config_hash bound to evidence journal."""
        return self._bound_config_hash

    @property
    def version_seq(self) -> int:
        """Return broadcast sequence number."""
        return self._version_seq

    def bind_config_hash(
        self,
        new_config_hash: str,
        version_seq: int,
        trigger_action: str = "BROADCAST",
        sop_id: str = "",
    ) -> ConfigBroadcastEvent:
        """Record config_hash propagation event and bind new version hash."""
        event = ConfigBroadcastEvent(
            event_id=f"BCAST-{uuid.uuid4().hex[:10].upper()}",
            old_config_hash=self._bound_config_hash,
            new_config_hash=new_config_hash,
            version_seq=version_seq,
            trigger_action=trigger_action,
            sop_id=sop_id,
            recorded_at=utc_now_iso(),
        )
        self._bound_config_hash = new_config_hash
        self._version_seq = version_seq
        self._broadcasts.append(event)
        return event

    def record_disposal_receipt(
        self,
        session_id: str,
        raw_query: str,
        expanded_query: str,
        acl_decision: AclFilterDecision,
        timeline_result: TimelineFilterResult,
        audit_report: QuoteAuditReport,
        retrieval_status: str,
        enforce_config_hash: bool = True,
        measured_readings: tuple[dict[str, Any], ...] = (),
        superseded_receipt_ids: tuple[str, ...] = (),
    ) -> DisposalEvidenceReceipt:
        """Persist a full provenance voucher for an answered or rejected chemist query."""
        if enforce_config_hash and acl_decision.config_hash != self._bound_config_hash:
            raise EvidenceConfigHashMismatchError(
                f"Evidence config_hash mismatch: decision={acl_decision.config_hash}, bound={self._bound_config_hash}"
            )

        if not audit_report.passed:
            final_status = "QUOTE_AUDIT_BLOCKED"
        elif retrieval_status == "OK":
            final_status = "DISPOSAL_ISSUED"
        else:
            final_status = retrieval_status

        acl_denied = tuple(
            {
                "sop_id": d.sop_id,
                "plant_id": d.plant_id,
                "zone_id": d.zone_id,
                "reason_code": d.reason_code,
                "reason_detail": d.reason_detail,
            }
            for d in acl_decision.denied_records
        )
        timeline_excluded = tuple(
            {
                "sop_id": e.sop_id,
                "status": e.status,
                "valid_from": e.valid_from,
                "valid_to": e.valid_to,
                "reason_code": e.reason_code,
                "reason_detail": e.reason_detail,
            }
            for e in timeline_result.excluded_records
        )
        sentences = tuple(
            {
                "sentence_index": s.sentence_index,
                "cited_sop_id": s.cited_sop_id,
                "cited_passage_id": s.cited_passage_id,
                "clause_no": s.clause_no,
                "claim_text": s.claim_text,
            }
            for s in audit_report.audited_sheet.sentences
        )
        reference = tuple(
            {
                "sentence_index": s.sentence_index,
                "cited_sop_id": s.cited_sop_id,
                "cited_passage_id": s.cited_passage_id,
                "clause_no": s.clause_no,
                "claim_text": s.claim_text,
                "reference_only": True,
            }
            for s in audit_report.audited_sheet.reference_sentences
        )

        receipt = DisposalEvidenceReceipt(
            receipt_id=f"EVD-{uuid.uuid4().hex[:12].upper()}",
            session_id=session_id,
            role_id=acl_decision.role_id,
            plant_id=acl_decision.requested_plant_id,
            query_ts=timeline_result.query_ts,
            raw_query=raw_query,
            expanded_query=expanded_query,
            config_hash=self._bound_config_hash,
            version_seq=self._version_seq,
            status=final_status,
            acl_denied_sops=acl_denied,
            timeline_excluded_sops=timeline_excluded,
            disposal_sentences=sentences if audit_report.passed else (),
            audit_passed=audit_report.passed,
            overall_fidelity=audit_report.overall_fidelity,
            leaked_sop_ids=audit_report.leaked_sop_ids,
            created_at=utc_now_iso(),
            measured_readings=tuple(measured_readings),
            reference_sentences=reference,
            superseded_receipt_ids=tuple(superseded_receipt_ids),
        )
        self._receipts.append(receipt)
        if self._db is not None:
            persist_receipt_to_db(self._db, receipt)
        return receipt

    def list_recent(self, limit: int = 20) -> list[dict[str, Any]]:
        """Return newest evidence receipts from SQLite ledger or memory buffer."""
        if self._db is not None:
            rows = load_recent_receipts_from_db(self._db, limit=limit)
            if rows:
                return rows
        safe_limit = max(1, min(200, int(limit)))
        return [r.to_dict() for r in reversed(self._receipts[-safe_limit:])]

    def list_broadcast_events(self) -> list[dict[str, Any]]:
        """Return recorded config_hash broadcast events."""
        return [ev.to_dict() for ev in self._broadcasts]

    def export_atomic_json(self, output_path: str | Path) -> EvidenceExportResult:
        """Atomically export all receipts and config_hash lineage to JSON."""
        return atomic_write_json_bundle(
            target_path=output_path,
            receipts=self._receipts,
            broadcasts=self._broadcasts,
            active_config_hash=self._bound_config_hash,
            version_seq=self._version_seq,
        )
