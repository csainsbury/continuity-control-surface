from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from pccp.api import central_app, relay_app
from pccp.briefing import render_briefing
from pccp.canonical import canonical_text, sha256
from pccp.domain import (
    CanonicalEvent,
    DecisionProposed,
    EventDraft,
    MilestoneStarted,
    TaskCreated,
    validate_draft,
)
from pccp.errors import IdentityConflict, ValidationFailure
from pccp.event_store import EventStore
from pccp.ids import new_id
from pccp.jsonl import export_jsonl, import_jsonl
from pccp.local_queue import LocalQueue
from pccp.projection import project
from pccp.sqlite import connect
from pccp.sync import sync_once

NOW = datetime(2026, 7, 17, 9, 0, tzinfo=timezone.utc)


def ids() -> dict[str, str]:
    return {
        "workspace_id": new_id("ws"),
        "project_id": new_id("prj"),
        "session_id": new_id("ses"),
        "finding_id": new_id("fnd"),
        "attempt_id": new_id("att"),
        "decision_id": new_id("dec"),
        "request_id": new_id("req"),
        "evidence_id": new_id("evd"),
    }


def draft(event_type: str, payload: dict, context: dict[str, str], number: int, **extra) -> dict:
    base = {
        "schema_version": 1,
        "event_type": event_type,
        "workspace_id": context["workspace_id"],
        "project_id": context["project_id"],
        "session_id": context["session_id"],
        "host_id": "host_machine-a",
        "actor_id": "actor_pi",
        "actor_snapshot": {"type": "agent", "harness": "pi", "model": "test-model"},
        "occurred_at": (NOW + timedelta(minutes=number)).isoformat(),
        "idempotency_key": f"session:semantic:{number}",
        "payload": payload,
        "evidence_refs": [],
        "supersedes": [],
        "confidence": "tested",
        "human_review_required": False,
    }
    base.update(extra)
    return base


def canonical(raw: dict, sequence: int, event_id: str | None = None) -> CanonicalEvent:
    validated = validate_draft(raw)
    return CanonicalEvent.model_validate(
        {
            **validated.model_dump(mode="json"),
            "event_id": event_id or new_id("evt"),
            "recorded_at": NOW.isoformat(),
            "host_sequence": sequence,
        }
    )


def history(queue: LocalQueue, context: dict[str, str]) -> list[CanonicalEvent]:
    created = queue.enqueue(
        draft(
            "core.project.created",
            {
                "name": "Synthetic pilot",
                "purpose": "Prove durable cross-session continuity.",
                "stable_constraints": ["Events remain authoritative"],
                "tags": ["synthetic"],
            },
            context,
            0,
        )
    ).event
    finding = queue.enqueue(
        draft(
            "core.finding.recorded",
            {
                "finding_id": context["finding_id"],
                "statement": "The offline queue retained the event after restart.",
                "epistemic_status": "tested",
                "implications": ["Capture can continue through central outage."],
                "requires_follow_up": False,
            },
            context,
            1,
            evidence_refs=[
                {
                    "evidence_id": context["evidence_id"],
                    "type": "test",
                    "location": "tests/test_vertical_slice.py",
                    "description": "Offline queue test",
                }
            ],
        )
    ).event
    attempt = queue.enqueue(
        draft(
            "core.attempt.recorded",
            {
                "attempt_id": context["attempt_id"],
                "objective": "Synchronise while central is unavailable.",
                "method": "Single immediate HTTP attempt.",
                "result": "Connection failed and the event remained pending.",
                "outcome": "failed",
                "failure_reason": "Central endpoint was deliberately offline.",
                "conditions": ["No central listener"],
                "retry_when": ["Central service returns"],
            },
            context,
            2,
        )
    ).event
    proposed = queue.enqueue(
        draft(
            "core.decision.proposed",
            {
                "decision_id": context["decision_id"],
                "subject": "Retry policy",
                "question": "Should background retry be added now?",
                "decision": "Keep one-shot sync in the prototype.",
                "rationale": ["It makes crash semantics directly testable."],
                "alternatives_considered": [],
                "consequences": ["Operators trigger sync explicitly."],
                "reversibility": "easy",
            },
            context,
            3,
            human_review_required=True,
        )
    ).event
    required = queue.enqueue(
        draft(
            "core.decision.required",
            {
                "request_id": context["request_id"],
                "question": "Which real project should be used for Gate 0?",
                "options": [
                    {
                        "option": "Independent pilot",
                        "benefits": ["Tests real continuity"],
                        "costs": ["Manual reconstruction"],
                    }
                ],
                "agent_recommendation": "Use an independent pilot.",
                "blocked_task_ids": [],
                "consequence_of_deferral": "Semantic adequacy remains unproven.",
                "severity": "high",
            },
            context,
            4,
            human_review_required=True,
        )
    ).event
    handoff = queue.enqueue(
        draft(
            "core.session.handoff",
            {
                "objective": "Build the standalone prototype slice.",
                "completed": ["Recorded all six semantic events."],
                "changes": [{"path": "src/pccp", "summary": "Implemented isolated core."}],
                "tests": [
                    {"command": "pytest", "result": "passed", "evidence_id": context["evidence_id"]}
                ],
                "finding_event_ids": [finding.event_id],
                "attempt_event_ids": [attempt.event_id],
                "decision_event_ids": [proposed.event_id, required.event_id],
                "unresolved_questions": ["Real pilot selection"],
                "recommended_next_actions": [
                    "Select and manually reconstruct an independent pilot history."
                ],
                "human_review_required": True,
            },
            context,
            5,
            human_review_required=True,
        )
    ).event
    return [created, finding, attempt, proposed, required, handoff]


def test_strict_schema_and_privacy(tmp_path: Path):
    context = ids()
    invalid = draft(
        "core.attempt.recorded",
        {
            "attempt_id": context["attempt_id"],
            "objective": "x",
            "method": "x",
            "result": "x",
            "outcome": "failed",
        },
        context,
        1,
    )
    with pytest.raises(ValidationFailure):
        validate_draft(invalid)
    queue = LocalQueue(tmp_path / "relay.sqlite")
    secret = draft(
        "core.project.created", {"name": "x", "purpose": "Bearer abcdefghijklmnop"}, context, 2
    )
    with pytest.raises(ValidationFailure, match="privacy policy"):
        queue.enqueue(secret)
    assert queue.status()["counts"]["pending"] == 0


def test_local_idempotency_and_durability(tmp_path: Path):
    context = ids()
    path = tmp_path / "relay.sqlite"
    queue = LocalQueue(path, now=lambda: NOW)
    raw = draft("core.project.created", {"name": "P", "purpose": "Test project"}, context, 0)
    first = queue.enqueue(raw)
    second = queue.enqueue(raw)
    assert first.status == "accepted"
    assert second.status == "duplicate"
    assert second.event.event_id == first.event.event_id
    changed = {**raw, "payload": {"name": "P", "purpose": "Different"}}
    with pytest.raises(IdentityConflict):
        queue.enqueue(changed)
    restarted = LocalQueue(path)
    assert [event.event_id for event in restarted.pending()] == [first.event.event_id]


def test_preupgrade_draft_fingerprint_remains_idempotent(tmp_path: Path):
    context = ids()
    raw = draft(
        "core.project.created",
        {"name": "P", "purpose": "Fingerprint compatibility"},
        context,
        0,
    )
    queue = LocalQueue(tmp_path / "relay.sqlite", now=lambda: NOW)
    event = queue.enqueue(raw).event
    old_fingerprint = sha256(validate_draft(raw))
    with connect(queue.path) as db:
        stored_fingerprint = db.execute(
            "SELECT draft_fingerprint FROM local_events WHERE event_id=?", (event.event_id,)
        ).fetchone()[0]
    assert stored_fingerprint == old_fingerprint == event.draft_fingerprint()

    store = EventStore(tmp_path / "central.sqlite")
    with connect(store.path) as db:
        db.execute(
            """INSERT INTO events(event_id,workspace_id,project_id,host_id,actor_id,
               host_sequence,event_type,idempotency_key,occurred_at,recorded_at,
               draft_fingerprint,canonical_sha256,canonical_json,received_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                event.event_id,
                event.workspace_id,
                event.project_id,
                event.host_id,
                event.actor_id,
                event.host_sequence,
                event.event_type,
                event.idempotency_key,
                event.occurred_at.isoformat(),
                event.recorded_at.isoformat(),
                old_fingerprint,
                event.content_hash(),
                canonical_text(event),
                NOW.isoformat(),
            ),
        )
    assert store.ingest(event).status == "duplicate"
    assert store.count() == 1

    handoff_context = ids()
    handoff_queue = LocalQueue(tmp_path / "handoff-relay.sqlite", now=lambda: NOW)
    handoff = history(handoff_queue, handoff_context)[-1]
    assert handoff.event_type == "core.session.handoff"
    assert "task_event_ids" not in handoff.payload
    with connect(handoff_queue.path) as db:
        handoff_fingerprint = db.execute(
            "SELECT draft_fingerprint FROM local_events WHERE event_id=?", (handoff.event_id,)
        ).fetchone()[0]
    assert handoff_fingerprint == handoff.draft_fingerprint()
    handoff_store = EventStore(tmp_path / "handoff-central.sqlite")
    with connect(handoff_store.path) as db:
        db.execute(
            """INSERT INTO events(event_id,workspace_id,project_id,host_id,actor_id,
               host_sequence,event_type,idempotency_key,occurred_at,recorded_at,
               draft_fingerprint,canonical_sha256,canonical_json,received_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                handoff.event_id,
                handoff.workspace_id,
                handoff.project_id,
                handoff.host_id,
                handoff.actor_id,
                handoff.host_sequence,
                handoff.event_type,
                handoff.idempotency_key,
                handoff.occurred_at.isoformat(),
                handoff.recorded_at.isoformat(),
                handoff_fingerprint,
                handoff.content_hash(),
                canonical_text(handoff),
                NOW.isoformat(),
            ),
        )
    assert handoff_store.ingest(handoff).status == "duplicate"


def test_immutable_sql_rows(tmp_path: Path):
    context = ids()
    queue = LocalQueue(tmp_path / "relay.sqlite")
    event = queue.enqueue(
        draft("core.project.created", {"name": "P", "purpose": "Test"}, context, 0)
    ).event
    with connect(queue.path) as db, pytest.raises(sqlite3.IntegrityError):
        db.execute("UPDATE local_events SET project_id='bad' WHERE event_id=?", (event.event_id,))
    store = EventStore(tmp_path / "central.sqlite")
    assert store.ingest(event).status == "accepted"
    with connect(store.path) as db, pytest.raises(sqlite3.IntegrityError):
        db.execute("DELETE FROM events WHERE event_id=?", (event.event_id,))


def test_central_collision_matrix(tmp_path: Path):
    context = ids()
    queue = LocalQueue(tmp_path / "relay.sqlite", now=lambda: NOW)
    event = queue.enqueue(
        draft("core.project.created", {"name": "P", "purpose": "Test"}, context, 0)
    ).event
    store = EventStore(tmp_path / "central.sqlite")
    assert store.ingest(event).status == "accepted"
    assert store.ingest(event).status == "duplicate"
    changed_raw = event.model_dump(mode="json")
    changed_raw["payload"]["purpose"] = "Changed"
    changed = CanonicalEvent.model_validate(changed_raw)
    result = store.ingest(changed)
    assert (result.status, result.code) == ("conflict", "event_id_conflict")
    assert store.count() == 1


def test_combined_identity_conflict_dominates_duplicate(tmp_path: Path):
    context = ids()
    shared = draft(
        "core.project.created",
        {"name": "P", "purpose": "Shared semantic draft"},
        context,
        0,
        idempotency_key="shared-key",
    )
    sequence_owner = draft(
        "core.finding.recorded",
        {
            "finding_id": context["finding_id"],
            "statement": "Different event",
            "epistemic_status": "observed",
        },
        context,
        1,
        idempotency_key="other-key",
    )
    store = EventStore(tmp_path / "central.sqlite")
    assert store.ingest(canonical(shared, 2)).status == "accepted"
    assert store.ingest(canonical(sequence_owner, 1)).status == "accepted"
    combined = canonical(shared, 1)
    result = store.ingest(combined)
    assert (result.status, result.code) == ("conflict", "host_sequence_conflict")
    assert store.count() == 2


def test_concurrent_central_ingest_is_duplicate_safe(tmp_path: Path):
    context = ids()
    event = canonical(
        draft("core.project.created", {"name": "P", "purpose": "Concurrent"}, context, 0),
        1,
    )
    store = EventStore(tmp_path / "central.sqlite")
    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(lambda _: store.ingest(event).status, range(24)))
    assert results.count("accepted") == 1
    assert results.count("duplicate") == 23
    assert store.count() == 1

    batch_store = EventStore(tmp_path / "central-batch.sqlite")
    payload = [event.model_dump(mode="json")]
    with ThreadPoolExecutor(max_workers=8) as pool:
        batch_results = list(
            pool.map(lambda _: batch_store.ingest_batch(payload)[0]["status"], range(16))
        )
    assert batch_results.count("accepted") == 1
    assert batch_results.count("duplicate") == 15
    assert batch_store.count() == 1


def test_typed_models_cannot_bypass_privacy(tmp_path: Path):
    context = ids()
    raw = draft(
        "core.project.created",
        {"name": "P", "purpose": "Bearer abcdefghijklmnop"},
        context,
        0,
    )
    typed_draft = EventDraft.model_validate(raw)
    queue = LocalQueue(tmp_path / "relay.sqlite")
    with pytest.raises(ValidationFailure):
        queue.enqueue(typed_draft)
    assert queue.status()["counts"]["pending"] == 0

    typed_event = CanonicalEvent.model_validate(
        {
            **typed_draft.model_dump(mode="json"),
            "event_id": new_id("evt"),
            "recorded_at": NOW.isoformat(),
            "host_sequence": 1,
        }
    )
    store = EventStore(tmp_path / "central.sqlite")
    result = store.ingest(typed_event)
    assert (result.status, result.event_id) == ("rejected", "invalid")
    assert store.count() == 0


def test_sync_results_must_match_attempted_batch(tmp_path: Path):
    context = ids()
    queue = LocalQueue(tmp_path / "relay.sqlite")
    first = queue.enqueue(
        draft("core.project.created", {"name": "P", "purpose": "One"}, context, 0)
    ).event
    second = queue.enqueue(
        draft(
            "core.finding.recorded",
            {
                "finding_id": context["finding_id"],
                "statement": "Two",
                "epistemic_status": "observed",
            },
            context,
            1,
        )
    )
    with pytest.raises(ValueError, match="attempted events"):
        sync_once(
            queue,
            transport=lambda _events: [{"event_id": first.event_id, "status": "accepted"}],
        )
    assert queue.status()["counts"]["pending"] == 2
    assert queue.status()["counts"]["acknowledged"] == 0

    with pytest.raises(ValidationFailure, match="privacy policy"):
        sync_once(
            queue,
            transport=lambda _events: [
                {
                    "event_id": first.event_id,
                    "status": "rejected",
                    "reason": "Bearer abcdefghijklmnop",
                },
                {"event_id": second.event.event_id, "status": "accepted"},
            ],
        )
    assert queue.status()["counts"]["pending"] == 2
    assert queue.status()["counts"]["rejected"] == 0


def test_sync_offline_replay_and_lost_ack(tmp_path: Path):
    context = ids()
    queue = LocalQueue(tmp_path / "relay.sqlite")
    history(queue, context)
    store = EventStore(tmp_path / "central.sqlite")

    with pytest.raises(OSError):
        sync_once(queue, transport=lambda _events: (_ for _ in ()).throw(OSError("offline")))
    assert queue.status()["counts"]["pending"] == 6

    def commit_then_lose(events):
        store.ingest_batch(events)
        raise OSError("ack lost")

    with pytest.raises(OSError):
        sync_once(queue, transport=commit_then_lose)
    assert store.count() == 6
    assert queue.status()["counts"]["pending"] == 6

    result = sync_once(queue, transport=store.ingest_batch)
    assert {item["status"] for item in result["results"]} == {"duplicate"}
    assert queue.status()["counts"]["acknowledged"] == 6


def test_projection_and_briefing_are_deterministic(tmp_path: Path):
    context = ids()
    queue = LocalQueue(tmp_path / "relay.sqlite")
    events = history(queue, context)
    forward = project(events)
    reverse = project(list(reversed(events)))
    assert canonical_text(forward) == canonical_text(reverse)
    briefing = render_briefing(forward)
    assert briefing == render_briefing(reverse)
    assert "DECISIONS REQUIRED" in briefing
    assert "Which real project should be used for Gate 0?" in briefing
    assert "Central endpoint was deliberately offline" in briefing
    assert briefing.count("The offline queue retained the event after restart") == 1
    assert "NOT DEPENDENCY-VALIDATED" in briefing
    assert forward.warnings == []
    assert "Structural integrity: STRUCTURALLY CONSISTENT" in briefing
    assert "Temporal freshness: NOT ASSESSED" in briefing


def test_current_state_and_decision_acceptance_projection(tmp_path: Path):
    context = ids()
    queue = LocalQueue(tmp_path / "relay.sqlite")
    queue.enqueue(
        draft(
            "core.project.created",
            {"name": "P", "purpose": "Initial purpose"},
            context,
            0,
        )
    )
    queue.enqueue(
        draft(
            "core.project.updated",
            {"status": "active", "purpose": "Current purpose"},
            context,
            1,
        )
    )
    milestone_id = new_id("mil")
    queue.enqueue(
        draft(
            "core.milestone.started",
            {
                "milestone_id": milestone_id,
                "title": "Pilot milestone",
                "objective": "Prove re-entry adequacy.",
                "acceptance_criteria": ["Briefing supports re-entry after 48 hours."],
            },
            context,
            2,
        )
    )
    proposal = queue.enqueue(
        draft(
            "core.decision.proposed",
            {
                "decision_id": context["decision_id"],
                "subject": "Pilot route",
                "question": "Which route?",
                "decision": "Use the bounded route.",
                "rationale": ["It is reversible."],
                "alternatives_considered": [],
                "consequences": ["Run the pilot."],
                "reversibility": "easy",
            },
            context,
            3,
        )
    ).event
    queue.enqueue(
        draft(
            "core.decision.accepted",
            {
                "decision_id": context["decision_id"],
                "proposal_event_id": proposal.event_id,
                "acceptance_basis": "The reviewer explicitly selected this route.",
            },
            context,
            4,
            actor_id="actor_reviewer",
            actor_snapshot={"type": "human"},
            confidence="accepted",
            occurred_at=(NOW + timedelta(minutes=2)).isoformat(),
        )
    )
    completed_task = new_id("tsk")
    created = queue.enqueue(
        draft(
            "core.task.created",
            {
                "task_id": completed_task,
                "milestone_id": milestone_id,
                "title": "Prepare fixture",
                "objective": "Create the pilot history.",
                "acceptance_criteria": ["Fixture projects without warnings."],
                "status": "active",
                "dependencies": [],
                "owner_type": "agent",
                "owner_id": "actor_pi",
            },
            context,
            5,
            task_id=completed_task,
        )
    ).event
    queue.enqueue(
        draft(
            "core.task.status_changed",
            {
                "task_id": completed_task,
                "from_status": "active",
                "to_status": "completed",
                "reason": "Fixture generated and reviewed.",
                "blocked_by_request_ids": [],
            },
            context,
            6,
            task_id=completed_task,
        )
    )
    human_task = new_id("tsk")
    queue.enqueue(
        draft(
            "core.task.created",
            {
                "task_id": human_task,
                "milestone_id": milestone_id,
                "title": "Review briefing",
                "objective": "Judge whether the briefing is accurate.",
                "acceptance_criteria": ["The reviewer records pass or fix-first."],
                "status": "ready",
                "dependencies": [completed_task],
                "owner_type": "human",
                "owner_id": "actor_reviewer",
            },
            context,
            7,
            task_id=human_task,
        )
    )
    state = project(queue.pending())
    assert state.project_status == "active"
    assert state.purpose == "Current purpose"
    assert state.current_milestone["title"] == "Pilot milestone"
    assert state.tasks["completed"][0]["task_id"] == completed_task
    assert state.human_next_actions[0]["task_id"] == human_task
    assert state.accepted_decisions[0]["accepted_by_actor_type"] == "human"
    assert state.proposed_decisions == []
    assert state.warnings == []
    briefing = render_briefing(state)
    assert "DECISIONS ACCEPTED" in briefing
    assert "The reviewer explicitly selected this route" in briefing
    assert "HUMAN NEXT ACTIONS" in briefing
    assert "Review briefing" in briefing
    assert "COMPLETED TASKS" in briefing
    assert "Prepare fixture" in briefing
    assert created.event_id


def test_invalid_task_transition_never_becomes_executable(tmp_path: Path):
    context = ids()
    queue = LocalQueue(tmp_path / "relay.sqlite")
    queue.enqueue(draft("core.project.created", {"name": "P", "purpose": "Test"}, context, 0))
    milestone_id = new_id("mil")
    queue.enqueue(
        draft(
            "core.milestone.started",
            {
                "milestone_id": milestone_id,
                "title": "M",
                "objective": "Test transitions.",
                "acceptance_criteria": ["Invalid chains never execute."],
            },
            context,
            1,
        )
    )
    task_id = new_id("tsk")
    queue.enqueue(
        draft(
            "core.task.created",
            {
                "task_id": task_id,
                "milestone_id": milestone_id,
                "title": "Unsafe task",
                "objective": "Must not execute.",
                "acceptance_criteria": ["Valid predecessor exists."],
                "status": "active",
                "dependencies": [],
                "owner_type": "agent",
                "owner_id": "actor_pi",
            },
            context,
            2,
            task_id=task_id,
        )
    )
    queue.enqueue(
        draft(
            "core.task.status_changed",
            {
                "task_id": task_id,
                "from_status": "pending",
                "to_status": "ready",
                "reason": "Invalid predecessor.",
                "blocked_by_request_ids": [],
            },
            context,
            3,
            task_id=task_id,
        )
    )
    state = project(queue.pending())
    assert state.tasks["active"][0]["task_id"] == task_id
    assert state.tasks["active"][0]["transition_valid"] is False
    assert state.agent_next_actions == []
    assert any("transition chain mismatch" in warning for warning in state.warnings)


def test_invalid_completed_dependency_cannot_authorise_ready_task(tmp_path: Path):
    context = ids()
    queue = LocalQueue(tmp_path / "relay.sqlite")
    queue.enqueue(draft("core.project.created", {"name": "P", "purpose": "Test"}, context, 0))
    milestone_id = new_id("mil")
    queue.enqueue(
        draft(
            "core.milestone.started",
            {
                "milestone_id": milestone_id,
                "title": "M",
                "objective": "Test dependency validity.",
                "acceptance_criteria": ["Only valid completions satisfy dependencies."],
            },
            context,
            1,
        )
    )
    dependency_id = new_id("tsk")
    queue.enqueue(
        draft(
            "core.task.created",
            {
                "task_id": dependency_id,
                "milestone_id": milestone_id,
                "title": "Invalid dependency",
                "objective": "Become invalid after completion.",
                "acceptance_criteria": ["Transition chain is valid."],
                "status": "active",
                "dependencies": [],
                "owner_type": "agent",
                "owner_id": "actor_pi",
            },
            context,
            2,
            task_id=dependency_id,
        )
    )
    queue.enqueue(
        draft(
            "core.task.status_changed",
            {
                "task_id": dependency_id,
                "from_status": "active",
                "to_status": "completed",
                "reason": "Initially completed.",
                "blocked_by_request_ids": [],
            },
            context,
            3,
            task_id=dependency_id,
        )
    )
    queue.enqueue(
        draft(
            "core.task.status_changed",
            {
                "task_id": dependency_id,
                "from_status": "pending",
                "to_status": "ready",
                "reason": "Contradictory extra transition.",
                "blocked_by_request_ids": [],
            },
            context,
            4,
            task_id=dependency_id,
        )
    )
    child_id = new_id("tsk")
    queue.enqueue(
        draft(
            "core.task.created",
            {
                "task_id": child_id,
                "milestone_id": milestone_id,
                "title": "Dependent ready task",
                "objective": "Must remain non-executable.",
                "acceptance_criteria": ["Dependency is validly completed."],
                "status": "ready",
                "dependencies": [dependency_id],
                "owner_type": "agent",
                "owner_id": "actor_pi",
            },
            context,
            5,
            task_id=child_id,
        )
    )
    state = project(queue.pending())
    assert state.tasks["completed"][0]["transition_valid"] is False
    assert state.agent_next_actions == []
    briefing = render_briefing(state)
    assert "READY WORK" in briefing
    assert "Dependent ready task" in briefing


def test_duplicate_milestone_never_authorises_execution(tmp_path: Path):
    context = ids()
    queue = LocalQueue(tmp_path / "relay.sqlite")
    queue.enqueue(draft("core.project.created", {"name": "P", "purpose": "Test"}, context, 0))
    milestone_id = new_id("mil")
    milestone_payload = {
        "milestone_id": milestone_id,
        "title": "Ambiguous milestone",
        "objective": "Must fail closed.",
        "acceptance_criteria": ["Only one start exists."],
    }
    queue.enqueue(draft("core.milestone.started", milestone_payload, context, 1))
    queue.enqueue(
        draft(
            "core.milestone.started",
            {**milestone_payload, "title": "Conflicting milestone"},
            context,
            2,
        )
    )
    task_id = new_id("tsk")
    queue.enqueue(
        draft(
            "core.task.created",
            {
                "task_id": task_id,
                "milestone_id": milestone_id,
                "title": "Ready but unsafe",
                "objective": "Must not execute.",
                "acceptance_criteria": ["Milestone is unambiguous."],
                "status": "ready",
                "dependencies": [],
                "owner_type": "agent",
                "owner_id": "actor_pi",
            },
            context,
            3,
            task_id=task_id,
        )
    )
    state = project(queue.pending())
    assert state.current_milestone is None
    assert state.agent_next_actions == []
    assert any("duplicate milestone start" in warning for warning in state.warnings)


def test_relay_order_predecessor_conflicts_fail_closed():
    context = ids()
    milestone_id = new_id("mil")
    task_id = new_id("tsk")
    events = [
        canonical(
            draft("core.project.created", {"name": "P", "purpose": "Test"}, context, 0),
            1,
        ),
        canonical(
            draft(
                "core.milestone.started",
                {
                    "milestone_id": milestone_id,
                    "title": "M",
                    "objective": "Test relay order.",
                    "acceptance_criteria": ["Order is valid."],
                },
                context,
                5,
            ),
            3,
        ),
        canonical(
            draft(
                "core.milestone.completed",
                {"milestone_id": milestone_id, "outcome": "Invalidly early."},
                context,
                6,
            ),
            2,
        ),
        canonical(
            draft(
                "core.task.created",
                {
                    "task_id": task_id,
                    "milestone_id": milestone_id,
                    "title": "T",
                    "objective": "Test relay order.",
                    "acceptance_criteria": ["Order is valid."],
                    "status": "active",
                    "dependencies": [],
                    "owner_type": "agent",
                    "owner_id": "actor_pi",
                },
                context,
                5,
                task_id=task_id,
            ),
            5,
        ),
        canonical(
            draft(
                "core.task.status_changed",
                {
                    "task_id": task_id,
                    "from_status": "active",
                    "to_status": "completed",
                    "reason": "Invalidly early.",
                    "blocked_by_request_ids": [],
                },
                context,
                6,
                task_id=task_id,
            ),
            4,
        ),
    ]
    state = project(events)
    assert state.current_milestone is None
    assert state.tasks["active"][0]["transition_valid"] is False
    assert any("milestone completion precedes start" in warning for warning in state.warnings)
    assert any("task transition precedes predecessor" in warning for warning in state.warnings)


def test_backdated_milestone_and_task_completion_follow_entity_causality(tmp_path: Path):
    context = ids()
    queue = LocalQueue(tmp_path / "relay.sqlite")
    queue.enqueue(draft("core.project.created", {"name": "P", "purpose": "Test"}, context, 0))
    milestone_id = new_id("mil")
    queue.enqueue(
        draft(
            "core.milestone.started",
            {
                "milestone_id": milestone_id,
                "title": "M",
                "objective": "Complete despite clock skew.",
                "acceptance_criteria": ["Completion projects correctly."],
            },
            context,
            5,
        )
    )
    queue.enqueue(
        draft(
            "core.milestone.completed",
            {"milestone_id": milestone_id, "outcome": "Done."},
            context,
            1,
        )
    )
    task_id = new_id("tsk")
    queue.enqueue(
        draft(
            "core.task.created",
            {
                "task_id": task_id,
                "milestone_id": milestone_id,
                "title": "T",
                "objective": "Complete despite clock skew.",
                "acceptance_criteria": ["Task is completed."],
                "status": "active",
                "dependencies": [],
                "owner_type": "agent",
                "owner_id": "actor_pi",
            },
            context,
            6,
            task_id=task_id,
        )
    )
    queue.enqueue(
        draft(
            "core.task.status_changed",
            {
                "task_id": task_id,
                "from_status": "active",
                "to_status": "completed",
                "reason": "Completed after creation in relay order.",
                "blocked_by_request_ids": [],
            },
            context,
            2,
            task_id=task_id,
        )
    )
    state = project(queue.pending())
    assert state.current_milestone is None
    assert state.tasks["completed"][0]["task_id"] == task_id
    assert state.warnings == []


def test_required_semantic_lists_and_schema_constraints():
    with pytest.raises(ValidationError):
        MilestoneStarted.model_validate(
            {
                "milestone_id": new_id("mil"),
                "title": "M",
                "objective": "O",
                "acceptance_criteria": [],
            }
        )
    with pytest.raises(ValidationError):
        TaskCreated.model_validate(
            {
                "task_id": new_id("tsk"),
                "title": "T",
                "objective": "O",
                "acceptance_criteria": [],
                "status": "ready",
                "owner_type": "agent",
                "owner_id": "actor_pi",
            }
        )
    historical_proposal = DecisionProposed.model_validate(
        {
            "decision_id": new_id("dec"),
            "subject": "D",
            "question": "Q",
            "decision": "A",
            "rationale": [],
        }
    )
    assert historical_proposal.rationale == []
    context = ids()
    with pytest.raises(ValidationFailure):
        validate_draft(
            draft(
                "core.decision.proposed",
                {
                    "decision_id": context["decision_id"],
                    "subject": "D",
                    "question": "Q",
                    "decision": "A",
                    "rationale": [],
                },
                context,
                0,
            )
        )
    bundle_path = Path(__file__).parents[1] / "schemas" / "core-v1.schema-bundle.json"
    bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
    assert bundle["bundle_version"] == "0.2.0"
    update_schema = bundle["payloads"]["core.project.updated"]
    update_validator = Draft202012Validator(update_schema)
    assert update_validator.is_valid({"status": "active"})
    assert not update_validator.is_valid({})
    assert not update_validator.is_valid({"status": None})
    assert (
        bundle["payloads"]["core.milestone.started"]["properties"]["acceptance_criteria"][
            "minItems"
        ]
        == 1
    )
    assert (
        bundle["payloads"]["core.task.created"]["properties"]["acceptance_criteria"]["minItems"]
        == 1
    )
    assert bundle["payloads"]["core.decision.proposed"]["properties"]["rationale"]["minItems"] == 1


def test_baseline_empty_rationale_history_remains_readable(tmp_path: Path):
    context = ids()
    project_event = canonical(
        draft("core.project.created", {"name": "P", "purpose": "Compatibility"}, context, 0),
        1,
    )
    proposal_raw = draft(
        "core.decision.proposed",
        {
            "decision_id": context["decision_id"],
            "subject": "Historical decision",
            "question": "What was proposed?",
            "decision": "Retain the baseline record.",
            "rationale": [],
        },
        context,
        1,
    )
    historical_event = CanonicalEvent.model_validate(
        {
            **proposal_raw,
            "event_id": new_id("evt"),
            "recorded_at": NOW.isoformat(),
            "host_sequence": 2,
        }
    )
    source = EventStore(tmp_path / "source.sqlite")
    assert source.ingest(project_event).status == "accepted"
    assert source.ingest(historical_event).status == "accepted"
    restored = source.events_for_project(context["project_id"])
    assert restored[1].payload["rationale"] == []
    exported = tmp_path / "baseline.jsonl"
    export_jsonl(source, exported)
    target = EventStore(tmp_path / "target.sqlite")
    assert import_jsonl(target, exported, apply=True)["applied"] == 2
    state = project(target.events_for_project(context["project_id"]))
    assert state.proposed_decisions[0]["rationale"] == []


def test_supersession_is_explicit_not_timestamp_selected(tmp_path: Path):
    context = ids()
    queue = LocalQueue(tmp_path / "relay.sqlite")
    original = queue.enqueue(
        draft(
            "core.finding.recorded",
            {
                "finding_id": context["finding_id"],
                "statement": "Old",
                "epistemic_status": "asserted",
            },
            context,
            5,
        )
    ).event
    correction_raw = draft(
        "core.finding.recorded",
        {"finding_id": new_id("fnd"), "statement": "Corrected", "epistemic_status": "tested"},
        context,
        1,
        supersedes=[original.event_id],
    )
    correction = queue.enqueue(correction_raw).event
    state = project([original, correction])
    assert [item["statement"] for item in state.findings] == ["Corrected"]


def test_jsonl_round_trip_and_atomic_conflict(tmp_path: Path):
    context = ids()
    queue = LocalQueue(tmp_path / "relay.sqlite")
    events = history(queue, context)
    source = EventStore(tmp_path / "source.sqlite")
    assert all(
        item["status"] == "accepted"
        for item in source.ingest_batch([event.model_dump(mode="json") for event in events])
    )
    output = tmp_path / "history.jsonl"
    assert export_jsonl(source, output) == 6
    target = EventStore(tmp_path / "target.sqlite")
    assert import_jsonl(target, output, apply=False) == {"validated": 6, "applied": 0}
    assert import_jsonl(target, output, apply=True) == {"validated": 6, "applied": 6}
    assert canonical_text(
        project(source.events_for_project(context["project_id"]))
    ) == canonical_text(project(target.events_for_project(context["project_id"])))

    bad = tmp_path / "bad.jsonl"
    lines = output.read_text().splitlines()
    collision = json.loads(lines[-1])
    collision["event_id"] = json.loads(lines[0])["event_id"]
    bad.write_text("\n".join(lines + [json.dumps(collision)]) + "\n")
    empty = EventStore(tmp_path / "empty.sqlite")
    with pytest.raises((IdentityConflict, ValidationFailure)):
        import_jsonl(empty, bad, apply=True)
    assert empty.count() == 0

    rollback_target = EventStore(tmp_path / "rollback.sqlite")
    conflicting_raw = events[1].model_dump(mode="json")
    conflicting_raw["payload"]["statement"] = "Conflicting stored finding"
    assert (
        rollback_target.ingest(CanonicalEvent.model_validate(conflicting_raw)).status == "accepted"
    )
    with pytest.raises(IdentityConflict):
        import_jsonl(rollback_target, output, apply=True)
    assert rollback_target.count() == 1


def test_api_auth_mixed_batch_and_relay_sanitisation(tmp_path: Path):
    context = ids()
    queue = LocalQueue(tmp_path / "relay.sqlite")
    event = queue.enqueue(
        draft("core.project.created", {"name": "P", "purpose": "Test"}, context, 0)
    ).event
    store = EventStore(tmp_path / "central.sqlite")
    central = TestClient(central_app(store, "token-value"))
    assert central.post("/v1/events/batch", json={"events": []}).status_code == 401
    assert central.get("/v1/health").status_code == 401
    response = central.post(
        "/v1/events/batch",
        json={"events": [event.model_dump(mode="json"), {"event_id": "bad"}]},
        headers={"Authorization": "Bearer token-value"},
    )
    assert response.status_code == 200
    assert [item["status"] for item in response.json()["results"]] == ["accepted", "rejected"]
    headers = {"Authorization": "Bearer token-value"}
    state = central.get(f"/v1/projects/{context['project_id']}/state", headers=headers)
    assert state.status_code == 200
    assert state.json()["name"] == "P"
    brief = central.get(f"/v1/projects/{context['project_id']}/briefing", headers=headers)
    assert brief.status_code == 200
    assert "Structural integrity: STRUCTURALLY CONSISTENT" in brief.text

    sentinel = "Bearer abcdefghijklmnop"
    echoed = central.post(
        "/v1/events/batch",
        json={"events": [{"event_id": sentinel}]},
        headers={"Authorization": "Bearer token-value"},
    )
    assert sentinel not in echoed.text
    malformed = central.post(
        "/v1/events/batch",
        json={"events": sentinel},
        headers={"Authorization": "Bearer token-value"},
    )
    assert malformed.status_code == 422
    assert sentinel not in malformed.text

    relay = TestClient(relay_app(LocalQueue(tmp_path / "relay-api.sqlite")))
    raw = draft(
        "core.project.created", {"name": "P", "purpose": "Bearer abcdefghijklmnop"}, context, 2
    )
    rejected = relay.post("/local/v1/events", json=raw)
    assert rejected.status_code == 422
    assert "abcdefghijklmnop" not in rejected.text


def test_administrative_cli_local_flow(tmp_path: Path):
    context = ids()
    relay_db = tmp_path / "cli-relay.sqlite"
    central_db = tmp_path / "cli-central.sqlite"
    event_file = tmp_path / "draft.json"
    event_file.write_text(
        json.dumps(
            draft(
                "core.project.created",
                {"name": "CLI pilot", "purpose": "Exercise the administrative CLI."},
                context,
                0,
            )
        ),
        encoding="utf-8",
    )
    command = [sys.executable, "-m", "pccp.cli"]
    subprocess.run(
        command
        + [
            "init",
            "--relay-db",
            str(relay_db),
            "--central-db",
            str(central_db),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    enqueued = subprocess.run(
        command + ["enqueue", "--relay-db", str(relay_db), "--file", str(event_file)],
        check=True,
        capture_output=True,
        text=True,
    )
    assert json.loads(enqueued.stdout)["status"] == "accepted"
    status = subprocess.run(
        command + ["queue-status", "--relay-db", str(relay_db)],
        check=True,
        capture_output=True,
        text=True,
    )
    assert json.loads(status.stdout)["counts"]["pending"] == 1
    synced = subprocess.run(
        command
        + [
            "sync-once",
            "--relay-db",
            str(relay_db),
            "--central-db",
            str(central_db),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    assert json.loads(synced.stdout)["results"][0]["status"] == "accepted"
    brief = subprocess.run(
        command
        + [
            "brief",
            context["project_id"],
            "--central-db",
            str(central_db),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    assert "CLI PILOT" in brief.stdout
    assert "Structural integrity: STRUCTURALLY CONSISTENT" in brief.stdout


def test_standalone_source_boundary():
    root = Path(__file__).parents[1] / "src"
    forbidden = ("private_continuity_tracker", "private_workbench")
    for path in root.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert not any(item in text for item in forbidden), path
