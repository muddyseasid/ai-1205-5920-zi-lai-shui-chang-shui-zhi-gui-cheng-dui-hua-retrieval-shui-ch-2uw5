"""Data contracts for M4 turbidity_passage_finder."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PassageCandidate:
    """Flattened SOP clause passage eligible for hybrid retrieval."""

    sop_id: str
    plant_id: str
    zone_id: str
    process_code: str
    revision: int
    valid_from: str
    valid_to: str
    passage_id: str
    clause_no: str
    text: str


@dataclass(frozen=True)
class ScoredPassage:
    """Retrieved SOP passage with BM25, vector similarity, hybrid logit, and Softmax weight."""

    passage: PassageCandidate
    bm25_score: float
    vector_score: float
    hybrid_logit: float
    softmax_prob: float
    matched_terms: tuple[str, ...]


@dataclass(frozen=True)
class RetrievalOutcome:
    """Structured outcome covering normal hits, empty candidates, no-match, and OOD rejection."""

    status: str
    query: str
    candidate_count: int
    passages: tuple[ScoredPassage, ...]
    raw_free_energy: float
    calibrated_free_energy: float
    max_logit: float
    is_ood: bool
    message: str

    def to_citation_pool(self) -> dict[str, ScoredPassage]:
        """Index retrieved passages by passage_id for downstream quote auditing."""
        return {item.passage.passage_id: item for item in self.passages}
