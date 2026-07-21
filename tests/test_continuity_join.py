from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from control_surface.continuity_join import join_surface, join_surfaces
from control_surface.presence_models import new_operational_id
from control_surface.presence_store import PresenceStore
from pccp.local_queue import LocalQueue

WORKSPACE_ID = "ws_00000000000000000000000071"
PROJECT_ID = "prj_00000000000000000000000071"
OTHER_PROJECT_ID = "prj_00000000000000000000000072"
SESSION_ID = "ses_00000000000000000000000071"


def _draft(
    event_type: str,
    payload: dict,
    *,
    project_id: str = PROJECT_ID,
    session_id: str | None = SESSION_ID,
    number: int = 1,
) -> dict:
    return {
        "schema_version": 1,
        "event_type": event_type,
        "workspace_id": WORKSPACE_ID,
        "project_id": project_id,
        "session_id": session_id,
        "host_id": "host_join-test",
        "actor_id": "actor_join-test",
        "actor_snapshot": {"type": "agent", "harness": "codex", "model": "test"},
        "occurred_at": f"2026-07-18T15:{number:02d}:00+00:00",
        "idempotency_key": f"join:{project_id}:{session_id}:{number}",
        "payload": payload,
        "evidence_refs": [],
        "supersedes": [],
        "confidence": "tested",
        "human_review_required": False,
    }


def _surface(tmp_path: Path):
    store = PresenceStore(
        tmp_path / "presence" / "presence.sqlite",
        now=lambda: datetime(2026, 7, 18, 15, 30, tzinfo=timezone.utc),
    )
    surface, _ = store.register(
        surface_incarnation_id=new_operational_id("srf"),
        workspace_id=WORKSPACE_ID,
        project_id=PROJECT_ID,
        session_id=SESSION_ID,
        host_id="host_join-test",
        actor_id="actor_join-test",
        adapter="generic",
        adapter_version="manual-1",
        harness="codex",
        model="test",
        local_label="Join test",
        lease_seconds=3600,
    )
    return store, surface


def test_exact_tuple_handoff_confirms_and_preserves_joined_context(tmp_path: Path):
    _, surface = _surface(tmp_path)
    queue = LocalQueue(tmp_path / "relay.sqlite")
    finding = queue.enqueue(
        _draft(
            "core.finding.recorded",
            {
                "finding_id": "fnd_00000000000000000000000071",
                "statement": "Exact tuple context is visible.",
                "epistemic_status": "tested",
                "implications": [],
                "requires_follow_up": False,
            },
        )
    ).event
    handoff = queue.enqueue(
        _draft(
            "core.session.handoff",
            {
                "objective": "Continue exact tuple work",
                "completed": ["Recorded the join"],
                "changes": [],
                "tests": [],
                "finding_event_ids": [finding.event_id],
                "attempt_event_ids": [],
                "decision_event_ids": [],
                "task_event_ids": [],
                "unresolved_questions": [],
                "recommended_next_actions": ["Resume the bounded task"],
                "human_review_required": False,
            },
            number=2,
        )
    ).event

    joined = join_surface(surface, [handoff, finding], observation_state="observed")
    assert joined.state == "handoff_confirmed"
    assert joined.semantic_event_count == 2
    assert joined.handoff_event_id == handoff.event_id
    assert joined.handoff_objective == "Continue exact tuple work"
    assert joined.handoff_recommendations == ["Resume the bounded task"]
    assert joined.recorded_context[0].harness == "codex"


def test_same_session_id_in_another_project_never_cross_joins(tmp_path: Path):
    _, surface = _surface(tmp_path)
    queue = LocalQueue(tmp_path / "relay.sqlite")
    wrong_handoff = queue.enqueue(
        _draft(
            "core.session.handoff",
            {
                "objective": "Other project handoff",
                "completed": [],
                "changes": [],
                "tests": [],
                "finding_event_ids": [],
                "attempt_event_ids": [],
                "decision_event_ids": [],
                "task_event_ids": [],
                "unresolved_questions": [],
                "recommended_next_actions": [],
                "human_review_required": False,
            },
            project_id=OTHER_PROJECT_ID,
        )
    ).event
    unscoped = queue.enqueue(
        _draft(
            "core.finding.recorded",
            {
                "finding_id": "fnd_00000000000000000000000072",
                "statement": "Ordinary history without a session remains canonical.",
                "epistemic_status": "observed",
                "implications": [],
                "requires_follow_up": False,
            },
            session_id=None,
            number=2,
        )
    ).event

    joined = join_surface(surface, [wrong_handoff, unscoped], observation_state="observed")
    assert joined.state == "handoff_unknown"
    assert joined.semantic_event_count == 0
    assert joined.handoff_event_id is None


def test_at_risk_requires_stale_or_closed_presence(tmp_path: Path):
    _, surface = _surface(tmp_path)
    assert join_surface(surface, [], observation_state="observed").state == "handoff_unknown"
    assert join_surface(surface, [], observation_state="stale").state == "handoff_at_risk"
    assert (
        join_surface(surface, [], observation_state="explicitly_closed").state == "handoff_at_risk"
    )
    assert "missing" not in join_surface(surface, [], observation_state="stale").reason.lower()


def test_conflicting_operational_ownership_is_displayed_not_chosen(tmp_path: Path):
    _, surface = _surface(tmp_path)
    conflicting = surface.model_copy(
        update={
            "surface_incarnation_id": new_operational_id("srf"),
            "project_id": OTHER_PROJECT_ID,
        }
    )
    joined = join_surfaces(
        [surface, conflicting],
        [],
        observation_states={
            surface.surface_incarnation_id: "observed",
            conflicting.surface_incarnation_id: "observed",
        },
    )
    assert joined[surface.surface_incarnation_id].ownership_conflict is True
    assert joined[surface.surface_incarnation_id].state == "handoff_unknown"
    assert "Conflicting operational ownership" in joined[surface.surface_incarnation_id].reason
