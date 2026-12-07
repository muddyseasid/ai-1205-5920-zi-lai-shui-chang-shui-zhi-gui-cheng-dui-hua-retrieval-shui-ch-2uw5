"""Data contracts for M5 quote_fidelity_auditor."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class DisposalSentence:
    """Single actionable instruction sentence inside a water-plant disposal sheet."""

    sentence_index: int
    claim_text: str
    cited_sop_id: str
    cited_passage_id: str
    cited_plant_id: str
    cited_zone_id: str
    clause_no: str


@dataclass(frozen=True)
class DisposalSheet:
    """Structured disposal recommendation bound to plant, role, and effective timestamp."""

    plant_id: str
    role_id: str
    query_ts: str
    config_hash: str
    summary_title: str
    sentences: tuple[DisposalSentence, ...]
    # Reference-only clauses (control targets, limits, calibration rules, and dosing clauses
    # whose combined gating conditions are not met). They are kept out of the actionable
    # sentences so they can never be mistaken for an operational instruction.
    reference_sentences: tuple[DisposalSentence, ...] = ()


@dataclass(frozen=True)
class SentenceAuditVerdict:
    """Per-sentence fidelity verification outcome and leak classification."""

    sentence_index: int
    cited_sop_id: str
    cited_passage_id: str
    fidelity_score: float
    numeric_match_ratio: float
    passed: bool
    violation_code: str
    violation_detail: str


@dataclass(frozen=True)
class QuoteAuditReport:
    """Aggregate audit verdict over a complete disposal sheet."""

    passed: bool
    overall_fidelity: float
    min_required_fidelity: float
    verdicts: tuple[SentenceAuditVerdict, ...]
    leaked_sop_ids: tuple[str, ...]
    blocked_reason: str
    audited_sheet: DisposalSheet
