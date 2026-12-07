"""CLI entrypoint and end-to-end orchestrator for water_plant_rag."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

from .chlorine_turn_tracker import ChlorineTurnTrackerService
from .condition_guard import ConditionGuardService, MetricReading, canonicalize_query_measurements
from .core import OptimisticLockError, WaterWalDatabase, load_json_config
from .lab_reading_ledger import LabReadingLedgerService
from .plant_zone_acl_filter import AclConfigHashMismatchError, PlantZoneAclFilterService
from .quote_fidelity_auditor import QuoteFidelityAuditorService
from .sop_effective_timeline import (
    InvalidTimelineWindowError,
    SopEffectiveTimelineService,
    TimelineConfigHashMismatchError,
    TimelineOverlapError,
)
from .turbidity_passage_finder import TurbidityPassageFinderService
from .water_rag_evidence import EvidenceConfigHashMismatchError, WaterRagEvidenceService
from .water_sop_registry_db import SopNotFoundError, WaterSopRegistryService


class WaterPlantRagPipeline:
    """Coordinates M1..M7 services for conversational water-plant SOP retrieval."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        defaults = load_json_config("configs/water_plant_defaults.json")
        policies_cfg = load_json_config("configs/water_plant_policies.json")

        self.defaults = defaults
        self.db = WaterWalDatabase(
            db_path=db_path,
            busy_timeout_ms=int(defaults.get("sqlite_busy_timeout_ms", 5000)),
        )
        self.turn_tracker = ChlorineTurnTrackerService()
        self.acl_filter = PlantZoneAclFilterService(policies=policies_cfg.get("roles", {}))
        self.timeline_filter = SopEffectiveTimelineService()
        self.passage_finder = TurbidityPassageFinderService(
            bm25_k1=float(defaults.get("bm25_k1", 1.4)),
            bm25_b=float(defaults.get("bm25_b", 0.72)),
            bm25_weight=float(defaults.get("hybrid_bm25_weight", 0.62)),
            vector_weight=float(defaults.get("hybrid_vector_weight", 0.38)),
            vector_dim=int(defaults.get("vector_dim", 64)),
            temperature=float(defaults.get("softmax_temperature", 1.0)),
            ood_energy_threshold=float(defaults.get("ood_energy_threshold", -0.95)),
            ood_min_max_logit=float(defaults.get("ood_min_max_logit", 0.55)),
        )
        self.quote_auditor = QuoteFidelityAuditorService(
            min_fidelity=float(defaults.get("min_quote_fidelity", 0.65)),
        )
        self.condition_guard = ConditionGuardService()
        self.reading_ledger = LabReadingLedgerService(db=self.db)
        self.evidence_journal = WaterRagEvidenceService(db=self.db)
        self.registry = WaterSopRegistryService(
            db=self.db,
            acl_service=self.acl_filter,
            timeline_service=self.timeline_filter,
            evidence_service=self.evidence_journal,
        )

    def ask(
        self,
        role_id: str,
        plant_id: str,
        raw_query: str,
        query_ts: str,
        session_id: str = "S-DEFAULT",
        expected_config_hash: str | None = None,
        explicit_readings: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Execute full 7-stage retrieval, ACL/timeline pruning, condition guard, audit, and evidence."""
        turn_res = self.turn_tracker.resolve_turn(
            session_id=session_id,
            plant_id=plant_id,
            raw_query=raw_query,
        )
        # Unit-equivalent reporting (μg/L vs mg/L) is canonicalized so retrieval is identical.
        canonical_query = canonicalize_query_measurements(turn_res.normalized_query)
        readings = self.condition_guard.extract_readings(canonical_query)
        extra = self._coerce_readings(explicit_readings)
        if extra:
            merged = {r.metric: r for r in readings}
            for reading in extra:
                merged[reading.metric] = reading
            readings = tuple(merged.values())

        for reading in readings:
            self.reading_ledger.record_reading(
                session_id=session_id,
                plant_id=plant_id,
                role_id=role_id,
                reading=reading,
                query_ts=query_ts,
                is_correction=False,
            )
        # Include any previously recorded active readings from earlier turns in this session.
        readings = self.reading_ledger.active_metric_readings(session_id, plant_id)

        snapshot = self.registry.get_snapshot()
        sops = list(snapshot.sops)

        acl_decision = self.acl_filter.filter_sops(
            role_id=role_id,
            requested_plant_id=plant_id,
            sops=sops,
            expected_config_hash=expected_config_hash,
            zone_hint=turn_res.inferred_zone_id,
        )
        timeline_result = self.timeline_filter.filter_by_effective_time(
            sops=list(acl_decision.allowed_sops),
            query_ts=query_ts,
            expected_config_hash=expected_config_hash,
        )
        retrieval = self.passage_finder.retrieve(
            query=self._canonical_turn_result(turn_res, canonical_query),
            eligible_sops=list(timeline_result.effective_sops),
            top_k=int(self.defaults.get("top_k_passages", 4)),
        )
        guard_result = self.condition_guard.evaluate(retrieval, readings)
        audit_report = self.quote_auditor.build_and_audit(
            acl_decision=acl_decision,
            timeline_result=timeline_result,
            retrieval_outcome=retrieval,
            guard_result=guard_result,
        )
        receipt = self.evidence_journal.record_disposal_receipt(
            session_id=session_id,
            raw_query=raw_query,
            expanded_query=turn_res.expanded_query,
            acl_decision=acl_decision,
            timeline_result=timeline_result,
            audit_report=audit_report,
            retrieval_status=retrieval.status,
            measured_readings=tuple(r.to_dict() for r in readings),
        )

        return {
            "receipt_id": receipt.receipt_id,
            "status": receipt.status,
            "config_hash": receipt.config_hash,
            "version_seq": receipt.version_seq,
            "turn_resolution": {
                "turn_index": turn_res.turn_index,
                "normalized_query": turn_res.normalized_query,
                "canonical_query": canonical_query,
                "expanded_query": turn_res.expanded_query,
                "inferred_zone_id": turn_res.inferred_zone_id,
                "chemicals": list(turn_res.chemicals),
                "resolved_pronouns": list(turn_res.resolved_pronouns),
                "entities": [
                    {
                        "type": e.entity_type,
                        "value": e.canonical_value,
                        "normalized_value": e.normalized_value or e.canonical_value,
                        "raw": e.raw_fragment,
                        "byte_span": [e.byte_start, e.byte_end],
                    }
                    for e in turn_res.entities
                ],
            },
            "measured_readings": [r.to_dict() for r in readings],
            "acl_summary": {
                "allowed_sop_ids": list(acl_decision.allowed_sop_ids()),
                "denied_count": len(acl_decision.denied_records),
                "denied_sops": list(receipt.acl_denied_sops),
            },
            "timeline_summary": {
                "effective_sop_ids": list(timeline_result.effective_sop_ids()),
                "excluded_sops": list(receipt.timeline_excluded_sops),
            },
            "retrieval_summary": {
                "status": retrieval.status,
                "is_ood": retrieval.is_ood,
                "raw_free_energy": retrieval.raw_free_energy,
                "calibrated_free_energy": retrieval.calibrated_free_energy,
                "max_logit": retrieval.max_logit,
                "hit_count": len(retrieval.passages),
                "message": retrieval.message,
            },
            "condition_guard": guard_result.to_dict(),
            "disposal_sheet": {
                "summary_title": audit_report.audited_sheet.summary_title,
                "audit_passed": audit_report.passed,
                "overall_fidelity": audit_report.overall_fidelity,
                "sentences": list(receipt.disposal_sentences),
                "reference_sentences": list(receipt.reference_sentences),
            },
        }

    @staticmethod
    def _coerce_readings(raw: list[dict[str, Any]] | None) -> tuple[MetricReading, ...]:
        """Convert API-supplied reading dicts into canonical MetricReading value objects."""
        from .condition_guard import normalize_reading

        if not raw:
            return ()
        coerced: list[MetricReading] = []
        for item in raw:
            coerced.append(
                normalize_reading(
                    metric=str(item["metric"]),
                    raw_value=float(item["value"]),
                    raw_unit=str(item["unit"]),
                    source=str(item.get("source", "QUERY")),
                )
            )
        return tuple(coerced)

    @staticmethod
    def _canonical_turn_result(turn_res, canonical_query: str):
        """Return a turn result whose expanded query uses canonical-unit measurements."""
        from dataclasses import replace

        canonical_expanded = canonicalize_query_measurements(turn_res.expanded_query)
        return replace(turn_res, expanded_query=canonical_expanded, normalized_query=canonical_query)

    def correct_reading(
        self,
        role_id: str,
        plant_id: str,
        session_id: str,
        query_ts: str,
        corrected_readings: list[dict[str, Any]],
        raw_query: str | None = None,
        expected_config_hash: str | None = None,
    ) -> dict[str, Any]:
        """Apply a lab correction: supersede the old reading, invalidate receipts, and recompute."""
        readings = self._coerce_readings(corrected_readings)
        if not readings:
            raise ValueError("corrected_readings must contain at least one metric reading")

        correction_results = []
        for reading in readings:
            corrected = self.reading_ledger.record_reading(
                session_id=session_id,
                plant_id=plant_id,
                role_id=role_id,
                reading=reading,
                query_ts=query_ts,
                is_correction=True,
            )
            correction_results.append(corrected)

        invalidated_receipt_ids = tuple(
            dict.fromkeys(
                receipt_id
                for result in correction_results
                for receipt_id in result.invalidated_receipt_ids
            )
        )
        # Recompute retrieval and the disposal sheet together against the corrected readings.
        recomposed_query = raw_query or self._compose_query_from_readings(
            self.reading_ledger.active_metric_readings(session_id, plant_id)
        )
        turn_res = self.turn_tracker.resolve_turn(
            session_id=session_id,
            plant_id=plant_id,
            raw_query=recomposed_query,
        )
        canonical_query = canonicalize_query_measurements(turn_res.normalized_query)
        active_readings = self.reading_ledger.active_metric_readings(session_id, plant_id)

        snapshot = self.registry.get_snapshot()
        acl_decision = self.acl_filter.filter_sops(
            role_id=role_id,
            requested_plant_id=plant_id,
            sops=list(snapshot.sops),
            expected_config_hash=expected_config_hash,
            zone_hint=turn_res.inferred_zone_id,
        )
        timeline_result = self.timeline_filter.filter_by_effective_time(
            sops=list(acl_decision.allowed_sops),
            query_ts=query_ts,
            expected_config_hash=expected_config_hash,
        )
        retrieval = self.passage_finder.retrieve(
            query=self._canonical_turn_result(turn_res, canonical_query),
            eligible_sops=list(timeline_result.effective_sops),
            top_k=int(self.defaults.get("top_k_passages", 4)),
        )
        guard_result = self.condition_guard.evaluate(retrieval, active_readings)
        audit_report = self.quote_auditor.build_and_audit(
            acl_decision=acl_decision,
            timeline_result=timeline_result,
            retrieval_outcome=retrieval,
            guard_result=guard_result,
        )
        receipt = self.evidence_journal.record_disposal_receipt(
            session_id=session_id,
            raw_query=recomposed_query,
            expanded_query=turn_res.expanded_query,
            acl_decision=acl_decision,
            timeline_result=timeline_result,
            audit_report=audit_report,
            retrieval_status=retrieval.status,
            measured_readings=tuple(r.to_dict() for r in active_readings),
            superseded_receipt_ids=invalidated_receipt_ids,
        )

        return {
            "correction": {
                "superseded_reading_ids": [
                    rid
                    for result in correction_results
                    for rid in result.superseded_reading_ids
                ],
                "invalidated_receipt_ids": list(invalidated_receipt_ids),
                "new_reading_ids": [result.new_reading.reading_id for result in correction_results],
            },
            "recomputed_receipt_id": receipt.receipt_id,
            "status": receipt.status,
            "config_hash": receipt.config_hash,
            "measured_readings": [r.to_dict() for r in active_readings],
            "condition_guard": guard_result.to_dict(),
            "retrieval_summary": {
                "status": retrieval.status,
                "hit_count": len(retrieval.passages),
                "message": retrieval.message,
            },
            "disposal_sheet": {
                "summary_title": audit_report.audited_sheet.summary_title,
                "audit_passed": audit_report.passed,
                "overall_fidelity": audit_report.overall_fidelity,
                "sentences": list(receipt.disposal_sentences),
                "reference_sentences": list(receipt.reference_sentences),
            },
        }

    @staticmethod
    def _compose_query_from_readings(readings: tuple[MetricReading, ...]) -> str:
        """Build a deterministic query string from active readings when none is supplied."""
        if not readings:
            return "水质实测值复核"
        parts = [f"{r.metric} {r.raw_value} {r.raw_unit}" for r in readings]
        return "化验室更正读数后复核：" + "，".join(parts)

    def publish_sop(
        self,
        sop_id: str,
        expected_revision: int,
        operator_id: str,
        change_summary: str,
        new_passages: list[dict[str, Any]] | None = None,
        new_valid_from: str | None = None,
        new_valid_to: str | None = None,
        status: str = "ACTIVE",
    ) -> dict[str, Any]:
        """Authorize operator and publish SOP revision with WAL optimistic lock."""
        if not self.acl_filter.can_publish(operator_id):
            raise PermissionError(f"Operator {operator_id} lacks publish permission")
        result = self.registry.publish_revision(
            sop_id=sop_id,
            expected_revision=expected_revision,
            operator_id=operator_id,
            change_summary=change_summary,
            new_passages=new_passages,
            new_valid_from=new_valid_from,
            new_valid_to=new_valid_to,
            status=status,
        )
        return result.to_dict()

    def rollback_sop(
        self,
        sop_id: str,
        target_revision: int,
        expected_revision: int,
        operator_id: str,
        reason: str = "回滚至历史稳定工艺版本",
    ) -> dict[str, Any]:
        """Authorize operator and roll back SOP revision with WAL optimistic lock."""
        if not self.acl_filter.can_publish(operator_id):
            raise PermissionError(f"Operator {operator_id} lacks rollback permission")
        result = self.registry.rollback_sop(
            sop_id=sop_id,
            target_revision=target_revision,
            expected_revision=expected_revision,
            operator_id=operator_id,
            reason=reason,
        )
        return result.to_dict()


def run_demo_workflow() -> dict[str, Any]:
    """Execute standard multi-turn chemist dialog + SOP publish + atomic evidence export."""
    dialog_data = load_json_config("sample_data/chemist_dialog_turns.json")
    with tempfile.TemporaryDirectory(prefix="water_rag_demo_") as tmpdir:
        db_file = Path(tmpdir) / "demo.db"
        export_file = Path(tmpdir) / "evidence_export.json"
        pipe = WaterPlantRagPipeline(db_path=db_file)
        initial_hash = pipe.registry.get_snapshot().config_hash

        turn_outputs: list[dict[str, Any]] = []
        for sess in dialog_data.get("sessions", []):
            for turn in sess.get("turns", []):
                res = pipe.ask(
                    role_id=sess["role_id"],
                    plant_id=sess["plant_id"],
                    raw_query=turn["utterance"],
                    query_ts=sess["query_ts"],
                    session_id=sess["session_id"],
                )
                turn_outputs.append(res)

        pub = pipe.publish_sop(
            sop_id="SOP-WP-NORTH-CHL-02",
            expected_revision=1,
            operator_id="CHIEF_AUDITOR",
            change_summary="夏季高峰调整出厂水游离余氯下限至 0.48 mg/L",
        )
        export_res = pipe.evidence_journal.export_atomic_json(export_file)
        return {
            "mode": "demo",
            "journal_mode": pipe.db.get_journal_mode(),
            "initial_config_hash": initial_hash,
            "published_mutation": pub,
            "synced_hashes": {
                "acl": pipe.acl_filter.bound_config_hash,
                "timeline": pipe.timeline_filter.bound_config_hash,
                "evidence": pipe.evidence_journal.bound_config_hash,
            },
            "turn_count": len(turn_outputs),
            "turns": turn_outputs,
            "atomic_export": {
                "receipt_count": export_res.receipt_count,
                "broadcast_count": export_res.broadcast_count,
                "export_sha256": export_res.export_sha256,
            },
        }


def run_degraded_workflow() -> dict[str, Any]:
    """Execute dirty/degraded cases covering boundary expiry, cross-plant ACL, OOD, and stale hash."""
    dirty_data = load_json_config("sample_data/dirty_water_rag_cases.json")
    with tempfile.TemporaryDirectory(prefix="water_rag_degraded_") as tmpdir:
        db_file = Path(tmpdir) / "degraded.db"
        pipe = WaterPlantRagPipeline(db_path=db_file)
        results: list[dict[str, Any]] = []

        for case in dirty_data.get("cases", []):
            case_id = case["case_id"]
            stale_hash = case.get("stale_config_hash")
            try:
                res = pipe.ask(
                    role_id=case["role_id"],
                    plant_id=case["plant_id"],
                    raw_query=case["utterance"],
                    query_ts=case["query_ts"],
                    session_id=f"DEGRADED-{case_id}",
                    expected_config_hash=stale_hash,
                )
                results.append({"case_id": case_id, "outcome": res})
            except (
                AclConfigHashMismatchError,
                TimelineConfigHashMismatchError,
                EvidenceConfigHashMismatchError,
            ) as exc:
                results.append(
                    {
                        "case_id": case_id,
                        "error_code": "CONFIG_HASH_MISMATCH",
                        "detail": str(exc),
                    }
                )

        # Also verify optimistic lock conflict on stale revision
        lock_conflict_msg = ""
        try:
            pipe.publish_sop(
                sop_id="SOP-WP-NORTH-CHL-02",
                expected_revision=999,
                operator_id="CHIEF_AUDITOR",
                change_summary="模拟过期版本号并发冲突",
            )
        except OptimisticLockError as exc:
            lock_conflict_msg = str(exc)

        return {
            "mode": "degraded",
            "case_count": len(results),
            "cases": results,
            "optimistic_lock_test": lock_conflict_msg,
        }


def build_parser() -> argparse.ArgumentParser:
    """Create CLI argument parser with demo, degraded, ask-sop, and publish-sop subcommands."""
    parser = argparse.ArgumentParser(prog="water_plant_rag.cli", description="自来水厂水质规程对话检索 CLI")
    parser.add_argument("--db-path", default=None, help="SQLite WAL 数据库路径")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("demo", help="运行完整多轮检索、版本广播与原子导出演示")
    sub.add_parser("degraded", help="运行失效边界、跨厂隔离、OOD拒识与版本冲突测试")

    ask_p = sub.add_parser("ask-sop", help="单轮水厂水质规程问询")
    ask_p.add_argument("--role", required=True)
    ask_p.add_argument("--plant", required=True)
    ask_p.add_argument("--query", required=True)
    ask_p.add_argument("--at", required=True)
    ask_p.add_argument("--session-id", default="CLI-SESSION")
    ask_p.add_argument("--expected-config-hash", default=None)

    pub_p = sub.add_parser("publish-sop", help="乐观锁发布水厂 SOP 新版本")
    pub_p.add_argument("--sop-id", required=True)
    pub_p.add_argument("--expected-revision", type=int, required=True)
    pub_p.add_argument("--operator", required=True)
    pub_p.add_argument("--summary", required=True)
    pub_p.add_argument("--status", default="ACTIVE")
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint returning exit code 0 on success."""
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "demo":
        print(json.dumps(run_demo_workflow(), ensure_ascii=False, indent=2))
        return 0
    if args.command == "degraded":
        print(json.dumps(run_degraded_workflow(), ensure_ascii=False, indent=2))
        return 0

    pipe = WaterPlantRagPipeline(db_path=args.db_path)
    if args.command == "ask-sop":
        try:
            res = pipe.ask(
                role_id=args.role,
                plant_id=args.plant,
                raw_query=args.query,
                query_ts=args.at,
                session_id=args.session_id,
                expected_config_hash=args.expected_config_hash,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        except (
            AclConfigHashMismatchError,
            TimelineConfigHashMismatchError,
            InvalidTimelineWindowError,
            ValueError,
        ) as exc:
            print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
            return 2

    if args.command == "publish-sop":
        try:
            res = pipe.publish_sop(
                sop_id=args.sop_id,
                expected_revision=args.expected_revision,
                operator_id=args.operator,
                change_summary=args.summary,
                status=args.status,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        except (
            PermissionError,
            SopNotFoundError,
            OptimisticLockError,
            TimelineOverlapError,
            InvalidTimelineWindowError,
        ) as exc:
            print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
            return 2

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
