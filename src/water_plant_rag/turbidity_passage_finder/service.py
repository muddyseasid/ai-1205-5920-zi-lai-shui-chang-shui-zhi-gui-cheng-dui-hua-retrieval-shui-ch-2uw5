"""Service facade for M4 turbidity_passage_finder."""

from __future__ import annotations

from typing import Sequence

from ..chlorine_turn_tracker.contracts import TurnResolutionResult
from .contracts import RetrievalOutcome, ScoredPassage
from .passage_retriever import (
    compute_helmholtz_free_energy,
    compute_sketch_vector,
    cosine_similarity,
    flatten_sop_passages,
    has_water_domain_anchor,
    score_bm25_corpus,
    stable_softmax,
    tokenize_water_text,
)


class TurbidityPassageFinderService:
    """Hybrid BM25+vector retriever with max-shift Softmax and Helmholtz free-energy OOD guard."""

    def __init__(
        self,
        bm25_k1: float = 1.4,
        bm25_b: float = 0.72,
        bm25_weight: float = 0.62,
        vector_weight: float = 0.38,
        vector_dim: int = 64,
        temperature: float = 1.0,
        ood_energy_threshold: float = -0.95,
        ood_min_max_logit: float = 0.55,
    ) -> None:
        self.bm25_k1 = bm25_k1
        self.bm25_b = bm25_b
        self.bm25_weight = bm25_weight
        self.vector_weight = vector_weight
        self.vector_dim = vector_dim
        self.temperature = temperature
        self.ood_energy_threshold = ood_energy_threshold
        self.ood_min_max_logit = ood_min_max_logit

    def compute_softmax(self, logits: Sequence[float]) -> list[float]:
        """Expose numerically stable max-shift Softmax for diagnostics and tests."""
        return stable_softmax(logits, temperature=self.temperature)

    def retrieve(
        self,
        query: str | TurnResolutionResult,
        eligible_sops: Sequence[dict[str, object]],
        top_k: int = 4,
    ) -> RetrievalOutcome:
        """Retrieve top-k SOP passages from ACL & timeline-approved SOPs."""
        query_text = query.expanded_query if isinstance(query, TurnResolutionResult) else str(query)
        zone_bias = query.inferred_zone_id if isinstance(query, TurnResolutionResult) else None

        candidates = flatten_sop_passages(eligible_sops)
        if not candidates:
            return RetrievalOutcome(
                status="EMPTY_CANDIDATES",
                query=query_text,
                candidate_count=0,
                passages=(),
                raw_free_energy=0.0,
                calibrated_free_energy=0.0,
                max_logit=0.0,
                is_ood=False,
                message="当前水厂权限或生效时间窗口内无可用规程段落，已安全返回空结果",
            )

        query_tokens = tokenize_water_text(query_text)
        domain_grounded = has_water_domain_anchor(query_text, query_tokens)
        docs_tokens = [
            tokenize_water_text(f"{c.sop_id} {c.zone_id} {c.text}")
            for c in candidates
        ]
        bm25_scores, matched_terms_list = score_bm25_corpus(
            query_tokens, docs_tokens, k1=self.bm25_k1, b=self.bm25_b
        )

        q_vec = compute_sketch_vector(query_text, dim=self.vector_dim)
        vec_scores = [
            max(0.0, cosine_similarity(q_vec, compute_sketch_vector(f"{c.zone_id} {c.text}", dim=self.vector_dim)))
            for c in candidates
        ]

        logits: list[float] = []
        for idx, cand in enumerate(candidates):
            zone_bonus = 0.45 if (zone_bias and cand.zone_id == zone_bias and bm25_scores[idx] > 0.0) else 0.0
            logit = (
                self.bm25_weight * bm25_scores[idx] * 0.9
                + self.vector_weight * vec_scores[idx] * 3.0
                + zone_bonus
            )
            logits.append(logit)

        raw_energy, cal_energy = compute_helmholtz_free_energy(logits, temperature=self.temperature)
        max_logit = max(logits)
        max_bm25 = max(bm25_scores)

        if not domain_grounded and (cal_energy > self.ood_energy_threshold or max_logit < self.ood_min_max_logit):
            return RetrievalOutcome(
                status="OOD_REJECTED",
                query=query_text,
                candidate_count=len(candidates),
                passages=(),
                raw_free_energy=round(raw_energy, 6),
                calibrated_free_energy=round(cal_energy, 6),
                max_logit=round(max_logit, 6),
                is_ood=True,
                message="问询超出自来水厂水质与工艺规程域（自由能 OOD 拒识），拒绝生成处置单",
            )

        if max_bm25 <= 0.0 and max_logit < self.ood_min_max_logit:
            return RetrievalOutcome(
                status="NO_MATCH",
                query=query_text,
                candidate_count=len(candidates),
                passages=(),
                raw_free_energy=round(raw_energy, 6),
                calibrated_free_energy=round(cal_energy, 6),
                max_logit=round(max_logit, 6),
                is_ood=False,
                message="未在当前授权且生效的规程段落中找到充分匹配条款",
            )

        probs = stable_softmax(logits, temperature=self.temperature)
        ranked = sorted(
            [
                ScoredPassage(
                    passage=candidates[i],
                    bm25_score=round(bm25_scores[i], 6),
                    vector_score=round(vec_scores[i], 6),
                    hybrid_logit=round(logits[i], 6),
                    softmax_prob=round(probs[i], 6),
                    matched_terms=matched_terms_list[i],
                )
                for i in range(len(candidates))
                if bm25_scores[i] > 0.0 or vec_scores[i] >= 0.28
            ],
            key=lambda item: (-item.hybrid_logit, item.passage.passage_id),
        )

        if not ranked:
            return RetrievalOutcome(
                status="NO_MATCH",
                query=query_text,
                candidate_count=len(candidates),
                passages=(),
                raw_free_energy=round(raw_energy, 6),
                calibrated_free_energy=round(cal_energy, 6),
                max_logit=round(max_logit, 6),
                is_ood=False,
                message="未在当前授权且生效的规程段落中找到充分匹配条款",
            )

        selected = tuple(ranked[: max(1, top_k)])
        return RetrievalOutcome(
            status="OK",
            query=query_text,
            candidate_count=len(candidates),
            passages=selected,
            raw_free_energy=round(raw_energy, 6),
            calibrated_free_energy=round(cal_energy, 6),
            max_logit=round(max_logit, 6),
            is_ood=False,
            message=f"命中 {len(selected)} 条授权生效工艺条款",
        )
