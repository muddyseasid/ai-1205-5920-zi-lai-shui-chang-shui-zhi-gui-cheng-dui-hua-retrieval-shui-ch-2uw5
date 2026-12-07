"""Data contracts for M7 water_rag_evidence."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


class EvidenceConfigHashMismatchError(RuntimeError):
    """Raised when an evidence write carries a stale config_hash."""


@dataclass(frozen=True)
class ConfigBroadcastEvent:
    """Audit event recorded when SOP registry broadcasts a config_hash transition."""

    event_id: str
    old_config_hash: str
    new_config_hash: str
    version_seq: int
    trigger_action: str
    sop_id: str
    recorded_at: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize broadcast event to plain dict."""
        return asdict(self)


@dataclass(frozen=True)
class DisposalEvidenceReceipt:
    """End-to-end provenance voucher for a single water-plant RAG query or block."""

    receipt_id: str
    session_id: str
    role_id: str
    plant_id: str
    query_ts: str
    raw_query: str
    expanded_query: str
    config_hash: str
    version_seq: int
    status: str
    acl_denied_sops: tuple[dict[str, str], ...]
    timeline_excluded_sops: tuple[dict[str, str], ...]
    disposal_sentences: tuple[dict[str, Any], ...]
    audit_passed: bool
    overall_fidelity: float
    leaked_sop_ids: tuple[str, ...]
    created_at: str
    # Measured readings (canonical units) that grounded condition evaluation, reference-only
    # clauses kept out of the actionable sheet, and correction lineage.
    measured_readings: tuple[dict[str, Any], ...] = ()
    reference_sentences: tuple[dict[str, Any], ...] = ()
    superseded_receipt_ids: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """Serialize receipt to JSON-compatible dictionary."""
        return asdict(self)


@dataclass(frozen=True)
class EvidenceExportResult:
    """Metadata returned by atomic JSON evidence export."""

    output_path: str
    receipt_count: int
    broadcast_count: int
    config_hash: str
    export_sha256: str
