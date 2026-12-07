"""Data contracts for M1 chlorine_turn_tracker."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ExtractedEntitySpan:
    """Entity matched in normalized text with exact original character and UTF-8 byte offsets."""

    entity_type: str
    canonical_value: str
    raw_fragment: str
    char_start: int
    char_end: int
    byte_start: int
    byte_end: int
    # Unit-normalized representation, e.g. "400 μg/L" -> "0.4 mg/L". Equal to canonical_value
    # when the reported unit already matches the canonical unit or is not a concentration.
    normalized_value: str = ""


@dataclass(frozen=True)
class NormalizedUtterance:
    """Normalized chemical/numeric utterance paired with character-to-byte alignment."""

    raw_text: str
    normalized_text: str
    raw_byte_length: int
    entities: tuple[ExtractedEntitySpan, ...] = ()


@dataclass
class DialogSessionState:
    """Stateful multi-turn memory per water-plant chemist session."""

    session_id: str
    plant_id: str
    active_zone_id: str | None = None
    active_chemicals: list[str] = field(default_factory=list)
    active_metrics: list[str] = field(default_factory=list)
    last_process_topic: str | None = None
    turn_history: list[str] = field(default_factory=list)

    def snapshot(self) -> dict[str, object]:
        """Return a serializable summary of current dialog state."""
        return {
            "session_id": self.session_id,
            "plant_id": self.plant_id,
            "active_zone_id": self.active_zone_id,
            "active_chemicals": list(self.active_chemicals),
            "active_metrics": list(self.active_metrics),
            "last_process_topic": self.last_process_topic,
            "turn_count": len(self.turn_history),
        }


@dataclass(frozen=True)
class TurnResolutionResult:
    """Output of multi-turn coreference and chemical formula normalization."""

    session_id: str
    turn_index: int
    raw_query: str
    normalized_query: str
    expanded_query: str
    inferred_zone_id: str | None
    chemicals: tuple[str, ...]
    metrics: tuple[str, ...]
    resolved_pronouns: tuple[str, ...]
    entities: tuple[ExtractedEntitySpan, ...]
    session_snapshot: dict[str, object]
