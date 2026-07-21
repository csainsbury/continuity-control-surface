from __future__ import annotations

from collections import defaultdict
from datetime import datetime

from pydantic import Field

from pccp.domain import CanonicalEvent

from .presence_models import PresenceSnapshot, StrictModel, SurfaceRegistration


class RecordedContext(StrictModel):
    actor_id: str
    actor_type: str
    harness: str | None
    model: str | None
    host_id: str


class ContinuitySummary(StrictModel):
    state: str
    reason: str = Field(max_length=300)
    coverage: str = "Available-ledger coverage only"
    semantic_event_count: int
    semantic_event_types: list[str]
    first_recorded_at: datetime | None
    latest_recorded_at: datetime | None
    handoff_event_id: str | None
    handoff_objective: str | None
    handoff_recommendations: list[str]
    recorded_context: list[RecordedContext]
    ownership_conflict: bool


def _display_key(event: CanonicalEvent) -> tuple[str, str, int, str]:
    return (
        event.occurred_at.isoformat(),
        event.host_id,
        event.host_sequence,
        event.event_id,
    )


def join_surface(
    surface: SurfaceRegistration | PresenceSnapshot,
    events: list[CanonicalEvent],
    *,
    observation_state: str,
    ownership_conflict: bool = False,
) -> ContinuitySummary:
    matching = sorted(
        (
            event
            for event in events
            if event.workspace_id == surface.workspace_id
            and event.project_id == surface.project_id
            and event.session_id == surface.session_id
        ),
        key=_display_key,
    )
    handoffs = [event for event in matching if event.event_type == "core.session.handoff"]
    latest_handoff = handoffs[-1] if handoffs else None
    if ownership_conflict:
        state = "handoff_unknown"
        reason = "Conflicting operational ownership exists for this session identifier."
    elif latest_handoff is not None:
        state = "handoff_confirmed"
        reason = "An exact workspace/project/session handoff is visible in the available ledger."
    elif observation_state in {"stale", "explicitly_closed"}:
        state = "handoff_at_risk"
        reason = (
            "Presence expired or explicitly closed without an exact handoff in the available "
            "ledger; lifecycle coverage remains incomplete."
        )
    else:
        state = "handoff_unknown"
        reason = (
            "The surface is observed without an exact handoff; available-ledger coverage does "
            "not establish a missing handoff."
        )
    contexts = {
        (
            event.actor_id,
            event.actor_snapshot.type,
            event.actor_snapshot.harness,
            event.actor_snapshot.model,
            event.host_id,
        )
        for event in matching
    }
    return ContinuitySummary(
        state=state,
        reason=reason,
        semantic_event_count=len(matching),
        semantic_event_types=sorted({event.event_type for event in matching}),
        first_recorded_at=matching[0].occurred_at if matching else None,
        latest_recorded_at=matching[-1].occurred_at if matching else None,
        handoff_event_id=latest_handoff.event_id if latest_handoff else None,
        handoff_objective=(latest_handoff.payload["objective"] if latest_handoff else None),
        handoff_recommendations=(
            latest_handoff.payload.get("recommended_next_actions", []) if latest_handoff else []
        ),
        recorded_context=[
            RecordedContext(
                actor_id=actor_id,
                actor_type=actor_type,
                harness=harness,
                model=model,
                host_id=host_id,
            )
            for actor_id, actor_type, harness, model, host_id in sorted(
                contexts, key=lambda item: tuple(value or "" for value in item)
            )
        ],
        ownership_conflict=ownership_conflict,
    )


def join_surfaces(
    surfaces: list[SurfaceRegistration],
    events: list[CanonicalEvent],
    *,
    observation_states: dict[str, str],
) -> dict[str, ContinuitySummary]:
    ownership: dict[str, set[tuple[str, str]]] = defaultdict(set)
    for surface in surfaces:
        ownership[surface.session_id].add((surface.workspace_id, surface.project_id))
    return {
        surface.surface_incarnation_id: join_surface(
            surface,
            events,
            observation_state=observation_states[surface.surface_incarnation_id],
            ownership_conflict=len(ownership[surface.session_id]) > 1,
        )
        for surface in surfaces
    }
