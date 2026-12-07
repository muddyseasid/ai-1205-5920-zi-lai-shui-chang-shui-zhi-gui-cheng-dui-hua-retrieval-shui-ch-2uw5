"""Service facade for M1 chlorine_turn_tracker."""

from __future__ import annotations

from .contracts import DialogSessionState, NormalizedUtterance, TurnResolutionResult
from .turn_resolver import analyze_utterance, merge_turn_context


class ChlorineTurnTrackerService:
    """Maintains multi-turn water-plant chemist dialog state and normalizes queries."""

    def __init__(self) -> None:
        self._sessions: dict[str, DialogSessionState] = {}

    def get_or_create_session(self, session_id: str, plant_id: str) -> DialogSessionState:
        """Fetch an existing session or initialize one bound to plant_id."""
        state = self._sessions.get(session_id)
        if state is None:
            state = DialogSessionState(session_id=session_id, plant_id=plant_id)
            self._sessions[session_id] = state
        return state

    def clear_session(self, session_id: str) -> None:
        """Reset dialog tracking memory for a given session_id."""
        self._sessions.pop(session_id, None)

    def normalize_only(self, raw_query: str) -> NormalizedUtterance:
        """Normalize raw utterance without mutating multi-turn state."""
        return analyze_utterance(raw_query)

    def resolve_turn(
        self,
        session_id: str,
        plant_id: str,
        raw_query: str,
    ) -> TurnResolutionResult:
        """Analyze a chemist turn, resolve pronouns across turns, and preserve byte offsets."""
        if not raw_query or not raw_query.strip():
            raise ValueError("raw_query must be a non-empty string")
        state = self.get_or_create_session(session_id=session_id, plant_id=plant_id)
        utterance = analyze_utterance(raw_query)
        expanded, chems, metrics, zone_id, pronouns = merge_turn_context(state, utterance)
        return TurnResolutionResult(
            session_id=session_id,
            turn_index=len(state.turn_history),
            raw_query=raw_query,
            normalized_query=utterance.normalized_text,
            expanded_query=expanded,
            inferred_zone_id=zone_id,
            chemicals=tuple(chems),
            metrics=tuple(metrics),
            resolved_pronouns=tuple(pronouns),
            entities=utterance.entities,
            session_snapshot=state.snapshot(),
        )
