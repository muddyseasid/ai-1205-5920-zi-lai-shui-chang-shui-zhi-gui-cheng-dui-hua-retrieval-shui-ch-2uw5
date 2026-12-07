"""Evaluate parsed clause conditions against measured readings with strict boundaries."""

from __future__ import annotations

from .contracts import (
    ClauseGuardVerdict,
    ConditionEvaluation,
    MetricReading,
    ThresholdCondition,
)


def _compare(value: float, condition: ThresholdCondition) -> bool:
    """Apply a single comparison. Endpoint operators are strict, so both range ends are checked."""
    op = condition.operator
    if op == "<":
        return value < condition.threshold
    if op == "<=":
        return value <= condition.threshold
    if op == ">":
        return value > condition.threshold
    if op == ">=":
        return value >= condition.threshold
    if op == "==":
        return value == condition.threshold
    if op == "within":
        upper = condition.threshold if condition.upper_threshold is None else condition.upper_threshold
        return condition.threshold <= value <= upper
    if op == "approaching":
        # "接近警戒线" means the reading has climbed into the approach band below the warning line.
        band_floor = condition.threshold * condition.approach_ratio
        return band_floor <= value < condition.threshold or value >= condition.threshold
    return False


def evaluate_condition(
    condition: ThresholdCondition,
    readings_by_metric: dict[str, MetricReading],
) -> ConditionEvaluation:
    """Evaluate one threshold against the current measured value for its metric."""
    reading = readings_by_metric.get(condition.metric)
    if reading is None:
        return ConditionEvaluation(
            condition=condition,
            status="UNMEASURED",
            measured_value=None,
            detail=f"缺少指标 {condition.metric} 的实测值，无法核验触发条件",
        )

    satisfied = _compare(reading.value, condition)
    status = "SATISFIED" if satisfied else "NOT_SATISFIED"
    detail = (
        f"{condition.metric} 实测 {reading.value} {reading.unit} "
        f"{condition.operator} 阈值 {condition.threshold}"
        + (f"..{condition.upper_threshold}" if condition.upper_threshold is not None else "")
        + f" {condition.unit} -> {'满足' if satisfied else '不满足'}"
    )
    return ConditionEvaluation(
        condition=condition,
        status=status,
        measured_value=reading.value,
        detail=detail,
    )


def build_clause_verdict(
    sop_id: str,
    passage_id: str,
    clause_no: str,
    clause_kind: str,
    conditions: tuple[ThresholdCondition, ...],
    readings_by_metric: dict[str, MetricReading],
) -> ClauseGuardVerdict:
    """Combine per-condition results into one actionable/reference verdict for a clause."""
    evaluations = tuple(evaluate_condition(c, readings_by_metric) for c in conditions)

    # Reference material is never turned into an operational instruction.
    if clause_kind == "REFERENCE":
        return ClauseGuardVerdict(
            sop_id=sop_id,
            passage_id=passage_id,
            clause_no=clause_no,
            clause_kind="REFERENCE",
            actionable=False,
            condition_evaluations=evaluations,
            reason_code="REFERENCE_CLAUSE",
            reason_detail="参考性条款（控制目标/限值/校准或监测要求），仅供值班员查阅，不作为操作指令",
        )

    # An action clause without measurable gating conditions remains actionable (unconditional rule).
    if not evaluations:
        return ClauseGuardVerdict(
            sop_id=sop_id,
            passage_id=passage_id,
            clause_no=clause_no,
            clause_kind="ACTION",
            actionable=True,
            condition_evaluations=evaluations,
            reason_code="UNCONDITIONAL_ACTION",
            reason_detail="无组合前置条件的操作条款，可直接执行",
        )

    if any(e.status == "UNMEASURED" for e in evaluations):
        missing = [e.condition.metric for e in evaluations if e.status == "UNMEASURED"]
        return ClauseGuardVerdict(
            sop_id=sop_id,
            passage_id=passage_id,
            clause_no=clause_no,
            clause_kind="ACTION",
            actionable=False,
            condition_evaluations=evaluations,
            reason_code="INSUFFICIENT_READINGS",
            reason_detail=f"组合条件缺少实测指标 {sorted(set(missing))}，证据不足，禁止建议增投/调节药剂",
        )

    all_satisfied = all(e.status == "SATISFIED" for e in evaluations)
    if all_satisfied:
        return ClauseGuardVerdict(
            sop_id=sop_id,
            passage_id=passage_id,
            clause_no=clause_no,
            clause_kind="ACTION",
            actionable=True,
            condition_evaluations=evaluations,
            reason_code="CONDITIONS_SATISFIED",
            reason_detail="组合前置条件全部满足（含两端边界核对），允许按条款执行操作",
        )

    return ClauseGuardVerdict(
        sop_id=sop_id,
        passage_id=passage_id,
        clause_no=clause_no,
        clause_kind="ACTION",
        actionable=False,
        condition_evaluations=evaluations,
        reason_code="COMBINED_CONDITION_NOT_MET",
        reason_detail="实测值不满足规程组合条件，处置单不得建议增投/调节药剂，条款降级为参考",
    )
