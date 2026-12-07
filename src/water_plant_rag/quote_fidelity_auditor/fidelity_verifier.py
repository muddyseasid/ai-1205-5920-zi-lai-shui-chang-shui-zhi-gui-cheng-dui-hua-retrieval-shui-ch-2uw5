"""Sentence-level quote fidelity verification and deprecated/cross-plant citation blocking."""

from __future__ import annotations

import re

from ..turbidity_passage_finder.contracts import RetrievalOutcome, ScoredPassage
from .contracts import (
    DisposalSentence,
    DisposalSheet,
    QuoteAuditReport,
    SentenceAuditVerdict,
)

NUM_TOKEN_RE = re.compile(r"\d+(?:\.\d+)?")
ASCII_CHEM_RE = re.compile(r"[A-Za-z][A-Za-z0-9-]*")


def _char_bigrams(text: str) -> set[str]:
    compact = re.sub(r"\s+", "", text.lower())
    if len(compact) < 2:
        return {compact} if compact else set()
    return {compact[i: i + 2] for i in range(len(compact) - 1)}


def compute_sentence_fidelity(claim_text: str, source_text: str) -> tuple[float, float]:
    """Measure claim overlap against cited passage via bigram recall and numeric alignment."""
    claim_bg = _char_bigrams(claim_text)
    source_bg = _char_bigrams(source_text)
    if not claim_bg:
        return 0.0, 0.0

    # Strip structured citation prefix like [SOP-...|条款x.y] before scoring lexical overlap
    cleaned_claim = re.sub(r"^\[[^\]]+\]\s*", "", claim_text)
    cleaned_bg = _char_bigrams(cleaned_claim) or claim_bg
    bigram_recall = len(cleaned_bg & source_bg) / max(1, len(cleaned_bg))

    claim_nums = set(NUM_TOKEN_RE.findall(cleaned_claim))
    source_nums = set(NUM_TOKEN_RE.findall(source_text))
    if claim_nums:
        numeric_ratio = len(claim_nums & source_nums) / len(claim_nums)
    else:
        numeric_ratio = 1.0

    claim_chems = {m.group(0).lower() for m in ASCII_CHEM_RE.finditer(cleaned_claim)}
    source_chems = {m.group(0).lower() for m in ASCII_CHEM_RE.finditer(source_text)}
    chem_ratio = (len(claim_chems & source_chems) / len(claim_chems)) if claim_chems else 1.0

    score = 0.55 * bigram_recall + 0.30 * numeric_ratio + 0.15 * chem_ratio
    return round(min(1.0, score), 4), round(numeric_ratio, 4)


def _build_sentence(idx: int, scored: ScoredPassage) -> DisposalSentence:
    p = scored.passage
    claim = f"[{p.sop_id}|条款{p.clause_no}] {p.text}"
    return DisposalSentence(
        sentence_index=idx,
        claim_text=claim,
        cited_sop_id=p.sop_id,
        cited_passage_id=p.passage_id,
        cited_plant_id=p.plant_id,
        cited_zone_id=p.zone_id,
        clause_no=p.clause_no,
    )


def compose_grounded_sheet(
    plant_id: str,
    role_id: str,
    query_ts: str,
    config_hash: str,
    outcome: RetrievalOutcome,
    actionable_passage_ids: frozenset[str] | set[str] | None = None,
    guard_evaluated: bool = False,
) -> DisposalSheet:
    """Draft a disposal sheet whose actionable sentences quote approved, condition-passing SOP passages.

    When a condition guard result is supplied, only actionable passages enter the operational
    sheet; the remaining retrieved clauses are attached separately as reference sentences.
    """
    sentences: list[DisposalSentence] = []
    reference: list[DisposalSentence] = []
    action_idx = 0
    ref_idx = 0
    for scored in outcome.passages:
        pid = scored.passage.passage_id
        is_actionable = actionable_passage_ids is None or pid in actionable_passage_ids
        if is_actionable:
            action_idx += 1
            sentences.append(_build_sentence(action_idx, scored))
        else:
            ref_idx += 1
            reference.append(_build_sentence(ref_idx, scored))

    if guard_evaluated:
        title = (
            f"{plant_id} 水质工艺处置建议单（可执行条款 {len(sentences)} 条，参考条款 {len(reference)} 条）"
            if sentences
            else f"{plant_id} 无满足组合条件的可执行处置条款（{len(reference)} 条参考）"
        )
    else:
        title = (
            f"{plant_id} 水质工艺处置建议单（共 {len(sentences)} 条生效条款）"
            if sentences
            else f"{plant_id} 无可用生效处置条款（{outcome.status}）"
        )
    return DisposalSheet(
        plant_id=plant_id,
        role_id=role_id,
        query_ts=query_ts,
        config_hash=config_hash,
        summary_title=title,
        sentences=tuple(sentences),
        reference_sentences=tuple(reference),
    )


def verify_disposal_sheet(
    sheet: DisposalSheet,
    citation_pool: dict[str, ScoredPassage],
    allowed_sop_ids: set[str],
    effective_sop_ids: set[str],
    blocked_deprecated_ids: set[str],
    blocked_cross_plant_ids: set[str],
    min_fidelity: float = 0.65,
) -> QuoteAuditReport:
    """Audit every sentence in DisposalSheet against ACL, timeline, and source passage fidelity."""
    if not sheet.sentences:
        return QuoteAuditReport(
            passed=True,
            overall_fidelity=1.0,
            min_required_fidelity=min_fidelity,
            verdicts=(),
            leaked_sop_ids=(),
            blocked_reason="",
            audited_sheet=sheet,
        )

    verdicts: list[SentenceAuditVerdict] = []
    leaked: list[str] = []

    for sent in sheet.sentences:
        sop_id = sent.cited_sop_id
        pid = sent.cited_passage_id

        if sop_id in blocked_deprecated_ids or sop_id not in effective_sop_ids:
            leaked.append(sop_id)
            verdicts.append(
                SentenceAuditVerdict(
                    sentence_index=sent.sentence_index,
                    cited_sop_id=sop_id,
                    cited_passage_id=pid,
                    fidelity_score=0.0,
                    numeric_match_ratio=0.0,
                    passed=False,
                    violation_code="DEPRECATED_OR_EXPIRED_LEAK",
                    violation_detail=f"阻断引用已作废或未生效规程 {sop_id}",
                )
            )
            continue

        if sop_id in blocked_cross_plant_ids or sop_id not in allowed_sop_ids or sent.cited_plant_id != sheet.plant_id:
            leaked.append(sop_id)
            verdicts.append(
                SentenceAuditVerdict(
                    sentence_index=sent.sentence_index,
                    cited_sop_id=sop_id,
                    cited_passage_id=pid,
                    fidelity_score=0.0,
                    numeric_match_ratio=0.0,
                    passed=False,
                    violation_code="CROSS_PLANT_OR_ACL_LEAK",
                    violation_detail=f"阻断跨水厂或越权车间引文 {sop_id} ({sent.cited_plant_id}/{sent.cited_zone_id})",
                )
            )
            continue

        scored = citation_pool.get(pid)
        if scored is None or scored.passage.sop_id != sop_id:
            leaked.append(sop_id)
            verdicts.append(
                SentenceAuditVerdict(
                    sentence_index=sent.sentence_index,
                    cited_sop_id=sop_id,
                    cited_passage_id=pid,
                    fidelity_score=0.0,
                    numeric_match_ratio=0.0,
                    passed=False,
                    violation_code="UNGROUNDED_PASSAGE_ID",
                    violation_detail=f"引文段落 {pid} 不在当前检索命中池中",
                )
            )
            continue

        fidelity, num_ratio = compute_sentence_fidelity(sent.claim_text, scored.passage.text)
        if fidelity < min_fidelity or num_ratio < 0.999:
            verdicts.append(
                SentenceAuditVerdict(
                    sentence_index=sent.sentence_index,
                    cited_sop_id=sop_id,
                    cited_passage_id=pid,
                    fidelity_score=fidelity,
                    numeric_match_ratio=num_ratio,
                    passed=False,
                    violation_code="FIDELITY_OR_NUMERIC_DRIFT",
                    violation_detail=(
                        f"引文忠实度 {fidelity:.2f} < {min_fidelity:.2f} 或参数数值对齐率 {num_ratio:.2f} 不足"
                    ),
                )
            )
            continue

        verdicts.append(
            SentenceAuditVerdict(
                sentence_index=sent.sentence_index,
                cited_sop_id=sop_id,
                cited_passage_id=pid,
                fidelity_score=fidelity,
                numeric_match_ratio=num_ratio,
                passed=True,
                violation_code="OK",
                violation_detail="引文与原规程条款数值及语义一致",
            )
        )

    overall = sum(v.fidelity_score for v in verdicts) / len(verdicts)
    all_passed = all(v.passed for v in verdicts)
    unique_leaked = tuple(dict.fromkeys(leaked))
    reason = "" if all_passed else "; ".join(v.violation_detail for v in verdicts if not v.passed)

    return QuoteAuditReport(
        passed=all_passed,
        overall_fidelity=round(overall, 4),
        min_required_fidelity=min_fidelity,
        verdicts=tuple(verdicts),
        leaked_sop_ids=unique_leaked,
        blocked_reason=reason,
        audited_sheet=sheet,
    )
