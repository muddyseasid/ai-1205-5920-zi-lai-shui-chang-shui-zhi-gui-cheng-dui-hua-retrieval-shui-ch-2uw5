"""M4 public facade for hybrid BM25+vector passage retrieval, stable Softmax, and free-energy OOD guard."""

from .contracts import (
    PassageCandidate,
    RetrievalOutcome,
    ScoredPassage,
)
from .service import TurbidityPassageFinderService

__all__ = [
    "PassageCandidate",
    "RetrievalOutcome",
    "ScoredPassage",
    "TurbidityPassageFinderService",
]
