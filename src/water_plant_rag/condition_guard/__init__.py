"""M8 public facade for measured-reading condition gating and action/reference clause split."""

from .contracts import (
    CANONICAL_CONCENTRATION_UNIT,
    CANONICAL_TURBIDITY_UNIT,
    ClauseGuardVerdict,
    ClauseRule,
    ConditionEvaluation,
    ConditionGuardResult,
    MetricReading,
    ThresholdCondition,
)
from .reading_normalizer import (
    canonicalize_query_measurements,
    canonicalize_unit,
    extract_measured_readings,
    normalize_reading,
)
from .service import ConditionGuardService

__all__ = [
    "CANONICAL_CONCENTRATION_UNIT",
    "CANONICAL_TURBIDITY_UNIT",
    "ClauseGuardVerdict",
    "ClauseRule",
    "ConditionEvaluation",
    "ConditionGuardService",
    "ConditionGuardResult",
    "MetricReading",
    "ThresholdCondition",
    "canonicalize_query_measurements",
    "canonicalize_unit",
    "extract_measured_readings",
    "normalize_reading",
]
