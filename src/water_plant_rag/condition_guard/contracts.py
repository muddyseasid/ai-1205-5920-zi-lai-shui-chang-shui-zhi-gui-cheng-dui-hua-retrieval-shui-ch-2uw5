"""Data contracts for M8 condition_guard.

The condition guard sits between retrieval (M4) and the quote-fidelity auditor (M5).
It evaluates the *measured* water-quality readings against the gating conditions of each
retrieved clause. A clause that instructs an operator to add/adjust a reagent is only
promoted to the actionable disposal sheet when every combined condition is satisfied;
otherwise it stays in the reference pool and must never be rendered as an instruction.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal


# Comparison operators. Threshold endpoints are strict so that both ends of a range are
# checked explicitly (e.g. "低于 0.40" is value < 0.40, equality does not trigger).
ComparisonOperator = Literal["<", "<=", ">", ">=", "==", "within", "approaching"]

# Whether a clause directly commands an operational action (dosing / switching equipment).
ClauseKind = Literal["ACTION", "REFERENCE"]

# Result of evaluating a single threshold condition against the measured readings.
ConditionStatus = Literal["SATISFIED", "NOT_SATISFIED", "UNMEASURED"]

# Canonical units per water-quality metric family.
CANONICAL_CONCENTRATION_UNIT = "mg/L"
CANONICAL_TURBIDITY_UNIT = "NTU"


@dataclass(frozen=True)
class MetricReading:
    """A single measured value reported by the chemist/lab, normalized to canonical units."""

    metric: str
    value: float
    unit: str
    raw_value: float
    raw_unit: str
    source: str = "QUERY"  # QUERY | CORRECTION

    def to_dict(self) -> dict[str, object]:
        """Serialize to a JSON-compatible dictionary."""
        return {
            "metric": self.metric,
            "value": self.value,
            "unit": self.unit,
            "raw_value": self.raw_value,
            "raw_unit": self.raw_unit,
            "source": self.source,
        }


@dataclass(frozen=True)
class ThresholdCondition:
    """One gating threshold embedded in a clause, e.g. 余氯 < 0.40 mg/L AND 浊度 > 0.30 NTU."""

    metric: str
    operator: ComparisonOperator
    threshold: float
    unit: str
    # For "within" ranges: the inclusive/exclusive endpoints parsed from the source text.
    upper_threshold: float | None = None
    # Fraction (0..1) of the threshold that still counts as "approaching" a warning line.
    approach_ratio: float = 0.9

    def to_dict(self) -> dict[str, object]:
        """Serialize to a JSON-compatible dictionary."""
        return {
            "metric": self.metric,
            "operator": self.operator,
            "threshold": self.threshold,
            "unit": self.unit,
            "upper_threshold": self.upper_threshold,
            "approach_ratio": self.approach_ratio,
        }


@dataclass(frozen=True)
class ConditionEvaluation:
    """Verdict for one ThresholdCondition given the current measured readings."""

    condition: ThresholdCondition
    status: ConditionStatus
    measured_value: float | None
    detail: str

    def to_dict(self) -> dict[str, object]:
        """Serialize to a JSON-compatible dictionary."""
        return {
            "condition": self.condition.to_dict(),
            "status": self.status,
            "measured_value": self.measured_value,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class ClauseGuardVerdict:
    """Per-clause decision separating actionable instructions from reference material."""

    sop_id: str
    passage_id: str
    clause_no: str
    clause_kind: ClauseKind
    actionable: bool
    condition_evaluations: tuple[ConditionEvaluation, ...]
    reason_code: str
    reason_detail: str

    def to_dict(self) -> dict[str, object]:
        """Serialize to a JSON-compatible dictionary."""
        return {
            "sop_id": self.sop_id,
            "passage_id": self.passage_id,
            "clause_no": self.clause_no,
            "clause_kind": self.clause_kind,
            "actionable": self.actionable,
            "condition_evaluations": [c.to_dict() for c in self.condition_evaluations],
            "reason_code": self.reason_code,
            "reason_detail": self.reason_detail,
        }


@dataclass(frozen=True)
class ConditionGuardResult:
    """Aggregate guard output partitioning the retrieval pool into action vs reference."""

    evaluated: bool
    readings: tuple[MetricReading, ...]
    verdicts: tuple[ClauseGuardVerdict, ...]
    actionable_passage_ids: tuple[str, ...]
    reference_passage_ids: tuple[str, ...]
    suppressed_dosing_passage_ids: tuple[str, ...]
    message: str

    def actionable_id_set(self) -> frozenset[str]:
        """Return the set of passage ids allowed into the actionable disposal sheet."""
        return frozenset(self.actionable_passage_ids)

    def verdict_by_passage(self) -> dict[str, ClauseGuardVerdict]:
        """Index verdicts by passage_id for downstream auditing."""
        return {v.passage_id: v for v in self.verdicts}

    def to_dict(self) -> dict[str, object]:
        """Serialize to a JSON-compatible dictionary."""
        return {
            "evaluated": self.evaluated,
            "readings": [r.to_dict() for r in self.readings],
            "verdicts": [v.to_dict() for v in self.verdicts],
            "actionable_passage_ids": list(self.actionable_passage_ids),
            "reference_passage_ids": list(self.reference_passage_ids),
            "suppressed_dosing_passage_ids": list(self.suppressed_dosing_passage_ids),
            "message": self.message,
        }


@dataclass(frozen=True)
class ClauseRule:
    """Explicit, auditable gating rule for a clause (overrides free-text parsing)."""

    passage_id: str
    clause_kind: ClauseKind
    conditions: tuple[ThresholdCondition, ...] = field(default_factory=tuple)
    note: str = ""
