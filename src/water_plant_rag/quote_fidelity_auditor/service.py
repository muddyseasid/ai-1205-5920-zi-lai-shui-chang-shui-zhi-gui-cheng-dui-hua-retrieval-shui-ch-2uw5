"""Service facade for M5 quote_fidelity_auditor."""

from __future__ import annotations

from ..condition_guard.contracts import ConditionGuardResult
from ..plant_zone_acl_filter.contracts import AclFilterDecision
from ..sop_effective_timeline.contracts import TimelineFilterResult
from ..turbidity_passage_finder.contracts import RetrievalOutcome
from .contracts import DisposalSheet, QuoteAuditReport
from .fidelity_verifier import compose_grounded_sheet, verify_disposal_sheet


class QuoteFidelityAuditorService:
    """Builds and audits water-plant disposal sheets against active ACL & timeline boundaries."""

    def __init__(self, min_fidelity: float = 0.65) -> None:
        self.min_fidelity = float(min_fidelity)

    def build_and_audit(
        self,
        acl_decision: AclFilterDecision,
        timeline_result: TimelineFilterResult,
        retrieval_outcome: RetrievalOutcome,
        guard_result: ConditionGuardResult | None = None,
    ) -> QuoteAuditReport:
        """Compose a disposal sheet from retrieved passages and audit all sentence citations."""
        actionable_ids = guard_result.actionable_id_set() if guard_result is not None else None
        sheet = compose_grounded_sheet(
            plant_id=acl_decision.requested_plant_id,
            role_id=acl_decision.role_id,
            query_ts=timeline_result.query_ts,
            config_hash=timeline_result.config_hash,
            outcome=retrieval_outcome,
            actionable_passage_ids=actionable_ids,
            guard_evaluated=bool(guard_result and guard_result.evaluated),
        )
        return self.audit_existing_sheet(
            sheet=sheet,
            acl_decision=acl_decision,
            timeline_result=timeline_result,
            retrieval_outcome=retrieval_outcome,
        )

    def audit_existing_sheet(
        self,
        sheet: DisposalSheet,
        acl_decision: AclFilterDecision,
        timeline_result: TimelineFilterResult,
        retrieval_outcome: RetrievalOutcome,
    ) -> QuoteAuditReport:
        """Verify an externally provided or draft DisposalSheet against active guardrails."""
        allowed_ids = set(acl_decision.allowed_sop_ids())
        effective_ids = set(timeline_result.effective_sop_ids())
        blocked_deprecated = {rec.sop_id for rec in timeline_result.excluded_records}
        blocked_cross_plant = {rec.sop_id for rec in acl_decision.denied_records}
        return verify_disposal_sheet(
            sheet=sheet,
            citation_pool=retrieval_outcome.to_citation_pool(),
            allowed_sop_ids=allowed_ids,
            effective_sop_ids=effective_ids,
            blocked_deprecated_ids=blocked_deprecated,
            blocked_cross_plant_ids=blocked_cross_plant,
            min_fidelity=self.min_fidelity,
        )
