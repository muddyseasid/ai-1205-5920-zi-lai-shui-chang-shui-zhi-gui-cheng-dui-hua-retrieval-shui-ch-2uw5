"""Service facade for M8 condition_guard.

Partitions retrieved passages into an *actionable* set (gating conditions satisfied by the
measured readings) and a *reference* set (control targets, limits, calibration rules, and any
dosing clause whose combined conditions are not met). The actionable set is the only input
allowed to reach the operational disposal sheet; reference clauses are returned separately so
the operator can still consult useful regulations near a warning line without mistaking them
for instructions.
"""

from __future__ import annotations

from typing import Any, Sequence

from ..core.water_wal_db import load_json_config
from ..turbidity_passage_finder.contracts import RetrievalOutcome, ScoredPassage
from .clause_parser import classify_clause_kind, parse_threshold_conditions
from .condition_evaluator import build_clause_verdict
from .contracts import (
    ClauseGuardVerdict,
    ClauseRule,
    ConditionGuardResult,
    MetricReading,
    ThresholdCondition,
)
from .reading_normalizer import extract_measured_readings


class ConditionGuardService:
    """Evaluates measured readings against clause gating conditions after retrieval."""

    def __init__(
        self,
        rules_config: dict[str, Any] | None = None,
        rules_config_path: str = "configs/water_plant_clause_rules.json",
    ) -> None:
        if rules_config is None:
            rules_config = load_json_config(rules_config_path)
        self.approach_ratio = float(rules_config.get("approach_ratio", 0.9))
        self._rules: dict[str, ClauseRule] = {
            rule["passage_id"]: self._rule_from_dict(rule)
            for rule in rules_config.get("clause_rules", [])
        }

    def _rule_from_dict(self, data: dict[str, Any]) -> ClauseRule:
        conditions = tuple(
            ThresholdCondition(
                metric=str(c.get("metric", "")),
                operator=c.get("operator", ">"),  # type: ignore[arg-type]
                threshold=float(c.get("threshold", 0.0)),
                unit=str(c.get("unit", "")),
                upper_threshold=(float(c["upper_threshold"]) if c.get("upper_threshold") is not None else None),
                approach_ratio=float(c.get("approach_ratio", self.approach_ratio)),
            )
            for c in data.get("conditions", [])
        )
        return ClauseRule(
            passage_id=str(data["passage_id"]),
            clause_kind=data.get("clause_kind", "ACTION"),  # type: ignore[arg-type]
            conditions=conditions,
            note=str(data.get("note", "")),
        )

    def _resolve_rule(self, scored: ScoredPassage) -> tuple[str, tuple[ThresholdCondition, ...]]:
        """Return (clause_kind, conditions) preferring explicit config, else free-text parsing."""
        passage = scored.passage
        explicit = self._rules.get(passage.passage_id)
        if explicit is not None:
            return explicit.clause_kind, explicit.conditions
        conditions = parse_threshold_conditions(passage.text)
        kind = classify_clause_kind(passage.text, conditions)
        return kind, conditions

    def evaluate(
        self,
        retrieval_outcome: RetrievalOutcome,
        readings: Sequence[MetricReading],
    ) -> ConditionGuardResult:
        """Guard every retrieved passage against the measured readings."""
        readings_tuple = tuple(readings)
        readings_by_metric = {r.metric: r for r in readings_tuple}

        # Without measurements we cannot verify any gating condition; keep legacy behavior and
        # let the auditor decide, but mark the guard as not evaluated.
        if not readings_tuple:
            return ConditionGuardResult(
                evaluated=False,
                readings=(),
                verdicts=(),
                actionable_passage_ids=tuple(p.passage.passage_id for p in retrieval_outcome.passages),
                reference_passage_ids=(),
                suppressed_dosing_passage_ids=(),
                message="未提供实测读数，条件闸门未启用，沿用检索结果",
            )

        verdicts: list[ClauseGuardVerdict] = []
        actionable: list[str] = []
        reference: list[str] = []
        suppressed: list[str] = []

        for scored in retrieval_outcome.passages:
            passage = scored.passage
            kind, conditions = self._resolve_rule(scored)
            verdict = build_clause_verdict(
                sop_id=passage.sop_id,
                passage_id=passage.passage_id,
                clause_no=passage.clause_no,
                clause_kind=kind,
                conditions=conditions,
                readings_by_metric=readings_by_metric,
            )
            verdicts.append(verdict)
            if verdict.actionable:
                actionable.append(passage.passage_id)
            else:
                reference.append(passage.passage_id)
                if kind == "ACTION":
                    suppressed.append(passage.passage_id)

        message = (
            f"条件闸门核验 {len(verdicts)} 条：可执行 {len(actionable)} 条，"
            f"参考 {len(reference)} 条（其中 {len(suppressed)} 条因组合条件不满足被抑制增投）"
        )
        return ConditionGuardResult(
            evaluated=True,
            readings=readings_tuple,
            verdicts=tuple(verdicts),
            actionable_passage_ids=tuple(actionable),
            reference_passage_ids=tuple(reference),
            suppressed_dosing_passage_ids=tuple(suppressed),
            message=message,
        )

    def extract_readings(
        self,
        normalized_text: str,
        extra_readings: Sequence[MetricReading] = (),
        source: str = "QUERY",
    ) -> tuple[MetricReading, ...]:
        """Convenience helper: pull readings out of a normalized query and merge explicit ones."""
        merged: dict[str, MetricReading] = {r.metric: r for r in extract_measured_readings(normalized_text, source)}
        for reading in extra_readings:
            merged[reading.metric] = reading
        return tuple(merged.values())
