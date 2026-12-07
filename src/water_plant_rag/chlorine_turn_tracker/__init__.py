"""M1 public facade for multi-turn water chemistry coreference and byte-offset normalization."""

from .contracts import (
    DialogSessionState,
    ExtractedEntitySpan,
    NormalizedUtterance,
    TurnResolutionResult,
)
from .service import ChlorineTurnTrackerService

__all__ = [
    "ChlorineTurnTrackerService",
    "DialogSessionState",
    "ExtractedEntitySpan",
    "NormalizedUtterance",
    "TurnResolutionResult",
]
